"""Telegram Bot notifier for daily plan previews, post confirmations, and error alerts."""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from src.models import DailyPlan, PublishResult, SlotPlan

logger = logging.getLogger(__name__)


def format_plan_summary_message(plan: DailyPlan) -> str:
    """Format the daily plan summary table, skipped list, and backups."""
    mode_label = "🧪 DRY RUN (Belum Diposting)" if plan.dry_run else "🚀 LIVE"
    fb_note = " (Fallback 48 jam)" if plan.used_fallback_window else ""
    lines = [
        f"*VRITIMES Auto Repost — Rencana {plan.date}* [{mode_label}]",
        f"Rentang: {plan.window_start_wib.strftime('%d %b %H:%M')} – {plan.window_end_wib.strftime('%d %b %H:%M')} WIB{fb_note}",
        "",
        "*Slot Terpilih:*",
        "```",
        f"{'Slot':<4} | {'Jam':<5} | {'Perusahaan':<18} | {'Kategori':<14} | Judul",
        "-" * 74,
    ]
    for s in plan.slots:
        comp = (s.article.company[:16] + "..") if len(s.article.company) > 18 else s.article.company
        cat = (s.article.category[:12] + "..") if len(s.article.category) > 14 else s.article.category
        short_title = (s.article.title[:38] + "...") if len(s.article.title) > 41 else s.article.title
        flag = " [LOW-RES]" if s.low_res_image else ""
        lines.append(f"#{s.slot:<3} | {s.time_wib:<5} | {comp:<18} | {cat:<14} | {short_title}{flag}")
    lines.append("```")

    if plan.backups:
        lines.append("")
        lines.append("*Cadangan:*")
        for idx, b in enumerate(plan.backups, 1):
            lines.append(f"{idx}. {b.company} — {b.title}\n   {b.url}")

    if plan.skipped:
        lines.append("")
        lines.append(f"*Dilewati hari ini ({len(plan.skipped)}):*")
        for sk in plan.skipped[:15]:
            short_t = (sk.title[:55] + "...") if len(sk.title) > 58 else sk.title
            lines.append(f"• {short_t} — _{sk.reason}_")

    return "\n".join(lines)


def format_post_result_message(
    plan_date: str, slot_plan: SlotPlan, results: list[PublishResult], dry_run: bool = False
) -> str:
    prefix = "🧪 [DRY RUN]" if dry_run else "✅ [POST SLOT]"
    lines = [
        f"*{prefix} Slot #{slot_plan.slot} ({slot_plan.time_wib} WIB) — {plan_date}*",
        f"Artikel: {slot_plan.article.title} ({slot_plan.article.company})",
        "",
    ]
    for r in results:
        if r.success:
            ref = r.permalink or r.schedule_id or r.post_id or "OK"
            lines.append(f"• {r.platform.title()}: Berhasil ({ref})")
        else:
            lines.append(f"• {r.platform.title()}: GAGAL setelah {r.attempts}x — `{r.error[:180]}`")
    return "\n".join(lines)


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str) -> None:
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}/{method}"

    def send_text(self, text: str, parse_mode: str = "Markdown") -> bool:
        if not self.enabled:
            logger.info("[Telegram disabled] Message:\n%s", text)
            return False
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    self._api_url("sendMessage"),
                    json={
                        "chat_id": self.chat_id,
                        "text": text[:4000],
                        "parse_mode": parse_mode,
                        "disable_web_page_preview": True,
                    },
                )
                if resp.status_code >= 400:
                    # Retry plain text if Markdown escaping caused 400
                    resp = client.post(
                        self._api_url("sendMessage"),
                        json={
                            "chat_id": self.chat_id,
                            "text": text[:4000],
                            "disable_web_page_preview": True,
                        },
                    )
                resp.raise_for_status()
                return True
        except Exception as exc:
            logger.error("Gagal kirim pesan Telegram: %s", exc)
            return False

    def send_photo(self, photo_path: Path, caption: str) -> bool:
        if not self.enabled:
            logger.info("[Telegram disabled] Photo %s | caption=%s", photo_path, caption[:120])
            return False
        if not photo_path.exists():
            return self.send_text(caption)
        try:
            with httpx.Client(timeout=30.0) as client:
                with photo_path.open("rb") as fh:
                    resp = client.post(
                        self._api_url("sendPhoto"),
                        data={
                            "chat_id": self.chat_id,
                            "caption": caption[:1000],
                        },
                        files={"photo": (photo_path.name, fh, "image/jpeg")},
                    )
                resp.raise_for_status()
                return True
        except Exception as exc:
            logger.error("Gagal kirim foto Telegram (%s): %s", photo_path, exc)
            return False

    def check_skip_reply(self, slot: int) -> bool:
        """Check recent Telegram updates for a 'skip' or 'skip <slot>' command."""
        if not self.enabled:
            return False
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(self._api_url("getUpdates"), params={"limit": 10})
                resp.raise_for_status()
                updates = resp.json().get("result", [])
            for upd in reversed(updates):
                msg = upd.get("message") or {}
                if str(msg.get("chat", {}).get("id", "")) != self.chat_id:
                    continue
                txt = (msg.get("text") or "").strip().lower()
                if txt in ("skip", f"skip {slot}", f"/skip {slot}", "/skip"):
                    return True
        except Exception as exc:
            logger.warning("Gagal cek perintah skip di Telegram: %s", exc)
        return False

    def notify_plan(self, plan: DailyPlan) -> None:
        self.send_text(format_plan_summary_message(plan))
        for s in plan.slots:
            if not s.captions:
                continue
            low_res_tag = " [LOW-RES IMAGE]" if s.low_res_image else ""
            header = f"Slot #{s.slot} ({s.time_wib} WIB){low_res_tag}\n\n"
            preview_caption = header + s.captions.caption_default
            if s.cover_local_path:
                self.send_photo(Path(s.cover_local_path), preview_caption)
            else:
                self.send_text(preview_caption, parse_mode="")

    def notify_post_result(
        self, plan_date: str, slot_plan: SlotPlan, results: list[PublishResult], dry_run: bool = False
    ) -> None:
        self.send_text(format_post_result_message(plan_date, slot_plan, results, dry_run=dry_run))

    def notify_error(self, stage: str, message: str) -> None:
        self.send_text(f"⚠️ *VRITIMES Auto Repost ERROR ({stage})*\n`{message[:1500]}`")
