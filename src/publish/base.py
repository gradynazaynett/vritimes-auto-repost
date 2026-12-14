"""Base publisher interface with per-platform isolation and retry with backoff."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone

from src.config import PlatformTargetConfig
from src.models import PublishResult, SlotPlan

logger = logging.getLogger(__name__)


class PublisherAdapter(ABC):
    def __init__(self, retry_attempts: int = 2, retry_backoff_seconds: float = 5.0) -> None:
        self.retry_attempts = max(0, retry_attempts)
        self.retry_backoff_seconds = max(0.5, retry_backoff_seconds)

    @abstractmethod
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
        """Publish or schedule one post to a single platform account."""

    def publish_all(
        self,
        *,
        platforms: dict[str, PlatformTargetConfig],
        slot_plan: SlotPlan,
        image_public_url: str,
        schedule_at_utc: datetime | None = None,
    ) -> list[PublishResult]:
        """Publish to all active platforms independently with exponential backoff retry."""
        results: list[PublishResult] = []
        assert slot_plan.captions is not None, "SlotPlan must contain captions before publishing."

        for platform, target in platforms.items():
            caption = (
                slot_plan.captions.caption_instagram
                if platform == "instagram"
                else slot_plan.captions.caption_default
            )
            last_error = ""
            attempts_used = 0
            succeeded: PublishResult | None = None

            for attempt in range(1, self.retry_attempts + 2):
                attempts_used = attempt
                try:
                    res = self.publish_single(
                        platform=platform,
                        target=target,
                        slot_plan=slot_plan,
                        caption=caption,
                        image_public_url=image_public_url,
                        schedule_at_utc=schedule_at_utc,
                    )
                    res.attempts = attempt
                    if res.success:
                        succeeded = res
                        break
                    last_error = res.error or "Unknown publishing error"
                except Exception as exc:
                    last_error = str(exc)

                logger.warning(
                    "Publish gagal ke %s (percobaan %d/%d): %s",
                    platform,
                    attempt,
                    self.retry_attempts + 1,
                    last_error,
                )
                if attempt <= self.retry_attempts:
                    time.sleep(self.retry_backoff_seconds * (2 ** (attempt - 1)))

            if succeeded:
                results.append(succeeded)
            else:
                results.append(
                    PublishResult(
                        platform=platform,
                        account_id=target.account_id,
                        success=False,
                        error=last_error,
                        attempts=attempts_used,
                        published_at=datetime.now(timezone.utc),
                    )
                )

        return results
