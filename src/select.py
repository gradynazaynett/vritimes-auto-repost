"""Deterministic hard filters and Gemini-powered article ranking."""

from __future__ import annotations

import logging
import re
from typing import Iterable

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from src.config import LLMConfig, SelectionConfig, SlotConfig
from src.db import HistoryDB
from src.models import Article, BackupArticle, SkippedArticle, SlotPlan

logger = logging.getLogger(__name__)

# --- Hard filter pattern groups (evaluated deterministically BEFORE LLM) ---

MARKET_BROKER_PATTERNS = [
    r"\b(analisis|analisa|proyeksi|outlook|prediksi|ulasan)\s+(pasar|harian|mingguan|teknikal|forex|emas|minyak|indeks)\b",
    r"\b(xauusd|eurusd|gbpusd|usdjpy|nasdaq|dow\s+jones|s&p\s*500|brent|wti)\b",
    r"\b(pergerakan\s+(harga\s+)?(emas|minyak|rupiah|ihsg)|sinyal\s+(trading|bearish|bullish))\b",
    r"\b(pialang\s+berjangka|broker\s+forex|trading\s+forex|dupoin\s+futures|perdagangan\s+derivatif)\b",
]

TRADING_BANKING_PROMO_PATTERNS = [
    r"\b(aplikasi\s+trading|daftar\s+trading|kontes\s+trading|bonus\s+deposit|spread\s+rendah|leverage\s+\d+|tradingpro)\b",
    r"\b(buka\s+rekening\s+dapat|cashback\s+hingga\s+rp|promo\s+kartu\s+kredit|bunga\s+deposito\s+spesial)\b",
]

PURE_DISCOUNT_PROMO_PATTERNS = [
    r"\b(ramaikan\s+\d{1,2}\.\d{1,2}|promo\s+\d{1,2}\.\d{1,2}|harbolnas\s+diskon|flash\s+sale)\b",
    r"\b(diskon\s+hingga\s+\d+%|potongan\s+harga|harga\s+spesial|ini\s+harganya|cuma\s+rp|mulai\s+dari\s+rp)\b",
    r"\b(kode\s+promo|voucher\s+diskon|beli\s+1\s+gratis\s+1|buy\s+1\s+get\s+1)\b",
]

SEO_NON_NEWS_PATTERNS = [
    r"^(apa\s+itu|pengertian|definisi|cara\s+mengatasi\s+error|tutorial\s+install|mengenal\s+kode|arti\s+kode)\b",
    r":\s*(fungsinya|arti|pengertian|jenis|perbedaan|cara\s+kerja)\b",
    r"\b(kubikel\s+\d+\s*kv|panel\s+incoming\s+outgoing|gardu\s+pabrik|trafo\s+distribusi|relay\s+proteksi)\b",
]

SENSITIVE_TOPIC_PATTERNS = [
    r"\b(pilpres|pilkada|kampanye\s+politik|partai\s+politik|caleg|capres|cawapres|koalisi\s+partai)\b",
    r"\b(pembunuhan|pemerkosaan|pelecehan\s+seksual|kekerasan\s+seksual|penembakan|narkoba|judi\s+online|slot\s+gacor)\b",
    r"\b(penistaan\s+agama|ujaran\s+kebencian|konflik\s+sara)\b",
]

NUMBER_PATTERN = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:%|persen|ribu|juta|miliar|triliun|unit|orang|negara|tahun|kota|mw|gw|kg|ton)?\b", re.IGNORECASE)
QUOTE_PATTERN = re.compile(r"[\"“][^\"”]{15,}[\"”]")


def evaluate_hard_filters(
    article: Article,
    *,
    db: HistoryDB | None = None,
    min_word_count: int = 150,
) -> str | None:
    """Return a concise 3-5 word Indonesian skip reason if rejected, else None."""
    if db and db.is_duplicate(article.url, article.title):
        return "Sudah pernah dipost sebelumnya"

    title_lower = article.title.lower().strip()
    combined = f"{article.title}\n{article.company}\n{article.body}".lower()

    for pat in SENSITIVE_TOPIC_PATTERNS:
        if re.search(pat, combined):
            return "Topik sensitif atau kontroversial"

    for pat in MARKET_BROKER_PATTERNS:
        if re.search(pat, combined):
            return "Analisis pasar harian berulang"

    for pat in TRADING_BANKING_PROMO_PATTERNS:
        if re.search(pat, combined):
            return "Promosi aplikasi trading/perbankan"

    for pat in PURE_DISCOUNT_PROMO_PATTERNS:
        if re.search(pat, title_lower) or (
            re.search(pat, combined) and not re.search(r"\b(kemitraan|ekspansi|investasi|penghargaan|riset|csr)\b", combined)
        ):
            return "Promo diskon atau harga murni"

    for pat in SEO_NON_NEWS_PATTERNS:
        if re.search(pat, title_lower):
            return "Artikel SEO tanpa nilai berita"

    words = article.word_count
    has_numbers = bool(NUMBER_PATTERN.search(article.body))
    has_quote = bool(QUOTE_PATTERN.search(article.body))

    if words < min_word_count:
        return "Isi rilis terlalu pendek"
    if not has_numbers and not has_quote:
        return "Rilis tipis tanpa data/kutipan"

    return None


def apply_hard_filters(
    articles: Iterable[Article],
    *,
    db: HistoryDB | None = None,
    selection_cfg: SelectionConfig | None = None,
) -> tuple[list[Article], list[SkippedArticle]]:
    cfg = selection_cfg or SelectionConfig()
    passed: list[Article] = []
    skipped: list[SkippedArticle] = []
    for art in articles:
        reason = evaluate_hard_filters(art, db=db, min_word_count=cfg.min_word_count)
        if reason:
            skipped.append(
                SkippedArticle(
                    url=art.url,
                    title=art.title,
                    company=art.company,
                    reason=reason,
                )
            )
        else:
            passed.append(art)
    return passed, skipped


# --- Gemini structured selection schema ---

class _LLMSelectedSlot(BaseModel):
    slot: int = Field(ge=1, le=3)
    url: str
    company: str = Field(description="Nama singkat perusahaan/brand pemilik rilis untuk 'Image Source'")
    category: str = Field(description="Kategori berita singkat Bahasa Indonesia (1-3 kata)")
    reason: str


class _LLMBackup(BaseModel):
    url: str
    reason: str


class _LLMSkipped(BaseModel):
    url: str
    reason: str


class _LLMSelectionResponse(BaseModel):
    selected: list[_LLMSelectedSlot]
    backups: list[_LLMBackup] = Field(default_factory=list)
    skipped: list[_LLMSkipped] = Field(default_factory=list)


def _score_article_heuristic(article: Article) -> tuple[float, str]:
    """Fallback scorer when Gemini API key is not configured."""
    text = f"{article.title} {article.category} {article.body}".lower()
    score = 0.0
    bucket = "corporate"

    if any(k in text for k in ("csr", "komunitas", "masyarakat", "pesisir", "air bersih", "guru", "pendidikan", "beasiswa", "sosial", "hewan")):
        bucket = "human"
        score += 3.0
    elif any(k in text for k in ("tips", "panduan", "hemat", "ai ", "teknologi", "edukasi", "umkm", "riset", "survei")):
        bucket = "tips"
        score += 3.0
    else:
        bucket = "corporate"
        score += 3.0

    for kw in ("luncur", "kemitraan", "ekspansi", "penghargaan", "investasi", "tumbuh", "gold", "skor", "juta", "miliar", "ribu"):
        if kw in text:
            score += 0.8
    if QUOTE_PATTERN.search(article.body):
        score += 1.0
    score += min(article.word_count / 300.0, 1.5)
    return score, bucket


def _select_heuristic(
    candidates: list[Article],
    slots_cfg: list[SlotConfig],
    selection_cfg: SelectionConfig,
) -> tuple[list[SlotPlan], list[BackupArticle], list[SkippedArticle]]:
    scored = [(art, *_score_article_heuristic(art)) for art in candidates]
    scored.sort(key=lambda item: item[1], reverse=True)

    bucket_prefs = {1: "corporate", 2: "human", 3: "tips"}
    used_urls: set[str] = set()
    used_companies: set[str] = set()
    used_categories: set[str] = set()
    slot_plans: list[SlotPlan] = []

    for slot_cfg in slots_cfg:
        pref = bucket_prefs.get(slot_cfg.number, "corporate")
        chosen: Article | None = None

        # Pass 1: matching bucket + new company + new category
        for art, _, bucket in scored:
            if art.url in used_urls or art.company.lower() in used_companies:
                continue
            if bucket == pref and art.category.lower() not in used_categories:
                chosen = art
                break

        # Pass 2: matching bucket + new company
        if chosen is None:
            for art, _, bucket in scored:
                if art.url in used_urls or art.company.lower() in used_companies:
                    continue
                if bucket == pref:
                    chosen = art
                    break

        # Pass 3: highest score + new company + prefer new category
        if chosen is None:
            for art, _, _ in scored:
                if art.url in used_urls or art.company.lower() in used_companies:
                    continue
                if art.category.lower() not in used_categories:
                    chosen = art
                    break

        # Pass 4: any remaining new company
        if chosen is None:
            for art, _, _ in scored:
                if art.url in used_urls or art.company.lower() in used_companies:
                    continue
                chosen = art
                break

        if chosen is not None:
            used_urls.add(chosen.url)
            used_companies.add(chosen.company.lower())
            used_categories.add(chosen.category.lower())
            slot_plans.append(
                SlotPlan(
                    slot=slot_cfg.number,
                    time_wib=slot_cfg.time_wib,
                    theme=slot_cfg.theme,
                    article=chosen,
                    selection_reason=f"Cocok untuk slot {slot_cfg.number} ({slot_cfg.theme})",
                    low_res_image=chosen.low_res,
                )
            )

    backups: list[BackupArticle] = []
    skipped_extra: list[SkippedArticle] = []
    for art, _, _ in scored:
        if art.url in used_urls:
            continue
        if len(backups) < selection_cfg.backup_count and art.company.lower() not in used_companies:
            backups.append(
                BackupArticle(
                    url=art.url,
                    title=art.title,
                    company=art.company,
                    category=art.category,
                    reason="Cadangan berita berkualitas",
                )
            )
            used_companies.add(art.company.lower())
        else:
            skipped_extra.append(
                SkippedArticle(
                    url=art.url,
                    title=art.title,
                    company=art.company,
                    reason="Kalah prioritas dari 3 slot utama",
                )
            )

    return slot_plans, backups, skipped_extra


def rank_and_select_articles(
    candidates: list[Article],
    *,
    slots_cfg: list[SlotConfig],
    selection_cfg: SelectionConfig,
    llm_cfg: LLMConfig,
    gemini_api_key: str,
) -> tuple[list[SlotPlan], list[BackupArticle], list[SkippedArticle]]:
    """Select top 3 articles into slots 1-3 + 2 backups using Gemini (with heuristic fallback)."""
    if not candidates:
        return [], [], []

    if not gemini_api_key.strip():
        logger.warning("GEMINI_API_KEY kosong — menggunakan seleksi heuristik lokal.")
        return _select_heuristic(candidates, slots_cfg, selection_cfg)

    by_url = {a.url: a for a in candidates}
    article_summaries = [
        {
            "url": a.url,
            "title": a.title,
            "company": a.company,
            "category": a.category,
            "published_at": a.published_at.isoformat(),
            "word_count": a.word_count,
            "excerpt": a.body[:900],
        }
        for a in candidates
    ]

    prompt = f"""Kamu adalah editor social media VRITIMES Indonesia.
Dari daftar kandidat press release berikut, pilih MAKSIMAL 3 artikel terbaik untuk 3 slot hari ini:
- Slot 1 (09:00 WIB): berita korporasi / pengumuman paling kuat (peluncuran, ekspansi, kemitraan, penghargaan, investasi, capaian besar).
- Slot 2 (13:00 WIB): human-interest, CSR, komunitas, pendidikan, atau keberlanjutan.
- Slot 3 (16:00 WIB): tips, teknologi, riset/data, atau insight edukatif untuk bisnis/UMKM/publik.

Aturan WAJIB:
1. Utamakan press release berbahasa Indonesia (hindari artikel berbahasa Inggris kecuali kandidat Indonesia kurang dari 3).
2. Maksimal 1 artikel per perusahaan (`company` harus unik di 3 slot terpilih). Isi field `company` dengan nama brand/perusahaan sebenarnya dari isi rilis (untuk kredit "Image Source: ..."), dan `category` dengan kategori singkat Bahasa Indonesia.
3. Usahakan 3 kategori berbeda.
4. Tolak artikel yang terasa promosi murahan, analisis pasar berulang, gangguan layanan pihak ketiga tanpa berita resmi perusahaan, atau artikel SEO/glosarium/edukasi teknis industri yang terlalu niche tanpa nilai berita (seperti penjelasan kode komponen listrik/mesin/panel); masukkan ke `skipped` dengan alasan 3-5 kata dalam Bahasa Indonesia.
5. Untuk Slot 3 (16:00 WIB), utamakan tips praktis untuk bisnis/UMKM/publik luas, riset/data menarik, inovasi teknologi populer, atau berita korporasi/prestasi kuat yang relevan bagi pembaca umum.
6. Pilih hingga {selection_cfg.backup_count} artikel cadangan ke `backups`.
7. Gunakan `url` PERSIS seperti pada input.

Kandidat (JSON):
{article_summaries}
"""

    try:
        client = genai.Client(api_key=gemini_api_key)
        response = client.models.generate_content(
            model=llm_cfg.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=llm_cfg.temperature,
                response_mime_type="application/json",
                response_schema=_LLMSelectionResponse,
            ),
        )
        parsed = _LLMSelectionResponse.model_validate_json(response.text)
    except Exception as exc:
        logger.error("Gemini ranking gagal (%s), fallback ke seleksi heuristik.", exc)
        return _select_heuristic(candidates, slots_cfg, selection_cfg)

    slot_map = {s.number: s for s in slots_cfg}
    used_urls: set[str] = set()
    used_companies: set[str] = set()
    slot_plans: list[SlotPlan] = []

    for item in sorted(parsed.selected, key=lambda s: s.slot):
        art = by_url.get(item.url)
        if not art or art.url in used_urls:
            continue
        if item.company.strip():
            art = art.model_copy(update={"company": item.company.strip()})
        if item.category.strip():
            art = art.model_copy(update={"category": item.category.strip()})
        if art.company.lower() in used_companies:
            continue
        sc = slot_map.get(item.slot)
        if not sc:
            continue
        used_urls.add(art.url)
        used_companies.add(art.company.lower())
        slot_plans.append(
            SlotPlan(
                slot=sc.number,
                time_wib=sc.time_wib,
                theme=sc.theme,
                article=art,
                selection_reason=item.reason.strip(),
                low_res_image=art.low_res,
            )
        )

    backups: list[BackupArticle] = []
    for item in parsed.backups:
        art = by_url.get(item.url)
        if not art or art.url in used_urls or len(backups) >= selection_cfg.backup_count:
            continue
        used_urls.add(art.url)
        backups.append(
            BackupArticle(
                url=art.url,
                title=art.title,
                company=art.company,
                category=art.category,
                reason=item.reason.strip(),
            )
        )

    skipped_extra: list[SkippedArticle] = []
    for item in parsed.skipped:
        art = by_url.get(item.url)
        if not art or art.url in used_urls:
            continue
        used_urls.add(art.url)
        skipped_extra.append(
            SkippedArticle(
                url=art.url,
                title=art.title,
                company=art.company,
                reason=item.reason.strip(),
            )
        )

    # Ensure any unselected candidate is accounted for
    for art in candidates:
        if art.url not in used_urls:
            skipped_extra.append(
                SkippedArticle(
                    url=art.url,
                    title=art.title,
                    company=art.company,
                    reason="Tidak terpilih dalam 3 slot",
                )
            )

    return slot_plans, backups, skipped_extra
