"""Configuration loader combining config.yaml and .env secrets."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SourceConfig(BaseModel):
    base_url: str = "https://www.vritimes.com/id"
    user_agent: str = "VRITIMES-AutoRepost/1.0 (+https://www.vritimes.com/id)"
    request_delay_seconds: float = 1.2
    timeout_seconds: float = 25.0
    max_pages: int = 4
    min_candidates_before_fallback: int = 3
    fallback_hours: int = 48


class LLMConfig(BaseModel):
    model: str = "gemini-3.5-flash-lite"
    temperature: float = 0.2


class SlotConfig(BaseModel):
    number: int
    time_wib: str
    theme: str


class SelectionConfig(BaseModel):
    min_word_count: int = 150
    max_per_company: int = 1
    backup_count: int = 2


class CoverConfig(BaseModel):
    width: int = 1080
    height: int = 1350
    min_source_width: int = 1000
    max_file_size_mb: float = 8.0
    jpeg_quality: int = 92
    logo_path: str = "assets/logo-vritimes-white.png"
    template_path: str = "templates/cover.html"


class PlatformTargetConfig(BaseModel):
    enabled: bool = True
    account_id: str = ""
    account_name: str = ""


class PublishingConfig(BaseModel):
    provider: Literal["repliz"] = "repliz"
    repliz_api_base: str = "https://api.repliz.com/public"
    use_repliz_native_schedule: bool = False
    retry_attempts: int = 2
    retry_backoff_seconds: float = 5.0
    platforms: dict[str, PlatformTargetConfig] = Field(default_factory=dict)


class PathsConfig(BaseModel):
    db_path: str = "data/history.db"
    data_dir: str = "data"
    output_dir: str = "output"
    linkinbio_path: str = "data/linkinbio.json"


class AppConfig(BaseModel):
    timezone: str = "Asia/Jakarta"
    source: SourceConfig = Field(default_factory=SourceConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    slots: list[SlotConfig] = Field(default_factory=list)
    selection: SelectionConfig = Field(default_factory=SelectionConfig)
    cover: CoverConfig = Field(default_factory=CoverConfig)
    publishing: PublishingConfig = Field(default_factory=PublishingConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    dry_run: bool = True
    pause: bool = False
    review_window_minutes: int = 0

    gemini_api_key: str = ""

    repliz_access_key: str = ""
    repliz_secret_key: str = ""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    public_media_base_url: str = ""

    vritimes_feed_url: str = ""
    vritimes_auth_header: str = ""


class RuntimeConfig(BaseModel):
    root_dir: Path
    app: AppConfig
    env: EnvSettings

    def resolve_path(self, relative_or_abs: str) -> Path:
        p = Path(relative_or_abs)
        return p if p.is_absolute() else (self.root_dir / p)

    def is_paused(self) -> bool:
        """Check both PAUSE env var and optional PAUSE kill-switch file at project root."""
        if self.env.pause:
            return True
        pause_file = self.root_dir / "PAUSE"
        if pause_file.exists():
            content = pause_file.read_text(encoding="utf-8").strip().lower()
            return content in ("", "1", "true", "yes", "on")
        return False

    def active_platforms(self) -> dict[str, PlatformTargetConfig]:
        return {
            name: cfg
            for name, cfg in self.app.publishing.platforms.items()
            if cfg.enabled and cfg.account_id
        }


def load_config(
    config_path: str | Path = "config.yaml",
    root_dir: str | Path | None = None,
) -> RuntimeConfig:
    root = Path(root_dir).resolve() if root_dir else Path.cwd().resolve()
    cfg_file = Path(config_path)
    if not cfg_file.is_absolute():
        cfg_file = root / cfg_file
    raw = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
    app_cfg = AppConfig.model_validate(raw or {})
    env_cfg = EnvSettings(_env_file=root / ".env")
    return RuntimeConfig(root_dir=root, app=app_cfg, env=env_cfg)
