"""Repliz Public API publisher covering Instagram, Facebook, and LinkedIn."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import httpx

from src.config import PlatformTargetConfig
from src.models import PublishResult, SlotPlan
from src.publish.base import PublisherAdapter


class ReplizPublisher(PublisherAdapter):
    """Publishes or schedules image posts via Repliz Public API (`POST /public/schedule`)."""

    def __init__(
        self,
        *,
        api_base: str,
        access_key: str,
        secret_key: str,
        retry_attempts: int = 2,
        retry_backoff_seconds: float = 5.0,
    ) -> None:
        super().__init__(
            retry_attempts=retry_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
        )
        self.api_base = api_base.rstrip("/")
        self.access_key = access_key.strip()
        self.secret_key = secret_key.strip()

    def _auth_header(self) -> str:
        if not self.access_key or not self.secret_key:
            raise ValueError(
                "REPLIZ_ACCESS_KEY dan REPLIZ_SECRET_KEY wajib diisi untuk publish via Repliz."
            )
        raw = f"{self.access_key}:{self.secret_key}".encode("utf-8")
        return f"Basic {base64.b64encode(raw).decode('ascii')}"

    def publish_single(
        self,
        *,
        platform: str,
        target: PlatformTargetConfig,
        slot_plan: SlotPlan,
        caption: str,
        image_public_url: str,
        schedule_at_utc: datetime | None = None,
    ) -> PublishResult:
        if not image_public_url or not image_public_url.startswith("https://"):
            raise ValueError(
                f"URL gambar publik HTTPS dibutuhkan untuk publish ke {platform} (got: {image_public_url!r})."
            )

        now_utc = datetime.now(timezone.utc)
        # Repliz requires scheduleAt to be in the future (UTC ISO 8601).
        target_utc = schedule_at_utc if (schedule_at_utc and schedule_at_utc > now_utc + timedelta(seconds=30)) else (now_utc + timedelta(seconds=60))
        schedule_iso = target_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        payload = {
            "accountId": target.account_id,
            "type": "image",
            "title": slot_plan.article.title[:120],
            "description": caption,
            "scheduleAt": schedule_iso,
            "medias": [
                {
                    "type": "image",
                    "url": image_public_url,
                    "alt": f"{slot_plan.article.title} — {slot_plan.article.company}",
                }
            ],
            "topic": f"vritimes-slot-{slot_plan.slot}",
        }

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.api_base}/schedule",
                headers={
                    "Authorization": self._auth_header(),
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            if resp.status_code >= 400:
                return PublishResult(
                    platform=platform,
                    account_id=target.account_id,
                    success=False,
                    error=f"HTTP {resp.status_code}: {resp.text[:300]}",
                    published_at=now_utc,
                )
            data = resp.json()

        schedule_id = str(data.get("id") or data.get("_id") or data.get("data", {}).get("id") or "")
        post_id = str(data.get("postId") or data.get("data", {}).get("postId") or "")
        permalink = str(data.get("permalink") or data.get("url") or data.get("data", {}).get("permalink") or "")

        return PublishResult(
            platform=platform,
            account_id=target.account_id,
            success=True,
            post_id=post_id,
            schedule_id=schedule_id,
            permalink=permalink,
            published_at=now_utc,
        )
