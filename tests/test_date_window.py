"""Unit tests for WIB date-window rules (weekday, Monday weekend coverage, 48h fallback) & image URL normalization."""

from datetime import datetime
from zoneinfo import ZoneInfo

from src.fetch import (
    compute_date_window,
    normalize_imagedelivery_url,
    parse_indonesian_datetime,
    parse_rss_xml,
)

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
    dt_rfc = parse_indonesian_datetime("Mon, 14 Dec 2026 05:33:33 +0000")
    assert dt_rfc == datetime(2026, 12, 14, 12, 33, 33, tzinfo=WIB)


def test_parse_vritimes_rss_xml():
    sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
      <channel>
        <item>
          <title>MOBOT Bangun Ekosistem Motor Listrik, Gandeng 100 Mitra Lokal</title>
          <link>https://vritimes.com/id/articles/abc/123</link>
          <pubDate>Mon, 14 Dec 2026 02:48:51 +0000</pubDate>
          <enclosure url="https://imagedelivery.net/hash/prd/img-1/w=1200,h=630,fit=pad" type="image/avif" length="0"/>
          <content:encoded><![CDATA[<p>MOBOT menggandeng 100 mitra lokal untuk memperluas ekosistem motor listrik di Indonesia.</p>]]></content:encoded>
        </item>
      </channel>
    </rss>"""
    items = parse_rss_xml(sample_xml)
    assert len(items) == 1
    assert items[0].company == "MOBOT"
    assert items[0].image_url.endswith("/public")
    assert items[0].published_at == datetime(2026, 12, 14, 9, 48, 51, tzinfo=WIB)
