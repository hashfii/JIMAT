================================================================================
JIMAT STUDIO (V4 TERPADU) - PANDUAN LENGKAP PRODUKSI VIDEO RECAP & VOICE OVER
================================================================================

JIMAT STUDIO adalah paket alat terpadu untuk memproduksi video recap film dari
bahan mentah hingga folder output yang siap langsung di-drag-and-drop ke CapCut:

1. JIMAT TIMESTAMP (UNIVERSAL)
   Ekstraksi timestamp dari SEMUA format file (.docx, .doc, .odt, .xlsx, .csv,
   .tsv, .rtf, .pdf, .srt, .vtt, .ass, .sbv, .lrc, .json, .jsonl, .yaml, .html,
   .xml, .txt, .md) maupun SEMUA format hasil AI (Claude / ChatGPT / Gemini,
   drag & drop, blok kode, tabel, Key-Value, chapter list), validasi otomatis
   (Timestamp Valid?), Undo, filter pencarian, dan export .srt/.csv/.json/.txt.

2. JIMAT 310 (PARALEL + GPU)
   Pemotong video otomatis berbasis timestamp tervalidasi dengan Mode Ganda,
   worker paralel multi-chunk, serta deteksi encoder GPU (NVENC/QSV/AMF):
   - Segmen narasi dipotong pola 3/10 (ambil 3 detik, lewati 10 detik; bisa diatur).
   - Celah catatan editor (seperti "Keluarin visualnya", "Keluarin visual dan
     dialognya", "Keluarin dialognya Im", "Keluarin kalimat Anna") otomatis
     dipotong UTUH (Part_XXX_VISUAL.mp4) dengan audio film asli tetap terjaga.

3. JIMAT BUNSHIN (V3 FIXED10 - OPTIMIZED)
   Generator Voice Over massal berbasis VoxCPM2 (1 voice reference WAV -> banyak
   Part_XXX.wav) dengan model tersimpan di VRAM antar-generate, inference_mode
   + TF32, support marker [PAUSE:0.5], ffmpeg atempo untuk Speed VO, equal-power
   crossfade + peak limiter, dan nomor Part otomatis sinkron dengan klip video.

4. OUTPUT SIAP CAPCUT
   Folder terstruktur (01_VIDEO_CLIPS, 02_AUDIO_VO, CAPCUT_SUMMARY.md, dan
   CAPCUT_SUMMARY.csv) yang urutannya otomatis kronologis saat masuk CapCut.

Diagram referensi alur kerja tersimpan di:
docs\alur-diagram-final.png


================================================================================
1. STRUKTUR FOLDER
================================================================================

Sekarang hanya ada SATU tempat untuk menaruh file input yaitu folder 01_INPUT\
(tidak ada lagi folder assets ganda):

JIMAT\
  01_INPUT\                              <-- TARUH SEMUA BAHAN DI SINI
    video\                               <-- Film original (.mp4 / .mkv / .mov)
    skrip\                               <-- Naskah recap (.docx / .txt / .md)
    voice_ref\                           <-- Sampel suara referensi (.wav)
  02_OUTPUT_CAPCUT\                      <-- HASIL JADI SIAP EDIT CAPCUT
    <Nama_Video>\
      01_VIDEO_CLIPS\                    <-- Part_001.mp4, Part_002.mp4, Part_002_VISUAL.mp4
      02_AUDIO_VO\                       <-- Part_001.wav, Part_002.wav, ...
      timestamps_validated.json          <-- Manifest timestamp tervalidasi
      timestamps_validated.txt           <-- Versi teks manifest
      CAPCUT_SUMMARY.md                  <-- Tabel urutan timeline, durasi & catatan editor
  app\                                   <-- Kode inti aplikasi (jangan taruh bahan di sini)
    core\                                <-- Engine timestamp, video cutter, CapCut packager
    engine\                              <-- Engine TTS VoxCPM2 FIXED10
    resources\                           <-- Gambar skin/dekorasi UI aplikasi
    ui\                                  <-- Antarmuka GUI PySide6 (4 tab)
    app.py
    requirements.txt
    RUN_APP.bat
    SETUP_ENV.bat
  docs\
    alur-diagram-final.png               <-- Diagram alur kerja
  START_JIMAT_STUDIO.bat                 <-- KLIK 2x INI UNTUK BUKA APLIKASI GUI TERPADU
  Setup.bat                              <-- KLIK 2x INI SEKALI DI AWAL UNTUK INSTALL OTOMATIS
  JIMATTIMESTAMP.bat                     <-- Alternatif CLI: Ekstraksi & Validasi Timestamp
  JIMAT310.bat                           <-- Alternatif CLI: Potong Video Dual-Mode
  README.md                              <-- Panduan ini (format Markdown)
  README.txt                             <-- Panduan ini (format teks untuk Notepad)

Tips: Jika file .mp4, .docx, atau .wav ditaruh langsung di 01_INPUT\ (di luar
subfolder), aplikasi tetap bisa mendeteksinya secara otomatis. Namun agar rapi,
biasakan menaruh di 01_INPUT\video\, 01_INPUT\skrip\, dan 01_INPUT\voice_ref\.


================================================================================
2. PERSYARATAN SISTEM & INSTALASI AWAL (1-KLIK OTOMATIS)
================================================================================

A. Instalasi Mudah untuk Pemula (Direkomendasikan):
Anda TIDAK perlu install Python, FFmpeg, atau library secara manual. Cukup:
1) Pastikan internet aktif (unduhan awal +/- 3-4 GB untuk PyTorch, Qt, & AI).
2) Klik 2x file: Setup.bat di folder utama (JIMAT\).
3) Setup.bat akan otomatis menjalankan 6 langkah berikut:
   - Memeriksa & memasang Python 3.12 (64-bit) via winget / python.org.
   - Memeriksa & memasang FFmpeg & FFprobe Latest (winget / tools\ffmpeg\bin\).
   - Membuat app\.venv dengan pip & wheel terbaru serta setuptools kompatibel.
   - Mendeteksi GPU otomatis: NVIDIA CUDA (cu132 -> cu130 -> cu128 -> cpu) atau
     mode CPU jika komputer memakai GPU non-NVIDIA.
   - Memasang & memperbarui seluruh library dari app\requirements.txt.
   - Menjalankan verifikasi akhir dan menawarkan langsung buka aplikasi.
(Untuk cek kesiapan PC tanpa mengubah apa pun, jalankan: Setup.bat --check)

B. Kebijakan Versi Dependency (LTS Latest / Latest Stable):
- Python      : 3.12 (64-bit) (syarat librosa 1.0+ & wheel Windows VoxCPM2)
- GUI         : PySide6 6.12 LTS Latest (Qt 6.12 LTS)
- Torch Stack : PyTorch 2.15+ + TorchAudio 2.11+ + TorchCodec Latest
- TTS & Audio : VoxCPM2 2.0+, librosa 1.0+, soundfile 0.14+, NumPy 2.5+
- Dokumen     : pypdf 7.3+, openpyxl 3.1+, PyYAML 6.0+
- Video       : FFmpeg 9.1+ (Latest Stable)

C. FFmpeg Manual (Hanya Jika Tanpa Internet Saat Setup):
Taruh ffmpeg.exe dan ffprobe.exe secara manual di:
JIMAT\tools\ffmpeg\bin\ (aplikasi otomatis mendeteksi folder ini & WinGet).


================================================================================
3. PANDUAN PENGGUNAAN STEP-BY-STEP (MODE GUI TERPADU)
================================================================================

Ini adalah alur utama yang direkomendasikan karena 4 tahap terhubung dalam 1 UI.

LANGKAH 0 - SIAPKAN BAHAN DI 01_INPUT\
1) Copy file film original (misal: TGF.mp4) ke folder: 01_INPUT\video\
2) Copy file naskah recap bertimestamp (.docx / .txt) ke: 01_INPUT\skrip\
3) Copy file sampel suara referensi .wav (5-15 detik, jernih, tanpa BGM)
   ke folder: 01_INPUT\voice_ref\

LANGKAH 1 - BUKA APLIKASI
1) Klik 2x START_JIMAT_STUDIO.bat di folder utama.
2) Di bar atas (Video & Skrip), aplikasi otomatis mendeteksi file dari
   01_INPUT\. Jika baru menambah file saat aplikasi terbuka, klik "Refresh Input".

LANGKAH 2 - TAB 1: 1. JIMAT TIMESTAMP (EKSTRAKSI, VALIDASI & PERBAIKAN)
1) Skrip dari 01_INPUT\skrip\ otomatis dimuat dan diekstrak ke tabel timestamp.
2) (Opsional) Jika memakai hasil timestamp dari Claude / GPT:
   - Klik tombol "Import / Paste Claude/GPT", paste hasilnya atau muat file .txt,
     lalu klik "Import Timestamp".
3) Pastikan opsi "Sertakan klip 'Keluarin visual/dialognya' (UTUH)" dicentang
   jika ingin catatan editor otomatis dibuatkan baris klip utuh (Part_XXX_VISUAL).
4) Periksa Banner Validasi ("Timestamp Valid?"):
   - Jika merah (TIDAK VALID), klik baris error pada daftar untuk melompat ke
     baris yang bermasalah. Perbaiki dengan salah satu cara:
     a) Klik langsung sel Start / End / Catatan Editor di tabel.
     b) Klik "Auto-Perbaiki" untuk merapikan format, menukar Start/End terbalik,
        dan membatasi akhir agar tidak melebihi durasi video.
     c) Klik "Perbaiki Massal" untuk mengedit semua baris dalam mode teks.
   - Jika hijau (VALID), klik "Simpan Timestamp" (opsional) lalu klik
     "Lanjut ke JIMAT 310".

LANGKAH 3 - TAB 2: 2. JIMAT 310 (POTONG VIDEO PER BAGIAN)
1) Pastikan Gate Timestamp hijau (jika merah, tombol potong terkunci hingga
   timestamp diperbaiki di Tab 1).
2) Atur parameter sesuai kebutuhan:
   - Take (detik) : durasi cuplikan per interval (default 3 detik).
   - Skip (detik) : jarak lompatan antar cuplikan (default 10 detik).
   - CRF (23) & Preset (fast) untuk encoding mode 3/10.
   - Mode cepat (-c copy) klip UTUH: aktif by default agar klip visual/dialog
     terpotong cepat tanpa re-encode.
   - Mute audio asli pada klip mode 3/10: centang jika ingin klip 3/10 bisu.
     Klip UTUH (*_VISUAL.mp4) selalu mempertahankan audio asli film.
3) Klik "POTONG SEMUA KLIP" (atau tombol Play pada baris tertentu). Anda bisa
   klik PAUSE / STOP kapan saja; klip yang sudah selesai tidak dipotong ulang.
4) Hasil tersimpan di:
   02_OUTPUT_CAPCUT\<Nama_Video>\01_VIDEO_CLIPS\

LANGKAH 4 - TAB 3: 3. JIMAT BUNSHIN (GENERATE VOICE OVER)
1) Pastikan Voice Reference WAV sudah terpilih (otomatis terdeteksi dari
   01_INPUT\voice_ref\, atau klik "Pilih WAV").
   - Default aman memakai Reference WAV saja (isolated cloning).
   - Aktifkan Ultimate Cloning hanya jika transcript reference diisi tepat.
2) Daftar Part narasi otomatis tersinkron dari Tab 1 (Part_001 s/d Part_023),
   atau klik "Sinkron dari Tab Timestamp".
3) Atur Maks. kata / Part (default 250), Speed VO (0.75x - 1.50x), dan centang
   "Sertakan Outro" hanya jika paragraf penutup di luar timestamp ingin dibacakan.
4) Klik "GENERATE ALL VO" (atau Play / Edit pada kartu Part tertentu).
5) Hasil audio tersimpan di:
   02_OUTPUT_CAPCUT\<Nama_Video>\02_AUDIO_VO\

LANGKAH 5 - TAB 4: 4. OUTPUT CAPCUT
1) Buka Tab 4 untuk memeriksa kecocokan antara klip video dan file VO beserta
   perbandingan durasinya (termasuk peringatan jika estimasi klip video 3/10
   lebih pendek daripada durasi VO).
2) Klik "Generate CAPCUT_SUMMARY.md" untuk membuat/memperbarui laporan lengkap.
3) Klik "Buka Folder CapCut" (atau buka langsung 01_VIDEO_CLIPS / 02_AUDIO_VO).

LANGKAH 6 - EDITING FINAL DI CAPCUT
1) Buka CapCut Desktop dan buat project baru.
2) Drag seluruh isi 01_VIDEO_CLIPS\ ke track Video utama. Penamaan Part_001.mp4,
   Part_002.mp4, Part_002_VISUAL.mp4 otomatis tersusun kronologis.
3) Drag seluruh isi 02_AUDIO_VO\ ke track Audio di bawah klip Part_XXX.mp4 sesuai
   nomor bagiannya.
4) Untuk klip Part_XXX_VISUAL.mp4, cek kolom Catatan Editor di Tab 4 atau
   CAPCUT_SUMMARY.md untuk momen/dialog pentingnya.
5) Lakukan Editing Final (transisi, audio/BGM, visual, subtitle) -> Review Final
   -> Export Video Final (DONE).


================================================================================
4. PENGGUNAAN ALTERNATIF VIA COMMAND LINE (.BAT)
================================================================================

1) JIMATTIMESTAMP.bat
   - Membaca skrip & video dari 01_INPUT\, memvalidasi, dan menyimpan
     timestamps_validated.json & .txt ke 02_OUTPUT_CAPCUT\<Nama_Video>\.
   - Jika tidak valid, otomatis membuka Notepad untuk perbaikan manual lalu
     memvalidasi ulang setelah disimpan dan ditutup.
   - Simulasi tanpa menulis file:
     JIMATTIMESTAMP.bat --dry-run

2) JIMAT310.bat
   - Membaca timestamps_validated.json (atau ekstrak dari 01_INPUT\ jika belum
     ada), mengecek gate Timestamp Valid?, memotong klip dual-mode ke
     02_OUTPUT_CAPCUT\<Nama_Video>\01_VIDEO_CLIPS\, dan memperbarui
     CAPCUT_SUMMARY.md.
   - Opsi tambahan:
     --dry-run       : simulasi rencana pemotongan tanpa ffmpeg
     --take 3        : durasi ambil (detik)
     --skip 10       : durasi skip (detik)
     --mute-310      : bisukan audio pada klip mode 3/10
     --reencode-full : re-encode klip UTUH agar presisi per frame
     --no-visual-gaps: hanya potong segmen narasi tanpa klip visual/dialog
     --overwrite     : timpa klip .mp4 yang sudah ada


================================================================================
5. FORMAT SKRIP & IMPORT CLAUDE/GPT YANG DIDUKUNG
================================================================================

1) Format Naskah Recap (.docx / .txt):
   [03:43] Isi paragraf narasi cerita di bagian ini... [06:14] - Keluarin visualnya
   [06:37] Lanjutan narasi bagian berikutnya... [09:00]

   - Mendukung [MM:SS] dan [H:MM:SS] / [HH:MM:SS] (termasuk campuran keduanya).
   - Catatan editor di akhir setelah ] otomatis dibuang dari teks TTS dan
     dijadikan penanda klip visual utuh ([06:14] -> [06:37]).

2) Format File & Hasil AI (Claude / ChatGPT / Gemini):
   - File Dokumen & Data : .docx (paragraf + tabel Word), .doc, .odt, .ods,
                           .xlsx, .csv, .tsv, .rtf, .pdf, .html, .xml,
                           .srt, .vtt, .ass, .sbv, .lrc, .json, .jsonl, .yaml
   - Rentang biasa/bold  : **00:28 - 03:20**, 00:28 -> 03:20, 00.28 - 03.20
   - Natural / SMPTE     : 1m 25s - 3m 20s, 00:00:28:15
   - Blok kode & Key-Val : ```json / ```csv / ```srt, Start: 00:28 / End: 03:20
   - Tabel & Chapter     : | 1 | 00:28 | 03:20 | catatan |, 00:28 Intro -> 03:20
   - Format manifest     : Part_001 | 310 | 00:00:28 - 00:03:20 | catatan


================================================================================
6. TROUBLESHOOTING CEPAT
================================================================================

- "ffmpeg tidak ditemukan di PATH":
  Jalankan Setup.bat (otomatis memasang FFmpeg via WinGet atau portable ke
  JIMAT\tools\ffmpeg\bin\), atau taruh ffmpeg.exe & ffprobe.exe di sana manual.

- Voice Over gagal start / error PySide6 atau Torch:
  Jalankan Setup.bat di folder utama JIMAT\ untuk memperbaiki Python 3.12,
  app\.venv, PyTorch, dan library (gunakan Setup.bat --check untuk diagnosa).

- Video terpotong gagal validasi / overlap:
  Buka Tab 1 (JIMAT TIMESTAMP), klik error pada daftar untuk mengecek baris,
  pakai tombol "Auto-Perbaiki" atau edit langsung, lalu validasi ulang.


================================================================================
7. UPDATE LOGS
================================================================================

[v4.7] - 2026-12-12
- Stabilisasi & Anti-Crash (Paket 1):
  - Menambahkan app\core\crash_guard.py dengan global crash logger
    (app\logs\jimat_crash.log via RotatingFileHandler 2MBx3, sys.excepthook,
    threading.excepthook, dan faulthandler), startup crash dialog guard di
    app\app.py, serta helper safe_open_path().
  - Atomic file writes (write_text_atomic, write_json_atomic, dan temp file +
    os.replace) di seluruh output penting: segmen MP4 (video_cutter.py),
    segmen WAV (voxcpm_engine.py, draft_tts_engine.py, voice_tab.py), manifest
    timestamp (timestamp_engine.py), save project (main_window.py), dan export
    CapCut CSV/SRT/MD (capcut_packager.py).
  - Validasi integritas load_manifest(), penghindaran drift presisi durasi
    (video_duration_exact / vo_duration_exact) pada SRT, Master VO, &
    Rough-Cut, serta sinkronisasi clip_cursor saat ada klip hilang pada
    render_rough_cut_preview().
  - Perbaikan file-lock MiniAudioPlayer Windows (release_if_matching() sebelum
    overwrite WAV), validasi part.output + file existence sebelum preview/open
    WAV, race-safe worker cleanup, closeEvent confirmation + retention thread
    yang belum berhenti, serta FFmpeg -progress pipe:1 stall watchdog
    (stall_timeout_sec) dan pembatalan cepat (_CombinedStop + cancel_futures).
- Performa & Efisiensi Memori (Paket 2):
  - Streaming disk writer pada export_master_vo_track() dan streaming per-slot
    mix pada render_rough_cut_preview() (<15 MB RAM), MasterVOWorker
    background QThread agar UI tetap responsif, lazy refresh CapCutTab,
    diff-check rebuild kartu VoiceTab, & debounce seleksi TimestampTab/MainWindow.
  - Pre-index folder audio sekali per refresh + binary search langkah skip 0.5s
    pada Auto-Fit (compute_autofit_take_skip), paralelisasi ffprobe CapCut,
    paralelisasi normalisasi klip Rough-Cut, batch Edge-TTS paralel + timeout,
    LRU OrderedDict cache & pruning cache disk (_ref_cache, _thumb_cache), serta
    BELOW_NORMAL_PRIORITY_CLASS pada proses FFmpeg background.
- Kualitas & Hardening Edge-Case (Paket 3):
  - Sampling multi-titik + union bounding box pada detect_crop_box() untuk
    menghindari salah crop pada video dengan intro gelap/hitam.
  - Pengucapan digit per-angka untuk kode berawalan nol di text_normalizer.py
    (mis. "007" -> "nol nol tujuh", "045" -> "nol empat lima", sedangkan
    "2026" tetap dibaca penuh).

[v4.6] - 2026-12-11
- Perbaikan Bug & Celah Tersembunyi:
  - Voice Over: edit teks part mereset status ke MENUNGGU tanpa popup Save File
    berulang; konfirmasi generate ulang jika .wav sudah SELESAI; marker [PAUSE:x]
    di awal/akhir narasi tidak lagi terpotong auto-trim silence.
  - Subtitle .SRT anti-tumpang tindih saat durasi VO > durasi klip video.
  - Pergantian film di dropdown langsung memperbarui Tab Video & Tab CapCut;
    setelan Workers tersimpan terlindungi dari overwrite deteksi GPU; tersedia
    opsi "Timpa klip lama (Overwrite)"; header V4.6; save_project(silent=True)
    aman tanpa popup dialog bila belum ada path project.
- Prioritas Tinggi (Master Track CapCut, Rough-Cut & Kualitas VO):
  - Export Master VO (.WAV): menggabungkan seluruh VO ke 1 file
    CAPCUT_MASTER_VO.wav sesuai slot timeline (anti-drift, slot _VISUAL hening).
  - Render Rough-Cut (.MP4): render preview CAPCUT_ROUGH_CUT.mp4 lengkap dengan
    progress bar & Stop Render (video + Master VO + audio dialog klip UTUH).
  - Referensi Audio/Video Universal (.mp3/.m4a/.flac/.ogg/.aac/.opus/.wma/.mp4/
    .mkv/.mov) dengan Auto-Clean Ref FFmpeg (highpass, trim, loudnorm).
  - Normalisasi Teks Bahasa Indonesia (Rp/$/%/angka/tahun/singkatan), Kamus
    Pelafalan (glossary), pemecahan klausa cerdas, kontrol CFG/Seed, & ETA VO.
- Prioritas Menengah (Anti-Copyright, Preview Adegan, Draft TTS & Tests):
  - Filter JIMAT 310: Mirror (Flip H), Zoom (100-115%), Auto-Crop Bar Hitam,
    9:16 Shorts/Reels, dan Presisi UTUH <5s (re-encode akurat frame).
  - Preview Adegan async (thumbnail Start & End) di Tab Timestamp.
  - Mode Draft Kilat TTS (Ardi/Gadis via Edge-TTS dengan fallback Windows SAPI
    offline) tanpa perlu audio referensi atau GPU.
  - Suite pengujian otomatis unittest di folder tests/.

[v4.5] - 2026-12-10
- Auto-Fit 3/10 >= Durasi VO (video_cutter.py & video_tab.py):
  Otomatis mengecilkan jeda skip pada Part 3/10 yang videonya lebih pendek dari
  VO agar langsung sinkron di CapCut (CLI: --auto-fit-vo).
- Eksekusi Paralel 1-Klik ("Jalankan Video + VO"):
  Memotong klip video dan men-generate audio VO secara bersamaan dari header.
- Auto-Generate Subtitle CapCut (CAPCUT_SUBTITLES.srt):
  Tombol "Export Subtitle .SRT" di Tab Output CapCut menghasilkan subtitle
  kronologis siap drag ke CapCut dengan mempertimbangkan jeda [PAUSE:x].
- Normalisasi Loudness -16 LUFS & Auto-Trim Hening VO:
  Volume seluruh Part WAV diseragamkan ke standar EBU R128 -16 LUFS disertai
  pemangkasan hening berlebih di awal/akhir audio.
- Hardware Decode GPU (-hwaccel d3d11va / cuda), Test Suara (1 Kalimat),
  Mini Audio Player bawaan di Tab Voice Over, Auto-Save Preferensi terakhir,
  Clean Shutdown seluruh worker thread, Shortcut Keyboard (Ctrl+1..4, Ctrl+S,
  Ctrl+Z, F5), Dialog Detail Error (Salin Pesan), dan pembersihan modul
  legacy V3 (queue_manager.py & script_splitter.py).

[v4.4] - 2026-12-10
- Perbaikan Total Deadlock Pemotongan Video (core\video_cutter.py):
  Memperbaiki proses cutting yang stuck/macet dengan membaca stderr/stdout
  ffmpeg terus-menerus di thread terpisah (-nostdin + -progress pipe:1),
  sehingga progress klip UTUH dan progress bar utama bergerak real-time.
- Auto-Deteksi Encoder GPU / iGPU / CPU (video_cutter.py & video_tab.py):
  Mendeteksi NVIDIA (h264_nvenc), AMD GPU/iGPU (h264_amf dengan probe 720p &
  -usage transcoding), serta Intel Arc/Spark & iGPU (h264_qsv). Bila iGPU
  terbukti lemah saat benchmark awal, otomatis fallback ke CPU (libx264).
- Percepatan Voice Cloning VoxCPM2 (voxcpm_engine.py & voice_tab.py):
  Auto-switch CPU ke float32 bila bfloat16 lambat di CPU standar, perbaikan
  prompt cache pada tts_model (reference WAV cukup di-encode 1x per sesi),
  nonaktifkan warmup torch.compile di CPU, serta default Steps adaptif (20 CUDA
  / 10 CPU).
- Perombakan UI Workstation + Animasi Halus (ui\motion.py & seluruh tab):
  Desain Warm Obsidian bebas emoji AI-slop, AnimatedButton 60fps (hover
  smooth, efek tekan skala, & ripple klik), AnimatedStageBar terpadu bergeser
  halus, AnimatedProgressBar, dan font monospace tabular untuk timestamp.

[v4.3] - 2026-12-10
- Installer 1-Klik untuk Pemula (Setup.bat):
  Menambahkan Setup.bat di folder root agar pengguna awam cukup klik 2x untuk
  memasang Python 3.12 (64-bit), FFmpeg & FFprobe (Latest Stable), app\.venv,
  PyTorch (auto-deteksi NVIDIA CUDA cu132/cu130/cu128 dengan fallback CPU), dan
  seluruh library Python, lengkap dengan verifikasi akhir + mode --check.
- Upgrade Dependency ke LTS Latest / Latest Stable (app\requirements.txt):
  PySide6 6.12 LTS (>=6.12.1,<6.13), VoxCPM2 (>=2.0.3), soundfile (>=0.14.0),
  NumPy (>=2.5.5,<3), librosa (>=1.0.1), pypdf (>=7.3.1), openpyxl (>=3.1.5),
  PyYAML (>=6.0.4), pip/wheel latest, serta setuptools>=77.0.3,<82.
- Penyelarasan & Fallback:
  Menyelaraskan app\SETUP_ENV.bat & app\RUN_APP.bat (menjaga Torch CUDA saat
  perbaikan package), menambah fallback CPU otomatis di engine\voxcpm_engine.py,
  serta deteksi FFmpeg dari folder WinGet di core\video_cutter.py.

[v4.2] - 2026-12-10
- JIMAT TIMESTAMP Universal (Semua Format File & AI):
  Menambahkan core\document_reader.py berbasis Python stdlib untuk membaca .docx
  (paragraf & tabel), .doc, .odt/.ods, .xlsx/.xlsm, .csv/.tsv, .rtf, .pdf,
  .srt, .vtt, .ass/.ssa, .sbv, .lrc, .json/.jsonl, .yaml/.yml, .html, .xml,
  dan .txt/.md (plus magic-byte sniffing). Mendukung blok kode AI, Key-Value
  (Start:/End:), dot-timestamp (00.28 - 03.20), SMPTE, bahasa natural (1m 25s),
  multi-line [START]...[END], chapter list, Drag & Drop, filter, Undo, & Export
  (.srt/.csv/.json/.txt).
- Optimasi Performa JIMAT 310:
  Pemrosesan chunk paralel (ThreadPoolExecutor + Workers), deteksi encoder GPU
  (h264_nvenc/h264_qsv/h264_amf + fallback libx264), flag CapCut yuv420p +
  faststart, caching ffprobe, pembatalan Stop instan, update tabel in-place & ETA.
- Optimasi Performa JIMAT BUNSHIN:
  Reuse model VoxCPM2 di VRAM antar-generate, inference_mode() + CUDA TF32/cuDNN,
  support Ultimate Cloning & marker [PAUSE:detik], equal-power crossfade + peak
  limiter, ffmpeg atempo untuk Speed VO, kontrol Steps, & update card in-place.
- Optimasi CapCut Packager:
  Single-pass O(N+M) directory indexing, cache durasi WAV, & Export CAPCUT_SUMMARY.csv.

[v4.1] - 2026-12-10
- Perapian Struktur Folder Total: Menghapus duplikasi folder assets agar tidak
  membingungkan. Semua bahan input dipusatkan ke 01_INPUT\ (video\, skrip\,
  voice_ref\), seluruh output ke 02_OUTPUT_CAPCUT\, aplikasi inti ke app\
  (resources\ untuk skin UI, SETUP_ENV.bat, RUN_APP.bat), dan diagram ke docs\.
- Smart Input Discovery: asset_loader.py kini otomatis memindai subfolder di
  01_INPUT\ sekaligus root 01_INPUT\, serta mengabaikan file berawalan _ dan ~$.
- Dokumentasi Root Lengkap: Menambahkan README.md dan README.txt berisi panduan
  step-by-step serta Update Logs.

[v4.0] - 2026-12-10
- Integrasi Penuh Sesuai Diagram Alur (JIMAT STUDIO): Menggabungkan JIMAT
  TIMESTAMP, JIMAT 310, dan JIMAT BUNSHIN ke dalam 1 aplikasi GUI PySide6 dengan
  4 tab terhubung + pipeline stepper bar.
- JIMAT TIMESTAMP Engine: Ekstraksi lokal .docx/.txt, import/paste Claude/GPT,
  validasi otomatis (Timestamp Valid? gate), perbaikan tabel inline, Auto-Perbaiki,
  Perbaiki Massal, serta perbaikan interaktif Notepad pada CLI.
- JIMAT 310 Dual-Mode: Pemotongan pola 3/10 untuk narasi + pemotongan UTUH
  otomatis (Part_XXX_VISUAL.mp4) untuk celah catatan editor, lengkap dengan
  kontrol Pause/Stop/Retry di worker thread.
- CapCut Packager: Output terstruktur 01_VIDEO_CLIPS/, 02_AUDIO_VO/,
  timestamps_validated.json/.txt, dan CAPCUT_SUMMARY.md.

[v3.1] - 2026-12-10
- Menyeragamkan JIMAT310.bat, JIMATTIMESTAMP.bat, dan JIMAT BUNSHIN agar membaca
  file video dan skrip (.docx/.txt) dari folder bersama tanpa hardcode TPL.mp4.
- Menambahkan pembaca .docx berbasis Python stdlib, dukungan UTF-8 (chcp 65001)
  untuk nama file dengan karakter khusus, dan perbaikan parsing durasi ffprobe.

[v3.0 - FINAL FIXED 10 PATCHED]
- Isolated reference cloning sebagai default aman + Ultimate Cloning opsional.
- Internal chunking, validasi durasi pendek + retry otomatis (hingga 4 attempt
  per chunk), 20 diffusion steps, retry badcase, Speed VO 0.75x-1.50x, serta
  penguncian setuptools<82 untuk kompatibilitas PyTorch CUDA.
