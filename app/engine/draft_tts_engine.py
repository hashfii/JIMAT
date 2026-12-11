import asyncio
import os
from pathlib import Path
import re
import subprocess
import tempfile
import numpy as np
import soundfile as sf

from core.pause_parser import parse_pause_markers
from core.text_normalizer import apply_glossary, normalize_indonesian_tts
from core.video_cutter import _run_ffmpeg, find_ffmpeg
from engine.voxcpm_engine import VoxCPMEngine

try:
    import edge_tts
except Exception:
    edge_tts = None

_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_EDGE_TIMEOUT_SEC = 25.0


class DraftTTSEngine:
    """Fast lightweight TTS engine for draft timing previews (Edge-TTS with Windows SAPI fallback)."""

    sample_rate = 48000
    SAFE_CHUNK_WORDS = 45

    def __init__(self, voice: str = "id-ID-ArdiNeural"):
        self.voice = str(voice or "id-ID-ArdiNeural")
        self.model = None
        self.backend_name = "Edge-TTS id-ID" if edge_tts is not None else "Windows SAPI Offline"

    def load(self):
        self.backend_name = "Edge-TTS id-ID" if edge_tts is not None else "Windows SAPI Offline"
        self.model = "ready"
        return self.model

    def check_environment(self):
        return {
            "torch": "N/A",
            "device": "draft",
            "dtype": self.backend_name,
            "cuda_available": False,
            "cuda_version": None,
            "gpu": "N/A",
            "cpu_threads": 1,
            "cpu_count": int(os.cpu_count() or 1),
        }

    @classmethod
    def _split_chunks(cls, text: str) -> list[str]:
        cleaned = re.sub(r"\s+", " ", str(text or "").strip())
        if not cleaned:
            return []
        if len(cleaned.split()) <= cls.SAFE_CHUNK_WORDS:
            return [cleaned]
        sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", cleaned) if s.strip()]
        chunks: list[str] = []
        current: list[str] = []
        count = 0
        for sent in sentences:
            words = sent.split()
            if len(words) > cls.SAFE_CHUNK_WORDS:
                if current:
                    chunks.append(" ".join(current))
                    current, count = [], 0
                for i in range(0, len(words), cls.SAFE_CHUNK_WORDS):
                    chunks.append(" ".join(words[i:i + cls.SAFE_CHUNK_WORDS]))
                continue
            if current and count + len(words) > cls.SAFE_CHUNK_WORDS:
                chunks.append(" ".join(current))
                current, count = [], 0
            current.append(sent)
            count += len(words)
        if current:
            chunks.append(" ".join(current))
        return chunks or [cleaned]

    @staticmethod
    def _to_mono_48k(audio: np.ndarray, sr: int, target_sr: int = 48000) -> np.ndarray:
        arr = np.asarray(audio, dtype=np.float32)
        if arr.ndim > 1:
            arr = arr.mean(axis=1)
        if arr.size == 0:
            return arr
        if int(sr) != int(target_sr):
            import librosa

            arr = librosa.resample(arr, orig_sr=int(sr), target_sr=int(target_sr))
        return np.asarray(arr, dtype=np.float32)

    def _mp3_bytes_or_file_to_wav(self, mp3_path: Path, wav_path: Path) -> np.ndarray:
        ffmpeg = find_ffmpeg()
        if ffmpeg:
            proc = subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(mp3_path),
                    "-ac", "1", "-ar", str(self.sample_rate), "-c:a", "pcm_s16le",
                    str(wav_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=_SUBPROCESS_FLAGS,
                timeout=60,
            )
            if proc.returncode == 0 and wav_path.is_file() and wav_path.stat().st_size > 0:
                audio, sr = sf.read(str(wav_path), dtype="float32")
                return self._to_mono_48k(audio, sr, self.sample_rate)

        import librosa

        audio, sr = librosa.load(str(mp3_path), sr=self.sample_rate, mono=True)
        return np.asarray(audio, dtype=np.float32)

    def _synthesize_edge_tts(self, text: str) -> np.ndarray:
        if edge_tts is None:
            raise RuntimeError("edge-tts tidak terpasang.")

        async def _save_mp3(out_mp3: str) -> None:
            comm = edge_tts.Communicate(text, self.voice)
            await asyncio.wait_for(comm.save(out_mp3), timeout=_EDGE_TIMEOUT_SEC)

        with tempfile.TemporaryDirectory(prefix="jimat_edgetts_") as td:
            mp3_path = Path(td) / "chunk.mp3"
            wav_path = Path(td) / "chunk.wav"

            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(_save_mp3(str(mp3_path)))
            finally:
                loop.close()

            if not mp3_path.is_file() or mp3_path.stat().st_size == 0:
                raise RuntimeError("Edge-TTS menghasilkan audio kosong.")
            return self._mp3_bytes_or_file_to_wav(mp3_path, wav_path)

    def _synthesize_edge_tts_batch(self, chunks: list[str], stop_event=None) -> list[np.ndarray | None]:
        """Fetch multiple Edge-TTS chunks concurrently in one event loop with Semaphore(3) and timeout."""
        if edge_tts is None or not chunks:
            return [None for _ in chunks]

        results: list[np.ndarray | None] = [None] * len(chunks)

        async def _run_batch() -> None:
            sem = asyncio.Semaphore(3)
            with tempfile.TemporaryDirectory(prefix="jimat_edgetts_batch_") as td:
                td_path = Path(td)

                async def _one(i: int, chunk_text: str) -> None:
                    if stop_event is not None and stop_event.is_set():
                        return
                    async with sem:
                        if stop_event is not None and stop_event.is_set():
                            return
                        mp3_path = td_path / f"c_{i}.mp3"
                        wav_path = td_path / f"c_{i}.wav"
                        try:
                            comm = edge_tts.Communicate(chunk_text, self.voice)
                            await asyncio.wait_for(comm.save(str(mp3_path)), timeout=_EDGE_TIMEOUT_SEC)
                            if mp3_path.is_file() and mp3_path.stat().st_size > 0:
                                arr = self._mp3_bytes_or_file_to_wav(mp3_path, wav_path)
                                if arr.size > 0 and np.all(np.isfinite(arr)):
                                    results[i] = (arr - float(np.mean(arr))).astype(np.float32, copy=False)
                        except Exception:
                            results[i] = None

                await asyncio.gather(*(_one(i, txt) for i, txt in enumerate(chunks)))

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_run_batch())
        finally:
            loop.close()
        return results

    def _synthesize_sapi_offline(self, text: str, stop_event=None) -> np.ndarray:
        if os.name != "nt":
            raise RuntimeError("Windows SAPI fallback hanya tersedia di Windows.")

        gender_hint = "Female" if "gadis" in self.voice.lower() else "Male"
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "try { "
            "  $v = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'id*' } | Select-Object -First 1; "
            "  if (-not $v) { "
            f"    $v = $s.GetInstalledVoices() | Where-Object {{ $_.Enabled -and $_.VoiceInfo.Gender -eq '{gender_hint}' }} | Select-Object -First 1; "
            "  } "
            "  if ($v) { $s.SelectVoice($v.VoiceInfo.Name) } "
            "} catch {} "
            "$s.SetOutputToWaveFile($env:JIMAT_TTS_OUT); "
            "$s.Speak($env:JIMAT_TTS_TEXT); "
            "$s.Dispose()"
        )

        import time

        with tempfile.TemporaryDirectory(prefix="jimat_sapi_") as td:
            wav_path = Path(td) / "sapi.wav"
            env = os.environ.copy()
            env["JIMAT_TTS_TEXT"] = text
            env["JIMAT_TTS_OUT"] = str(wav_path)
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=_SUBPROCESS_FLAGS,
            )
            deadline = time.monotonic() + 60.0
            try:
                while proc.poll() is None:
                    if stop_event is not None and stop_event.is_set():
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                        raise InterruptedError("Generate VO dihentikan.")
                    if time.monotonic() > deadline:
                        proc.kill()
                        raise RuntimeError("Windows SAPI timeout > 60s.")
                    time.sleep(0.05)
            finally:
                if proc.stderr is not None:
                    err_bytes = proc.stderr.read()
                    proc.stderr.close()
                else:
                    err_bytes = b""

            if proc.returncode != 0 or not wav_path.is_file() or wav_path.stat().st_size <= 44:
                err = err_bytes.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Windows SAPI gagal mensintesis suara: {err or 'output kosong'}")
            audio, sr = sf.read(str(wav_path), dtype="float32")
            return self._to_mono_48k(audio, sr, self.sample_rate)

    def _synthesize_chunk(self, text: str, stop_event=None) -> np.ndarray:
        if edge_tts is not None:
            try:
                wav = self._synthesize_edge_tts(text)
                if wav.size > 0 and np.all(np.isfinite(wav)):
                    self.backend_name = "Edge-TTS id-ID"
                    return (wav - float(np.mean(wav))).astype(np.float32, copy=False)
            except Exception:
                pass
        wav = self._synthesize_sapi_offline(text, stop_event=stop_event)
        self.backend_name = "Windows SAPI Offline"
        if wav.size > 0:
            wav = (wav - float(np.mean(wav))).astype(np.float32, copy=False)
        return wav

    def generate(
        self,
        text,
        reference_wav=None,
        reference_transcript=None,
        output_wav=None,
        cfg_value=2.0,
        inference_timesteps=10,
        normalize=False,
        seed=None,
        retry_badcase=True,
        retry_badcase_max_times=1,
        retry_badcase_ratio_threshold=6.0,
        trim_silence=True,
        normalize_id_text=True,
        glossary=None,
        stop_event=None,
        progress_cb=None,
    ):
        if self.model is None:
            self.load()
        text = str(text or "").strip()
        if not text:
            raise ValueError("Target text kosong: tidak ada narasi yang akan dibacakan.")

        segments = parse_pause_markers(text)
        plan: list[tuple[str, object]] = []
        total_speech_chunks = 0
        for kind, val in segments:
            if kind == "pause":
                plan.append(("pause", float(val)))
            else:
                speech_text = str(val)
                if normalize_id_text:
                    speech_text = normalize_indonesian_tts(speech_text, glossary=glossary)
                elif glossary:
                    speech_text = apply_glossary(speech_text, glossary)
                for chunk in self._split_chunks(speech_text):
                    if chunk.strip():
                        plan.append(("speech", chunk))
                        total_speech_chunks += 1

        if total_speech_chunks == 0:
            raise ValueError("Target text tidak berisi segmen ucapan yang valid.")

        if progress_cb is not None:
            progress_cb(5)

        sr = self.sample_rate
        generated: list[np.ndarray] = []
        done_chunks = 0

        speech_texts = [str(val) for kind, val in plan if kind == "speech"]
        prefetched: list[np.ndarray | None] = [None] * len(speech_texts)
        if edge_tts is not None and len(speech_texts) > 1:
            prefetched = self._synthesize_edge_tts_batch(speech_texts, stop_event=stop_event)

        speech_pos = 0
        for kind, val in plan:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Generate VO dihentikan.")
            if kind == "pause":
                pause_samples = int(sr * max(0.0, float(val)))
                if pause_samples > 0:
                    generated.append(np.zeros(pause_samples, dtype=np.float32))
                continue

            wav_chunk = prefetched[speech_pos]
            speech_pos += 1
            if wav_chunk is not None:
                self.backend_name = "Edge-TTS id-ID"
            else:
                wav_chunk = self._synthesize_chunk(str(val), stop_event=stop_event)
            generated.append(wav_chunk)
            done_chunks += 1
            if progress_cb is not None:
                progress_cb(5 + int((done_chunks / max(total_speech_chunks, 1)) * 93))

        wav = VoxCPMEngine._concat_audio(generated, sr)
        if not VoxCPMEngine._audio_is_valid(wav):
            raise ValueError("Draft TTS menghasilkan audio yang tidak valid.")

        has_leading_pause = bool(plan and plan[0][0] == "pause")
        has_trailing_pause = bool(plan and plan[-1][0] == "pause")
        if trim_silence and not (has_leading_pause and has_trailing_pause):
            wav = VoxCPMEngine._trim_edge_silence(
                wav,
                sr,
                trim_leading=not has_leading_pause,
                trim_trailing=not has_trailing_pause,
            )

        if output_wav:
            out_path = Path(output_wav)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.stem}_", suffix=".tmp.wav", dir=str(out_path.parent))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                sf.write(str(tmp_path), wav, sr, subtype="PCM_16", format="WAV")
                os.replace(tmp_path, out_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
        if progress_cb is not None:
            progress_cb(100)
        return wav
