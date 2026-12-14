"""Unit tests for anti-hallucination fact/quote verification and caption formatting."""

from src.caption import (
    build_platform_captions,
    enforce_emoji_limit,
    verify_facts_against_source,
)
from src.models import FactExtraction, QuoteItem

SOURCE_TEXT = (
    "KAI Logistik mencatat layanan pengiriman hewan peliharaan telah melampaui 138 ribu "
    "pengiriman hingga Triwulan III 2026, atau tumbuh 19% dibandingkan periode sama tahun lalu. "
    "“Kepercayaan pelanggan menjadi motivasi kami untuk terus menjaga standar keamanan dan "
    "kenyamanan pengiriman hewan peliharaan di seluruh jalur kereta,” ujar Fredi Firmansyah, "
    "Direktur Utama KAI Logistik."
)


def test_verifies_verbatim_numbers_and_drops_hallucinated_numbers():
    extracted = FactExtraction(
        key_facts=[
            "Pengiriman hewan peliharaan melampaui 138 ribu hingga Triwulan III 2026.",
            "Pertumbuhan tercatat sebesar 19% secara tahunan.",
            "Perusahaan menargetkan pertumbuhan 85% pada tahun depan.",  # hallucinated!
        ],
        key_numbers=["138 ribu", "19%", "85%"],
        direct_quote=QuoteItem(
            quote=(
                "Kepercayaan pelanggan menjadi motivasi kami untuk terus menjaga standar "
                "keamanan dan kenyamanan pengiriman hewan peliharaan di seluruh jalur kereta,"
            ),
            speaker_name="Fredi Firmansyah",
            speaker_role="Direktur Utama KAI Logistik",
        ),
    )

    verified = verify_facts_against_source(extracted, SOURCE_TEXT)
    assert "138 ribu" in verified.verified_numbers
    assert "19%" in verified.verified_numbers
    assert "85%" in verified.dropped_numbers
    assert "85%" not in verified.verified_numbers
    # Fact containing dropped hallucinated number must also be removed
    assert all("85%" not in f for f in verified.key_facts)
    assert verified.quote_verified is True
    assert verified.direct_quote is not None


def test_rejects_modified_or_hallucinated_quote():
    extracted = FactExtraction(
        key_facts=["KAI Logistik mencatat pertumbuhan 19%."],
        key_numbers=["19%"],
        direct_quote=QuoteItem(
            quote="Kami yakin layanan ini akan mendominasi pasar Asia Tenggara tahun depan.",
            speaker_name="Fredi Firmansyah",
            speaker_role="Direktur Utama",
        ),
    )
    verified = verify_facts_against_source(extracted, SOURCE_TEXT)
    assert verified.quote_verified is False
    assert verified.direct_quote is None


def test_caption_format_hashtags_emoji_limit_and_instagram_linkinbio():
    bundle = build_platform_captions(
        paragraph_1="🚀✨🔥 KAI Logistik melayani lebih dari 138 ribu pengiriman hewan peliharaan hingga Triwulan III 2026 dengan pertumbuhan 19%.",
        paragraph_2="Capaian ini menegaskan standar keamanan layanan logistik nasional.",
        url="https://www.vritimes.com/id/articles/kai-logistik-138-ribu",
        hashtags=["KAILogistik", "Logistik", "HewanPeliharaan"],
        company="KAI Logistik",
        category="Logistik",
    )

    assert "#VRITIMES" in bundle.hashtags
    assert 4 <= len(bundle.hashtags) <= 6
    assert "Baca selengkapnya di VRITIMES 👉 https://www.vritimes.com/id/articles/kai-logistik-138-ribu" in bundle.caption_default
    assert "Link di bio" in bundle.caption_instagram
    assert "Link di bio" not in bundle.caption_default
    # Emoji limit: max 2 emojis total
    assert enforce_emoji_limit("🚀✨🔥 Test 👉 link", max_emojis=2).count("👉") == 1
