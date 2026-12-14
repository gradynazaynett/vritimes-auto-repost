"""Unit tests for deterministic article selection hard filters."""

from datetime import datetime
from zoneinfo import ZoneInfo

from src.models import Article
from src.select import apply_hard_filters, evaluate_hard_filters

WIB = ZoneInfo("Asia/Jakarta")


def _make_article(title: str, body: str, company: str = "PT Contoh Nusantara", category: str = "Korporasi") -> Article:
    return Article(
        url=f"https://www.vritimes.com/id/articles/{abs(hash(title))}",
        title=title,
        company=company,
        published_at=datetime(2026, 12, 14, 7, 30, tzinfo=WIB),
        category=category,
        body=body,
    )


VALID_LONG_BODY = (
    "PT Waskita Beton Precast Tbk mengumumkan pencapaian peningkatan skor Green Product "
    "Readymix menjadi 90,5 serta berhasil mempertahankan predikat Gold pada Desember 2026. "
    "Capaian ini didukung oleh inovasi formulasi beton rendah karbon yang mengurangi emisi "
    "hingga 18% di 12 fasilitas batching plant di seluruh Indonesia. Perusahaan menyatakan "
    "investasi berkelanjutan sebesar Rp 45 miliar tahun ini diarahkan untuk modernisasi "
    "peralatan ramah lingkungan dan efisiensi energi di lini produksi utama. "
    '"Peningkatan skor ini merupakan bukti nyata komitmen kami terhadap konstruksi hijau '
    'dan kualitas infrastruktur nasional yang berkelanjutan," ujar Fajar Pratama, Direktur '
    "Operasi PT Waskita Beton Precast Tbk dalam keterangan resminya di Jakarta. "
    "Selain efisiensi energi, perusahaan juga menerapkan sistem daur ulang air limbah produksi "
    "yang mampu menghemat konsumsi air bersih lebih dari 25.000 liter per bulan di tiap pabrik. "
    "Ke depan, perseroan menargetkan seluruh proyek strategis nasional yang digarap pada 2027 "
    "telah menggunakan portofolio material bersertifikat hijau dengan standar audit independen. "
    "Kolaborasi dengan pemasok lokal serta lembaga riset perguruan tinggi juga diperkuat guna "
    "memastikan rantai pasok bahan baku konstruksi memenuhi prinsip ekonomi sirkular, menekan "
    "limbah operasional secara terukur, dan meningkatkan daya saing produk beton nasional di "
    "pasar infrastruktur regional Asia Tenggara sepanjang lima tahun mendatang."
)


def test_accepts_valid_corporate_release():
    art = _make_article(
        "Waskita Beton Precast Raih Peningkatan Skor Green Product Readymix menjadi 90,5",
        VALID_LONG_BODY,
        company="PT Waskita Beton Precast Tbk",
    )
    assert evaluate_hard_filters(art) is None


def test_skips_daily_forex_broker_analysis():
    body = (
        "Analisis harian forex menunjukkan pergerakan harga emas XAUUSD hari ini masih "
        "tertekan oleh penguatan dolar AS menjelang rilis data inflasi Amerika Serikat. "
        "Pialang berjangka memperkirakan level resistance berada di 2.680 dan support 2.610. "
    ) * 8
    art = _make_article("Outlook Harian XAUUSD dan Pergerakan Harga Emas Hari Ini", body)
    reason = evaluate_hard_filters(art)
    assert reason is not None
    assert "pasar" in reason.lower()


def test_skips_pure_discount_promo():
    body = (
        "Ramaikan 12.12 dengan diskon hingga 70% untuk semua koleksi sepatu terbaru kami. "
        "Dapatkan potongan harga dan kode promo spesial mulai dari Rp 99.000 hanya hari ini! "
    ) * 8
    art = _make_article("Ramaikan 12.12, Ini Harganya untuk Semua Produk Favorit", body)
    reason = evaluate_hard_filters(art)
    assert reason is not None
    assert "promo" in reason.lower()


def test_skips_trading_app_promo():
    body = (
        "Unduh aplikasi trading kami sekarang dan nikmati bonus deposit serta spread rendah "
        "dengan leverage 500 untuk memulai transaksi global dari ponsel Anda setiap hari. "
    ) * 8
    art = _make_article("Cara Mudah Memulai dengan Aplikasi Trading Modern", body)
    reason = evaluate_hard_filters(art)
    assert reason is not None


def test_skips_seo_non_news():
    art = _make_article("Apa Itu Cloud Computing dan Pengertian Lengkapnya", VALID_LONG_BODY)
    reason = evaluate_hard_filters(art)
    assert reason is not None
    assert "seo" in reason.lower()

    tech_glossary = _make_article(
        "Kode Kubikel 20 kV: Arti IM, QM, DM1A, dan CM",
        VALID_LONG_BODY,
        company="PT Mikmar Gracindo",
    )
    reason2 = evaluate_hard_filters(tech_glossary)
    assert reason2 is not None
    assert "seo" in reason2.lower()


def test_skips_sensitive_topic():
    body = (
        "Dalam kampanye politik pilpres tahun ini, sejumlah partai politik menggelar rapat "
        "koalisi partai untuk menentukan strategi pemenangan di 15 provinsi utama Indonesia. "
    ) * 8
    art = _make_article("Dinamika Koalisi Partai Menjelang Kampanye Politik", body)
    reason = evaluate_hard_filters(art)
    assert reason is not None
    assert "sensitif" in reason.lower()


def test_skips_thin_short_release():
    short_body = "Perusahaan meluncurkan produk baru hari ini di Jakarta bersama mitra lokal."
    art = _make_article("Peluncuran Produk Baru", short_body)
    reason = evaluate_hard_filters(art)
    assert reason is not None


def test_skips_release_without_numbers_or_quotes():
    no_num_no_quote = (
        "Perusahaan teknologi nasional terus berkomitmen menghadirkan layanan terbaik bagi "
        "seluruh pelanggan di berbagai wilayah Indonesia melalui kolaborasi lintas sektor "
        "yang inovatif dan adaptif terhadap perkembangan kebutuhan masyarakat modern. "
    ) * 10
    art = _make_article("Komitmen Perusahaan Menghadirkan Layanan Terbaik", no_num_no_quote)
    reason = evaluate_hard_filters(art)
    assert reason is not None
    assert "data/kutipan" in reason.lower()


def test_apply_hard_filters_splits_passed_and_skipped():
    good = _make_article("KAI Logistik Layani 138 Ribu Pengiriman", VALID_LONG_BODY)
    bad = _make_article("Ramaikan 12.12, Diskon Hingga 80%", "Diskon besar hari ini.")
    passed, skipped = apply_hard_filters([good, bad])
    assert len(passed) == 1
    assert len(skipped) == 1
    assert skipped[0].title == bad.title
