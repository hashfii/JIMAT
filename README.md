# JIMAT STUDIO (V4 Terpadu) — Alur Produksi Video Recap & Voice Over

**JIMAT STUDIO** adalah paket alat terpadu untuk memproduksi video recap film dari bahan mentah hingga folder output yang siap langsung di-drag-and-drop ke **CapCut**:

1. **JIMAT TIMESTAMP (Universal)** — Ekstraksi timestamp dari **semua format file** (`.docx`, `.doc`, `.odt`, `.xlsx`, `.csv`, `.tsv`, `.rtf`, `.pdf`, `.srt`, `.vtt`, `.ass`, `.sbv`, `.lrc`, `.json`, `.jsonl`, `.yaml`, `.html`, `.xml`, `.txt`, `.md`) serta **semua format hasil AI** (Claude / ChatGPT / Gemini, drag-and-drop, blok kode, tabel, Key-Value, chapter list), validasi otomatis (`Timestamp Valid?`), Undo, filter pencarian, dan export `.srt`/`.csv`/`.json`/`.txt`.
2. **JIMAT 310 (Paralel + GPU)** — Pemotong video otomatis berbasis timestamp tervalidasi dengan **Mode Ganda**, pekerja paralel multi-chunk (`Workers`), serta dukungan encoder GPU (`h264_nvenc`, `h264_qsv`, `h264_amf`) + fallback `libx264`:
   - Segmen narasi dipotong pola **3/10** (*ambil 3 detik, lewati 10 detik* — bisa diatur).
   - Celah catatan editor (seperti `— Keluarin visualnya`, `— Keluarin visual dan dialognya`, `— Keluarin dialognya Im`, `— Keluarin kalimat Anna`) otomatis dipotong **UTUH** (`Part_XXX_VISUAL.mp4`) dengan audio film asli tetap terjaga.
3. **JIMAT BUNSHIN (V3 FIXED10 — Optimized)** — Generator Voice Over massal berbasis **VoxCPM2** (1 voice reference WAV → banyak `Part_XXX.wav`) dengan model tersimpan di VRAM antar-generate, `torch.inference_mode()` + CUDA TF32, dukungan marker jeda `[PAUSE:0.5]`, `ffmpeg atempo` untuk Speed VO, equal-power crossfade + peak limiter, dan nomor Part otomatis sinkron dengan klip video.
4. **OUTPUT SIAP CAPCUT** — Folder terstruktur (`01_VIDEO_CLIPS`, `02_AUDIO_VO`, `CAPCUT_SUMMARY.md`, `CAPCUT_SUMMARY.csv`) yang urutannya otomatis kronologis saat dimasukkan ke timeline CapCut.

Diagram referensi alur kerja tersimpan di: `docs/alur-diagram-final.png`

---

## 1. Struktur Folder (Sudah Dirapikan)

Sekarang hanya ada **satu tempat** untuk menaruh file input yaitu folder **`01_INPUT\`** (tidak ada lagi folder `assets` ganda):

```text
JIMAT\
├── 01_INPUT\                              <-- TARUH SEMUA BAHAN DI SINI
│   ├── video\                             <-- Taruh film original (.mp4 / .mkv / .mov)
│   ├── skrip\                             <-- Taruh naskah recap (.docx / .txt / .md)
│   └── voice_ref\                         <-- Taruh sampel suara referensi (.wav)
├── 02_OUTPUT_CAPCUT\                      <-- HASIL JADI SIAP EDIT CAPCUT
│   └── <Nama_Video>\
│       ├── 01_VIDEO_CLIPS\                <-- Part_001.mp4, Part_002.mp4, Part_002_VISUAL.mp4, ...
│       ├── 02_AUDIO_VO\                   <-- Part_001.wav, Part_002.wav, ...
│       ├── timestamps_validated.json      <-- Manifest timestamp tervalidasi
│       ├── timestamps_validated.txt       <-- Versi teks manifest
│       └── CAPCUT_SUMMARY.md              <-- Tabel urutan timeline, durasi, & catatan editor
├── app\                                   <-- Kode inti aplikasi (jangan taruh bahan di sini)
│   ├── core\                              <-- Engine timestamp, video cutter, CapCut packager
│   ├── engine\                            <-- Engine TTS VoxCPM2 FIXED10
│   ├── resources\                         <-- Gambar skin/dekorasi UI aplikasi
│   ├── ui\                                <-- Antarmuka GUI PySide6 (4 tab)
│   ├── app.py
│   ├── requirements.txt
│   ├── RUN_APP.bat
│   └── SETUP_ENV.bat
├── docs\
│   └── alur-diagram-final.png             <-- Diagram alur kerja
├── START_JIMAT_STUDIO.bat                 <-- KLIK 2x INI UNTUK BUKA APLIKASI GUI TERPADU
├── Setup.bat                              <-- KLIK 2x INI SEKALI DI AWAL UNTUK INSTALL SEMUA KEBUTUHAN OTOMATIS
├── JIMATTIMESTAMP.bat                     <-- Alternatif CLI: Ekstraksi & Validasi Timestamp
├── JIMAT310.bat                           <-- Alternatif CLI: Potong Video Dual-Mode
├── README.md                              <-- Panduan ini (format Markdown)
└── README.txt                             <-- Panduan ini (format teks biasa untuk Notepad)
```

> **Tips:** Jika file `.mp4`, `.docx`, atau `.wav` telanjur ditaruh langsung di `01_INPUT\` (di luar subfolder), aplikasi tetap bisa mendeteksinya secara otomatis. Namun agar rapi, biasakan menaruh di `01_INPUT\video\`, `01_INPUT\skrip\`, dan `01_INPUT\voice_ref\`.

---

## 2. Persyaratan Sistem & Instalasi Awal (1-Klik Otomatis)

### A. Instalasi Mudah untuk Pemula (Direkomendasikan)
Anda **tidak perlu** menginstall Python, FFmpeg, atau library satu per satu secara manual. Cukup:
1. Pastikan koneksi internet aktif *(unduhan awal ± 3–4 GB untuk PyTorch, Qt, dan dependency audio/AI)*.
2. **Klik 2× file `Setup.bat`** di folder utama (`JIMAT\`).
3. **`Setup.bat`** akan melakukan 6 tahap ini secara otomatis:
   - Memeriksa & memasang **Python 3.12 (64-bit)** *(via `winget` atau installer resmi python.org)* jika belum ada.
   - Memeriksa & memasang **FFmpeg & FFprobe (Latest Stable)** *(via `winget` atau portable ke `JIMAT\tools\ffmpeg\bin\`)* jika belum ada.
   - Membuat virtual environment terisolasi **`app\.venv`** dengan `pip` & `wheel` terbaru serta `setuptools` kompatibel (`>=77.0.3,<82`).
   - Mendeteksi GPU Anda secara otomatis: jika terpasang **GPU NVIDIA CUDA**, dipasang **PyTorch CUDA Latest** (`cu132` / fallback otomatis `cu130` → `cu128` → `cpu`); jika tidak ada GPU NVIDIA, otomatis memakai mode **CPU**.
   - Memasang & memperbarui seluruh library aplikasi dari `app\requirements.txt`.
   - Menjalankan verifikasi akhir dan menawarkan langsung membuka **`START_JIMAT_STUDIO.bat`**.

> **Tips:** Untuk sekadar memeriksa kesiapan komputer tanpa mengunduh atau mengubah apa pun, jalankan `Setup.bat --check` di Command Prompt.

### B. Versi Dependency yang Digunakan (Kebijakan LTS Latest / Latest Stable)
Seluruh paket mengacu pada **LTS Latest** (bila tersedia jalur LTS resmi) atau **Latest Stable** yang saling kompatibel:
- **Python**: **3.12 (64-bit)** *(syarat minimum `librosa 1.0+` / `numpy 2.5+` sekaligus mendukung wheel Windows `VoxCPM2` tanpa perlu compiler Visual Studio)*
- **GUI Framework**: **PySide6 6.12 LTS Latest** *(Qt 6.12 LTS — dukungan resmi jangka panjang)*
- **AI / Torch Stack**: **PyTorch 2.15+** + **TorchAudio 2.11+** + **TorchCodec Latest** + **VoxCPM2 2.0+**
- **Audio & Dokumen**: **librosa 1.0+**, **soundfile 0.14+**, **NumPy 2.5+**, **pypdf 7.3+**, **openpyxl 3.1+**, **PyYAML 6.0+**
- **Video Processing**: **FFmpeg 9.1+ (Latest Stable)**

### C. Instalasi FFmpeg Manual *(Hanya Jika Diperlukan)*
Jika komputer tidak memiliki internet saat setup FFmpeg, taruh `ffmpeg.exe` dan `ffprobe.exe` secara manual di folder:
`JIMAT\tools\ffmpeg\bin\` *(aplikasi otomatis mendeteksi folder ini dan juga folder WinGet)*.

---

## 3. Panduan Penggunaan Step-by-Step (Mode GUI Terpadu)

Ini adalah alur utama yang paling direkomendasikan karena seluruh 4 tahap saling terhubung dalam satu jendela.

### Langkah 0 — Siapkan Bahan di `01_INPUT\`
1. Copy file film original (misalnya `TGF.mp4`) ke **`01_INPUT\video\`**.
2. Copy file naskah recap bertimestamp (`.docx` atau `.txt`) ke **`01_INPUT\skrip\`**.
3. Copy file sampel suara referensi `.wav` (durasi disarankan 5–15 detik, suara jernih tanpa musik) ke **`01_INPUT\voice_ref\`**.

### Langkah 1 — Jalankan Aplikasi
1. Klik 2× **`START_JIMAT_STUDIO.bat`** di folder root.
2. Di bar atas (**Video & Skrip**), aplikasi otomatis mendeteksi file dari `01_INPUT\`. Jika Anda baru menambah file saat aplikasi sudah terbuka, klik tombol **🔄 Refresh Input**.

### Langkah 2 — Tab 1: `1. JIMAT TIMESTAMP` (Ekstraksi, Validasi & Perbaikan)
1. Naskah `.docx`/`.txt` dari `01_INPUT\skrip\` otomatis dimuat dan diekstrak ke tabel timestamp.
2. *(Opsional)* Jika Anda memakai hasil ekstraksi timestamp dari **Claude / GPT**:
   - Klik **📋 Import / Paste Claude/GPT**, lalu paste hasil dari Claude/GPT (atau muat dari file `.txt`), kemudian klik **Import Timestamp**.
3. Pastikan centang **`Sertakan klip "Keluarin visual/dialognya" (UTUH)`** aktif jika Anda ingin catatan editor (seperti `— Keluarin visualnya` atau `— Keluarin dialognya`) otomatis dibuatkan baris klip utuh (`Part_XXX_VISUAL`).
4. Periksa **Banner Validasi (`Timestamp Valid?`)**:
   - Jika muncul **merah (`✕ TIDAK VALID`)**, klik baris error pada daftar untuk langsung melompat ke baris tabel yang bermasalah. Anda bisa:
     - Klik langsung sel **Start** / **End** / **Catatan Editor** di tabel untuk mengedit, **atau**
     - Klik **✨ Auto-Perbaiki** untuk merapikan format, menukar Start/End terbalik, dan membatasi akhir timestamp agar tidak melebihi durasi video, **atau**
     - Klik **✏ Perbaiki Massal** untuk mengedit semua baris dalam mode teks.
   - Jika sudah **hijau (`✓ VALID`)**, klik **💾 Simpan Timestamp** (opsional untuk menyimpan manifest lebih awal) lalu klik **➡ Lanjut ke JIMAT 310**.

### Langkah 3 — Tab 2: `2. JIMAT 310` (Potong Video Per Bagian)
1. Pastikan **Gate Timestamp** berwarna hijau (jika merah, tombol potong terkunci hingga timestamp diperbaiki di Tab 1).
2. Atur parameter pemotongan bila perlu:
   - **Take (detik)**: lama cuplikan yang diambil per interval (default `3` detik).
   - **Skip (detik)**: jarak lompatan antar cuplikan (default `10` detik).
   - **CRF** (`23`) & **Preset** (`fast`) untuk encoding x264 mode 3/10.
   - **Mode cepat (-c copy) klip UTUH**: aktif secara default agar pemotongan klip visual/dialog berlangsung sangat cepat tanpa re-encode.
   - **Mute audio asli pada klip mode 3/10**: centang jika ingin klip 3/10 bisu (khusus diisi VO saja). Klip `UTUH` (`*_VISUAL.mp4`) selalu mempertahankan audio asli film.
3. Klik **▶ POTONG SEMUA KLIP** (atau tombol **▶** pada baris tertentu). Anda bisa menekan **⏸ PAUSE** atau **■ STOP** kapan saja; klip yang sudah selesai tidak akan dipotong ulang.
4. Hasil tersimpan di **`02_OUTPUT_CAPCUT\<Nama_Video>\01_VIDEO_CLIPS\`** sebagai `Part_001.mp4`, `Part_002.mp4`, `Part_002_VISUAL.mp4`, dst.

### Langkah 4 — Tab 3: `3. JIMAT BUNSHIN` (Generate Voice Over)
1. Pastikan **Voice Reference WAV** sudah terpilih (otomatis terdeteksi dari `01_INPUT\voice_ref\`, atau klik **Pilih WAV**).
   - Mode default aman hanya memakai **Reference WAV saja** (isolated cloning) agar transcript tidak terbaca sebagai narasi.
   - Aktifkan *Ultimate Cloning* hanya jika Anda mengisi transcript reference secara tepat.
2. Daftar Part narasi otomatis tersinkron dari Tab 1 (`Part_001` sampai `Part_023`, atau klik **🔗 Sinkron dari Tab Timestamp** jika ada perubahan).
3. Atur **Maks. kata / Part** (default `250`), **Speed VO** (`0.75×` s/d `1.50×`, default `1.00×`), dan centang **Sertakan Outro** hanya jika paragraf penutup di luar timestamp ingin ikut dijadikan VO.
4. Klik **▶ GENERATE ALL VO** (atau tombol **▶ Generate** / **✏ Edit** di kartu Part tertentu).
5. Hasil audio `.wav` tersimpan di **`02_OUTPUT_CAPCUT\<Nama_Video>\02_AUDIO_VO\`**.

### Langkah 5 — Tab 4: `4. OUTPUT CAPCUT`
1. Buka tab **4. OUTPUT CAPCUT** untuk memeriksa kecocokan antara klip video dan file VO beserta perbandingan durasinya (termasuk peringatan jika estimasi video 3/10 lebih pendek dari durasi VO).
2. Klik **📝 Generate CAPCUT_SUMMARY.md** untuk memperbarui dokumen ringkasan lengkap dan catatan editor per bagian.
3. Klik **📁 Buka Folder CapCut** (atau buka langsung `01_VIDEO_CLIPS` dan `02_AUDIO_VO`).

### Langkah 6 — Editing Final di CapCut
1. Buka **CapCut Desktop** dan buat project baru.
2. Drag semua file dari **`01_VIDEO_CLIPS\`** ke track Video utama. Karena penamaan `Part_001.mp4`, `Part_002.mp4`, `Part_002_VISUAL.mp4` sudah berurutan, timeline otomatis tersusun kronologis.
3. Drag semua file dari **`02_AUDIO_VO\`** ke track Audio dan sejajarkan dengan klip `Part_XXX.mp4` bernomor sama.
4. Untuk klip **`Part_XXX_VISUAL.mp4`**, cek kolom **Catatan Editor** di Tab 4 / `CAPCUT_SUMMARY.md` (misal dialog atau adegan ledakan yang harus ditonjolkan).
5. Lakukan **Editing Final** (transisi, level audio/BGM, visual, auto-subtitle) → **Review Final** → jika pas, **Export Video Final** (`DONE`).

---

## 4. Penggunaan Alternatif via Command Line (`.bat`)

Jika ingin menjalankan ekstraksi timestamp atau pemotongan video tanpa membuka GUI:

- **`JIMATTIMESTAMP.bat`**
  - Otomatis membaca skrip & video dari `01_INPUT\`, melakukan validasi, dan menyimpan `timestamps_validated.json` & `.txt` ke `02_OUTPUT_CAPCUT\<Nama_Video>\`.
  - Jika timestamp tidak valid, otomatis membuka Notepad agar Anda bisa langsung memperbaikinya lalu memvalidasi ulang setelah Notepad disimpan & ditutup.
  - Simulasi tanpa menulis file: `JIMATTIMESTAMP.bat --dry-run`

- **`JIMAT310.bat`**
  - Membaca `timestamps_validated.json` (atau mengekstrak dari `01_INPUT\` jika manifest belum ada), mengecek gate `Timestamp Valid?`, lalu memotong seluruh klip mode ganda ke `02_OUTPUT_CAPCUT\<Nama_Video>\01_VIDEO_CLIPS\` dan membuat `CAPCUT_SUMMARY.md`.
  - Opsi tambahan yang didukung:
    - `--dry-run` : simulasi rencana pemotongan tanpa menjalankan `ffmpeg`
    - `--take 3 --skip 10` : ubah pola take/skip (detik)
    - `--mute-310` : bisukan audio pada klip 3/10
    - `--reencode-full` : re-encode klip visual/dialog agar potongan super presisi per frame
    - `--no-visual-gaps` : hanya potong segmen narasi tanpa klip visual/dialog
    - `--overwrite` : timpa klip `.mp4` yang sudah ada

---

## 5. Format Skrip & Import Claude/GPT yang Didukung

1. **Format Naskah Recap (`.docx` / `.txt`)**:
   ```text
   [03:43] Isi paragraf narasi cerita di bagian ini... [06:14] — Keluarin visualnya
   [06:37] Lanjutan narasi bagian berikutnya... [09:00]
   ```
   - Mendukung format `[MM:SS]` dan `[H:MM:SS]` / `[HH:MM:SS]` (termasuk campuran keduanya).
   - Catatan editor di akhir setelah `]` (`— Keluarin visualnya`, `— Keluarin dialognya Im`, `— Keluarin kalimat Anna`, dll.) otomatis dibuang dari teks TTS dan dijadikan penanda klip visual utuh (`[06:14] -> [06:37]`).

2. **Format Hasil AI (Claude / ChatGPT / Gemini) & File Universal**:
   - **File Dokumen & Spreadsheet**: `.docx` (paragraf + tabel Word), `.docm`, `.doc`, `.odt`, `.ods`, `.xlsx`/`.xlsm`, `.csv`/`.tsv`, `.rtf`, `.pdf`, `.html`, `.xml`.
   - **Subtitle & Data**: `.srt`, `.vtt`, `.ass`/`.ssa`, `.sbv`, `.lrc`, `.json`/`.jsonl`, `.yaml`/`.yml`.
   - **Gaya Teks AI**:
     - Rentang biasa / Markdown bold: `**00:28 - 03:20**`, `00:28 -> 03:20`, `00.28 - 03.20`, `1m 25s - 3m 20s`, `00:00:28:15` (SMPTE)
     - Blok kode berpagar (```` ```json ````, ```` ```csv ````, ```` ```srt ````) di tengah jawaban chat AI
     - Key-Value multi-baris (`Start: 00:28` / `End: 03:20` / `Catatan: ...`)
     - Tabel Markdown (`| 1 | 00:28 | 03:20 | catatan |`) & daftar chapter berurutan (`00:00 Intro` → `00:28 Scene 1`)
     - Format manifest: `Part_001 | 310 | 00:00:28 - 00:03:20 | catatan`

---

## 6. Troubleshooting Cepat

- **`ffmpeg tidak ditemukan di PATH`**: Jalankan **`Setup.bat`** (akan memasang FFmpeg otomatis via WinGet atau portable ke `JIMAT\tools\ffmpeg\bin\`), atau taruh `ffmpeg.exe` & `ffprobe.exe` secara manual ke `JIMAT\tools\ffmpeg\bin\`.
- **Voice Over gagal start / PySide6 atau Torch error**: Jalankan **`Setup.bat`** di folder root (`JIMAT\`) untuk memperbarui Python 3.12, `app\.venv`, PyTorch, dan seluruh library. Gunakan `Setup.bat --check` bila ingin mengecek status sistem saja.
- **Video terpotong tidak sesuai atau ada error overlap**: Buka Tab 1 (`JIMAT TIMESTAMP`), klik baris error pada daftar untuk mengecek `Start` & `End`, gunakan **✨ Auto-Perbaiki** atau edit manual, lalu validasi ulang.

---

## 7. Update Logs

### v4.7 (2026-12-12)
- **Stabilisasi & Anti-Crash (Paket 1)**:
  - Menambahkan `app/core/crash_guard.py` dengan global crash logger (`app/logs/jimat_crash.log` via `RotatingFileHandler` 2MBx3, `sys.excepthook`, `threading.excepthook`, dan `faulthandler`), guard startup di `app/app.py`, serta helper `safe_open_path()`.
  - Atomic file writes (`write_text_atomic`, `write_json_atomic`, dan temp-file + `os.replace`) di seluruh output penting: segmen MP4 (`video_cutter.py`), segmen WAV (`voxcpm_engine.py`, `draft_tts_engine.py`, `voice_tab.py`), manifest timestamp (`timestamp_engine.py`), save project (`main_window.py`), serta export CapCut CSV/SRT/MD (`capcut_packager.py`).
  - Integritas `load_manifest()`, penghindaran drift presisi durasi (`video_duration_exact`/`vo_duration_exact`) pada SRT, Master VO, dan Rough-Cut Preview, serta sinkronisasi `clip_cursor` saat ada klip yang hilang di `render_rough_cut_preview()`.
  - Perbaikan file-lock `MiniAudioPlayer` Windows (`release_if_matching()` sebelum overwrite WAV), validasi `part.output` + file existence sebelum preview/open WAV, race-safe worker cleanup, penutupan jendela yang aman (`closeEvent` confirmation + retention thread yang belum berhenti), serta FFmpeg `-progress pipe:1` stall watchdog (`stall_timeout_sec`) dan fast cancel (`_CombinedStop` + `cancel_futures=True`).
- **Performa & Efisiensi Memori (Paket 2)**:
  - Streaming disk writer pada `export_master_vo_track()` dan per-slot streaming mix pada `render_rough_cut_preview()` (<15 MB RAM), `MasterVOWorker` background `QThread` agar UI tetap responsif, serta lazy refresh `CapCutTab`, diff-check rebuild kartu `VoiceTab`, dan debounce seleksi `TimestampTab`/`MainWindow`.
  - Pre-index folder audio sekali per refresh + binary search langkah skip 0.5s pada Auto-Fit (`compute_autofit_take_skip`), paralelisasi `ffprobe` (`ThreadPoolExecutor`) di CapCut packager, paralelisasi normalisasi klip Rough-Cut, batch Edge-TTS paralel (`Semaphore(3)`) + timeout 25s (SAPI timeout 60s), serta LRU `OrderedDict` cache (`_PROBE_CACHE`, `_CROP_CACHE`, `_THUMB_CACHE`, `_WAV_DUR_CACHE`) dan pruning cache disk (`_ref_cache`, `_thumb_cache`) plus `BELOW_NORMAL_PRIORITY_CLASS` pada proses FFmpeg background.
- **Kualitas & Hardening Edge-Case (Paket 3)**:
  - Sampling multi-titik + union bounding box pada `detect_crop_box()` (menghindari false crop pada intro gelap/hitam).
  - Pengucapan digit per-angka untuk kode dengan leading-zero di `text_normalizer.py` (mis. `"007"` -> `"nol nol tujuh"`, `"045"` -> `"nol empat lima"`, sementara `"2026"` tetap angka penuh).

### v4.6 (2026-12-11)
- **Perbaikan Bug & Celah Tersembunyi**:
  - **Voice Over Regenerate & Edit Aman**: Mengedit teks part pada Tab Voice Over kini mereset status part ke `MENUNGGU` secara otomatis tanpa memunculkan popup `Save File` di setiap edit, serta konfirmasi ulang sebelum menimpa `.wav` yang sudah `SELESAI`.
  - **Subtitle `.SRT` Anti-Tumpang Tindih & Jeda `[PAUSE:x]` Akurat**: `write_capcut_srt()` kini membatasi cue terhadap durasi slot video (`last_cue_end` & `max_end`) agar tidak pernah tumpang tindih saat `VO > Video`, dan `VoxCPMEngine` tidak lagi memangkas `[PAUSE:x]` di awal/akhir kalimat.
  - **Sinkronisasi Ganti Film, Persistensi `Workers`, Overwrite, & Auto-Save Aman**: Pergantian film di dropdown langsung memperbarui Tab Video & Tab CapCut; nilai `workers` tersimpan kini terlindungi dari overwrite deteksi GPU latar belakang; tersedia checkbox **Timpa klip lama (Overwrite)**; label header diperbarui ke `V4.6`; dan `save_project(silent=True)` tidak lagi memunculkan `QFileDialog` bila file project belum pernah disimpan.
- **Prioritas Tinggi (Pipeline Master CapCut, Rough-Cut & Kualitas VO)**:
  - **Master VO 1-Track (`CAPCUT_MASTER_VO.wav`) & Rough-Cut Preview (`CAPCUT_ROUGH_CUT.mp4`)**: Tab Output CapCut kini menyediakan **Export Master VO (.WAV)** yang menyusun seluruh audio VO ke 1 track akurat anti-drift (menjaga slot `_VISUAL` tetap hening + fade-out 20ms bila VO melebihi slot) serta **Render Rough-Cut (.MP4)** dengan worker background + tombol **Stop Render** untuk preview gabungan video, Master VO, dan dialog asli klip `UTUH`.
  - **Referensi Audio/Video Universal + Auto-Clean FFmpeg**: Tab Voice Over kini mendukung `.wav`, `.mp3`, `.m4a`, `.flac`, `.ogg`, `.aac`, `.opus`, `.wma`, maupun ekstrak dari `.mp4`/`.mkv`/`.mov` (termasuk lewat drag-and-drop) dengan opsi **Auto-Clean Ref** (`highpass`, `silenceremove`, `loudnorm`) dan cache `_ref_cache/`.
  - **Normalisasi Teks Bahasa Indonesia + Kamus Pelafalan**: Modul `text_normalizer.py` otomatis mengubah angka, tahun, mata uang (`Rp`, `$`), persen, desimal, dan singkatan umum menjadi pelafalan Indonesia alami sambil menjaga `[PAUSE:x]`, dilengkapi editor **Kamus Pelafalan**, pemecahan kalimat cerdas berbasis tanda baca klausa, serta kontrol **CFG**, **Seed**, dan estimasi **Elapsed/ETA** VO.
- **Prioritas Menengah (Anti-Copyright, Preview Adegan, Draft TTS & Pengujian)**:
  - **Filter Visual `JIMAT 310` & Presisi Klip Pendek**: Menambahkan kontrol **Mirror (Flip H)**, **Zoom (100–115%)**, **Auto-Crop Bar Hitam**, **9:16 Shorts/Reels**, dan **Presisi UTUH <5s** (otomatis re-encode frame-accurate untuk klip `UTUH` di bawah 5 detik).
  - **Preview Adegan di Tab 01**: Menampilkan thumbnail `Start` dan `End` secara asinkron saat segmen dipilih beserta catatan peringatan untuk segmen `UTUH` `<5s`.
  - **Draft Kilat TTS (`edge-tts` + Windows SAPI Fallback)**: Opsi **Draft Kilat — Pria (Ardi)** dan **Draft Kilat — Wanita (Gadis)** untuk pratinjau ritme/durasi VO super cepat tanpa memerlukan file referensi suara maupun GPU.
  - **Automated Regression Suite (`tests/`)**: Menambahkan unit test dan smoke test UI (`unittest`) untuk menjaga stabilitas seluruh engine dan antarmuka.

### v4.5 (2026-12-10)
- **Prioritas Tinggi (Otomatisasi & Kecepatan Produksi)**:
  - **Auto-Fit 3/10 >= Durasi VO (`video_cutter.py` & `video_tab.py`)**: Menyesuaikan otomatis jeda `skip` khusus pada Part `3/10` yang durasi klipnya lebih pendek dari durasi VO agar langsung pas di CapCut tanpa perlu stretch manual (tersedia juga di CLI via `--auto-fit-vo`).
  - **Eksekusi Paralel 1-Klik (`Jalankan Video + VO`)**: Menjalankan pemotongan video (`JIMAT 310`) dan generate audio VO (`JIMAT BUNSHIN`) secara bersamaan dari header aplikasi.
  - **Auto-Generate Subtitle `.SRT` (`CAPCUT_SUBTITLES.srt`)**: Tombol **Export Subtitle .SRT** di Tab Output CapCut untuk menghasilkan file subtitle kronologis siap drag ke timeline CapCut (memperhitungkan posisi klip visual `UTUH` dan jeda `[PAUSE:x]`).
  - **Loudness `-16 LUFS` & Auto-Trim Hening VO**: Normalisasi volume standar *broadcast* (`loudnorm=I=-16:TP=-1.5:LRA=11`) dalam satu pass FFmpeg beserta pemangkasan otomatis jeda hening awal/akhir tiap `Part_XXX.wav`.
- **Prioritas Menengah & Stabilitas**:
  - **Hardware Decode GPU (`-hwaccel d3d11va` / `cuda`)**: Akselerasi dekode video di GPU dengan fallback bertingkat otomatis (`--no-hwaccel-decode` di CLI).
  - **Test Suara (1 Kalimat) & Mini Audio Player**: Preview sampel suara referensi maupun hasil VO langsung di dalam Tab Voice Over sebelum batch penuh berjalan.
  - **Auto-Save Preferensi (`app/.jimat_settings.json`)**: Mengingat otomatis setelan terakhir (`Take/Skip`, `Auto-Fit`, `Encoder`, `Steps`, `Speed VO`, `-16 LUFS`, `Voice Ref`, dan ukuran jendela).
  - **Clean Shutdown, Shortcut Keyboard, & Dialog Error**: Penutupan aman seluruh thread video/VO/audio saat keluar aplikasi, shortcut (`Ctrl+1..4`, `Ctrl+S`, `Ctrl+Z`, `F5`), dialog detail error yang bisa disalin (`Salin Pesan`), serta pembersihan modul legacy `queue_manager.py` & `script_splitter.py`.

### v4.4 (2026-12-10)
- **Perbaikan Total Deadlock Pemotongan Video (`video_cutter.py`)**:
  - Memperbaiki hang/stuck pada `_run_ffmpeg` akibat pipe buffer 4 KB penuh dengan menambahkan reader thread berkelanjutan pada `stderr`/`stdout`, `-nostdin`, serta pembacaan progress FFmpeg real-time (`-progress pipe:1`) agar persentase klip `UTUH` dan total progress bar selalu bergerak.
- **Auto-Deteksi Encoder GPU / iGPU / CPU (`video_cutter.py` & `video_tab.py`)**:
  - Mengenali otomatis GPU dedicated maupun integrated graphics: **NVIDIA** (`h264_nvenc`), **AMD Radeon** (`h264_amf`, perbaikan probe resolusi 720p sehingga RX/Radeon tidak gagal `error 5` dan otomatis aktif dengan `-usage transcoding`), **Intel Arc/Spark & iGPU QSV** (`h264_qsv`), serta **benchmark throughput otomatis**: jika hanya terpasang iGPU lemah, otomatis fallback ke **CPU (`libx264`)**.
- **Percepatan Voice Cloning VoxCPM2 di CPU (`voxcpm_engine.py` & `voice_tab.py`)**:
  - Menambahkan auto-benchmark `float32` vs `bfloat16` di CPU (mengalihkan otomatis ke `float32` saat CPU tidak mendukung instruksi `bfloat16` cepat, menghindari perlambatan ekstrem di Ryzen Zen 2/Core standar).
  - Memperbaiki *prompt cache* agar memanggil `tts_model.build_prompt_cache` & `generate_with_prompt_cache` dengan benar (reference WAV hanya di-encode sekali per sesi), menonaktifkan warmup `torch.compile` di CPU, menyesuaikan default `Steps` (`20` di CUDA GPU / `10` di CPU), serta menampilkan status engine & progress VO secara akurat.
- **Perombakan Tampilan & Animasi Studio (`ui/motion.py` + seluruh Tab UI)**:
  - Mengganti tampilan generik menjadi desain workstation **Warm Obsidian** yang bersih tanpa ikon emoji berlebihan, dilengkapi **`AnimatedButton`** (animasi hover 60fps, efek tekan skala, dan ripple klik), **`AnimatedStageBar`** dengan indikator aktif bergeser halus, **`AnimatedProgressBar`** beranimasi, transisi antar-tab, serta font monospace tabular untuk timestamp & durasi.

### v4.3 (2026-12-10)
- **Installer 1-Klik untuk Pemula (`Setup.bat`)**:
  - Menambahkan **`Setup.bat`** di folder root sehingga pengguna awam cukup klik 2× untuk memasang **Python 3.12 (64-bit)**, **FFmpeg & FFprobe (Latest Stable)**, virtual environment `app\.venv`, **PyTorch** *(deteksi otomatis GPU NVIDIA CUDA `cu132`/`cu130`/`cu128` dengan fallback otomatis ke CPU)*, dan seluruh library Python, lalu verifikasi akhir + opsi langsung membuka aplikasi.
  - Mendukung mode `Setup.bat --check` / `--dry-run` untuk diagnosis kesiapan sistem tanpa mengubah file.
- **Upgrade Dependency ke LTS Latest / Latest Stable (`app\requirements.txt`)**:
  - Memperbarui ke **PySide6 6.12 LTS (`>=6.12.1,<6.13`)**, **VoxCPM2 (`>=2.0.3`)**, **soundfile (`>=0.14.0`)**, **NumPy (`>=2.5.5,<3`)**, **librosa (`>=1.0.1`)**, serta pembaca dokumen resmi terbaru (**pypdf `>=7.3.1`**, **openpyxl `>=3.1.5`**, **PyYAML `>=6.0.4`**) dengan `pip`/`wheel` latest dan `setuptools>=77.0.3,<82`.
- **Stabilitas & Deteksi Otomatis**:
  - Menyelaraskan `app\SETUP_ENV.bat` dan `app\RUN_APP.bat` (mempertahankan wheel PyTorch CUDA terpasang saat perbaikan dependency).
  - Menambahkan fallback otomatis CPU di `app\engine\voxcpm_engine.py` pada PC tanpa GPU NVIDIA serta deteksi binary WinGet FFmpeg di `app\core\video_cutter.py`.

### v4.2 (2026-12-10)
- **JIMAT TIMESTAMP Universal (Semua Format File & AI)**:
  - Menambahkan `core/document_reader.py` berbasis Python stdlib untuk membaca `.docx` (paragraf & tabel), `.doc`, `.odt`/`.ods`, `.xlsx`/`.xlsm`, `.csv`/`.tsv`, `.rtf`, `.pdf`, `.srt`, `.vtt`, `.ass`/`.ssa`, `.sbv`, `.lrc`, `.json`/`.jsonl`, `.yaml`/`.yml`, `.html`, `.xml`, dan `.txt`/`.md` (plus magic-byte sniffing).
  - Menambahkan parser otomatis untuk blok kode AI (```` ```json ````/```` ```csv ````/```` ```srt ````), JSON/JSONL, YAML/Key-Value (`Start:`/`End:`), timestamp titik (`00.28 - 03.20`), SMPTE (`00:00:28:15`), bahasa natural (`1m 25s - 3m 20s`), Markdown bold, multi-line `[START] ... [END]`, dan daftar chapter berurutan.
  - Menambahkan fitur **Drag & Drop** file ke Tab Timestamp, badge deteksi format, kolom pencarian/filter, **Undo** (hingga 30 langkah), serta **Export** ke `.srt`, `.csv`, `.json`, dan `.txt`.
- **Optimasi Performa JIMAT 310 (`video_cutter.py` & `video_tab.py`)**:
  - Menambahkan pemrosesan chunk paralel (`ThreadPoolExecutor`) dengan kontrol `Workers`, deteksi otomatis encoder GPU (`h264_nvenc`, `h264_qsv`, `h264_amf` dengan fallback `libx264`), flag optimal CapCut (`-pix_fmt yuv420p`, `-movflags +faststart`), caching `ffprobe`, pembatalan proses ffmpeg instan saat klik Stop, serta update baris tabel in-place + Live ETA tanpa flicker.
- **Optimasi Performa JIMAT BUNSHIN (`voxcpm_engine.py` & `voice_tab.py`)**:
  - Model VoxCPM2 kini dipertahankan di VRAM antar-generate (tidak reload berulang), dilengkapi `torch.inference_mode()` + CUDA TF32/cuDNN, dukungan penuh **Ultimate Cloning** & marker jeda `[PAUSE:detik]`, equal-power cosine crossfade + peak limiter non-clipping, `ffmpeg atempo` yang lebih cepat untuk Speed VO, kontrol `Steps`, serta update kartu Part in-place tanpa kehilangan posisi scroll.
- **Optimasi CapCut Packager (`capcut_packager.py` & `capcut_tab.py`)**:
  - Single-pass `O(N + M)` directory indexing + cache durasi WAV, serta tambahan tombol **Export CSV** (`CAPCUT_SUMMARY.csv` ramah Excel).

### v4.1 (2026-12-10)
- **Perapian Struktur Folder Total**: Menghapus duplikasi folder `assets` agar tidak membingungkan. Semua bahan input dipusatkan ke `01_INPUT\` (`video\`, `skrip\`, `voice_ref\`), seluruh hasil siap CapCut ke `02_OUTPUT_CAPCUT\`, dan aplikasi inti dipindahkan ke `app\` (`resources\` untuk skin UI, `SETUP_ENV.bat`, `RUN_APP.bat`), serta diagram ke `docs\`.
- **Smart Input Discovery**: `asset_loader.py` kini otomatis memindai subfolder `01_INPUT\video\`, `01_INPUT\skrip\`, `01_INPUT\voice_ref\` sekaligus root `01_INPUT\`, dan mengabaikan file instruksi berawalan `_` serta file lock Word `~$`.
- **Dokumentasi Root Lengkap**: Menambahkan `README.md` dan `README.txt` step-by-step lengkap beserta Update Logs.

### v4.0 (2026-12-10)
- **Integrasi Penuh Sesuai Diagram Alur (`JIMAT STUDIO`)**: Menggabungkan `JIMAT TIMESTAMP`, `JIMAT 310`, dan `JIMAT BUNSHIN` menjadi 1 aplikasi GUI PySide6 dengan 4 tab terhubung + pipeline stepper bar.
- **JIMAT TIMESTAMP Engine**: Ekstraksi lokal instan `.docx`/`.txt`, import/paste output Claude/GPT, validasi otomatis (`Timestamp Valid?` gate), perbaikan langsung via tabel, Auto-Perbaiki, Perbaiki Massal, serta perbaikan interaktif Notepad di CLI.
- **JIMAT 310 Dual-Mode**: Pemotongan pola `3/10` untuk segmen narasi + pemotongan `UTUH` otomatis (`Part_XXX_VISUAL.mp4`) untuk celah catatan editor (`Keluarin visual/dialognya`), lengkap dengan kontrol Pause/Stop/Retry di worker thread.
- **CapCut Packager**: Pembuatan otomatis struktur `01_VIDEO_CLIPS/`, `02_AUDIO_VO/`, `timestamps_validated.json/.txt`, dan `CAPCUT_SUMMARY.md` berisi tabel perbandingan durasi Video vs VO & catatan editor.

### v3.1 (2026-12-10)
- Menyeragamkan seluruh script (`JIMAT310.bat`, `JIMATTIMESTAMP.bat`, dan aplikasi `JIMAT BUNSHIN`) agar membaca file video dan skrip `.docx`/`.txt` langsung dari folder bersama tanpa hardcode `TPL.mp4` / `ttTPL.txt`.
- Menambahkan pembaca `.docx` berbasis Python stdlib (tanpa ketergantungan `python-docx`), dukungan UTF-8 (`chcp 65001`) untuk nama file dengan karakter khusus (`—`), dan perbaikan parsing durasi `ffprobe`.

### v3.0 — FINAL FIXED 10 PATCHED
- Menjaga kemiripan suara speaker dengan *isolated reference cloning* sebagai mode default dan *Ultimate Cloning* sebagai opsi terpisah.
- Menambahkan internal chunking, validasi durasi output pendek + retry otomatis (hingga 4 attempt per chunk), 20 diffusion steps, retry badcase, Speed VO `0.75x–1.50x` (pitch terjaga), serta penguncian `setuptools<82` di launcher untuk kompatibilitas Torch CUDA.
