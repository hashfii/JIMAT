from contextlib import nullcontext
import inspect
from pathlib import Path
import re
import numpy as np
import soundfile as sf

from core.pause_parser import parse_pause_markers


class VoxCPMEngine:
    """Stable VoxCPM2 adapter for long-form narration.

    FIXED10 keeps isolated reference cloning as the default and adds safety
    + performance layers around the official VoxCPM2 generation API:
    - CUDA TF32/cuDNN optimizations + torch.inference_mode() for faster VRAM inference;
    - optional Ultimate Cloning support when reference_transcript is explicitly supplied;
    - [PAUSE:seconds] marker support via core.pause_parser;
    - internal sentence-aware chunking + short-output validation/retries;
    - equal-power cosine crossfade, DC removal, and non-clipping peak limiter.
    """

    SAFE_CHUNK_WORDS = 24
    MAX_EXPECTED_CHUNK_SECONDS = 8.8
    MIN_DURATION_RATIO = 0.58
    RETRIES = 4

    def __init__(self, model_id="openbmb/VoxCPM2", device=None):
        self.model_id = model_id
        self.device = device
        self.model = None
        self._prompt_cache = None
        self._prompt_cache_key = None

    def check_environment(self):
        import torch
        return {
            "torch": torch.__version__,
            "cuda_available": bool(torch.cuda.is_available()),
            "cuda_version": torch.version.cuda,
            "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "N/A",
        }

    def load(self):
        target_device = self.device
        try:
            import torch
            has_cuda = bool(torch.cuda.is_available())
            if target_device is None:
                target_device = "cuda" if has_cuda else "cpu"
            if target_device == "cuda" and has_cuda:
                torch.backends.cuda.matmul.allow_tf32 = True
                torch.backends.cudnn.benchmark = True
        except Exception:
            if target_device is None:
                target_device = "cpu"
        self.device = target_device

        from voxcpm import VoxCPM
        self.model = VoxCPM.from_pretrained(
            self.model_id,
            load_denoiser=False,
            device=target_device,
        )
        return self.model

    @property
    def sample_rate(self):
        if self.model is None:
            return 48000
        return int(self.model.tts_model.sample_rate)

    def _get_prompt_cache(self, reference_wav, reference_transcript=None):
        """Build/reuse prompt cache for isolated cloning or explicit Ultimate Cloning."""
        if not reference_wav or not hasattr(self.model, "build_prompt_cache"):
            return None
        transcript = str(reference_transcript or "").strip()
        key = (str(Path(reference_wav).resolve()), transcript)
        if self._prompt_cache is not None and self._prompt_cache_key == key:
            return self._prompt_cache

        if not transcript:
            self._prompt_cache = self.model.build_prompt_cache(
                reference_wav_path=str(reference_wav)
            )
            self._prompt_cache_key = key
            return self._prompt_cache

        try:
            sig = inspect.signature(self.model.build_prompt_cache)
            params = sig.parameters
            kwargs = {}
            if "prompt_wav_path" in params:
                kwargs["prompt_wav_path"] = str(reference_wav)
            elif "reference_wav_path" in params:
                kwargs["reference_wav_path"] = str(reference_wav)
            if "prompt_text" in params:
                kwargs["prompt_text"] = transcript
            elif "reference_text" in params:
                kwargs["reference_text"] = transcript

            if "prompt_text" in kwargs or "reference_text" in kwargs:
                self._prompt_cache = self.model.build_prompt_cache(**kwargs)
                self._prompt_cache_key = key
                return self._prompt_cache
        except Exception:
            pass
        return None

    @staticmethod
    def _word_count(text):
        return len(re.findall(r"\S+", str(text or "")))

    @classmethod
    def _estimate_seconds(cls, text):
        """Conservative Indonesian narration duration estimate."""
        words = cls._word_count(text)
        if words <= 0:
            return 0.0
        punctuation_pauses = len(re.findall(r"[,;:!?…]", text))
        return max(1.0, words / 2.7 + punctuation_pauses * 0.10)

    @classmethod
    def _split_long_text(cls, text):
        """Split long text into short, sentence-aware generation chunks."""
        text = re.sub(r"\s+", " ", str(text or "").strip())
        if cls._word_count(text) <= cls.SAFE_CHUNK_WORDS:
            return [text]

        sentences = re.split(r"(?<=[.!?…])\s+", text)
        sentences = [s.strip() for s in sentences if s.strip()]
        chunks, current = [], []
        count = 0

        def flush():
            nonlocal current, count
            if current:
                chunks.append(" ".join(current).strip())
                current, count = [], 0

        for sentence in sentences:
            words = sentence.split()
            if len(words) > cls.SAFE_CHUNK_WORDS:
                flush()
                for i in range(0, len(words), cls.SAFE_CHUNK_WORDS):
                    piece = " ".join(words[i:i + cls.SAFE_CHUNK_WORDS]).strip()
                    if piece:
                        chunks.append(piece)
                continue
            if current and count + len(words) > cls.SAFE_CHUNK_WORDS:
                flush()
            current.append(sentence)
            count += len(words)
        flush()
        return chunks or [text]

    @staticmethod
    def _audio_is_valid(wav):
        return wav is not None and np.asarray(wav).size > 0 and np.all(np.isfinite(wav))

    def _duration_is_suspicious(self, wav, text):
        sr = self.sample_rate
        duration = float(np.asarray(wav).shape[-1]) / max(sr, 1)
        expected = self._estimate_seconds(text)
        if expected < 2.5:
            return duration < max(0.65, expected * 0.45)
        if duration < expected * self.MIN_DURATION_RATIO:
            return True
        if expected >= 10.5 and 8.8 <= duration <= 10.35:
            return True
        return False

    def _generate_once(
        self,
        text,
        reference_wav,
        cfg_value,
        inference_timesteps,
        seed,
        reference_transcript=None,
        retry_badcase=True,
        retry_badcase_max_times=3,
        retry_badcase_ratio_threshold=6.0,
    ):
        transcript = str(reference_transcript or "").strip() or None
        cache = self._get_prompt_cache(reference_wav, reference_transcript=transcript)

        try:
            import torch
            ctx = torch.inference_mode()
        except Exception:
            ctx = nullcontext()

        with ctx:
            if cache is not None and hasattr(self.model, "generate_with_prompt_cache"):
                result = self.model.generate_with_prompt_cache(
                    target_text=text,
                    prompt_cache=cache,
                    cfg_value=float(cfg_value),
                    inference_timesteps=int(inference_timesteps),
                    retry_badcase=bool(retry_badcase),
                    retry_badcase_max_times=int(retry_badcase_max_times),
                    retry_badcase_ratio_threshold=float(retry_badcase_ratio_threshold),
                    seed=None if seed is None else int(seed),
                )
            else:
                kwargs = {
                    "text": text,
                    "cfg_value": float(cfg_value),
                    "inference_timesteps": int(inference_timesteps),
                    "normalize": False,
                    "retry_badcase": bool(retry_badcase),
                    "retry_badcase_max_times": int(retry_badcase_max_times),
                    "retry_badcase_ratio_threshold": float(retry_badcase_ratio_threshold),
                }
                if transcript:
                    kwargs["prompt_wav_path"] = str(reference_wav)
                    kwargs["prompt_text"] = transcript
                else:
                    kwargs["reference_wav_path"] = str(reference_wav)
                if seed is not None:
                    kwargs["seed"] = int(seed)
                result = self.model.generate(**kwargs)

        if isinstance(result, tuple):
            wav = result[0]
        else:
            wav = result
        if hasattr(wav, "detach"):
            wav = wav.detach().cpu().numpy()
        return np.asarray(wav, dtype=np.float32).squeeze()

    def _generate_stable_chunk(
        self,
        text,
        reference_wav,
        cfg_value,
        inference_timesteps,
        seed_base=None,
        reference_transcript=None,
        retry_badcase=True,
        retry_badcase_max_times=3,
        retry_badcase_ratio_threshold=6.0,
        stop_event=None,
    ):
        last = None
        for attempt in range(self.RETRIES):
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Generate VO dihentikan.")
            seed = None if seed_base is None else int(seed_base) + attempt
            wav = self._generate_once(
                text=text,
                reference_wav=reference_wav,
                cfg_value=cfg_value,
                inference_timesteps=inference_timesteps,
                seed=seed,
                reference_transcript=reference_transcript,
                retry_badcase=retry_badcase,
                retry_badcase_max_times=retry_badcase_max_times,
                retry_badcase_ratio_threshold=retry_badcase_ratio_threshold,
            )
            if not self._audio_is_valid(wav):
                last = ValueError("VoxCPM menghasilkan audio tidak valid (NaN/Inf/kosong).")
                continue
            last = wav
            if not self._duration_is_suspicious(wav, text):
                return wav
        if isinstance(last, Exception):
            raise last
        return last

    @staticmethod
    def _concat_audio(chunks, sr):
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        if len(chunks) == 1:
            result = chunks[0].astype(np.float32, copy=True)
        else:
            result = chunks[0].astype(np.float32, copy=True)
            fade = max(1, int(sr * 0.035))
            for nxt in chunks[1:]:
                nxt = nxt.astype(np.float32, copy=False)
                n = min(fade, len(result), len(nxt))
                if n <= 0:
                    result = np.concatenate([result, nxt])
                    continue
                # Equal-power cosine/sine crossfade prevents energy dips at joins
                t = np.linspace(0.0, np.pi * 0.5, n, dtype=np.float32)
                fade_out = np.cos(t)
                fade_in = np.sin(t)
                overlap = result[-n:] * fade_out + nxt[:n] * fade_in
                result = np.concatenate([result[:-n], overlap, nxt[n:]])

        if result.size > 0:
            result = result - float(np.mean(result))
            peak = float(np.max(np.abs(result)))
            if peak > 0.98:
                result = result * (0.98 / peak)
        return result.astype(np.float32, copy=False)

    def generate(
        self,
        text,
        reference_wav=None,
        reference_transcript=None,
        output_wav=None,
        cfg_value=2.0,
        inference_timesteps=20,
        normalize=False,
        seed=None,
        retry_badcase=True,
        retry_badcase_max_times=3,
        retry_badcase_ratio_threshold=6.0,
        stop_event=None,
        progress_cb=None,
    ):
        if self.model is None:
            self.load()
        text = str(text or "").strip()
        if not text:
            raise ValueError("Target text kosong: tidak ada narasi yang akan dibacakan.")
        if not reference_wav:
            raise ValueError("Reference WAV wajib dipilih.")

        segments = parse_pause_markers(text)
        plan: list[tuple[str, object]] = []
        total_speech_chunks = 0
        for kind, val in segments:
            if kind == "pause":
                plan.append(("pause", float(val)))
            else:
                for chunk in self._split_long_text(str(val)):
                    if chunk.strip():
                        plan.append(("speech", chunk))
                        total_speech_chunks += 1

        if total_speech_chunks == 0:
            raise ValueError("Target text tidak berisi segmen ucapan yang valid.")

        sr = self.sample_rate
        generated: list[np.ndarray] = []
        done_chunks = 0
        speech_idx = 0

        for kind, val in plan:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Generate VO dihentikan.")
            if kind == "pause":
                pause_samples = int(sr * max(0.0, float(val)))
                if pause_samples > 0:
                    generated.append(np.zeros(pause_samples, dtype=np.float32))
                continue

            wav_chunk = self._generate_stable_chunk(
                str(val),
                reference_wav,
                cfg_value,
                inference_timesteps,
                None if seed is None else int(seed) + speech_idx * 1000,
                reference_transcript=reference_transcript,
                retry_badcase=retry_badcase,
                retry_badcase_max_times=retry_badcase_max_times,
                retry_badcase_ratio_threshold=retry_badcase_ratio_threshold,
                stop_event=stop_event,
            )
            generated.append(wav_chunk)
            speech_idx += 1
            done_chunks += 1
            if progress_cb is not None:
                progress_cb(int((done_chunks / max(total_speech_chunks, 1)) * 100))

        wav = self._concat_audio(generated, sr)
        if not self._audio_is_valid(wav):
            raise ValueError("VoxCPM menghasilkan audio yang tidak valid (NaN/Inf/kosong).")

        if output_wav:
            output_wav = Path(output_wav)
            output_wav.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(output_wav), wav, sr)
        return wav
