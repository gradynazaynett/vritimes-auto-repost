"""SQLite persistence for posted article history and deduplication."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from src.models import PublishResult


def normalize_url(url: str) -> str:
    """Normalize article URL for reliable deduplication."""
    raw = url.strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, "", ""))


def normalize_title(title: str) -> str:
    """Normalize headline for duplicate checking (case/whitespace/punctuation tolerant)."""
    cleaned = re.sub(r"[^\w\s]", " ", title.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


class HistoryDB:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS posted_articles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL,
                    normalized_url TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    normalized_title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    category TEXT DEFAULT '',
                    plan_date TEXT NOT NULL,
                    slot INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_posted_norm_title
                    ON posted_articles (normalized_title);

                CREATE TABLE IF NOT EXISTS platform_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    article_id INTEGER NOT NULL,
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    post_id TEXT DEFAULT '',
                    schedule_id TEXT DEFAULT '',
                    permalink TEXT DEFAULT '',
                    error TEXT DEFAULT '',
                    attempts INTEGER DEFAULT 1,
                    published_at TEXT NOT NULL,
                    FOREIGN KEY (article_id) REFERENCES posted_articles(id)
                );
                """
            )

    def is_duplicate(self, url: str, title: str) -> bool:
        norm_url = normalize_url(url)
        norm_title = normalize_title(title)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM posted_articles
                WHERE normalized_url = ? OR normalized_title = ?
                LIMIT 1
                """,
                (norm_url, norm_title),
            ).fetchone()
            return row is not None

    def record_article_post(
        self,
        *,
        url: str,
        title: str,
        company: str,
        category: str,
        plan_date: str,
        slot: int,
        results: list[PublishResult],
    ) -> int:
        norm_url = normalize_url(url)
        norm_title = normalize_title(title)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO posted_articles (
                    url, normalized_url, title, normalized_title,
                    company, category, plan_date, slot, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(normalized_url) DO UPDATE SET
                    plan_date = excluded.plan_date,
                    slot = excluded.slot
                RETURNING id
                """,
                (url, norm_url, title, norm_title, company, category, plan_date, slot, now_iso),
            )
            article_id = int(cur.fetchone()["id"])
            for res in results:
                pub_at = (res.published_at or datetime.now(timezone.utc)).isoformat()
                conn.execute(
                    """
                    INSERT INTO platform_posts (
                        article_id, platform, account_id, status,
                        post_id, schedule_id, permalink, error, attempts, published_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        article_id,
                        res.platform,
                        res.account_id,
                        "success" if res.success else "failed",
                        res.post_id,
                        res.schedule_id,
                        res.permalink,
                        res.error,
                        res.attempts,
                        pub_at,
                    ),
                )
            return article_id

    def get_posts_for_date(self, plan_date: str) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT a.plan_date, a.slot, a.title, a.company, a.url,
                       p.platform, p.status, p.post_id, p.schedule_id, p.permalink, p.error
                FROM posted_articles a
                LEFT JOIN platform_posts p ON p.article_id = a.id
                WHERE a.plan_date = ?
                ORDER BY a.slot ASC, p.platform ASC
                """,
                (plan_date,),
            ).fetchall()
            return [dict(r) for r in rows]
