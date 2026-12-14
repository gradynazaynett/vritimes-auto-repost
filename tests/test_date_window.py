"""Unit tests for WIB date-window rules (weekday, Monday weekend coverage, 48h fallback) & image URL normalization."""

from datetime import datetime
from zoneinfo import ZoneInfo

from src.fetch import compute_date_window, normalize_imagedelivery_url, parse_indonesian_datetime

WIB = ZoneInfo("Asia/Jakarta")


def test_tuesday_covers_previous_business_day_monday():
    # Tuesday 2026-12-15 08:30 WIB -> should start Monday 2026-12-14 00:00 WIB
    now = datetime(2026, 12, 15, 8, 30, tzinfo=WIB)
    start, end = compute_date_window(now, fallback=False)
    assert start == datetime(2026, 12, 14, 0, 0, tzinfo=WIB)
    assert end == now


def test_monday_covers_saturday_and_sunday():
    # Monday 2026-12-14 08:30 WIB -> must cover Saturday (12 Dec) & Sunday (13 Dec)
    now = datetime(2026, 12, 14, 8, 30, tzinfo=WIB)
    assert now.weekday() == 0  # Verify 2026-12-14 is indeed Monday
    start, end = compute_date_window(now, fallback=False)
    assert start == datetime(2026, 12, 12, 0, 0, tzinfo=WIB)
    assert end == now


def test_fallback_48_hours_window():
    now = datetime(2026, 12, 16, 8, 30, tzinfo=WIB)
    start, end = compute_date_window(now, fallback=True, fallback_hours=48)
    assert start == datetime(2026, 12, 14, 8, 30, tzinfo=WIB)
    assert end == now


def test_imagedelivery_converts_padded_variant_to_public():
    padded = "https://imagedelivery.net/abc123hash/img-uuid-999/w=1200,h=630,fit=pad"
    expected = "https://imagedelivery.net/abc123hash/img-uuid-999/public"
    assert normalize_imagedelivery_url(padded) == expected


def test_non_imagedelivery_url_remains_unchanged():
    regular = "https://cdn.example.com/photos/press-release.jpg"
    assert normalize_imagedelivery_url(regular) == regular


def test_parse_indonesian_date_formats():
    dt = parse_indonesian_datetime("14 Desember 2026 07:45")
    assert dt == datetime(2026, 12, 14, 7, 45, tzinfo=WIB)
    dt_iso = parse_indonesian_datetime("2026-12-14T01:00:00Z")
    assert dt_iso == datetime(2026, 12, 14, 8, 0, tzinfo=WIB)
