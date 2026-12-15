# VRITIMES Auto Repost (`vritimes-auto-repost`)

Pipeline otomatis harian untuk sosial media **VRITIMES Indonesia** (`vritimes.com/id`). Setiap hari kerja (**Senin–Jumat**), pipeline ini:
1. Mengambil press release terbaru dari VRITIMES Indonesia (hari Senin mencakup Sabtu & Minggu; fallback 48 jam bila kandidat < 3).
2. Menyaring artikel dengan *hard filter* deterministik (anti forex/broker harian, anti promo diskon murni, anti rilis tipis, anti duplikat SQLite) lalu memilih 3 artikel terbaik memakai **Gemini API** (JSON tervalidasi Pydantic).
3. Mengekstrak fakta/angka & kutipan langsung dengan **verifikasi substring anti-halusinasi**, lalu menyusun caption Bahasa Indonesia (60–120 kata).
4. Merender cover **1080×1350 (4:5)** sesuai template resmi *Article Repost* VRITIMES menggunakan Playwright.
5. Mengunggah otomatis ke **Instagram (`@vritimes.id`)**, **Facebook (`Vritimes Indonesia`)**, dan **LinkedIn (`VRITIMES Indonesia`)** melalui **Repliz Public API** pada pukul **09:00, 13:00, dan 16:00 WIB**.
6. Mengirim laporan pratinjau harian dan konfirmasi/error posting via **Telegram Bot**.

---

## Jadwal Cron (WIB → UTC)

GitHub Actions memakai zona waktu **UTC** (`WIB = UTC + 7`). Untuk menghindari antrean padat di menit `:00` dan `:30`, `plan.yml` berjalan di menit *off-peak* dengan **2 jadwal cadangan otomatis** (idempotent — langsung skip bila plan hari ini sudah jadi), lalu menjadwalkan ketiga slot langsung ke **Repliz (`scheduleAt`)** agar tayang tepat di **09:00, 13:00, dan 16:00 WIB**:

| Workflow | Tugas | Jam WIB | Jam UTC | Ekspresi Cron |
| :--- | :--- | :--- | :--- | :--- |
| `.github/workflows/plan.yml` | Plan harian + render 3 cover + `gh-pages` + jadwalkan 3 slot ke Repliz (utama + 2 cadangan) | 08:17, 08:43, 09:17 WIB | 01:17, 01:43, 02:17 UTC | `17 1 * * 1-5`, `43 1 * * 1-5`, `17 2 * * 1-5` |
| `.github/workflows/post-slot-{1,2,3}.yml` | Manual / retry 1 slot tertentu | Manual (`workflow_dispatch`) | — | — |

---

## Setup Lokal

### 1. Prasyarat
- [uv](https://docs.astral.sh/uv/) (mengelola Python 3.11+ otomatis)

### 2. Instalasi
```bash
cd vritimes-auto-repost
uv sync --python 3.11
uv run playwright install chromium
```

### 3. Konfigurasi `.env`
Salin template dan isi kredensial Anda sendiri (JANGAN commit `.env`):
```bash
cp .env.example .env
```

### 4. Uji Coba Lokal (Dry Run)
```bash
# Uji dengan data contoh offline (tidak menyentuh jaringan & tidak memposting)
uv run python -m src.main plan --date 2026-12-14 --dry-run --fixture tests/fixtures/sample_articles_2026_12_14.json

# Uji dengan sumber live VRITIMES (setelah VRITIMES_FEED_URL atau VRITIMES_AUTH_HEADER diisi)
uv run python -m src.main plan --date 2026-12-14 --dry-run

# Simulasi post slot 1 (tetap dry-run)
uv run python -m src.main post --slot 1 --date 2026-12-14 --dry-run

# Lihat laporan harian
uv run python -m src.main report --date 2026-12-14
```

### 5. Jalankan Unit Tests
```bash
uv run pytest -v
```

---

## Panduan Mendapatkan Kredensial & GitHub Secrets

Simpan rahasia berikut di **GitHub Repository → Settings → Secrets and variables → Actions**:

### A. Secrets (Tab *Secrets*)
1. **`GEMINI_API_KEY`**
   - Buka [Google AI Studio](https://aistudio.google.com/apikey) → klik **Create API Key** → salin kunci.
2. **`REPLIZ_ACCESS_KEY`** & **`REPLIZ_SECRET_KEY`**
   - Login ke **Repliz Dashboard** → buka **Settings → Public API**.
   - Salin **Access Key** dan **Secret Key**.
   - Pastikan akun **VRITIMES Indonesia** (IG, FB, LinkedIn) berstatus *Connected* di Repliz — ID akun sudah terpasang di `config.yaml`:
     - Instagram (`@vritimes.id`): `6b1f6dcabef4036675616520`
     - Facebook (`Vritimes Indonesia`): `6b1f6d94bef4036675616444`
     - LinkedIn (`VRITIMES Indonesia`): `6b1f6952bef4036675613fbd`
3. **`TELEGRAM_BOT_TOKEN`** & **`TELEGRAM_CHAT_ID`**
   - Chat ke `@BotFather` di Telegram → kirim `/newbot` → salin **Bot Token**.
   - Mulai chat dengan bot baru Anda (klik **Start**), lalu buka `https://api.telegram.org/bot<TOKEN>/getUpdates` untuk melihat angka `chat.id` (atau masukkan bot ke grup laporan dan ambil ID grupnya, biasanya diawali `-100...`).
4. **`VRITIMES_FEED_URL`** atau **`VRITIMES_AUTH_HEADER`** *(untuk melewati Vercel Security Checkpoint secara resmi)*
   - Karena `vritimes.com` dilindungi Vercel Security Checkpoint, minta salah satu dari tim engineering VRITIMES:
     - **Opsi 1 (Terbaik)**: Endpoint JSON/RSS internal press release Indonesia → masukkan ke `VRITIMES_FEED_URL`.
     - **Opsi 2**: Vercel Firewall bypass header resmi (mis. `x-vercel-protection-bypass: <secret>`) → masukkan ke `VRITIMES_AUTH_HEADER`.

### B. Variables (Tab *Variables*)
- **`DRY_RUN`**: Set `true` selama 2–3 hari pertama uji coba. Ganti ke `false` setelah hasil cover & caption di Telegram sudah rapi.
- **`PAUSE`**: Set `false` (ubah ke `true` kapan saja sebagai kill switch darurat).
- **`REVIEW_WINDOW_MINUTES`**: Default `0`. Jika diisi `> 0`, membalas `skip` atau `skip 1` ke bot Telegram sebelum jam tayang akan membatalkan slot tersebut.
- **`PUBLIC_MEDIA_BASE_URL`**: URL GitHub Pages repo Anda, mis. `https://<username>.github.io/vritimes-auto-repost` (aktifkan **Settings → Pages → Branch `gh-pages` / `(root)`** agar cover 1080×1350 memiliki URL HTTPS publik untuk Repliz/Instagram).

---

## Operasional Harian

### Cara Pause / Hentikan Posting Seketika
Pilih salah satu:
1. Ubah GitHub Actions Variable **`PAUSE`** menjadi `true`, **atau**
2. Buat file kosong bernama `PAUSE` di root repository lalu commit (`touch PAUSE`).

### Cara Mengubah Jam Slot Tayang
1. Ubah `time_wib` pada `config.yaml` (bagian `slots`).
2. Sesuaikan ekspresi `cron` (konversi `UTC = WIB - 7`) di `.github/workflows/post-slot-{1,2,3}.yml`.
3. Jalankan `uv run pytest tests/test_schedule.py` untuk memastikan jadwal sinkron.

### Mengganti Aset Cover
Aset resmi sudah ditempatkan di `assets/`:
- `assets/logo-vritimes-white.png` — logo VRITIMES putih (sudah dipotong margin transparannya).
- `assets/decor-strip.svg` — elemen 3 garis diagonal biru–putih–biru.
- `templates/cover.html` — template HTML 1080×1350.
