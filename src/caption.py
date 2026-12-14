"""Fact extraction with strict verbatim verification and Indonesian caption generator."""

from __future__ import annotations

import logging
import re

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from src.config import LLMConfig
from src.models import Article, CaptionBundle, FactExtraction, QuoteItem

logger = logging.getLogger(__name__)

# Matches common emojis so we can strictly enforce max 2 emojis per caption.
EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E0-\U0001F1FF"
    "]",
    flags=re.UNICODE,
)


def _normalize_for_substring(text: str) -> str:
    """Normalize typography (curly quotes, dashes, whitespace) without altering factual characters."""
    s = text.replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2018", "'").replace("\u2019", "'")
    s = s.replace("\u2013", "-").replace("\u2014", "-")
    s = s.replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def verify_facts_against_source(facts: FactExtraction, source_text: str) -> FactExtraction:
    """Verify every extracted number and direct quote exists verbatim in source_text.

    - Any number not found verbatim in source_text is dropped.
    - Any direct quote not found verbatim in source_text is discarded (`direct_quote = None`,
      `quote_verified = False`).
    """
    norm_source = _normalize_for_substring(source_text)
    norm_source_lower = norm_source.lower()

    verified_numbers: list[str] = []
    dropped_numbers: list[str] = []

    for num_str in facts.key_numbers:
        candidate = _normalize_for_substring(num_str)
        if not candidate:
            continue
        if candidate.lower() in norm_source_lower:
            verified_numbers.append(num_str.strip())
        else:
            dropped_numbers.append(num_str.strip())

    # Filter key_facts so none rely on dropped numbers
    verified_facts: list[str] = []
    for fact in facts.key_facts:
        contains_unverified_num = False
        for dropped in dropped_numbers:
            if dropped and dropped.lower() in fact.lower():
                contains_unverified_num = True
                break
        if not contains_unverified_num:
            verified_facts.append(fact.strip())

    verified_quote: QuoteItem | None = None
    quote_verified = False
    if facts.direct_quote and facts.direct_quote.quote.strip():
        raw_q = facts.direct_quote.quote.strip().strip('"').strip("'").strip("“”")
        norm_q = _normalize_for_substring(raw_q)
        norm_speaker = _normalize_for_substring(facts.direct_quote.speaker_name)
        if (
            len(norm_q) >= 10
            and norm_q in norm_source
            and norm_speaker
            and norm_speaker.lower() in norm_source_lower
        ):
            verified_quote = QuoteItem(
                quote=raw_q,
                speaker_name=facts.direct_quote.speaker_name.strip(),
                speaker_role=facts.direct_quote.speaker_role.strip(),
            )
            quote_verified = True

    return FactExtraction(
        key_facts=verified_facts,
        key_numbers=verified_numbers,
        direct_quote=verified_quote,
        external_sources=facts.external_sources,
        verified_numbers=verified_numbers,
        dropped_numbers=dropped_numbers,
        quote_verified=quote_verified,
    )


def enforce_emoji_limit(text: str, max_emojis: int = 2) -> str:
    """Keep at most `max_emojis` emojis in caption (preserving CTA 👉)."""
    matches = list(EMOJI_RE.finditer(text))
    if len(matches) <= max_emojis:
        return text
    # Keep last emoji if it's 👉 in CTA, plus earliest allowed ones
    keep_indices: set[int] = set()
    for idx, m in enumerate(matches):
        if m.group(0) == "👉":
            keep_indices.add(idx)
    for idx in range(len(matches)):
        if len(keep_indices) >= max_emojis:
            break
        keep_indices.add(idx)

    out_parts: list[str] = []
    last_pos = 0
    for idx, m in enumerate(matches):
        out_parts.append(text[last_pos : m.start()])
        if idx in keep_indices:
            out_parts.append(m.group(0))
        last_pos = m.end()
    out_parts.append(text[last_pos:])
    return re.sub(r"[ \t]{2,}", " ", "".join(out_parts))


def sanitize_hashtags(hashtags: list[str], company: str, category: str) -> list[str]:
    """Ensure 4-6 clean hashtags always starting with #VRITIMES."""
    cleaned: list[str] = ["#VRITIMES"]
    seen = {"#vritimes"}

    def _add(raw: str) -> None:
        token = re.sub(r"[^A-Za-z0-9]", "", raw)
        if len(token) < 2:
            return
        tag = f"#{token}"
        if tag.lower() not in seen:
            seen.add(tag.lower())
            cleaned.append(tag)

    for h in hashtags:
        _add(h)
    _add(company)
    _add(category)
    for fallback in ("PressRelease", "BeritaBisnis", "Indonesia", "SiaranPers"):
        if len(cleaned) >= 5:
            break
        _add(fallback)

    return cleaned[:6]


def build_platform_captions(
    *,
    paragraph_1: str,
    paragraph_2: str,
    url: str,
    hashtags: list[str],
    company: str,
    category: str,
) -> CaptionBundle:
    """Assemble LinkedIn/Facebook and Instagram captions adhering to brand format."""
    p1 = paragraph_1.strip()
    p2 = paragraph_2.strip()
    tags = sanitize_hashtags(hashtags, company, category)
    tag_line = " ".join(tags)

    body_text = f"{p1}\n\n{p2}" if p2 else p1
    word_count = len(body_text.split())

    cta_default = f"Baca selengkapnya di VRITIMES 👉 {url}"
    cta_instagram = f"Baca selengkapnya di VRITIMES 👉 {url}\nLink di bio untuk akses cepat."

    caption_default = enforce_emoji_limit(f"{body_text}\n\n{cta_default}\n\n{tag_line}", max_emojis=2)
    caption_instagram = enforce_emoji_limit(
        f"{body_text}\n\n{cta_instagram}\n\n{tag_line}", max_emojis=2
    )

    return CaptionBundle(
        caption_default=caption_default,
        caption_instagram=caption_instagram,
        hashtags=tags,
        word_count=word_count,
    )


# --- Gemini structured schemas ---

class _LLMFactOutput(BaseModel):
    key_facts: list[str] = Field(min_length=1, max_length=5)
    key_numbers: list[str] = Field(default_factory=list)
    direct_quote: QuoteItem | None = None
    external_sources: list[str] = Field(default_factory=list)


class _LLMCaptionOutput(BaseModel):
    paragraph_1: str
    paragraph_2: str
    hashtags: list[str] = Field(min_length=4, max_length=6)


def _extract_facts_heuristic(article: Article) -> FactExtraction:
    source = f"{article.title}\n\n{article.body}"
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", article.body) if len(s.strip()) > 25]
    nums = re.findall(r"\b\d+(?:[.,]\d+)?(?:\s*(?:%|persen|ribu|juta|miliar|triliun|tahun|kota|unit))?\b", source)
    unique_nums: list[str] = []
    for n in nums:
        n_clean = n.strip()
        if n_clean and n_clean not in unique_nums:
            unique_nums.append(n_clean)

    # Attempt to find a verbatim quote with speaker attribution
    direct_quote: QuoteItem | None = None
    q_match = re.search(
        r'["“]([^"”]{20,220})["”],?\s*(?:ujar|kata|jelas|ungkap|tutur|tambah)\s+([A-Z][A-Za-z.\s]{2,40}?)(?:,\s*([^.\n]{3,60}))?[.\n]',
        article.body,
    )
    if q_match:
        direct_quote = QuoteItem(
            quote=q_match.group(1).strip(),
            speaker_name=q_match.group(2).strip(),
            speaker_role=(q_match.group(3) or "").strip(),
        )

    raw_facts = FactExtraction(
        key_facts=sentences[:4] if sentences else [article.title],
        key_numbers=unique_nums[:5],
        direct_quote=direct_quote,
    )
    return verify_facts_against_source(raw_facts, source)


def _generate_caption_heuristic(article: Article, facts: FactExtraction) -> CaptionBundle:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", article.body) if len(s.strip()) > 20]
    p1 = " ".join(sentences[:2]) if len(sentences) >= 2 else (sentences[0] if sentences else article.title)

    if facts.quote_verified and facts.direct_quote:
        role_part = f", {facts.direct_quote.speaker_role}" if facts.direct_quote.speaker_role else ""
        p2 = f'"{facts.direct_quote.quote}" ujar {facts.direct_quote.speaker_name}{role_part}.'
    elif len(sentences) >= 3:
        p2 = sentences[2]
    else:
        p2 = f"Langkah ini menjadi bagian dari komitmen {article.company} dalam menghadirkan nilai tambah berkelanjutan bagi masyarakat dan mitra di Indonesia."

    # Trim gently if body exceeds 120 words
    words = f"{p1} {p2}".split()
    if len(words) > 118:
        p1_words = p1.split()[:62]
        p2_words = p2.split()[:52]
        p1 = " ".join(p1_words).rstrip(",;") + ("." if not p1_words[-1].endswith(".") else "")
        p2 = " ".join(p2_words).rstrip(",;") + ("." if not p2_words[-1].endswith(".") else "")

    bundle = build_platform_captions(
        paragraph_1=p1,
        paragraph_2=p2,
        url=article.url,
        hashtags=["#VRITIMES", article.company, article.category, "SiaranPers", "Indonesia"],
        company=article.company,
        category=article.category,
    )
    bundle.facts = facts
    return bundle


def generate_verified_caption(
    article: Article,
    *,
    llm_cfg: LLMConfig,
    gemini_api_key: str,
) -> CaptionBundle:
    """Two-step anti-hallucination pipeline: extract+verify facts -> generate caption."""
    source_text = f"{article.title}\n\n{article.body}"

    if not gemini_api_key.strip():
        logger.warning("GEMINI_API_KEY kosong — menggunakan ekstraksi & caption heuristik lokal.")
        facts = _extract_facts_heuristic(article)
        return _generate_caption_heuristic(article, facts)

    client = genai.Client(api_key=gemini_api_key)

    # Step 1: Extract facts, verbatim numbers, and max 1 verbatim quote
    fact_prompt = f"""Ekstrak fakta kunci dari press release berikut secara AKURAT (DILARANG mengarang angka atau kutipan).
Aturan WAJIB:
1. Ambil 3-5 `key_facts` singkat berdasarkan teks.
2. Masukkan setiap angka penting ke `key_numbers` PERSIS seperti tertulis di teks (contoh: "138 ribu", "19%", "90,5", "ke-70").
3. Ambil maksimal 1 `direct_quote` yang teks `quote` dan `speaker_name`-nya PERSIS substring dari teks sumber. Jika tidak ada kutipan langsung dari narasumber bernama, isi null.
4. Jika rilis mengutip pihak/lembaga eksternal, catat di `external_sources`.

Judul: {article.title}
Perusahaan: {article.company}
Isi Artikel:
{article.body[:6000]}
"""

    try:
        fact_resp = client.models.generate_content(
            model=llm_cfg.model,
            contents=fact_prompt,
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=_LLMFactOutput,
            ),
        )
        raw_fact_out = _LLMFactOutput.model_validate_json(fact_resp.text)
        unverified = FactExtraction(
            key_facts=raw_fact_out.key_facts,
            key_numbers=raw_fact_out.key_numbers,
            direct_quote=raw_fact_out.direct_quote,
            external_sources=raw_fact_out.external_sources,
        )
        verified_facts = verify_facts_against_source(unverified, source_text)
    except Exception as exc:
        logger.error("Ekstraksi fakta Gemini gagal (%s), fallback ke heuristik.", exc)
        verified_facts = _extract_facts_heuristic(article)

    # Step 2: Generate Indonesian caption ONLY from verified facts
    quote_instruction = (
        f'Gunakan kutipan terverifikasi ini di Paragraf 2: "{verified_facts.direct_quote.quote}" '
        f"— {verified_facts.direct_quote.speaker_name} ({verified_facts.direct_quote.speaker_role})."
        if verified_facts.quote_verified and verified_facts.direct_quote
        else "TIDAK ADA kutipan terverifikasi. Paragraf 2 WAJIB berupa konteks/dampak berita TANPA tanda kutip langsung."
    )
    source_attr = (
        f"Sebutkan sumber eksternal berikut jika relevan ('menurut data ...'): {verified_facts.external_sources}."
        if verified_facts.external_sources
        else ""
    )

    caption_prompt = f"""Tulis caption media sosial Bahasa Indonesia profesional untuk akun VRITIMES Indonesia.
Aturan WAJIB:
1. Total panjang `paragraph_1` + `paragraph_2` harus antara 60 sampai 115 kata.
2. `paragraph_1`: inti berita (siapa, apa, kapan, di mana, dan angka kunci terverifikasi).
3. `paragraph_2`: {quote_instruction}
4. {source_attr}
5. HANYA boleh memakai angka dari daftar terverifikasi berikut (jangan tambahkan angka lain): {verified_facts.verified_numbers}.
6. JANGAN sertakan URL, baris 'Baca selengkapnya', atau hashtag di dalam paragraph_1/paragraph_2 (itu akan ditambahkan sistem).
7. Maksimal 1 emoji di isi paragraf (atau 0 emoji).
8. Berikan 4-6 `hashtags` relevan, wajib mencakup `#VRITIMES`, nama perusahaan/brand, dan topik.

Judul: {article.title}
Perusahaan: {article.company}
Kategori: {article.category}
Fakta Terverifikasi:
{verified_facts.key_facts}
"""

    try:
        cap_resp = client.models.generate_content(
            model=llm_cfg.model,
            contents=caption_prompt,
            config=types.GenerateContentConfig(
                temperature=llm_cfg.temperature,
                response_mime_type="application/json",
                response_schema=_LLMCaptionOutput,
            ),
        )
        cap_out = _LLMCaptionOutput.model_validate_json(cap_resp.text)
        bundle = build_platform_captions(
            paragraph_1=cap_out.paragraph_1,
            paragraph_2=cap_out.paragraph_2,
            url=article.url,
            hashtags=cap_out.hashtags,
            company=article.company,
            category=article.category,
        )
        bundle.facts = verified_facts
        return bundle
    except Exception as exc:
        logger.error("Generate caption Gemini gagal (%s), fallback ke heuristik.", exc)
        return _generate_caption_heuristic(article, verified_facts)
