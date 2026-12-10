import os
from pathlib import Path
import re
import subprocess
import threading
import time

from PySide6.QtCore import Qt, QObject, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.timestamp_engine import TimestampSegment, clean_narration
from core.video_cutter import find_ffmpeg
from ui.motion import PALETTE, AnimatedButton, AnimatedProgressBar, monospace_font

try:
    from engine.voxcpm_engine import VoxCPMEngine
except Exception:
    VoxCPMEngine = None


TIMESTAMP_RE = re.compile(r"\[(?:(\d{1,3}):)?(\d{1,2}):(\d{2})\]")
EDITOR_NOTE_RE = re.compile(
    r"^\s*(?:[-—–]\s*)?(?:keluarin|keluarkan|keluar|visual|dialog|catatan|note|editor|visual tambahan)\b.*$",
    re.I,
)
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class Part:
    def __init__(self, number, text="", start="", end="", suffix=""):
        self.number = number
        self.text = text.strip()
        self.start = start
        self.end = end
        self.suffix = suffix
        self.status = "MENUNGGU"
        self.progress = 0
        self.output = ""
        self.error = ""

    @property
    def label(self):
        return f"PART {self.number:03d}{self.suffix}"

    @property
    def file_stem(self):
        return f"Part_{self.number:03d}{self.suffix}"


def split_sentences(text):
    chunks = re.split(r"(?<=[.!?…])\s+(?=[A-ZÀ-Ý0-9“\"'])", text)
    return [c.strip() for c in chunks if c.strip()]


def split_by_word_limit(text, max_words):
    words = text.split()
    if len(words) <= max_words:
        return [text.strip()]
    sentences = split_sentences(text)
    result, current = [], []
    count = 0
    for sent in sentences:
        n = len(sent.split())
        if current and count + n > max_words:
            result.append(" ".join(current).strip())
            current, count = [], 0
        if n > max_words:
            sw = sent.split()
            for i in range(0, len(sw), max_words):
                piece = " ".join(sw[i:i + max_words])
                if piece:
                    result.append(piece)
            current, count = [], 0
        else:
            current.append(sent)
            count += n
    if current:
        result.append(" ".join(current).strip())
    return result


def _timestamp_label(match):
    if match.group(1) is not None:
        return f"{match.group(1)}:{match.group(2)}:{match.group(3)}"
    return f"{match.group(2)}:{match.group(3)}"


def parse_timestamp_sections(raw, max_words=250):
    """Parse only text between timestamp markers. Supports both [MM:SS]
    and [HH:MM:SS], including mixed formats in the same script."""
    matches = list(TIMESTAMP_RE.finditer(raw))
    parts = []
    if len(matches) < 2:
        return parts
    num = 1
    for i in range(len(matches) - 1):
        m1, m2 = matches[i], matches[i + 1]
        between = raw[m1.end():m2.start()].strip()
        if not between or EDITOR_NOTE_RE.match(between):
            continue
        between = re.sub(
            r"\n+\s*(?:[-—–]\s*)?(?:keluarin|keluarkan|keluar|visual|dialog|catatan|note|editor|visual tambahan)\b.*$",
            "",
            between,
            flags=re.I | re.S,
        ).strip()
        between = re.sub(r"\n{3,}", "\n\n", between).strip()
        if not between:
            continue
        start_lbl = _timestamp_label(m1)
        end_lbl = _timestamp_label(m2)
        pieces = split_by_word_limit(between, max_words)
        for j, piece in enumerate(pieces):
            suffix = "" if j == 0 else chr(ord("A") + j - 1)
            parts.append(Part(num, piece, start_lbl, end_lbl, suffix))
        num += 1
    return parts


def parse_plain_script(raw, max_words=250):
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
    parts = []
    current, words, num = [], 0, 1
    for p in paragraphs:
        n = len(p.split())
        if current and words + n > max_words:
            parts.append(Part(num, "\n\n".join(current), "AUTO", "AUTO"))
            num += 1
            current, words = [], 0
        if n > max_words:
            for j, piece in enumerate(split_by_word_limit(p, max_words)):
                suffix = "" if j == 0 else chr(ord("A") + j - 1)
                parts.append(Part(num, piece, "AUTO", "AUTO", suffix))
            num += 1
        else:
            current.append(p)
            words += n
    if current:
        parts.append(Part(num, "\n\n".join(current), "AUTO", "AUTO"))
    return parts


def _detect_default_steps() -> int:
    """Use 20 steps on CUDA GPU, 10 fast balanced steps when running on CPU."""
    try:
        import torch

        return 20 if torch.cuda.is_available() else 10
    except Exception:
        return 10


class GenerationWorker(QObject):
    part_updated = Signal(object)
    part_progress = Signal(object, int)
    engine_loading = Signal()
    engine_loaded = Signal(object)
    finished = Signal()
    fatal = Signal(str)

    def __init__(
        self,
        parts,
        reference_path,
        reference_transcript,
        output_dir,
        ultimate_clone,
        run_all=False,
        single_part=None,
        pause_event=None,
        stop_event=None,
        speed=1.0,
        inference_timesteps=20,
        engine=None,
    ):
        super().__init__()
        self.parts = parts
        self.reference_path = reference_path
        self.reference_transcript = reference_transcript
        self.output_dir = output_dir
        self.ultimate_clone = ultimate_clone
        self.run_all = run_all
        self.single_part = single_part
        self.pause_event = pause_event or threading.Event()
        self.stop_event = stop_event or threading.Event()
        self.speed = float(speed)
        self.inference_timesteps = int(inference_timesteps)
        self.engine = engine

    def _ensure_engine(self):
        if VoxCPMEngine is None:
            raise RuntimeError("VoxCPM engine tidak bisa diimport. Pastikan dependency dan engine tersedia.")
        if not self.reference_path:
            raise RuntimeError("Pilih reference WAV terlebih dahulu.")
        if self.ultimate_clone and not self.reference_transcript.strip():
            raise RuntimeError("Ultimate Cloning aktif, jadi transcript reference wajib diisi.")
        if self.engine is None:
            self.engine = VoxCPMEngine()
        if self.engine.model is None:
            self.engine_loading.emit()
            self.engine.load()
        self.engine_loaded.emit(self.engine)

    def _wait_if_paused(self):
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.08)

    def _build_atempo_filter(self, rate: float) -> str:
        factors: list[float] = []
        r = float(rate)
        while r > 2.0:
            factors.append(2.0)
            r /= 2.0
        while r < 0.5:
            factors.append(0.5)
            r /= 0.5
        factors.append(r)
        return ",".join(f"atempo={f:.4f}" for f in factors)

    def _apply_speed(self, wav_path: str):
        """Time-stretch WAV preserving pitch; uses fast ffmpeg atempo with librosa fallback."""
        if abs(self.speed - 1.0) < 1e-6:
            return
        ffmpeg = find_ffmpeg()
        if ffmpeg:
            tmp_wav = wav_path + ".speed.tmp.wav"
            try:
                proc = subprocess.run(
                    [
                        ffmpeg, "-nostdin", "-y",
                        "-i", wav_path,
                        "-filter:a", self._build_atempo_filter(self.speed),
                        tmp_wav,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=_SUBPROCESS_FLAGS,
                    timeout=60,
                )
                if proc.returncode == 0 and os.path.isfile(tmp_wav) and os.path.getsize(tmp_wav) > 0:
                    os.replace(tmp_wav, wav_path)
                    return
            except Exception:
                pass
            finally:
                if os.path.exists(tmp_wav):
                    try:
                        os.remove(tmp_wav)
                    except OSError:
                        pass

        import soundfile as sf
        import librosa

        audio, sr = sf.read(wav_path, dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        stretched = librosa.effects.time_stretch(audio, rate=self.speed)
        sf.write(wav_path, stretched.astype("float32"), sr)

    def _generate_part(self, part):
        if self.stop_event.is_set():
            return False
        self._wait_if_paused()
        if self.stop_event.is_set():
            return False
        if part.status == "SELESAI" and part.output and os.path.exists(part.output):
            return True

        part.status = "PROSES"
        part.progress = 1
        part.error = ""
        self.part_updated.emit(part)

        try:
            self._ensure_engine()
            os.makedirs(self.output_dir, exist_ok=True)
            out_path = os.path.join(self.output_dir, part.file_stem + ".wav")
            transcript = self.reference_transcript.strip() if self.ultimate_clone else None
            self.engine.generate(
                text=part.text,
                reference_wav=self.reference_path,
                reference_transcript=transcript,
                output_wav=out_path,
                cfg_value=2.0,
                inference_timesteps=self.inference_timesteps,
                retry_badcase=True,
                retry_badcase_max_times=3,
                retry_badcase_ratio_threshold=6.0,
                stop_event=self.stop_event,
                progress_cb=lambda pct, p=part: self.part_progress.emit(p, pct),
            )
            self._apply_speed(out_path)
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
            part.progress = 100
            part.status = "SELESAI"
            part.output = out_path
            self.part_updated.emit(part)
            return True
        except InterruptedError:
            part.status = "STOP"
            self.part_updated.emit(part)
            return False
        except Exception as exc:
            part.status = "GAGAL"
            part.error = str(exc)
            self.part_updated.emit(part)
            return False

    def run(self):
        try:
            if self.run_all:
                for part in self.parts:
                    if self.stop_event.is_set():
                        break
                    if part.status == "SELESAI" and part.output and os.path.exists(part.output):
                        continue
                    self._wait_if_paused()
                    if self.stop_event.is_set():
                        break
                    self._generate_part(part)
            elif self.single_part is not None:
                self._generate_part(self.single_part)
        except Exception as exc:
            self.fatal.emit(str(exc))
        finally:
            self.finished.emit()


class PartCard(QFrame):
    edit_requested = Signal(object)
    generate_requested = Signal(object)
    open_requested = Signal(object)

    def __init__(self, part, parent=None):
        super().__init__(parent)
        self.part = part
        self.setObjectName("PartCard")
        self.build()

    def build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        top = QHBoxLayout()
        title = QLabel(self.part.label)
        title.setObjectName("PartTitle")
        ts = QLabel(f"[{self.part.start} -> {self.part.end}]")
        ts.setObjectName("Timestamp")
        self.status = QLabel()
        self.status.setObjectName("Status")
        top.addWidget(title)
        top.addWidget(ts)
        top.addStretch()
        top.addWidget(self.status)
        layout.addLayout(top)

        self.preview = QLabel(self.part.text[:300] + ("..." if len(self.part.text) > 300 else ""))
        self.preview.setWordWrap(True)
        self.preview.setObjectName("Preview")
        layout.addWidget(self.preview)

        self.bar = AnimatedProgressBar()
        self.bar.setValue(self.part.progress)
        layout.addWidget(self.bar)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.file_label = QLabel(self.part.output or f"{self.part.file_stem}.wav")
        self.file_label.setObjectName("FileLabel")
        bottom.addWidget(self.file_label, 1)

        edit = AnimatedButton("Edit", icon_name="edit", variant="ghost", compact=True)
        edit.clicked.connect(lambda: self.edit_requested.emit(self.part))
        bottom.addWidget(edit)

        gen = AnimatedButton("Generate", icon_name="play", variant="secondary", compact=True)
        gen.clicked.connect(lambda: self.generate_requested.emit(self.part))
        bottom.addWidget(gen)

        open_btn = AnimatedButton("Buka WAV", icon_name="mic", variant="ghost", compact=True)
        open_btn.clicked.connect(lambda: self.open_requested.emit(self.part))
        bottom.addWidget(open_btn)
        layout.addLayout(bottom)

        self.refresh()

    def refresh(self):
        self.bar.setValue(self.part.progress)
        self.preview.setText(self.part.text[:300] + ("..." if len(self.part.text) > 300 else ""))
        status_map = {
            "MENUNGGU": ("MENUNGGU", PALETTE["text_muted"]),
            "PROSES": (f"PROSES {self.part.progress}%", "#7AB6F0"),
            "SELESAI": ("SELESAI", PALETTE["success"]),
            "GAGAL": ("GAGAL", PALETTE["danger"]),
            "STOP": ("STOP", PALETTE["warning"]),
        }
        lbl, col = status_map.get(self.part.status, (self.part.status, PALETTE["text"]))
        self.status.setText(lbl)
        self.status.setStyleSheet(f"color:{col}; font-weight:700;")

        if self.part.output:
            self.file_label.setText(self.part.output)
        elif self.part.status == "GAGAL" and self.part.error:
            self.file_label.setText(self.part.error[:120])
        else:
            self.file_label.setText(self.part.file_stem + ".wav")


class EditDialog(QDialog):
    def __init__(self, part, parent=None):
        super().__init__(parent)
        self.part = part
        self.setWindowTitle(f"Edit {part.label}")
        self.resize(760, 430)
        layout = QVBoxLayout(self)
        info = QLabel(f"{part.label}   [{part.start} -> {part.end}]")
        info.setFont(monospace_font(10, bold=True))
        layout.addWidget(info)
        self.editor = QTextEdit()
        self.editor.setPlainText(part.text)
        layout.addWidget(self.editor)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        self.part.text = self.editor.toPlainText().strip()
        super().accept()


class VoiceTab(QWidget):
    """Tab 3: JIMAT BUNSHIN - Voice Over synthesis with optimized VoxCPM2 FIXED10 engine."""

    vo_updated = Signal()
    sync_requested = Signal()
    project_save_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parts: list[Part] = []
        self.reference_path: str = ""
        self.default_assets_dir: str = ""
        self.output_dir: str = ""
        self.speed_rate: float = 1.0
        self.paused = False
        self.stopped = False
        self.shared_engine = None
        self.worker_thread: QThread | None = None
        self.worker: GenerationWorker | None = None
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self._cards_by_stem: dict[str, PartCard] = {}
        self._latest_segments: list[TimestampSegment] = []
        self._latest_outro: str = ""
        self._active_part_pct = 0
        self._build_ui()

    def _hint_label(self, text: str) -> QLabel:
        x = QLabel(text)
        x.setWordWrap(True)
        x.setStyleSheet(f"color:{PALETTE['text_muted']}; font-size:12px;")
        return x

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Voice Reference Panel
        ref = QFrame()
        ref.setObjectName("Panel")
        rl = QVBoxLayout(ref)
        rl.setContentsMargins(12, 10, 12, 10)
        rtop = QHBoxLayout()
        rtop.setSpacing(8)
        ref_title = QLabel("VOICE REFERENCE (1 Reference -> Semua Part)")
        ref_title.setStyleSheet("font-weight:700;")
        rtop.addWidget(ref_title)
        rtop.addStretch()
        self.engine_badge = QLabel("Engine: Belum Dimuat")
        self.engine_badge.setStyleSheet(f"color:{PALETTE['text_muted']}; margin-right:6px;")
        rtop.addWidget(self.engine_badge)
        self.ref_label = QLabel("Belum ada reference")
        self.ref_label.setFont(monospace_font(9))
        self.ref_label.setStyleSheet(f"color:{PALETTE['text_muted']};")
        rtop.addWidget(self.ref_label)
        choose = AnimatedButton("Pilih WAV", icon_name="mic", variant="secondary")
        choose.clicked.connect(self.choose_reference)
        rtop.addWidget(choose)
        rl.addLayout(rtop)

        self.transcript = QTextEdit()
        self.transcript.setPlaceholderText(
            "Transcript reference (opsional; hanya dipakai jika mode Ultimate Cloning diaktifkan)..."
        )
        self.transcript.setMaximumHeight(64)
        rl.addWidget(self.transcript)
        self.ultimate_clone = QCheckBox("Gunakan transcript reference untuk Ultimate Cloning (lebih berat)")
        self.ultimate_clone.setChecked(False)
        rl.addWidget(self.ultimate_clone)
        rl.addWidget(
            self._hint_label(
                "Mode default aman memakai isolated reference cloning dengan prompt cache + dukungan marker [PAUSE:0.5]."
            )
        )
        root.addWidget(ref)

        # Script & Split Controls
        script_panel = QFrame()
        script_panel.setObjectName("Panel")
        sl = QVBoxLayout(script_panel)
        sl.setContentsMargins(12, 10, 12, 10)
        s_head = QHBoxLayout()
        sh_lbl = QLabel("SKRIP NARASI VO")
        sh_lbl.setStyleSheet("font-weight:700;")
        s_head.addWidget(sh_lbl)
        s_head.addStretch()
        self.sync_btn = AnimatedButton("Sinkron dari Tab Timestamp", icon_name="link", variant="secondary", compact=True)
        self.sync_btn.clicked.connect(self.sync_requested.emit)
        s_head.addWidget(self.sync_btn)
        sl.addLayout(s_head)

        self.script = QTextEdit()
        self.script.setPlaceholderText(
            "Otomatis tersinkron dengan skrip dari Tahap 01 / 01_INPUT\\skrip, atau paste manual di sini."
        )
        self.script.setMaximumHeight(100)
        sl.addWidget(self.script)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(QLabel("Maks. kata/Part:"))
        self.word_limit = QSpinBox()
        self.word_limit.setRange(50, 1000)
        self.word_limit.setValue(250)
        controls.addWidget(self.word_limit)

        controls.addWidget(QLabel("Steps:"))
        self.steps_spin = QSpinBox()
        self.steps_spin.setRange(6, 30)
        self.steps_spin.setValue(_detect_default_steps())
        self.steps_spin.setToolTip(
            "Diffusion steps VoxCPM2 (otomatis 20 di GPU CUDA NVIDIA, 10 cepat & jernih di CPU)."
        )
        controls.addWidget(self.steps_spin)

        self.timestamp_mode = QCheckBox("Pakai timestamp")
        self.timestamp_mode.setChecked(True)
        controls.addWidget(self.timestamp_mode)

        self.include_outro = QCheckBox("Sertakan Outro")
        self.include_outro.setChecked(False)
        controls.addWidget(self.include_outro)

        controls.addWidget(QLabel("Speed VO:"))
        self.speed_combo = QComboBox()
        speed_options = [
            ("0.75x  Sangat Lambat", 0.75),
            ("0.85x  Lambat", 0.85),
            ("0.90x", 0.90),
            ("1.00x  Normal", 1.00),
            ("1.10x", 1.10),
            ("1.15x", 1.15),
            ("1.25x  Cepat", 1.25),
            ("1.50x  Sangat Cepat", 1.50),
        ]
        for label, value in speed_options:
            self.speed_combo.addItem(label, value)
        self.speed_combo.setCurrentIndex(3)
        controls.addWidget(self.speed_combo)

        split_btn = AnimatedButton("Auto Split", icon_name="extract", variant="secondary", compact=True)
        split_btn.clicked.connect(self.auto_split)
        controls.addWidget(split_btn)
        controls.addStretch()
        sl.addLayout(controls)
        root.addWidget(script_panel)

        # Overview & Generation Controls
        overview = QFrame()
        overview.setObjectName("Panel")
        ol = QVBoxLayout(overview)
        ol.setContentsMargins(12, 10, 12, 10)
        ol.setSpacing(8)
        top = QHBoxLayout()
        self.overall_label = QLabel("0 / 0 PART SELESAI")
        self.overall_label.setObjectName("Overview")
        top.addWidget(self.overall_label)
        top.addStretch()
        self.stats = QLabel("SELESAI 0  |  PROSES 0  |  MENUNGGU 0  |  GAGAL 0")
        self.stats.setStyleSheet(f"color:{PALETTE['text_muted']};")
        top.addWidget(self.stats)
        ol.addLayout(top)

        self.overall_bar = AnimatedProgressBar()
        ol.addWidget(self.overall_bar)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.generate_all_btn = AnimatedButton("Generate All VO", icon_name="play", variant="primary")
        self.generate_all_btn.clicked.connect(self.generate_all)
        buttons.addWidget(self.generate_all_btn)

        self.pause_btn = AnimatedButton("Pause", icon_name="pause", variant="secondary")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self.toggle_pause)
        buttons.addWidget(self.pause_btn)

        self.stop_btn = AnimatedButton("Stop", icon_name="stop", variant="danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_queue)
        buttons.addWidget(self.stop_btn)

        retry = AnimatedButton("Retry Gagal", icon_name="retry", variant="ghost")
        retry.clicked.connect(self.retry_failed)
        buttons.addWidget(retry)

        buttons.addStretch()
        self.output_label = QLabel("")
        self.output_label.setStyleSheet(f"color:{PALETTE['text_muted']};")
        buttons.addWidget(self.output_label)
        output = AnimatedButton("Folder VO", icon_name="folder", variant="secondary")
        output.clicked.connect(self.choose_output)
        buttons.addWidget(output)
        ol.addLayout(buttons)
        root.addWidget(overview)

        # Scrollable Cards
        self.scroll = QScrollArea()
        self.scroll.setObjectName("PartScroll")
        self.scroll.setWidgetResizable(True)
        self.cards_widget = QWidget()
        self.cards_widget.setObjectName("PartCards")
        self.cards_layout = QVBoxLayout(self.cards_widget)
        self.cards_layout.setAlignment(Qt.AlignTop)
        self.cards_layout.setSpacing(10)
        self.scroll.setWidget(self.cards_widget)
        self.scroll.setMinimumHeight(230)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        root.addWidget(self.scroll, 1)

    def set_output_dir(self, path: str):
        self.output_dir = path
        if path:
            os.makedirs(path, exist_ok=True)
            self.output_label.setText(f"Output: {Path(path).name}")
            self._sync_existing_wavs()
            self.refresh_cards()

    def _sync_existing_wavs(self):
        if not self.output_dir:
            return
        for p in self.parts:
            expected = os.path.join(self.output_dir, f"{p.file_stem}.wav")
            if os.path.isfile(expected) and os.path.getsize(expected) > 0:
                p.output = expected
                p.progress = 100
                p.status = "SELESAI"

    def set_reference(self, path: str):
        self.reference_path = path or ""
        self.ref_label.setText(os.path.basename(path) if path else "Belum ada reference")

    def choose_reference(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Pilih reference WAV", self.default_assets_dir, "WAV (*.wav)"
        )
        if path:
            self.set_reference(path)

    def choose_output(self):
        path = QFileDialog.getExistingDirectory(self, "Pilih folder output VO", self.output_dir)
        if path:
            self.set_output_dir(path)
            self.vo_updated.emit()

    def sync_from_segments(
        self,
        segments: list[TimestampSegment],
        outro_text: str = "",
        raw_script: str | None = None,
        silent: bool = True,
    ):
        self._latest_segments = list(segments)
        self._latest_outro = outro_text or ""
        if raw_script is not None:
            self.script.setPlainText(raw_script)

        prev_by_stem = {p.file_stem: p for p in self.parts}
        max_words = self.word_limit.value()
        new_parts: list[Part] = []

        narration_segs = [s for s in segments if s.enabled and s.kind == "narration"]
        for seg in narration_segs:
            body = clean_narration(seg.text)
            if not body:
                continue
            pieces = split_by_word_limit(body, max_words)
            for j, piece in enumerate(pieces):
                suffix = "" if j == 0 else chr(ord("A") + j - 1)
                part = Part(seg.part_number, piece, seg.start, seg.end, suffix)
                old = prev_by_stem.get(part.file_stem)
                if old and old.text == part.text:
                    part.status = old.status
                    part.progress = old.progress
                    part.output = old.output
                    part.error = old.error
                new_parts.append(part)

        if self.include_outro.isChecked() and self._latest_outro.strip():
            outro_num = (narration_segs[-1].part_number + 1) if narration_segs else (len(new_parts) + 1)
            for j, piece in enumerate(split_by_word_limit(self._latest_outro, max_words)):
                suffix = "" if j == 0 else chr(ord("A") + j - 1)
                part = Part(outro_num, piece, "OUTRO", "END", suffix)
                old = prev_by_stem.get(part.file_stem)
                if old and old.text == part.text:
                    part.status = old.status
                    part.progress = old.progress
                    part.output = old.output
                    part.error = old.error
                new_parts.append(part)

        self.parts = new_parts
        self._sync_existing_wavs()
        self.refresh_cards()
        self.vo_updated.emit()

        if not silent:
            QMessageBox.information(
                self, "Sinkronisasi Selesai", f"Tersinkron {len(self.parts)} Part VO dari Tab Timestamp."
            )

    def auto_split(self):
        raw = self.script.toPlainText()
        if self.timestamp_mode.isChecked():
            self.parts = parse_timestamp_sections(raw, self.word_limit.value())
            if self.include_outro.isChecked() and self._latest_outro.strip():
                next_num = (self.parts[-1].number + 1) if self.parts else 1
                for j, piece in enumerate(split_by_word_limit(self._latest_outro, self.word_limit.value())):
                    suffix = "" if j == 0 else chr(ord("A") + j - 1)
                    self.parts.append(Part(next_num, piece, "OUTRO", "END", suffix))
        else:
            self.parts = parse_plain_script(raw, self.word_limit.value())

        self._sync_existing_wavs()
        self.refresh_cards()
        self.vo_updated.emit()

        if not self.parts:
            QMessageBox.warning(
                self,
                "Tidak Ada Part",
                "Tidak ditemukan minimal dua timestamp dengan narasi di antaranya.\n\n"
                "Format yang didukung: [01:37] atau [00:01:37]",
            )
        else:
            QMessageBox.information(
                self,
                "Parsing Selesai",
                f"Ditemukan {len(self.parts)} Part yang siap digenerate.",
            )

    def refresh_cards(self):
        self._cards_by_stem.clear()
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        for part in self.parts:
            card = PartCard(part)
            card.edit_requested.connect(self.edit_part)
            card.generate_requested.connect(self.generate_one)
            card.open_requested.connect(self.open_wav)
            self._cards_by_stem[part.file_stem] = card
            self.cards_layout.addWidget(card)
        self.update_overview()

    def _refresh_single_card(self, part):
        card = self._cards_by_stem.get(part.file_stem)
        if card is not None:
            card.refresh()
        else:
            self.refresh_cards()
        self.update_overview()

    def edit_part(self, part):
        dlg = EditDialog(part, self)
        if dlg.exec():
            self._refresh_single_card(part)
            self.project_save_requested.emit()
            self.vo_updated.emit()

    def open_wav(self, part):
        path = part.output if os.path.isabs(part.output) else os.path.join(self.output_dir, part.output)
        if path and os.path.exists(path):
            os.startfile(path)
        else:
            QMessageBox.information(self, "Belum ada WAV", "WAV untuk Part ini belum tersedia.")

    def update_overview(self):
        total = len(self.parts)
        done = sum(p.status == "SELESAI" for p in self.parts)
        proc = sum(p.status == "PROSES" for p in self.parts)
        wait = sum(p.status == "MENUNGGU" for p in self.parts)
        fail = sum(p.status == "GAGAL" for p in self.parts)
        frac = (self._active_part_pct / 100.0) if (proc > 0 and self._active_part_pct > 0) else 0.0
        percent = min(100, int(((done + frac) / total) * 100)) if total else 0
        self.overall_label.setText(f"{done} / {total} PART SELESAI")
        self.overall_bar.setValue(percent)
        self.stats.setText(f"SELESAI {done}  |  PROSES {proc}  |  MENUNGGU {wait}  |  GAGAL {fail}")

    def ensure_engine(self):
        if VoxCPMEngine is None:
            raise RuntimeError("VoxCPM engine tidak bisa diimport. Pastikan dependency dan engine tersedia.")
        if not self.reference_path:
            raise RuntimeError("Pilih reference WAV terlebih dahulu.")
        if self.ultimate_clone.isChecked() and not self.transcript.toPlainText().strip():
            raise RuntimeError("Ultimate Cloning aktif, jadi transcript reference wajib diisi.")

    def _is_generation_running(self):
        return self.worker_thread is not None and self.worker_thread.isRunning()

    def generate_one(self, part):
        if self._is_generation_running():
            return
        if part.status == "SELESAI" and part.output and os.path.exists(part.output):
            return
        self._start_generation(run_all=False, single_part=part)

    def generate_all(self):
        if not self.parts:
            QMessageBox.warning(self, "Belum ada Part", "Sinkron dari Tab Timestamp atau klik Auto Split.")
            return
        if self._is_generation_running():
            return
        self._start_generation(run_all=True)

    def _start_generation(self, run_all=False, single_part=None):
        try:
            self.ensure_engine()
        except Exception as exc:
            QMessageBox.critical(self, "Tidak bisa mulai", str(exc))
            return

        self.speed_rate = float(self.speed_combo.currentData() or 1.0)
        self.paused = False
        self.stopped = False
        self._active_part_pct = 0
        self.pause_event.clear()
        self.stop_event.clear()

        self.worker_thread = QThread()
        self.worker = GenerationWorker(
            parts=self.parts,
            reference_path=self.reference_path,
            reference_transcript=self.transcript.toPlainText(),
            output_dir=self.output_dir,
            ultimate_clone=self.ultimate_clone.isChecked(),
            run_all=run_all,
            single_part=single_part,
            pause_event=self.pause_event,
            stop_event=self.stop_event,
            speed=self.speed_rate,
            inference_timesteps=int(self.steps_spin.value()),
            engine=self.shared_engine,
        )
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.part_updated.connect(self._on_worker_part_update)
        self.worker.part_progress.connect(self._on_worker_part_progress)
        self.worker.engine_loading.connect(self._on_engine_loading)
        self.worker.engine_loaded.connect(self._on_engine_loaded)
        self.worker.fatal.connect(self._on_worker_fatal)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.finished.connect(self.worker_thread.quit)
        self.worker_thread.finished.connect(self._cleanup_worker)
        self._set_generation_ui(True)
        self.worker_thread.start()

    def _on_engine_loading(self):
        self.engine_badge.setText("Engine: Memuat VoxCPM2...")
        self.engine_badge.setStyleSheet(f"color:{PALETTE['warning']}; font-weight:700; margin-right:6px;")

    def _on_engine_loaded(self, engine):
        self.shared_engine = engine
        env = engine.check_environment()
        dev = str(env.get("device", "cpu")).upper()
        dtype = str(env.get("dtype", "float32"))
        if env.get("cuda_available"):
            gpu = env.get("gpu", "CUDA")
            label = f"Engine: Siap | {dev} {dtype} ({gpu})"
        else:
            threads = env.get("cpu_threads", "auto")
            label = f"Engine: Siap | CPU {dtype} ({threads}T)"
        self.engine_badge.setText(label)
        self.engine_badge.setStyleSheet(f"color:{PALETTE['success']}; font-weight:700; margin-right:6px;")

    def _set_generation_ui(self, running):
        self.generate_all_btn.setEnabled(not running)
        self.pause_btn.setEnabled(running)
        self.stop_btn.setEnabled(running)
        self.pause_btn.setText("Pause")

    def _on_worker_part_progress(self, part, pct: int):
        part.progress = int(pct)
        self._active_part_pct = int(pct)
        self._refresh_single_card(part)

    def _on_worker_part_update(self, part):
        if part.status in ("SELESAI", "GAGAL", "STOP"):
            self._active_part_pct = 0
        self._refresh_single_card(part)
        self.vo_updated.emit()

    def _on_worker_fatal(self, message):
        QMessageBox.critical(self, "Generate Gagal", message)

    def _on_worker_finished(self):
        self.paused = False
        self._active_part_pct = 0
        self.stopped = self.stop_event.is_set()
        self._set_generation_ui(False)
        self.update_overview()
        self.vo_updated.emit()

    def _cleanup_worker(self):
        if self.worker_thread is not None:
            self.worker_thread.deleteLater()
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker_thread = None
        self.worker = None
        self.pause_event.clear()
        self.stop_event.clear()

    def toggle_pause(self):
        if not self._is_generation_running():
            return
        self.paused = not self.paused
        if self.paused:
            self.pause_event.set()
            self.pause_btn.setText("Resume")
        else:
            self.pause_event.clear()
            self.pause_btn.setText("Pause")

    def stop_queue(self):
        if not self._is_generation_running():
            return
        self.stopped = True
        self.stop_event.set()
        self.pause_event.clear()
        self.paused = False
        self.pause_btn.setText("Pause")

    def retry_failed(self):
        for p in self.parts:
            if p.status in ("GAGAL", "STOP"):
                p.status = "MENUNGGU"
                p.progress = 0
                p.error = ""
        self.refresh_cards()
