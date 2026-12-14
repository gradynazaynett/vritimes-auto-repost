"""Playwright HTML -> 1080x1350 JPEG cover renderer matching VRITIMES Article Repost template."""

from __future__ import annotations

import base64
import html
import logging
import mimetypes
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image
from playwright.sync_api import sync_playwright

from src.config import CoverConfig

logger = logging.getLogger(__name__)


def _file_to_data_uri(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    mime = mime or "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _fetch_image_as_data_uri(
    image_url_or_path: str,
    *,
    user_agent: str = "VRITIMES-AutoRepost/1.0",
    min_source_width: int = 1000,
) -> tuple[str, int | None, int | None, bool]:
    """Load local or remote image into a data URI and return (uri, width, height, low_res)."""
    raw = (image_url_or_path or "").strip()
    if not raw:
        # Solid dark fallback canvas if an article unexpectedly lacks an image
        buf = BytesIO()
        Image.new("RGB", (1080, 1350), color=(18, 28, 52)).save(buf, format="JPEG", quality=90)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}", 1080, 1350, True

    if raw.startswith("file://"):
        local_path = Path(raw.removeprefix("file://"))
        content = local_path.read_bytes()
    elif Path(raw).exists():
        content = Path(raw).read_bytes()
    else:
        with httpx.Client(
            headers={
                "User-Agent": user_agent,
                "Accept": "image/jpeg, image/png, image/webp;q=0.9, */*;q=0.8",
            },
            timeout=25.0,
        ) as client:
            resp = client.get(raw, follow_redirects=True)
            resp.raise_for_status()
            content = resp.content
            resp_ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()

    w, h = None, None
    mime = "image/jpeg"
    try:
        with Image.open(BytesIO(content)) as img:
            w, h = img.size
            fmt = (img.format or "JPEG").lower()
            mime = "image/jpeg" if fmt in ("jpg", "jpeg") else f"image/{fmt}"
    except Exception:
        # Chromium natively decodes AVIF/WebP even if Pillow lacks a codec plugin
        if "resp_ct" in locals() and resp_ct.startswith("image/"):
            mime = resp_ct

    b64 = base64.b64encode(content).decode("ascii")
    low_res = (w < min_source_width) if w is not None else False
    return f"data:{mime};base64,{b64}", w, h, low_res


def render_cover_image(
    *,
    headline: str,
    image_source: str,
    bg_image_url_or_path: str,
    output_path: Path,
    cover_cfg: CoverConfig,
    root_dir: Path,
    user_agent: str = "VRITIMES-AutoRepost/1.0",
) -> dict:
    """Render a 1080x1350 JPEG cover (< 8 MB) and return layout & image diagnostics."""
    template_path = root_dir / cover_cfg.template_path
    logo_path = root_dir / cover_cfg.logo_path
    decor_path = root_dir / "assets/decor-strip.svg"

    bg_uri, src_w, src_h, low_res = _fetch_image_as_data_uri(
        bg_image_url_or_path,
        user_agent=user_agent,
        min_source_width=cover_cfg.min_source_width,
    )
    logo_uri = _file_to_data_uri(logo_path)
    decor_uri = _file_to_data_uri(decor_path)

    rendered_html = (
        template_path.read_text(encoding="utf-8")
        .replace("{{BG_IMAGE_URI}}", bg_uri)
        .replace("{{LOGO_URI}}", logo_uri)
        .replace("{{DECOR_URI}}", decor_uri)
        .replace("{{HEADLINE}}", html.escape(headline.strip()))
        .replace("{{IMAGE_SOURCE}}", html.escape(image_source.strip()))
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    max_bytes = int(cover_cfg.max_file_size_mb * 1024 * 1024)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": cover_cfg.width, "height": cover_cfg.height},
            device_scale_factor=1,
        )
        page.set_content(rendered_html, wait_until="load")
        metrics = page.evaluate("window.fitHeadline()")

        quality = cover_cfg.jpeg_quality
        while True:
            img_bytes = page.screenshot(type="jpeg", quality=quality)
            if len(img_bytes) <= max_bytes or quality <= 60:
                break
            quality -= 6

        browser.close()

    output_path.write_bytes(img_bytes)
    size_kb = round(len(img_bytes) / 1024, 1)
    logger.info(
        "Rendered cover %s (%s KB, font=%spx, lines=%s, clearance=%spx, low_res=%s)",
        output_path,
        size_kb,
        metrics.get("fontSize"),
        metrics.get("lines"),
        metrics.get("clearancePx"),
        low_res,
    )
    return {
        "output_path": str(output_path),
        "size_bytes": len(img_bytes),
        "source_width": src_w,
        "source_height": src_h,
        "low_res": low_res,
        **metrics,
    }
