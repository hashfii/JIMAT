import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import threading
import time

from PySide6.QtCore import Qt, QObject, QThread, QUrl, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.asset_loader import prepare_clean_voice_reference
from core.crash_guard import safe_open_path
from core.text_normalizer import load_glossary, save_glossary
from core.timestamp_engine import TimestampSegment, clean_narration
from core.video_cutter import _run_ffmpeg, find_ffmpeg
from ui.motion import (
    PALETTE,
    AnimatedButton,
    AnimatedProgressBar,
    ErrorDetailDialog,
    monospace_font,
)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    _HAS_QT_AUDIO = True
except Exception:
    QAudioOutput = None
    QMediaPlayer = None
    _HAS_QT_AUDIO = False

try:
    from engine.voxcpm_engine import VoxCPMEngine
except Exception:
    VoxCPMEngine = None

try:
    from engine.draft_tts_engine import DraftTTSEngine
except Exception:
    DraftTTSEngine = None


TIMESTAMP_RE = re.compile(r"\[(?:(\d{1,3}):)?(\d{1,2}):(\d{2})\]")
EDITOR_NOTE_RE = re.compile(
    r"^\s*(?:[-—–]\s*)?(?:keluarin|keluarkan|keluar|visual|dialog|catatan|note|editor|visual tambahan)\b.*$",
    re.I,
)
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_TEST_SENTENCE = (
    "Halo, ini adalah tes suara untuk memastikan kejernihan dan kemiripan narasi recap film."
)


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


def _build_atempo_filters(rate: float) -> list[str]:
    factors: list[str] = []
    r = float(rate)
    while r > 2.0:
        factors.append("atempo=2.0")
        r /= 2.0
    while r < 0.5:
        factors.append("atempo=0.5")
        r /= 0.5
    factors.append(f"atempo={r:.4f}")
    return factors


def postprocess_audio_file(
    wav_path: str,
    speed: float = 1.0,
    normalize_lufs: bool = True,
    stop_event: threading.Event | None = None,
) -> None:
    """Apply pitch-preserving speed + EBU R128 -16 LUFS normalization in one atomic FFmpeg pass."""
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("Generate VO dihentikan.")
    need_speed = abs(float(speed) - 1.0) >= 1e-6
    if not need_speed and not normalize_lufs:
        return

    filters: list[str] = []
    if need_speed:
        filters.extend(_build_atempo_filters(float(speed)))
    if normalize_lufs:
        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")

    ffmpeg = find_ffmpeg()
    if ffmpeg and filters:
        tmp_wav = wav_path + ".post.tmp.wav"
        try:
            _run_ffmpeg(
                [
                    ffmpeg, "-y",
                    "-i", wav_path,
                    "-filter:a", ",".join(filters),
                    "-ar", "48000",
                    "-c:a", "pcm_s16le",
                    tmp_wav,
                ],
                stop_event=stop_event,
                stall_timeout_sec=90.0,
            )
            if os.path.isfile(tmp_wav) and os.path.getsize(tmp_wav) > 0:
                os.replace(tmp_wav, wav_path)
                return
        except InterruptedError:
            raise
        except Exception:
            pass
        finally:
            if os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except OSError:
                    pass

    # Fallback pure-Python postprocess (atomic replace)
    import numpy as np
    import soundfile as sf

    audio, sr = sf.read(wav_path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if need_speed:
        import librosa

        audio = librosa.effects.time_stretch(audio, rate=float(speed))
    if normalize_lufs and audio.size > 0:
        rms = float(np.sqrt(np.mean(audio * audio)))
        if rms > 1e-6:
            # Approximate -16 dBFS RMS loudness target safely bounded under -1.5 dBFS peak
            target_rms = 10.0 ** (-18.0 / 20.0)
            gain = min(target_rms / rms, 0.85 / max(float(np.max(np.abs(audio))), 1e-6))
            audio = audio * gain
    p = Path(wav_path)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.stem}_", suffix=".tmp.wav", dir=str(p.parent))
    os.close(fd)
    try:
        sf.write(tmp_name, audio.astype("float32"), sr, subtype="PCM_16", format="WAV")
        os.replace(tmp_name, wav_path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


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
        normalize_lufs=True,
        trim_silence=True,
        clean_reference=True,
        normalize_id_text=True,
        glossary=None,
        cfg_value=2.0,
        seed=None,
        tts_mode="voxcpm",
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
        self.normalize_lufs = bool(normalize_lufs)
        self.trim_silence = bool(trim_silence)
        self.clean_reference = bool(clean_reference)
        self.normalize_id_text = bool(normalize_id_text)
        self.glossary = dict(glossary) if glossary else None
        self.cfg_value = float(cfg_value)
        self.seed = seed
        self.tts_mode = str(tts_mode or "voxcpm")
        self.engine = engine
        self._effective_reference_path: str | None = None

    def _ensure_engine(self):
        if self.tts_mode != "voxcpm":
            if DraftTTSEngine is None:
                raise RuntimeError("Draft TTS engine tidak bisa diimport.")
            target_voice = "id-ID-GadisNeural" if self.tts_mode == "draft_female" else "id-ID-ArdiNeural"
            if self.engine is None or not isinstance(self.engine, DraftTTSEngine) or self.engine.voice != target_voice:
                self.engine = DraftTTSEngine(voice=target_voice)
            if self.engine.model is None:
                self.engine_loading.emit()
                self.engine.load()
            self.engine_loaded.emit(self.engine)
            return

        if VoxCPMEngine is None:
            raise RuntimeError("VoxCPM engine tidak bisa diimport. Pastikan dependency dan engine tersedia.")
        if not self.reference_path:
            raise RuntimeError("Pilih reference audio terlebih dahulu.")
        if self.ultimate_clone and not self.reference_transcript.strip():
            raise RuntimeError("Ultimate Cloning aktif, jadi transcript reference wajib diisi.")
        if not self._effective_reference_path:
            self._effective_reference_path = str(
                prepare_clean_voice_reference(
                    self.reference_path,
                    clean_audio=self.clean_reference,
                    stop_event=self.stop_event,
                )
            )
        if self.engine is None:
            self.engine = VoxCPMEngine()
        if self.engine.model is None:
            self.engine_loading.emit()
            self.engine.load()
        self.engine_loaded.emit(self.engine)

    def _wait_if_paused(self):
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.08)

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
            transcript = self.reference_transcript.strip() if (self.tts_mode == "voxcpm" and self.ultimate_clone) else None
            ref_wav = (self._effective_reference_path or self.reference_path) if self.tts_mode == "voxcpm" else None
            self.engine.generate(
                text=part.text,
                reference_wav=ref_wav,
                reference_transcript=transcript,
                output_wav=out_path,
                cfg_value=self.cfg_value,
                inference_timesteps=self.inference_timesteps,
                seed=self.seed,
                retry_badcase=True,
                retry_badcase_max_times=3,
                retry_badcase_ratio_threshold=6.0,
                trim_silence=self.trim_silence,
                normalize_id_text=self.normalize_id_text,
                glossary=self.glossary,
                stop_event=self.stop_event,
                progress_cb=lambda pct, p=part: self.part_progress.emit(p, pct),
            )
            postprocess_audio_file(
                out_path,
                speed=self.speed,
                normalize_lufs=self.normalize_lufs,
                stop_event=self.stop_event,
            )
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


class VoiceTestWorker(QObject):
    """Generate a quick 1-sentence voice clone preview for verification before batch runs."""

    engine_loading = Signal()
    engine_loaded = Signal(object)
    succeeded = Signal(str)
    failed = Signal(str)
    finished = Signal()

    def __init__(
        self,
        reference_path: str,
        reference_transcript: str,
        ultimate_clone: bool,
        out_wav: str,
        speed: float,
        inference_timesteps: int,
        normalize_lufs: bool,
        trim_silence: bool,
        stop_event: threading.Event,
        clean_reference: bool = True,
        normalize_id_text: bool = True,
        glossary: dict[str, str] | None = None,
        cfg_value: float = 2.0,
        seed: int | None = None,
        tts_mode: str = "voxcpm",
        engine=None,
    ):
        super().__init__()
        self.reference_path = reference_path
        self.reference_transcript = reference_transcript
        self.ultimate_clone = ultimate_clone
        self.out_wav = out_wav
        self.speed = float(speed)
        self.inference_timesteps = int(inference_timesteps)
        self.normalize_lufs = bool(normalize_lufs)
        self.trim_silence = bool(trim_silence)
        self.stop_event = stop_event
        self.clean_reference = bool(clean_reference)
        self.normalize_id_text = bool(normalize_id_text)
        self.glossary = dict(glossary) if glossary else None
        self.cfg_value = float(cfg_value)
        self.seed = seed
        self.tts_mode = str(tts_mode or "voxcpm")
        self.engine = engine

    def run(self):
        try:
            if self.tts_mode != "voxcpm":
                if DraftTTSEngine is None:
                    raise RuntimeError("Draft TTS engine tidak bisa diimport.")
                target_voice = "id-ID-GadisNeural" if self.tts_mode == "draft_female" else "id-ID-ArdiNeural"
                if self.engine is None or not isinstance(self.engine, DraftTTSEngine) or self.engine.voice != target_voice:
                    self.engine = DraftTTSEngine(voice=target_voice)
                effective_ref = None
                transcript = None
            else:
                if VoxCPMEngine is None:
                    raise RuntimeError("VoxCPM engine tidak bisa diimport.")
                effective_ref = str(
                    prepare_clean_voice_reference(
                        self.reference_path,
                        clean_audio=self.clean_reference,
                        stop_event=self.stop_event,
                    )
                )
                if self.engine is None:
                    self.engine = VoxCPMEngine()
                transcript = self.reference_transcript.strip() if self.ultimate_clone else None

            if self.engine.model is None:
                self.engine_loading.emit()
                self.engine.load()
            self.engine_loaded.emit(self.engine)

            out_parent = os.path.dirname(self.out_wav)
            if out_parent:
                os.makedirs(out_parent, exist_ok=True)
            self.engine.generate(
                text=_TEST_SENTENCE,
                reference_wav=effective_ref,
                reference_transcript=transcript,
                output_wav=self.out_wav,
                cfg_value=self.cfg_value,
                inference_timesteps=self.inference_timesteps,
                seed=self.seed,
                retry_badcase=True,
                retry_badcase_max_times=2,
                trim_silence=self.trim_silence,
                normalize_id_text=self.normalize_id_text,
                glossary=self.glossary,
                stop_event=self.stop_event,
            )
            postprocess_audio_file(
                self.out_wav,
                speed=self.speed,
                normalize_lufs=self.normalize_lufs,
                stop_event=self.stop_event,
            )
            self.succeeded.emit(self.out_wav)
        except InterruptedError:
            pass
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()


class MiniAudioPlayer(QFrame):
    """Lightweight in-app WAV preview bar powered by QtMultimedia."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self._current_path = ""
        self._seeking = False
        self._player = None
        self._audio_out = None
        self._build_ui()

        if _HAS_QT_AUDIO:
            try:
                self._audio_out = QAudioOutput(self)
                self._audio_out.setVolume(0.95)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_out)
                self._player.positionChanged.connect(self._on_pos)
                self._player.durationChanged.connect(self._on_dur)
                self._player.playbackStateChanged.connect(self._on_state)
            except Exception:
                self._player = None
                self._audio_out = None

        if self._player is None:
            self.play_btn.setEnabled(False)
            self.stop_btn.setEnabled(False)
            self.track_label.setText("Player audio tidak tersedia di sistem ini")

    def _build_ui(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)

        self.play_btn = AnimatedButton("Putar", icon_name="play", variant="secondary", compact=True)
        self.play_btn.setEnabled(False)
        self.play_btn.clicked.connect(self.toggle_play)
        lay.addWidget(self.play_btn)

        self.stop_btn = AnimatedButton("Stop", icon_name="stop", variant="ghost", compact=True)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        lay.addWidget(self.stop_btn)

        self.track_label = QLabel("Pilih Putar pada Reference atau kartu Part untuk preview audio")
        self.track_label.setStyleSheet(f"color:{PALETTE['text_muted']};")
        lay.addWidget(self.track_label, 1)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setMaximumWidth(240)
        self.slider.sliderPressed.connect(self._start_seek)
        self.slider.sliderReleased.connect(self._end_seek)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        lay.addWidget(self.slider)

        self.clock_label = QLabel("00:00 / 00:00")
        self.clock_label.setFont(monospace_font(9))
        self.clock_label.setStyleSheet(f"color:{PALETTE['text_muted']};")
        lay.addWidget(self.clock_label)

    @staticmethod
    def _fmt_ms(ms: int) -> str:
        s = max(0, int(ms) // 1000)
        return f"{s // 60:02d}:{s % 60:02d}"

    def load_and_play(self, path: str, label: str = ""):
        if not path or not os.path.isfile(path):
            return
        self._current_path = path
        self.track_label.setText(label or os.path.basename(path))
        self.track_label.setStyleSheet(f"color:{PALETTE['text']}; font-weight:600;")
        if self._player is None:
            safe_open_path(path, self)
            return
        self.play_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
        self._player.play()

    def toggle_play(self):
        if self._player is None or not self._current_path:
            return
        state = self._player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def stop(self):
        if self._player is not None:
            self._player.stop()
            self._player.setPosition(0)

    def clear_source(self):
        self._current_path = ""
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())

    def release_if_matching(self, path_or_dir: str) -> None:
        """Stop playback and clear source lock if currently loaded track matches file or sits under dir."""
        if not self._current_path or not path_or_dir:
            return
        try:
            cur = os.path.normcase(os.path.abspath(self._current_path))
            tgt = os.path.normcase(os.path.abspath(path_or_dir))
            if cur == tgt or (os.path.isdir(path_or_dir) and os.path.commonpath([cur, tgt]) == tgt):
                self.clear_source()
        except Exception:
            self.clear_source()

    def _start_seek(self):
        self._seeking = True

    def _end_seek(self):
        self._seeking = False
        if self._player is not None:
            self._player.setPosition(self.slider.value())

    def _on_slider_moved(self, pos: int):
        if self._player is not None:
            dur = max(0, int(self._player.duration()))
            self.clock_label.setText(f"{self._fmt_ms(pos)} / {self._fmt_ms(dur)}")

    def _on_pos(self, pos: int):
        if not self._seeking:
            self.slider.setValue(int(pos))
        dur = max(0, int(self._player.duration())) if self._player else 0
        self.clock_label.setText(f"{self._fmt_ms(pos)} / {self._fmt_ms(dur)}")

    def _on_dur(self, dur: int):
        self.slider.setRange(0, max(0, int(dur)))
        pos = max(0, int(self._player.position())) if self._player else 0
        self.clock_label.setText(f"{self._fmt_ms(pos)} / {self._fmt_ms(dur)}")

    def _on_state(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.play_btn.setText("Jeda")
        else:
            self.play_btn.setText("Putar")


class PartCard(QFrame):
    edit_requested = Signal(object)
    generate_requested = Signal(object)
    play_requested = Signal(object)
    open_requested = Signal(object)
    error_requested = Signal(object)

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

        self.err_btn = AnimatedButton("Detail Error", variant="danger", compact=True)
        self.err_btn.clicked.connect(lambda: self.error_requested.emit(self.part))
        self.err_btn.hide()
        bottom.addWidget(self.err_btn)

        edit = AnimatedButton("Edit", icon_name="edit", variant="ghost", compact=True)
        edit.clicked.connect(lambda: self.edit_requested.emit(self.part))
        bottom.addWidget(edit)

        gen = AnimatedButton("Generate", icon_name="play", variant="secondary", compact=True)
        gen.clicked.connect(lambda: self.generate_requested.emit(self.part))
        bottom.addWidget(gen)

        self.play_btn = AnimatedButton("Putar", icon_name="speaker", variant="ghost", compact=True)
        self.play_btn.clicked.connect(lambda: self.play_requested.emit(self.part))
        bottom.addWidget(self.play_btn)

        open_btn = AnimatedButton("Buka WAV", icon_name="folder", variant="ghost", compact=True)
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

        if self.part.status == "GAGAL" and self.part.error:
            self.err_btn.show()
        else:
            self.err_btn.hide()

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


class GlossaryDialog(QDialog):
    """Modal editor for custom pronunciation glossary saved to .jimat_glossary.json."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Kamus Pelafalan")
        self.resize(560, 380)
        layout = QVBoxLayout(self)
        info = QLabel(
            "Format per baris: kata = pelafalan (contoh: AI = e ai, RTX = ar ti eks)"
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color:{PALETTE['text_muted']}; font-size:12px;")
        layout.addWidget(info)

        self.editor = QTextEdit()
        self.editor.setFont(monospace_font(10))
        existing = load_glossary()
        self.editor.setPlainText("\n".join(f"{k} = {v}" for k, v in existing.items()))
        layout.addWidget(self.editor)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        parsed: dict[str, str] = {}
        for raw_line in self.editor.toPlainText().splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            ks, vs = k.strip(), v.strip()
            if ks and vs:
                parsed[ks] = vs
        save_glossary(parsed)
        super().accept()


class VoiceTab(QWidget):
    """Tab 3: JIMAT BUNSHIN - Voice Over synthesis with optimized VoxCPM2 FIXED10 engine."""

    vo_updated = Signal()
    sync_requested = Signal()
    project_save_requested = Signal()
    speed_changed = Signal(float)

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
        self._draft_engine = None
        self.worker_thread: QThread | None = None
        self.worker: GenerationWorker | None = None
        self._test_thread: QThread | None = None
        self._test_worker: VoiceTestWorker | None = None
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self._cards_by_stem: dict[str, PartCard] = {}
        self._latest_segments: list[TimestampSegment] = []
        self._latest_outro: str = ""
        self._active_part_pct = 0
        self._run_started_at: float = 0.0
        self._run_done_count: int = 0
        self._run_target_count: int = 0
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
        rl.setSpacing(6)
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

        play_ref_btn = AnimatedButton("Putar Ref", icon_name="speaker", variant="ghost", compact=True)
        play_ref_btn.clicked.connect(self.play_reference)
        rtop.addWidget(play_ref_btn)

        self.test_voice_btn = AnimatedButton("Test Suara (1 Kalimat)", icon_name="mic", variant="secondary", compact=True)
        self.test_voice_btn.setToolTip("Generate 1 kalimat pendek untuk uji kemiripan & kejernihan suara sebelum batch.")
        self.test_voice_btn.clicked.connect(self.run_test_voice)
        rtop.addWidget(self.test_voice_btn)

        choose = AnimatedButton("Pilih Audio Ref", icon_name="open", variant="secondary")
        choose.clicked.connect(self.choose_reference)
        rtop.addWidget(choose)
        rl.addLayout(rtop)

        self.transcript = QTextEdit()
        self.transcript.setPlaceholderText(
            "Transcript reference (opsional; hanya dipakai jika mode Ultimate Cloning diaktifkan)..."
        )
        self.transcript.setMaximumHeight(58)
        rl.addWidget(self.transcript)

        ref_opts = QHBoxLayout()
        ref_opts.setSpacing(14)
        self.ultimate_clone = QCheckBox("Gunakan transcript reference untuk Ultimate Cloning (lebih berat)")
        self.ultimate_clone.setChecked(False)
        ref_opts.addWidget(self.ultimate_clone)

        self.normalize_lufs = QCheckBox("Normalisasi VO (-16 LUFS)")
        self.normalize_lufs.setChecked(True)
        self.normalize_lufs.setToolTip("Samakan kenyaringan suara seluruh Part ke standar EBU R128 -16 LUFS untuk CapCut.")
        ref_opts.addWidget(self.normalize_lufs)

        self.trim_silence_chk = QCheckBox("Trim hening awal/akhir")
        self.trim_silence_chk.setChecked(True)
        self.trim_silence_chk.setToolTip("Pangkas jeda hening berlebih di awal dan akhir setiap Part WAV.")
        ref_opts.addWidget(self.trim_silence_chk)
        ref_opts.addStretch()
        rl.addLayout(ref_opts)

        ref_opts2 = QHBoxLayout()
        ref_opts2.setSpacing(14)
        ref_opts2.addWidget(QLabel("Engine TTS:"))
        self.tts_engine_combo = QComboBox()
        self.tts_engine_combo.addItem("VoxCPM2 (Cloning Final)", "voxcpm")
        self.tts_engine_combo.addItem("Draft Kilat — Pria (Ardi)", "draft_male")
        self.tts_engine_combo.addItem("Draft Kilat — Wanita (Gadis)", "draft_female")
        self.tts_engine_combo.setToolTip(
            "Pilih VoxCPM2 untuk suara cloning final, atau Draft Kilat (tanpa GPU/reference) untuk cek timing cepat."
        )
        ref_opts2.addWidget(self.tts_engine_combo)

        self.clean_reference_chk = QCheckBox("Auto-Clean Ref")
        self.clean_reference_chk.setChecked(True)
        self.clean_reference_chk.setToolTip(
            "Bersihkan noise rendah, pangkas hening awal, dan samakan kenyaringan audio reference ke -18 LUFS."
        )
        ref_opts2.addWidget(self.clean_reference_chk)

        self.normalize_id_chk = QCheckBox("Normalisasi Teks ID")
        self.normalize_id_chk.setChecked(True)
        self.normalize_id_chk.setToolTip(
            "Ubah angka, tahun, mata uang (Rp/$), persentase, dan singkatan umum menjadi pelafalan bahasa Indonesia."
        )
        ref_opts2.addWidget(self.normalize_id_chk)

        glossary_btn = AnimatedButton("Kamus Pelafalan", variant="ghost", compact=True)
        glossary_btn.setToolTip("Atur pelafalan khusus kata/istilah (contoh: AI = e ai).")
        glossary_btn.clicked.connect(self.open_glossary_dialog)
        ref_opts2.addWidget(glossary_btn)
        ref_opts2.addStretch()
        rl.addLayout(ref_opts2)

        rl.addWidget(
            self._hint_label(
                "Mode default aman memakai isolated reference cloning dengan prompt cache + dukungan marker [PAUSE:0.5]."
            )
        )
        root.addWidget(ref)

        # Mini Audio Player Bar
        self.player_bar = MiniAudioPlayer()
        root.addWidget(self.player_bar)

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
        self.script.setMaximumHeight(92)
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

        controls.addWidget(QLabel("CFG:"))
        self.cfg_spin = QDoubleSpinBox()
        self.cfg_spin.setRange(1.0, 3.5)
        self.cfg_spin.setSingleStep(0.1)
        self.cfg_spin.setDecimals(1)
        self.cfg_spin.setValue(2.0)
        self.cfg_spin.setToolTip("Classifier-Free Guidance scale (default 2.0; lebih tinggi = lebih patuh teks/ekspresif).")
        controls.addWidget(self.cfg_spin)

        controls.addWidget(QLabel("Seed:"))
        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(-1, 999999)
        self.seed_spin.setValue(-1)
        self.seed_spin.setSpecialValueText("Acak")
        self.seed_spin.setToolTip("Seed acak (-1 = Acak) untuk hasil suara yang konsisten saat diulang.")
        controls.addWidget(self.seed_spin)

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
        self.speed_combo.currentIndexChanged.connect(
            lambda _idx: self.speed_changed.emit(float(self.speed_combo.currentData() or 1.0))
        )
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
        self.eta_label = QLabel("")
        self.eta_label.setFont(monospace_font(9))
        self.eta_label.setStyleSheet(f"color:{PALETTE['text_muted']}; margin-right:10px;")
        top.addWidget(self.eta_label)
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
        self.scroll.setMinimumHeight(210)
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
            self,
            "Pilih Audio Reference",
            self.default_assets_dir,
            "Audio / Video (*.wav *.mp3 *.m4a *.flac *.ogg *.aac *.opus *.wma *.mp4 *.mkv *.mov);;Semua File (*.*)",
        )
        if path:
            self.set_reference(path)

    def open_glossary_dialog(self):
        GlossaryDialog(self).exec()

    def play_reference(self):
        if not self.reference_path or not os.path.isfile(self.reference_path):
            QMessageBox.information(self, "Belum ada Reference", "Pilih file Voice Reference WAV terlebih dahulu.")
            return
        self.player_bar.load_and_play(self.reference_path, f"Reference: {os.path.basename(self.reference_path)}")

    def play_part_wav(self, part):
        if not part.output:
            QMessageBox.information(self, "Belum ada WAV", "WAV untuk Part ini belum tersedia.")
            return
        path = part.output if os.path.isabs(part.output) else os.path.join(self.output_dir, part.output)
        if path and os.path.isfile(path):
            self.player_bar.load_and_play(path, f"{part.label}: {os.path.basename(path)}")
        else:
            QMessageBox.information(self, "Belum ada WAV", "WAV untuk Part ini belum tersedia.")

    def show_part_error(self, part):
        ErrorDetailDialog(
            f"{part.label} ({part.start} -> {part.end})",
            part.error or "Tidak ada pesan error.",
            parent=self,
        ).exec()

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

        old_sig = [(p.file_stem, p.text, p.start, p.end, p.status, p.output) for p in self.parts]
        self.parts = new_parts
        self._sync_existing_wavs()
        new_sig = [(p.file_stem, p.text, p.start, p.end, p.status, p.output) for p in self.parts]
        if old_sig == new_sig and len(self._cards_by_stem) == len(self.parts):
            for p in self.parts:
                card = self._cards_by_stem.get(p.file_stem)
                if card is not None:
                    card.part = p
            self.update_overview()
        else:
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
            card.play_requested.connect(self.play_part_wav)
            card.open_requested.connect(self.open_wav)
            card.error_requested.connect(self.show_part_error)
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
        old_text = part.text
        dlg = EditDialog(part, self)
        if dlg.exec():
            if part.text != old_text:
                part.status = "MENUNGGU"
                part.progress = 0
                part.output = ""
                part.error = ""
            self._refresh_single_card(part)
            self.vo_updated.emit()

    def open_wav(self, part):
        if not part.output:
            QMessageBox.information(self, "Belum ada WAV", "WAV untuk Part ini belum tersedia.")
            return
        path = part.output if os.path.isabs(part.output) else os.path.join(self.output_dir, part.output)
        if path and os.path.isfile(path):
            safe_open_path(path, self)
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
        if self._run_started_at > 0 and self._run_target_count > 0:
            elapsed = max(0.0, time.monotonic() - self._run_started_at)
            if self._run_done_count > 0:
                avg = elapsed / self._run_done_count
                rem = max(0, self._run_target_count - self._run_done_count)
                eta = max(0, int(round(avg * rem)))
                self.eta_label.setText(f"Elapsed: {int(elapsed)}s | ETA: ~{eta}s")
            else:
                self.eta_label.setText(f"Elapsed: {int(elapsed)}s | ETA: ~--s")

    def _tts_mode(self) -> str:
        return str(self.tts_engine_combo.currentData() or "voxcpm") if hasattr(self, "tts_engine_combo") else "voxcpm"

    def ensure_engine(self):
        mode = self._tts_mode()
        if mode != "voxcpm":
            if DraftTTSEngine is None:
                raise RuntimeError("Draft TTS engine tidak bisa diimport.")
            return
        if VoxCPMEngine is None:
            raise RuntimeError("VoxCPM engine tidak bisa diimport. Pastikan dependency dan engine tersedia.")
        if not self.reference_path:
            raise RuntimeError("Pilih reference WAV terlebih dahulu.")
        if self.ultimate_clone.isChecked() and not self.transcript.toPlainText().strip():
            raise RuntimeError("Ultimate Cloning aktif, jadi transcript reference wajib diisi.")

    def _is_generation_running(self):
        gen_busy = self.worker_thread is not None and self.worker_thread.isRunning()
        test_busy = self._test_thread is not None and self._test_thread.isRunning()
        return gen_busy or test_busy

    def run_test_voice(self):
        if self._is_generation_running():
            return
        try:
            self.ensure_engine()
        except Exception as exc:
            QMessageBox.critical(self, "Tidak bisa Test Suara", str(exc))
            return

        out_dir = (
            self.output_dir
            or (os.path.dirname(self.reference_path) if self.reference_path else "")
            or self.default_assets_dir
            or os.getcwd()
        )
        preview_wav = os.path.join(out_dir, "_voice_test_preview.wav")
        self.player_bar.release_if_matching(preview_wav)
        self.stop_event.clear()
        self.test_voice_btn.setEnabled(False)
        self.test_voice_btn.setText("Mengetes...")
        self.generate_all_btn.setEnabled(False)

        tts_mode = self._tts_mode()
        raw_seed = int(self.seed_spin.value())
        test_seed = None if raw_seed < 0 else raw_seed
        thread = QThread()
        worker = VoiceTestWorker(
            reference_path=self.reference_path,
            reference_transcript=self.transcript.toPlainText(),
            ultimate_clone=self.ultimate_clone.isChecked(),
            out_wav=preview_wav,
            speed=float(self.speed_combo.currentData() or 1.0),
            inference_timesteps=int(self.steps_spin.value()),
            normalize_lufs=self.normalize_lufs.isChecked(),
            trim_silence=self.trim_silence_chk.isChecked(),
            stop_event=self.stop_event,
            clean_reference=self.clean_reference_chk.isChecked(),
            normalize_id_text=self.normalize_id_chk.isChecked(),
            glossary=load_glossary(),
            cfg_value=float(self.cfg_spin.value()),
            seed=test_seed,
            tts_mode=tts_mode,
            engine=(self.shared_engine if tts_mode == "voxcpm" else None),
        )
        self._test_thread = thread
        self._test_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.engine_loading.connect(self._on_engine_loading)
        worker.engine_loaded.connect(self._on_engine_loaded)
        worker.succeeded.connect(self._on_test_succeeded)
        worker.failed.connect(self._on_worker_fatal)
        worker.finished.connect(self._on_test_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread, w=worker: self._cleanup_test_worker(t, w))
        thread.start()

    def _on_test_succeeded(self, wav_path: str):
        self.player_bar.load_and_play(wav_path, "Preview Test Suara (1 Kalimat)")

    def _on_test_finished(self):
        self.test_voice_btn.setEnabled(True)
        self.test_voice_btn.setText("Test Suara (1 Kalimat)")
        self.generate_all_btn.setEnabled(True)

    def _cleanup_test_worker(self, thread: QThread | None = None, worker: VoiceTestWorker | None = None):
        t = thread or self._test_thread
        w = worker or self._test_worker
        if t is not None:
            t.deleteLater()
        if w is not None:
            w.deleteLater()
        if thread is None or self._test_thread is thread:
            self._test_thread = None
            self._test_worker = None

    def generate_one(self, part):
        if self._is_generation_running():
            return
        if part.status == "SELESAI" and part.output and os.path.exists(part.output):
            reply = QMessageBox.question(
                self,
                "Generate Ulang?",
                f"{part.file_stem}.wav sudah ada. Generate ulang?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
            part.status = "MENUNGGU"
            part.progress = 0
            part.error = ""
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

        if run_all:
            target_count = sum(
                1
                for p in self.parts
                if not (p.status == "SELESAI" and p.output and os.path.exists(p.output))
            )
        elif single_part is not None:
            target_count = 1
        else:
            target_count = 0
        self._run_started_at = time.monotonic()
        self._run_done_count = 0
        self._run_target_count = target_count

        raw_seed = int(self.seed_spin.value())
        if raw_seed < 0:
            seed_val = random.randint(1, 999999) if single_part is not None else None
        else:
            seed_val = raw_seed

        if single_part is not None and single_part.output:
            self.player_bar.release_if_matching(single_part.output)
        elif self.output_dir:
            self.player_bar.release_if_matching(self.output_dir)

        tts_mode = self._tts_mode()
        thread = QThread()
        worker = GenerationWorker(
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
            normalize_lufs=self.normalize_lufs.isChecked(),
            trim_silence=self.trim_silence_chk.isChecked(),
            clean_reference=self.clean_reference_chk.isChecked(),
            normalize_id_text=self.normalize_id_chk.isChecked(),
            glossary=load_glossary(),
            cfg_value=float(self.cfg_spin.value()),
            seed=seed_val,
            tts_mode=tts_mode,
            engine=(self.shared_engine if tts_mode == "voxcpm" else None),
        )
        self.worker_thread = thread
        self.worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.part_updated.connect(self._on_worker_part_update)
        worker.part_progress.connect(self._on_worker_part_progress)
        worker.engine_loading.connect(self._on_engine_loading)
        worker.engine_loaded.connect(self._on_engine_loaded)
        worker.fatal.connect(self._on_worker_fatal)
        worker.finished.connect(self._on_worker_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread, w=worker: self._cleanup_worker(t, w))
        self._set_generation_ui(True)
        self.update_overview()
        thread.start()

    def _on_engine_loading(self):
        mode = self._tts_mode()
        msg = "Engine: Memuat Draft TTS..." if mode != "voxcpm" else "Engine: Memuat VoxCPM2..."
        self.engine_badge.setText(msg)
        self.engine_badge.setStyleSheet(f"color:{PALETTE['warning']}; font-weight:700; margin-right:6px;")

    def _on_engine_loaded(self, engine):
        env = engine.check_environment()
        if env.get("device") == "draft":
            self._draft_engine = engine
            dtype = str(env.get("dtype", "Edge-TTS id-ID"))
            self.engine_badge.setText(f"Engine: Siap | DRAFT ({dtype})")
            self.engine_badge.setStyleSheet(f"color:{PALETTE['success']}; font-weight:700; margin-right:6px;")
            return
        self.shared_engine = engine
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
        self.test_voice_btn.setEnabled(not running)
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
            self._run_done_count += 1
        self._refresh_single_card(part)
        self.vo_updated.emit()

    def _on_worker_fatal(self, message):
        QMessageBox.critical(self, "Generate Gagal", message)

    def _on_worker_finished(self):
        self.paused = False
        self._active_part_pct = 0
        self.stopped = self.stop_event.is_set()
        if self._run_started_at > 0:
            elapsed = max(0, int(time.monotonic() - self._run_started_at))
            self.eta_label.setText(f"Elapsed: {elapsed}s | ETA: ~0s")
        self._run_started_at = 0.0
        self._run_done_count = 0
        self._run_target_count = 0
        self._set_generation_ui(False)
        self.update_overview()
        self.vo_updated.emit()

    def _cleanup_worker(self, thread: QThread | None = None, worker: GenerationWorker | None = None):
        t = thread or self.worker_thread
        w = worker or self.worker
        if t is not None:
            t.deleteLater()
        if w is not None:
            w.deleteLater()
        if thread is None or self.worker_thread is thread:
            self.worker_thread = None
            self.worker = None
            self.pause_event.clear()
            self.stop_event.clear()

    def shutdown_background_tasks(self) -> list[QThread]:
        self.stop_event.set()
        self.pause_event.clear()
        self.player_bar.clear_source()
        dangling: list[QThread] = []
        if self.worker_thread is not None and self.worker_thread.isRunning():
            self.worker_thread.quit()
            if not self.worker_thread.wait(3000):
                dangling.append(self.worker_thread)
        if self._test_thread is not None and self._test_thread.isRunning():
            self._test_thread.quit()
            if not self._test_thread.wait(2500):
                dangling.append(self._test_thread)
        return dangling

    def toggle_pause(self):
        if not (self.worker_thread is not None and self.worker_thread.isRunning()):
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
