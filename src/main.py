"""CLI entry point: python -m src.main [plan | post --slot N | report]."""

from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import typer

from src.caption import generate_verified_caption
from src.config import load_config
from src.db import HistoryDB
from src.fetch import BotCheckpointError, FetchError, VRITimesFetcher, WIB
from src.hosting import build_public_cover_url, update_linkinbio, upload_to_repliz_storage
from src.models import DailyPlan, PublishResult
from src.notify import TelegramNotifier, format_plan_summary_message
from src.publish.repliz import ReplizPublisher
from src.render import render_cover_image
from src.select import apply_hard_filters, rank_and_select_articles

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Prevent httpx from logging full Telegram bot URLs containing bot tokens
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("vritimes")

app = typer.Typer(help="VRITIMES Indonesia Auto Repost CLI")


def _parse_wib_date(date_str: str | None) -> tuple[str, datetime]:
    now = datetime.now(WIB)
    if not date_str:
        return now.strftime("%Y-%m-%d"), now
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(
        hour=8, minute=30, second=0, microsecond=0, tzinfo=WIB
    )
    return date_str, dt


def wib_slot_to_utc(plan_date: str, time_wib: str) -> datetime:
    """Convert a WIB date + HH:MM slot string to a timezone-aware UTC datetime."""
    hour, minute = (int(part) for part in time_wib.split(":"))
    wib_dt = datetime.strptime(plan_date, "%Y-%m-%d").replace(
        hour=hour, minute=minute, second=0, microsecond=0, tzinfo=WIB
    )
    return wib_dt.astimezone(timezone.utc)


def _plan_file_path(data_dir: Path, plan_date: str) -> Path:
    return data_dir / f"plan-{plan_date}.json"


@app.command()
def plan(
    date: str | None = typer.Option(None, "--date", help="Tanggal rencana YYYY-MM-DD (WIB)."),
    dry_run: bool | None = typer.Option(
        None, "--dry-run/--no-dry-run", help="Override DRY_RUN dari .env."
    ),
    fixture: Path | None = typer.Option(
        None, "--fixture", help="Path file JSON artikel lokal untuk uji offline."
    ),
    force: bool = typer.Option(
        False, "--force", help="Paksa buat ulang plan meski file plan hari ini sudah ada."
    ),
    config_path: Path = typer.Option(Path("config.yaml"), "--config", help="Path config.yaml."),
) -> None:
    """Ambil kandidat VRITIMES, pilih 3 slot, buat caption terverifikasi & cover 1080x1350."""
    cfg = load_config(config_path)
    effective_dry_run = cfg.env.dry_run if dry_run is None else dry_run
    plan_date, now_wib = _parse_wib_date(date)

    data_dir = cfg.resolve_path(cfg.app.paths.data_dir)
    plan_file = _plan_file_path(data_dir, plan_date)
    if plan_file.exists() and not force:
        logger.info(
            "Plan untuk %s sudah ada di %s — lewati (gunakan --force untuk buat ulang).",
            plan_date,
            plan_file,
        )
        typer.echo(f"Plan untuk {plan_date} sudah ada ({plan_file}) — dilewati.")
        return

    notifier = TelegramNotifier(cfg.env.telegram_bot_token, cfg.env.telegram_chat_id)
    db = HistoryDB(cfg.resolve_path(cfg.app.paths.db_path))

    fetcher = VRITimesFetcher(
        cfg.app.source,
        auth_header=cfg.env.vritimes_auth_header,
        feed_url=cfg.env.vritimes_feed_url,
        min_source_width=cfg.app.cover.min_source_width,
    )

    try:
        candidates, win_start, win_end, used_fallback = fetcher.fetch_candidates(
            now_wib=now_wib,
            fixture_path=fixture,
        )
    except (BotCheckpointError, FetchError) as exc:
        logger.error("Fetch VRITIMES gagal: %s", exc)
        notifier.notify_error("plan/fetch", str(exc))
        raise typer.Exit(code=1)

    logger.info(
        "Ditemukan %d kandidat pada rentang %s – %s WIB (fallback=%s)",
        len(candidates),
        win_start.strftime("%Y-%m-%d %H:%M"),
        win_end.strftime("%Y-%m-%d %H:%M"),
        used_fallback,
    )

    filtered, hard_skipped = apply_hard_filters(
        candidates, db=db, selection_cfg=cfg.app.selection
    )
    logger.info("Lolos hard-filter: %d | Ditolak hard-filter: %d", len(filtered), len(hard_skipped))

    slots, backups, llm_skipped = rank_and_select_articles(
        filtered,
        slots_cfg=cfg.app.slots,
        selection_cfg=cfg.app.selection,
        llm_cfg=cfg.app.llm,
        gemini_api_key=cfg.env.gemini_api_key,
    )

    output_day_dir = cfg.resolve_path(cfg.app.paths.output_dir) / plan_date
    linkinbio_path = cfg.resolve_path(cfg.app.paths.linkinbio_path)

    for slot_plan in slots:
        slot_plan.captions = generate_verified_caption(
            slot_plan.article,
            llm_cfg=cfg.app.llm,
            gemini_api_key=cfg.env.gemini_api_key,
        )
        cover_path = output_day_dir / f"slot-{slot_plan.slot}.jpg"
        diag = render_cover_image(
            headline=slot_plan.article.title,
            image_source=slot_plan.article.company,
            bg_image_url_or_path=slot_plan.article.image_url,
            output_path=cover_path,
            cover_cfg=cfg.app.cover,
            root_dir=cfg.root_dir,
            user_agent=cfg.app.source.user_agent,
        )
        slot_plan.cover_local_path = str(cover_path)
        slot_plan.low_res_image = bool(diag.get("low_res"))
        slot_plan.cover_public_url = build_public_cover_url(
            cfg.env.public_media_base_url, plan_date, slot_plan.slot
        )
        update_linkinbio(
            linkinbio_path,
            plan_date=plan_date,
            slot=slot_plan.slot,
            title=slot_plan.article.title,
            company=slot_plan.article.company,
            url=slot_plan.article.url,
        )

    daily_plan = DailyPlan(
        date=plan_date,
        generated_at=datetime.now(WIB),
        window_start_wib=win_start,
        window_end_wib=win_end,
        used_fallback_window=used_fallback,
        dry_run=effective_dry_run,
        slots=slots,
        backups=backups,
        skipped=[*hard_skipped, *llm_skipped],
    )

    data_dir = cfg.resolve_path(cfg.app.paths.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    plan_file = _plan_file_path(data_dir, plan_date)
    plan_file.write_text(daily_plan.model_dump_json(indent=2), encoding="utf-8")

    summary = format_plan_summary_message(daily_plan)
    typer.echo(summary)
    typer.echo(f"\nPlan tersimpan di: {plan_file}")
    notifier.notify_plan(daily_plan)


@app.command()
def post(
    slot: int = typer.Option(..., "--slot", min=1, max=3, help="Nomor slot (1, 2, atau 3)."),
    date: str | None = typer.Option(None, "--date", help="Tanggal rencana YYYY-MM-DD (WIB)."),
    dry_run: bool | None = typer.Option(
        None, "--dry-run/--no-dry-run", help="Override DRY_RUN dari .env."
    ),
    config_path: Path = typer.Option(Path("config.yaml"), "--config", help="Path config.yaml."),
) -> None:
    """Publish 1 slot dari plan harian ke semua platform aktif (IG, FB, LinkedIn via Repliz)."""
    cfg = load_config(config_path)
    effective_dry_run = cfg.env.dry_run if dry_run is None else dry_run
    plan_date, _ = _parse_wib_date(date)
    notifier = TelegramNotifier(cfg.env.telegram_bot_token, cfg.env.telegram_chat_id)

    if cfg.is_paused():
        msg = f"PAUSE aktif — posting slot #{slot} ({plan_date}) dibatalkan."
        logger.warning(msg)
        notifier.send_text(f"⏸️ {msg}")
        raise typer.Exit(code=0)

    data_dir = cfg.resolve_path(cfg.app.paths.data_dir)
    plan_file = _plan_file_path(data_dir, plan_date)
    if not plan_file.exists():
        msg = f"File plan tidak ditemukan: {plan_file}"
        logger.error(msg)
        notifier.notify_error(f"post/slot-{slot}", msg)
        raise typer.Exit(code=1)

    daily_plan = DailyPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    slot_plan = next((s for s in daily_plan.slots if s.slot == slot), None)
    if not slot_plan:
        msg = f"Slot #{slot} tidak ada di {plan_file}"
        logger.warning(msg)
        notifier.send_text(f"ℹ️ {msg}")
        raise typer.Exit(code=0)

    if slot_plan.status == "posted":
        msg = f"Slot #{slot} ({plan_date}) sudah berstatus posted — lewati untuk mencegah double-post."
        logger.info(msg)
        typer.echo(msg)
        return

    # Optional review window skip check
    skip_marker = data_dir / f"skip-{plan_date}-slot-{slot}"
    if skip_marker.exists() or (
        cfg.env.review_window_minutes > 0 and notifier.check_skip_reply(slot)
    ):
        slot_plan.status = "skipped"
        plan_file.write_text(daily_plan.model_dump_json(indent=2), encoding="utf-8")
        msg = f"Slot #{slot} ({plan_date}) dibatalkan sesuai perintah skip."
        logger.info(msg)
        notifier.send_text(f"⏭️ {msg}")
        raise typer.Exit(code=0)

    active_platforms = cfg.active_platforms()
    if not active_platforms:
        logger.warning("Tidak ada platform aktif di config.yaml.")
        raise typer.Exit(code=0)

    if effective_dry_run:
        results = [
            PublishResult(
                platform=p,
                account_id=target.account_id,
                success=True,
                post_id="DRY_RUN",
                permalink="(dry-run: tidak diposting)",
                published_at=datetime.now(timezone.utc),
            )
            for p, target in active_platforms.items()
        ]
        typer.echo(f"[DRY RUN] Slot #{slot} ({plan_date}) siap untuk: {list(active_platforms)}")
        notifier.notify_post_result(plan_date, slot_plan, results, dry_run=True)
        return

    # Resolve public HTTPS image URL (PUBLIC_MEDIA_BASE_URL or Repliz Storage upload)
    image_url = slot_plan.cover_public_url
    if not image_url and slot_plan.cover_local_path:
        cover_file = Path(slot_plan.cover_local_path)
        if cover_file.exists():
            image_url = upload_to_repliz_storage(
                cover_file,
                api_base=cfg.app.publishing.repliz_api_base,
                access_key=cfg.env.repliz_access_key,
                secret_key=cfg.env.repliz_secret_key,
            )
            slot_plan.cover_public_url = image_url

    publisher = ReplizPublisher(
        api_base=cfg.app.publishing.repliz_api_base,
        access_key=cfg.env.repliz_access_key,
        secret_key=cfg.env.repliz_secret_key,
        retry_attempts=cfg.app.publishing.retry_attempts,
        retry_backoff_seconds=cfg.app.publishing.retry_backoff_seconds,
    )

    sched_utc = (
        wib_slot_to_utc(plan_date, slot_plan.time_wib)
        if cfg.app.publishing.use_repliz_native_schedule
        else None
    )
    results = publisher.publish_all(
        platforms=active_platforms,
        slot_plan=slot_plan,
        image_public_url=image_url,
        schedule_at_utc=sched_utc,
    )

    db = HistoryDB(cfg.resolve_path(cfg.app.paths.db_path))
    if any(r.success for r in results):
        db.record_article_post(
            url=slot_plan.article.url,
            title=slot_plan.article.title,
            company=slot_plan.article.company,
            category=slot_plan.article.category,
            plan_date=plan_date,
            slot=slot,
            results=results,
        )

    if all(r.success for r in results):
        slot_plan.status = "posted"
    elif any(r.success for r in results):
        slot_plan.status = "partial"
    else:
        slot_plan.status = "failed"

    plan_file.write_text(daily_plan.model_dump_json(indent=2), encoding="utf-8")
    notifier.notify_post_result(plan_date, slot_plan, results, dry_run=False)

    if slot_plan.status == "failed":
        raise typer.Exit(code=1)


def _wait_for_public_urls(urls: list[str], timeout_seconds: int = 120) -> None:
    """Wait until GitHub Pages finishes deploying the newly pushed cover JPEGs (HTTP 200)."""
    pending = [u for u in urls if u and u.startswith("https://")]
    if not pending or timeout_seconds <= 0:
        return
    deadline = time.monotonic() + timeout_seconds
    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        while pending and time.monotonic() < deadline:
            still_missing: list[str] = []
            for url in pending:
                try:
                    resp = client.head(url)
                    if resp.status_code != 200:
                        still_missing.append(url)
                except Exception:
                    still_missing.append(url)
            if not still_missing:
                logger.info("Semua URL cover publik sudah aktif (HTTP 200 OK).")
                return
            pending = still_missing
            logger.info("Menunggu %d cover aktif di GitHub Pages...", len(pending))
            time.sleep(6)
    if pending:
        logger.warning("Timeout menunggu URL cover publik: %s", pending)


@app.command("schedule-all")
def schedule_all(
    date: str | None = typer.Option(None, "--date", help="Tanggal rencana YYYY-MM-DD (WIB)."),
    dry_run: bool | None = typer.Option(
        None, "--dry-run/--no-dry-run", help="Override DRY_RUN dari .env."
    ),
    wait_media_seconds: int = typer.Option(
        120, "--wait-media-seconds", help="Batas tunggu (detik) agar cover aktif di GitHub Pages."
    ),
    config_path: Path = typer.Option(Path("config.yaml"), "--config", help="Path config.yaml."),
) -> None:
    """Jadwalkan semua slot hari ini langsung ke Repliz (09:00, 13:00, 16:00 WIB)."""
    cfg = load_config(config_path)
    effective_dry_run = cfg.env.dry_run if dry_run is None else dry_run
    plan_date, _ = _parse_wib_date(date)
    notifier = TelegramNotifier(cfg.env.telegram_bot_token, cfg.env.telegram_chat_id)

    if cfg.is_paused():
        msg = f"PAUSE aktif — penjadwalan otomatis ({plan_date}) dibatalkan."
        logger.warning(msg)
        notifier.send_text(f"⏸️ {msg}")
        return

    data_dir = cfg.resolve_path(cfg.app.paths.data_dir)
    plan_file = _plan_file_path(data_dir, plan_date)
    if not plan_file.exists():
        msg = f"File plan tidak ditemukan: {plan_file}"
        logger.error(msg)
        notifier.notify_error("schedule-all", msg)
        raise typer.Exit(code=1)

    daily_plan = DailyPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    pending_slots = [s for s in daily_plan.slots if s.status not in ("posted", "skipped")]
    if not pending_slots:
        typer.echo(f"Semua slot untuk {plan_date} sudah berstatus posted/skipped.")
        return

    if effective_dry_run:
        typer.echo(f"[DRY RUN] schedule-all ({plan_date}): {len(pending_slots)} slot siap dijadwalkan (tidak diposting).")
        return

    active_platforms = cfg.active_platforms()
    if not active_platforms:
        logger.warning("Tidak ada platform aktif di config.yaml.")
        return

    _wait_for_public_urls(
        [s.cover_public_url for s in pending_slots], timeout_seconds=wait_media_seconds
    )

    publisher = ReplizPublisher(
        api_base=cfg.app.publishing.repliz_api_base,
        access_key=cfg.env.repliz_access_key,
        secret_key=cfg.env.repliz_secret_key,
        retry_attempts=cfg.app.publishing.retry_attempts,
        retry_backoff_seconds=cfg.app.publishing.retry_backoff_seconds,
    )
    db = HistoryDB(cfg.resolve_path(cfg.app.paths.db_path))

    now_utc = datetime.now(timezone.utc)
    past_slot_offset_min = 1
    any_failed = False

    for slot_plan in pending_slots:
        if db.is_duplicate(slot_plan.article.url, slot_plan.article.title):
            logger.info("Slot #%d sudah tercatat di DB — lewati.", slot_plan.slot)
            slot_plan.status = "posted"
            continue

        image_url = slot_plan.cover_public_url
        if not image_url and slot_plan.cover_local_path:
            cover_file = Path(slot_plan.cover_local_path)
            if cover_file.exists():
                image_url = upload_to_repliz_storage(
                    cover_file,
                    api_base=cfg.app.publishing.repliz_api_base,
                    access_key=cfg.env.repliz_access_key,
                    secret_key=cfg.env.repliz_secret_key,
                )
                slot_plan.cover_public_url = image_url

        target_utc = wib_slot_to_utc(plan_date, slot_plan.time_wib)
        if target_utc <= now_utc + timedelta(seconds=45):
            # Jika sudah melewati jam slot (mis. run siang/manual), jadwalkan bergiliran +1m, +3m, +5m
            target_utc = now_utc + timedelta(minutes=past_slot_offset_min)
            past_slot_offset_min += 2

        results = publisher.publish_all(
            platforms=active_platforms,
            slot_plan=slot_plan,
            image_public_url=image_url,
            schedule_at_utc=target_utc,
        )

        if any(r.success for r in results):
            db.record_article_post(
                url=slot_plan.article.url,
                title=slot_plan.article.title,
                company=slot_plan.article.company,
                category=slot_plan.article.category,
                plan_date=plan_date,
                slot=slot_plan.slot,
                results=results,
            )

        if all(r.success for r in results):
            slot_plan.status = "posted"
        elif any(r.success for r in results):
            slot_plan.status = "partial"
        else:
            slot_plan.status = "failed"
            any_failed = True

        notifier.notify_post_result(plan_date, slot_plan, results, dry_run=False)

    plan_file.write_text(daily_plan.model_dump_json(indent=2), encoding="utf-8")
    if any_failed:
        raise typer.Exit(code=1)


@app.command()
def report(
    date: str | None = typer.Option(None, "--date", help="Tanggal laporan YYYY-MM-DD (WIB)."),
    config_path: Path = typer.Option(Path("config.yaml"), "--config", help="Path config.yaml."),
) -> None:
    """Tampilkan dan kirim ringkasan harian (plan + status posting tiap platform)."""
    cfg = load_config(config_path)
    plan_date, _ = _parse_wib_date(date)
    data_dir = cfg.resolve_path(cfg.app.paths.data_dir)
    plan_file = _plan_file_path(data_dir, plan_date)
    db = HistoryDB(cfg.resolve_path(cfg.app.paths.db_path))
    notifier = TelegramNotifier(cfg.env.telegram_bot_token, cfg.env.telegram_chat_id)

    lines = [f"*Laporan Harian VRITIMES Auto Repost — {plan_date}*", ""]
    if plan_file.exists():
        daily_plan = DailyPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
        lines.append(format_plan_summary_message(daily_plan))
        lines.append("")

    rows = db.get_posts_for_date(plan_date)
    if rows:
        lines.append("*Riwayat Publish Database:*")
        for r in rows:
            ref = r["permalink"] or r["schedule_id"] or r["post_id"] or r["error"]
            lines.append(f"• Slot #{r['slot']} | {r['platform']} | {r['status']} | {ref}")
    else:
        lines.append("_Belum ada post tercatat di database untuk tanggal ini._")

    report_text = "\n".join(lines)
    typer.echo(report_text)
    notifier.send_text(report_text)


if __name__ == "__main__":
    app()
