"""Unit tests for SQLite history deduplication and post tracking."""

from pathlib import Path

from src.db import HistoryDB, normalize_title, normalize_url
from src.models import PublishResult


def test_url_and_title_deduplication(tmp_path: Path):
    db = HistoryDB(tmp_path / "history.db")
    url = "https://www.vritimes.com/id/articles/sucofindo-hut-70/"
    title = "Rayakan HUT ke-70, SUCOFINDO Hadirkan Perluas Akses Air Bersih"

    assert db.is_duplicate(url, title) is False

    db.record_article_post(
        url=url,
        title=title,
        company="SUCOFINDO",
        category="CSR",
        plan_date="2026-12-14",
        slot=2,
        results=[
            PublishResult(
                platform="instagram",
                account_id="6b1f6dcabef4036675616520",
                success=True,
                schedule_id="sched-123",
            )
        ],
    )

    # Same URL without www / trailing slash / query param -> still duplicate!
    assert db.is_duplicate("https://vritimes.com/id/articles/sucofindo-hut-70?utm_source=ig", "Different Title") is True
    # Different URL but same headline (ignoring case & punctuation) -> still duplicate!
    assert db.is_duplicate(
        "https://www.vritimes.com/id/articles/other-slug",
        "rayakan hut ke 70 sucofindo hadirkan perluas akses air bersih",
    ) is True

    rows = db.get_posts_for_date("2026-12-14")
    assert len(rows) == 1
    assert rows[0]["schedule_id"] == "sched-123"


def test_normalization_helpers():
    assert normalize_url("https://www.VRITIMES.com/id/articles/abc/?ref=1") == "https://vritimes.com/id/articles/abc"
    assert normalize_title("  Judul: Uji-Coba!!  ") == "judul uji coba"
