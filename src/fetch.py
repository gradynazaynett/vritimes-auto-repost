"""Scraper and feed loader for VRITIMES Indonesia press releases."""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from io import BytesIO
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from PIL import Image
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from src.config import SourceConfig
from src.models import Article

logger = logging.getLogger(__name__)

WIB = ZoneInfo("Asia/Jakarta")

INDONESIAN_MONTHS = {
    "januari": 1,
    "jan": 1,
    "februari": 2,
    "feb": 2,
    "maret": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "mei": 5,
    "may": 5,
    "juni": 6,
    "jun": 6,
    "juli": 7,
    "jul": 7,
    "agustus": 8,
    "agu": 8,
    "agt": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "oktober": 10,
    "okt": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "desember": 12,
    "des": 12,
    "dec": 12,
    "january": 1,
    "february": 2,
    "march": 3,
    "june": 6,
    "july": 7,
    "august": 8,
    "october": 10,
    "december": 12,
}


class FetchError(RuntimeError):
    """Raised when VRITIMES cannot be accessed after retries."""


class BotCheckpointError(FetchError):
    """Raised when the site responds with an anti-bot checkpoint (e.g., Vercel Security Checkpoint)."""


def compute_date_window(
    now_wib: datetime,
    fallback: bool = False,
    fallback_hours: int = 48,
) -> tuple[datetime, datetime]:
    """Compute candidate release time window in WIB.

    Rules:
    - Standard window: since the previous business day at 00:00 WIB until `now_wib`.
      - On Monday (weekday == 0): covers Friday 00:00 WIB? Wait: prompt specifies
        "sejak hari kerja sebelumnya sampai sekarang (WIB). Hari Senin mencakup Sabtu & Minggu."
        Specifically:
        * Tuesday–Friday: yesterday 00:00 WIB -> now_wib
        * Monday: Saturday 00:00 WIB -> now_wib (covers Saturday & Sunday + Monday so far)
        * Saturday/Sunday (manual weekend run): Friday 00:00 WIB -> now_wib
    - Fallback window: `now_wib - timedelta(hours=fallback_hours)` -> `now_wib`.
    """
    current = now_wib.astimezone(WIB) if now_wib.tzinfo else now_wib.replace(tzinfo=WIB)
    if fallback:
        return current - timedelta(hours=fallback_hours), current

    weekday = current.weekday()  # 0=Mon, 1=Tue, ..., 6=Sun
    if weekday == 0:
        # Monday covers Saturday & Sunday (back to Saturday 00:00 WIB)
        days_back = 2
    elif weekday == 5:
        # Saturday -> Friday 00:00 WIB
        days_back = 1
    elif weekday == 6:
        # Sunday -> Friday 00:00 WIB
        days_back = 2
    else:
        # Tue-Fri -> previous day 00:00 WIB
        days_back = 1

    start = (current - timedelta(days=days_back)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return start, current


def normalize_imagedelivery_url(url: str) -> str:
    """Convert Cloudflare imagedelivery.net variant URLs (e.g. w=1200,h=630,fit=pad) to /public."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if "imagedelivery.net" not in parts.netloc.lower():
        return raw
    segments = [seg for seg in parts.path.split("/") if seg]
    # Standard imagedelivery path: /<account_hash>/<image_id>/<variant>
    if len(segments) >= 3:
        segments[-1] = "public"
        new_path = "/" + "/".join(segments)
        return urlunsplit((parts.scheme, parts.netloc, new_path, "", ""))
    return raw


def parse_indonesian_datetime(raw: str, default_tz: ZoneInfo = WIB) -> datetime | None:
    """Parse ISO timestamps or Indonesian/English human dates into timezone-aware WIB datetime."""
    text = (raw or "").strip()
    if not text:
        return None

    # 1) ISO-8601
    try:
        iso_candidate = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_candidate)
        return dt.astimezone(default_tz) if dt.tzinfo else dt.replace(tzinfo=default_tz)
    except ValueError:
        pass

    # 1b) RFC 2822 (standard RSS pubDate, e.g. "Mon, 14 Dec 2026 05:33:33 +0000")
    try:
        dt = parsedate_to_datetime(text)
        if dt:
            return dt.astimezone(default_tz) if dt.tzinfo else dt.replace(tzinfo=default_tz)
    except (TypeError, ValueError):
        pass

    # 2) DD Month YYYY [HH:MM]
    m = re.search(
        r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})(?:[,\s]+(\d{1,2})[:.](\d{2}))?",
        text,
    )
    if m:
        day = int(m.group(1))
        month_name = m.group(2).lower()
        year = int(m.group(3))
        hour = int(m.group(4)) if m.group(4) else 9
        minute = int(m.group(5)) if m.group(5) else 0
        month = INDONESIAN_MONTHS.get(month_name)
        if month:
            return datetime(year, month, day, hour, minute, tzinfo=default_tz)

    # 3) Month DD, YYYY
    m2 = re.search(r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})", text)
    if m2:
        month = INDONESIAN_MONTHS.get(m2.group(1).lower())
        if month:
            return datetime(int(m2.group(3)), month, int(m2.group(2)), 9, 0, tzinfo=default_tz)

    # 4) YYYY-MM-DD or YYYY/MM/DD
    m3 = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if m3:
        return datetime(int(m3.group(1)), int(m3.group(2)), int(m3.group(3)), 9, 0, tzinfo=default_tz)

    return None


def _is_vercel_checkpoint(html: str) -> bool:
    lower = html.lower()
    return (
        "vercel security checkpoint" in lower
        or "we're verifying your browser" in lower
        or "vercel.link/security-checkpoint" in lower
    )


def _parse_auth_header(header_spec: str) -> dict[str, str]:
    spec = (header_spec or "").strip()
    if not spec or ":" not in spec:
        return {}
    name, value = spec.split(":", 1)
    return {name.strip(): value.strip()}


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def extract_listing_urls(html: str, base_url: str) -> tuple[list[str], str | None]:
    """Extract candidate press release URLs and optional next-page URL from a listing page."""
    tree = HTMLParser(html)
    seen: set[str] = set()
    urls: list[str] = []
    next_page: str | None = None

    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href:
            continue
        full = urljoin(base_url, href)
        parsed = urlsplit(full)
        if "vritimes.com" not in parsed.netloc.lower():
            continue

        link_text = _clean_text(a.text()).lower()
        if any(k in link_text for k in ("view more", "lihat lainnya", "next", "selanjutnya")):
            if "page=" in parsed.query or "/articles" in parsed.path or "/news" in parsed.path:
                next_page = full
                continue

        # Typical VRITIMES Indonesia press release URL pattern: /id/articles/<slug> or /id/press-releases/<slug>
        if re.search(r"/id/(articles|article|press-release|press-releases|news)/[^/?#]+", parsed.path):
            clean_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))
            if clean_url not in seen:
                seen.add(clean_url)
                urls.append(clean_url)

    return urls, next_page


def parse_article_html(html: str, url: str) -> Article:
    """Parse a VRITIMES Indonesia press release detail page into an Article."""
    soup = BeautifulSoup(html, "html.parser")

    # 1) Exact title from <h1> (never truncated listing title)
    h1 = soup.find("h1")
    title = _clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not title:
        og_title = soup.find("meta", attrs={"property": "og:title"})
        title = _clean_text(og_title["content"]) if og_title and og_title.get("content") else ""

    # 2) JSON-LD metadata (NewsArticle / Article)
    json_ld_data: dict = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(script.string or "{}")
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                if isinstance(item, dict) and item.get("@type") in (
                    "NewsArticle",
                    "Article",
                    "PressRelease",
                ):
                    json_ld_data = item
                    break
        except json.JSONDecodeError:
            continue

    # 3) Published timestamp
    pub_dt: datetime | None = None
    for candidate in (
        json_ld_data.get("datePublished"),
        (soup.find("meta", attrs={"property": "article:published_time"}) or {}).get("content"),
        (soup.find("time") or {}).get("datetime"),
        soup.find("time").get_text(" ", strip=True) if soup.find("time") else None,
    ):
        if candidate:
            pub_dt = parse_indonesian_datetime(str(candidate))
            if pub_dt:
                break
    if pub_dt is None:
        pub_dt = datetime.now(WIB)

    # 4) Company name
    company = ""
    author = json_ld_data.get("author")
    if isinstance(author, dict) and author.get("name"):
        company = _clean_text(str(author["name"]))
    elif isinstance(author, list) and author and isinstance(author[0], dict):
        company = _clean_text(str(author[0].get("name", "")))

    if not company:
        for selector in (
            "[data-testid='company-name']",
            ".company-name",
            ".publisher-name",
            "a[href*='/companies/']",
            "a[href*='/company/']",
        ):
            el = soup.select_one(selector)
            if el and _clean_text(el.get_text()):
                company = _clean_text(el.get_text())
                break
    if not company:
        company = "VRITIMES"

    # 5) Category
    category = ""
    section = json_ld_data.get("articleSection")
    if isinstance(section, list) and section:
        category = _clean_text(str(section[0]))
    elif isinstance(section, str):
        category = _clean_text(section)
    if not category:
        cat_meta = soup.find("meta", attrs={"property": "article:section"})
        if cat_meta and cat_meta.get("content"):
            category = _clean_text(cat_meta["content"])
    if not category:
        for selector in ("a[href*='/categories/']", "a[href*='/category/']", ".category-badge"):
            el = soup.select_one(selector)
            if el and _clean_text(el.get_text()):
                category = _clean_text(el.get_text())
                break
    category = category or "Umum"

    # 6) og:image -> twitter:image -> JSON-LD image -> main article <img> -> normalized imagedelivery /public
    og_img = soup.find("meta", attrs={"property": "og:image"})
    raw_image_url = _clean_text(og_img["content"]) if og_img and og_img.get("content") else ""
    if not raw_image_url:
        tw_img = soup.find("meta", attrs={"name": "twitter:image"}) or soup.find(
            "meta", attrs={"property": "twitter:image"}
        )
        if tw_img and tw_img.get("content"):
            raw_image_url = _clean_text(tw_img["content"])
    if not raw_image_url:
        ld_img = json_ld_data.get("image")
        if isinstance(ld_img, str):
            raw_image_url = _clean_text(ld_img)
        elif isinstance(ld_img, list) and ld_img:
            first_ld = ld_img[0]
            raw_image_url = _clean_text(first_ld.get("url", "") if isinstance(first_ld, dict) else str(first_ld))
        elif isinstance(ld_img, dict) and ld_img.get("url"):
            raw_image_url = _clean_text(str(ld_img["url"]))
    if not raw_image_url:
        img_container = soup.find("article") or soup.find("main") or soup.body
        if img_container:
            for img_tag in img_container.find_all("img", src=True):
                src = _clean_text(img_tag.get("src", ""))
                if not src or src.startswith("data:") or "logo" in src.lower() or "icon" in src.lower():
                    continue
                raw_image_url = urljoin(url, src)
                break
    image_url = normalize_imagedelivery_url(raw_image_url)

    # 7) Full body text
    body_container = (
        soup.find("article")
        or soup.select_one(".article-content")
        or soup.select_one(".press-release-content")
        or soup.find("main")
        or soup.body
    )
    paragraphs: list[str] = []
    if body_container:
        for p in body_container.find_all(["p", "li"]):
            txt = _clean_text(p.get_text(" ", strip=True))
            if len(txt) >= 20:
                paragraphs.append(txt)
    body = "\n\n".join(paragraphs)

    return Article(
        url=url,
        title=title,
        company=company,
        published_at=pub_dt,
        category=category,
        image_url=image_url,
        raw_image_url=raw_image_url,
        body=body,
    )


def _infer_company_from_text(title: str, body: str) -> str:
    """Best-effort company/brand extraction when RSS omits an explicit author/company tag."""
    # Look for "Tentang <Company>" boilerplate at bottom of press release
    m_about = re.search(r"Tentang\s+([A-Z][A-Za-z0-9&.,\-\s]{1,50}?)(?:\n|\.| adalah| merupakan)", body)
    if m_about:
        return _clean_text(m_about.group(1))
    # Look for explicit Indonesian company entity "PT ... Tbk" or "PT ..."
    m_pt = re.search(r"\b(PT\s+[A-Z][A-Za-z0-9&\-]+(?:\s+[A-Z][A-Za-z0-9&\-]+){0,4}(?:\s+Tbk)?)\b", body)
    if m_pt:
        return _clean_text(m_pt.group(1))
    # Fallback: leading brand name in headline before Indonesian action verb
    m_head = re.match(
        r"^([A-Z][A-Za-z0-9&\-\.]+(?:\s+[A-Z][A-Za-z0-9&\-\.]+){0,2})\s+"
        r"(?:Raih|Luncurkan|Resmikan|Hadirkan|Bangun|Umumkan|Perluas|Gandeng|Catat|Bagikan|Tops|Launches)\b",
        title.strip(),
    )
    if m_head:
        return _clean_text(m_head.group(1))
    return "VRITIMES"


def parse_rss_xml(xml_text: str) -> list[Article]:
    """Parse VRITIMES official RSS 2.0 XML directly without scraping article HTML pages."""
    root = ET.fromstring(xml_text)
    content_ns = "{http://purl.org/rss/1.0/modules/content/}encoded"
    dc_creator_ns = "{http://purl.org/dc/elements/1.1/}creator"
    media_content_ns = "{http://search.yahoo.com/mrss/}content"

    articles: list[Article] = []
    for item in root.findall(".//item"):
        link = _clean_text(item.findtext("link") or item.findtext("guid") or "")
        title = _clean_text(html_lib.unescape(item.findtext("title") or ""))
        if not link or not title:
            continue

        pub_raw = _clean_text(item.findtext("pubDate") or "")
        pub_dt = parse_indonesian_datetime(pub_raw) or datetime.now(WIB)

        raw_html = item.findtext(content_ns) or item.findtext("description") or ""
        soup = BeautifulSoup(html_lib.unescape(raw_html), "html.parser")
        paragraphs = [
            _clean_text(el.get_text(" ", strip=True))
            for el in soup.find_all(["p", "li"])
            if len(_clean_text(el.get_text(" ", strip=True))) >= 15
        ]
        body = "\n\n".join(paragraphs) if paragraphs else _clean_text(soup.get_text("\n", strip=True))

        # Image from <enclosure url="..."> or <media:content url="..."> or inline <img>
        raw_img = ""
        enc = item.find("enclosure")
        if enc is not None and enc.attrib.get("url"):
            raw_img = _clean_text(enc.attrib["url"])
        if not raw_img:
            media = item.find(media_content_ns)
            if media is not None and media.attrib.get("url"):
                raw_img = _clean_text(media.attrib["url"])
        if not raw_img:
            first_img = soup.find("img", src=True)
            if first_img:
                raw_img = _clean_text(first_img["src"])

        company = _clean_text(item.findtext(dc_creator_ns) or item.findtext("author") or "")
        if not company:
            company = _infer_company_from_text(title, body)

        category = _clean_text(item.findtext("category") or "") or "Umum"

        articles.append(
            Article(
                url=link,
                title=title,
                company=company,
                published_at=pub_dt,
                category=category,
                raw_image_url=raw_img,
                image_url=normalize_imagedelivery_url(raw_img),
                body=body,
            )
        )
    return articles


class VRITimesFetcher:
    """Fetches press releases from VRITIMES HTML pages, official JSON/RSS feed, or local fixture."""

    def __init__(
        self,
        config: SourceConfig,
        auth_header: str = "",
        feed_url: str = "",
        min_source_width: int = 1000,
    ) -> None:
        self.config = config
        self.feed_url = (feed_url or "").strip()
        self.min_source_width = min_source_width
        self.headers = {
            "User-Agent": config.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
            **_parse_auth_header(auth_header),
        }
        self._last_request_at = 0.0

    def _polite_sleep(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        wait = self.config.request_delay_seconds - elapsed
        if wait > 0:
            time.sleep(wait)

    def _get_with_retry(self, client: httpx.Client, url: str) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(2):  # 1 initial + 1 retry
            self._polite_sleep()
            try:
                resp = client.get(url, follow_redirects=True)
                self._last_request_at = time.monotonic()
                if _is_vercel_checkpoint(resp.text):
                    raise BotCheckpointError(
                        f"VRITIMES mengembalikan Vercel Security Checkpoint untuk {url}. "
                        "Gunakan VRITIMES_FEED_URL atau VRITIMES_AUTH_HEADER resmi dari pemilik situs."
                    )
                resp.raise_for_status()
                return resp
            except BotCheckpointError:
                raise
            except Exception as exc:
                last_exc = exc
                logger.warning("Request gagal (percobaan %d/2) untuk %s: %s", attempt + 1, url, exc)
                if attempt == 0:
                    time.sleep(max(1.5, self.config.request_delay_seconds))
        raise FetchError(f"Gagal mengakses {url} setelah 2 percobaan: {last_exc}") from last_exc

    def probe_image_dimensions(
        self, client: httpx.Client, article: Article
    ) -> Article:
        """Check source image resolution and flag `low_res` when width < min_source_width."""
        if not article.image_url or article.image_url.startswith("file://"):
            return article
        try:
            self._polite_sleep()
            resp = client.get(
                article.image_url,
                headers={"Accept": "image/jpeg, image/png, image/webp;q=0.9, */*;q=0.8"},
                follow_redirects=True,
            )
            self._last_request_at = time.monotonic()
            resp.raise_for_status()
            with Image.open(BytesIO(resp.content)) as img:
                w, h = img.size
            article.image_width = w
            article.image_height = h
            article.low_res = w < self.min_source_width
        except Exception as exc:
            logger.warning("Gagal cek resolusi gambar %s: %s", article.image_url, exc)
        return article

    def load_from_fixture(self, fixture_path: str | Path) -> list[Article]:
        """Load articles from a local JSON fixture file (for offline dev/testing)."""
        raw = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else raw.get("articles", [])
        articles: list[Article] = []
        for item in items:
            item = dict(item)
            if item.get("image_url"):
                item["raw_image_url"] = item.get("raw_image_url") or item["image_url"]
                item["image_url"] = normalize_imagedelivery_url(item["image_url"])
            dt = parse_indonesian_datetime(str(item.get("published_at", "")))
            if dt:
                item["published_at"] = dt
            art = Article.model_validate(item)
            if art.image_width is not None:
                art.low_res = art.image_width < self.min_source_width
            articles.append(art)
        return articles

    def fetch_from_feed(self) -> list[Article]:
        """Load articles from an official VRITIMES JSON or RSS feed URL."""
        with httpx.Client(headers=self.headers, timeout=self.config.timeout_seconds) as client:
            resp = self._get_with_retry(client, self.feed_url)
            content_type = resp.headers.get("content-type", "").lower()
            articles: list[Article] = []
            if "json" in content_type or resp.text.lstrip().startswith(("{", "[")):
                payload = resp.json()
                items = payload if isinstance(payload, list) else payload.get("data", payload.get("articles", []))
                for item in items:
                    pub_dt = parse_indonesian_datetime(
                        str(item.get("published_at") or item.get("publishedAt") or "")
                    ) or datetime.now(WIB)
                    raw_img = str(item.get("image_url") or item.get("image") or item.get("og_image") or "")
                    art = Article(
                        url=str(item.get("url", "")),
                        title=_clean_text(str(item.get("title", ""))),
                        company=_clean_text(str(item.get("company") or item.get("company_name") or "VRITIMES")),
                        published_at=pub_dt,
                        category=_clean_text(str(item.get("category") or "Umum")),
                        raw_image_url=raw_img,
                        image_url=normalize_imagedelivery_url(raw_img),
                        body=str(item.get("body") or item.get("content") or ""),
                    )
                    articles.append(self.probe_image_dimensions(client, art))
            else:
                # Direct RSS 2.0 XML parsing (no HTML scraping of vritimes.com needed!)
                articles = parse_rss_xml(resp.text)
            return articles

    def fetch_from_web(self) -> list[Article]:
        """Scrape listing pages and article details from https://www.vritimes.com/id."""
        with httpx.Client(headers=self.headers, timeout=self.config.timeout_seconds) as client:
            candidate_urls: list[str] = []
            seen: set[str] = set()
            next_url: str | None = self.config.base_url

            for _ in range(self.config.max_pages):
                if not next_url:
                    break
                resp = self._get_with_retry(client, next_url)
                page_urls, next_url = extract_listing_urls(resp.text, next_url)
                for u in page_urls:
                    if u not in seen:
                        seen.add(u)
                        candidate_urls.append(u)

            articles: list[Article] = []
            for url in candidate_urls:
                try:
                    detail_resp = self._get_with_retry(client, url)
                    art = parse_article_html(detail_resp.text, url)
                    art = self.probe_image_dimensions(client, art)
                    articles.append(art)
                except BotCheckpointError:
                    raise
                except Exception as exc:
                    logger.warning("Lewati artikel gagal di-fetch (%s): %s", url, exc)
            return articles

    def fetch_candidates(
        self,
        now_wib: datetime,
        fixture_path: str | Path | None = None,
    ) -> tuple[list[Article], datetime, datetime, bool]:
        """Fetch and filter articles by WIB date window, with automatic 48-hour fallback."""
        if fixture_path:
            all_articles = self.load_from_fixture(fixture_path)
        elif self.feed_url:
            all_articles = self.fetch_from_feed()
        else:
            all_articles = self.fetch_from_web()

        start, end = compute_date_window(now_wib, fallback=False)
        in_window = _filter_by_window(all_articles, start, end)
        used_fallback = False

        if len(in_window) < self.config.min_candidates_before_fallback:
            fb_start, fb_end = compute_date_window(
                now_wib, fallback=True, fallback_hours=self.config.fallback_hours
            )
            fb_articles = _filter_by_window(all_articles, fb_start, fb_end)
            if len(fb_articles) > len(in_window):
                return fb_articles, fb_start, fb_end, True

        return in_window, start, end, used_fallback


def _filter_by_window(
    articles: Iterable[Article], start: datetime, end: datetime
) -> list[Article]:
    results: list[Article] = []
    for art in articles:
        dt = art.published_at.astimezone(WIB) if art.published_at.tzinfo else art.published_at.replace(tzinfo=WIB)
        if start <= dt <= end:
            results.append(art)
    results.sort(key=lambda a: a.published_at, reverse=True)
    return results
