"""Pydantic data models shared across the pipeline."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Article(BaseModel):
    url: str
    title: str
    company: str
    published_at: datetime
    category: str = "Umum"
    image_url: str = ""
    raw_image_url: str = ""
    body: str = ""
    image_width: int | None = None
    image_height: int | None = None
    low_res: bool = False

    @property
    def word_count(self) -> int:
        return len(self.body.split())


class SkippedArticle(BaseModel):
    url: str
    title: str
    company: str = ""
    reason: str


class QuoteItem(BaseModel):
    quote: str
    speaker_name: str
    speaker_role: str = ""


class FactExtraction(BaseModel):
    key_facts: list[str] = Field(default_factory=list)
    key_numbers: list[str] = Field(default_factory=list)
    direct_quote: QuoteItem | None = None
    external_sources: list[str] = Field(default_factory=list)
    verified_numbers: list[str] = Field(default_factory=list)
    dropped_numbers: list[str] = Field(default_factory=list)
    quote_verified: bool = False


class CaptionBundle(BaseModel):
    caption_default: str
    caption_instagram: str
    hashtags: list[str] = Field(default_factory=list)
    word_count: int = 0
    facts: FactExtraction = Field(default_factory=FactExtraction)


class SlotPlan(BaseModel):
    slot: int
    time_wib: str
    theme: str
    article: Article
    selection_reason: str = ""
    captions: CaptionBundle | None = None
    cover_local_path: str = ""
    cover_public_url: str = ""
    low_res_image: bool = False
    status: Literal["planned", "posted", "partial", "failed", "skipped"] = "planned"


class BackupArticle(BaseModel):
    url: str
    title: str
    company: str
    category: str = "Umum"
    reason: str = ""


class DailyPlan(BaseModel):
    date: str  # YYYY-MM-DD (WIB)
    generated_at: datetime
    window_start_wib: datetime
    window_end_wib: datetime
    used_fallback_window: bool = False
    dry_run: bool = True
    slots: list[SlotPlan] = Field(default_factory=list)
    backups: list[BackupArticle] = Field(default_factory=list)
    skipped: list[SkippedArticle] = Field(default_factory=list)


class PublishResult(BaseModel):
    platform: str
    account_id: str
    success: bool
    post_id: str = ""
    schedule_id: str = ""
    permalink: str = ""
    error: str = ""
    attempts: int = 1
    published_at: datetime | None = None
