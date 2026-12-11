from contextlib import nullcontext
import inspect
import os
from pathlib import Path
import re
import tempfile
import time
import numpy as np
import soundfile as sf

from core.pause_parser import parse_pause_markers
from core.text_normalizer import apply_glossary, normalize_indonesian_tts

_CPU_NEEDS_FP32_CACHE: bool | None = None


def _cpu_needs_float32() -> bool:
    """Detect CPUs without fast native bfloat16 matmul (e.g., Zen 2/Intel Core where fp32 is >100x faster)."""
    global _CPU_NEEDS_FP32_CACHE
    if _CPU_NEEDS_FP32_CACHE is not None:
        return _CPU_NEEDS_FP32_CACHE
    try:
        import torch

        with torch.inference_mode():
            a32 = torch.randn(1, 32, 512, dtype=torch.float32)
            w32 = torch.randn(512, 1024, dtype=torch.float32)
            _ = a32 @ w32
            t0 = time.perf_counter()
            for _ in range(3):
                _ = a32 @ w32
            fp32_dt = time.perf_counter() - t0

            a16 = a32.to(torch.bfloat16)
            w16 = w32.to(torch.bfloat16)
            _ = a16 @ w16
            t1 = time.perf_counter()
            for _ in range(3):
                _ = a16 @ w16
            bf16_dt = time.perf_counter() - t1

        _CPU_NEEDS_FP32_CACHE = bf16_dt > max(fp32_dt * 1.25, 1e-4)
    except Exception:
        _CPU_NEEDS_FP32_CACHE = True
    return _CPU_NEEDS_FP32_CACHE


class VoxCPMEngine:
    """Stable VoxCPM2 adapter for long-form narration.

    FIXED10 keeps isolated reference cloning as the default and adds safety
    + performance layers around the official VoxCPM2 generation API:
    - Auto CPU float32 switching when CPU lacks fast native bfloat16 instructions;
    - Reused prompt cache on tts_model so reference WAV is encoded once per session;
    - CUDA TF32/cuDNN optimizations + torch.inference_mode() for VRAM inference;
    - Optional Ultimate Cloning support when reference_transcript is explicitly supplied;
    - [PAUSE:seconds] marker support via core.pause_parser;
    - Internal sentence-aware chunking + short-output validation/retries;
    - Equal-power cosine crossfade, DC removal, and non-clipping peak limiter.
    """

    SAFE_CHUNK_WORDS = 24
    MAX_EXPECTED_CHUNK_SECONDS = 8.8
    MIN_DURATION_RATIO = 0.58
    RETRIES = 4

    def __init__(self, model_id="openbmb/VoxCPM2", device=None):
        self.model_id = model_id
        self.device = device
        self.active_dtype = "unknown"
        self.model = None
        self._prompt_cache = None
        self._prompt_cache_key = None

    def check_environment(self):
        import os
        import torch

        has_cuda = bool(torch.cuda.is_available())
        return {
            "torch": torch.__version__,
            "device": self.device or ("cuda" if has_cuda else "cpu"),
            "dtype": self.active_dtype,
            "cuda_available": has_cuda,
            "cuda_version": torch.version.cuda,
            "gpu": torch.cuda.get_device_name(0) if has_cuda else "N/A",
            "cpu_threads": int(torch.get_num_threads()),
            "cpu_count": int(os.cpu_count() or 1),
        }

    def load(self):
        target_device = self.device
        use_fp32_cpu = False
        try:
            import torch

            has_cuda = bool(torch.cuda.is_available())
            if target_device is None:
                target_device = "cuda" if has_cuda else "cpu"
            if target_device == "cuda" and has_cuda:
                torch.backends.cuda.matmul.allow_tf32 = True
                torch.backends.cudnn.benchmark = True
            elif target_device == "cpu":
                try:
                    torch.set_flush_denormal(True)
                except Exception:
                    pass
                use_fp32_cpu = _cpu_needs_float32()
        except Exception:
            if target_device is None:
                target_device = "cpu"
        self.device = target_device

        from voxcpm import VoxCPM

        patched_modules = []
        if use_fp32_cpu:
            # Override pick_runtime_dtype temporarily so VoxCPM builds native float32 KV caches and weights on CPU
            def _cpu_fp32_picker(dev, configured_dtype, _orig=None):
                if str(dev).lower() == "cpu":
                    return "float32"
                return _orig(dev, configured_dtype) if _orig else configured_dtype

            for mod_name in ("voxcpm.model.utils", "voxcpm.model.voxcpm2", "voxcpm.model.voxcpm"):
                try:
                    mod = __import__(mod_name, fromlist=["pick_runtime_dtype"])
                    if hasattr(mod, "pick_runtime_dtype"):
                        orig_fn = getattr(mod, "pick_runtime_dtype")
                        patched_modules.append((mod, orig_fn))
                        setattr(
                            mod,
                            "pick_runtime_dtype",
                            lambda d, c, _o=orig_fn: _cpu_fp32_picker(d, c, _o),
                        )
                except Exception:
                    pass

        try:
            # optimize=True triggers torch.compile + warmup which only supports CUDA; disable on CPU to save startup time
            self.model = VoxCPM.from_pretrained(
                self.model_id,
                load_denoiser=False,
                optimize=(target_device == "cuda"),
                device=target_device,
            )
        finally:
            for mod, orig_fn in patched_modules:
                try:
                    setattr(mod, "pick_runtime_dtype", orig_fn)
                except Exception:
                    pass

        tts = self._tts_backend()
        cfg = getattr(tts, "config", None)
        self.active_dtype = str(getattr(cfg, "dtype", "float32" if use_fp32_cpu else "unknown"))
        return self.model

    def _tts_backend(self):
        return getattr(self.model, "tts_model", self.model)

    @property
    def sample_rate(self):
        if self.model is None:
            return 48000
        return int(self.model.tts_model.sample_rate)

    def _get_prompt_cache(self, reference_wav, reference_transcript=None):
        """Build/reuse prompt cache on tts_model for isolated cloning or explicit Ultimate Cloning."""
        tts = self._tts_backend()
        if not reference_wav or tts is None or not hasattr(tts, "build_prompt_cache"):
            return None
        transcript = str(reference_transcript or "").strip()
        key = (str(Path(reference_wav).resolve()), transcript)
        if self._prompt_cache is not None and self._prompt_cache_key == key:
            return self._prompt_cache

        try:
            sig = inspect.signature(tts.build_prompt_cache)
            params = sig.parameters
            kwargs = {}
            if not transcript:
                if "reference_wav_path" in params:
                    kwargs["reference_wav_path"] = str(reference_wav)
                elif "prompt_wav_path" in params:
                    kwargs["prompt_wav_path"] = str(reference_wav)
            else:
                if "prompt_wav_path" in params:
                    kwargs["prompt_wav_path"] = str(reference_wav)
                if "reference_wav_path" in params:
                    kwargs["reference_wav_path"] = str(reference_wav)
                if "prompt_text" in params:
                    kwargs["prompt_text"] = transcript
                elif "reference_text" in params:
                    kwargs["reference_text"] = transcript

            if kwargs:
                self._prompt_cache = tts.build_prompt_cache(**kwargs)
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
        """Split long text into short, sentence- and clause-aware generation chunks."""
        text = re.sub(r"\s+", " ", str(text or "").strip())
        if not text:
            return []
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
                clauses = re.split(r"(?<=[,;:])\s+|(?<=[—–])\s*", sentence)
                clauses = [c.strip() for c in clauses if c.strip()]
                for clause in clauses:
                    cwords = clause.split()
                    if len(cwords) > cls.SAFE_CHUNK_WORDS:
                        flush()
                        for i in range(0, len(cwords), cls.SAFE_CHUNK_WORDS):
                            piece = " ".join(cwords[i:i + cls.SAFE_CHUNK_WORDS]).strip()
                            if piece:
                                chunks.append(piece)
                        continue
                    if current and count + len(cwords) > cls.SAFE_CHUNK_WORDS:
                        flush()
                    current.append(clause)
                    count += len(cwords)
                flush()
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
        tts = self._tts_backend()

        try:
            import torch

            if seed is not None:
                torch.manual_seed(int(seed))
                if torch.cuda.is_available():
                    torch.cuda.manual_seed_all(int(seed))
            ctx = torch.inference_mode()
        except Exception:
            ctx = nullcontext()

        with ctx:
            if cache is not None and tts is not None and hasattr(tts, "generate_with_prompt_cache"):
                result = tts.generate_with_prompt_cache(
                    target_text=text,
                    prompt_cache=cache,
                    cfg_value=float(cfg_value),
                    inference_timesteps=int(inference_timesteps),
                    retry_badcase=bool(retry_badcase),
                    retry_badcase_max_times=int(retry_badcase_max_times),
                    retry_badcase_ratio_threshold=float(retry_badcase_ratio_threshold),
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
        max_attempts = self.RETRIES if self.device == "cuda" else 2
        last = None
        for attempt in range(max_attempts):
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

    @staticmethod
    def _trim_edge_silence(
        wav,
        sr,
        threshold_db: float = -42.0,
        pad_sec: float = 0.06,
        trim_leading: bool = True,
        trim_trailing: bool = True,
    ):
        """Trim excess leading/trailing silence while preserving a natural edge pad and fade."""
        arr = np.asarray(wav, dtype=np.float32).squeeze()
        if not trim_leading and not trim_trailing:
            return arr
        min_keep = int(sr * 0.35)
        if arr.size <= min_keep:
            return arr
        peak = float(np.max(np.abs(arr)))
        if peak <= 1e-6:
            return arr
        thresh = peak * (10.0 ** (float(threshold_db) / 20.0))
        win = max(1, int(sr * 0.010))
        n_frames = arr.size // win
        if n_frames <= 4:
            return arr
        frames = arr[: n_frames * win].reshape(n_frames, win)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        active = np.flatnonzero(rms >= thresh)
        if active.size == 0:
            return arr
        pad = int(sr * max(0.01, float(pad_sec)))
        start = max(0, int(active[0]) * win - pad) if trim_leading else 0
        end = min(arr.size, int(active[-1] + 1) * win + pad) if trim_trailing else arr.size
        if start == 0 and end == arr.size:
            return arr
        if end - start <= min_keep:
            return arr
        trimmed = arr[start:end].copy()
        fade = min(int(sr * 0.008), trimmed.size // 6)
        if fade > 1:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            if trim_leading and start > 0:
                trimmed[:fade] *= ramp
            if trim_trailing and end < arr.size:
                trimmed[-fade:] *= ramp[::-1]
        return trimmed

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
        if not reference_wav:
            raise ValueError("Reference WAV wajib dipilih.")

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
                for chunk in self._split_long_text(speech_text):
                    if chunk.strip():
                        plan.append(("speech", chunk))
                        total_speech_chunks += 1

        if total_speech_chunks == 0:
            raise ValueError("Target text tidak berisi segmen ucapan yang valid.")

        # Pre-build/warm prompt cache before reporting initial progress
        transcript = str(reference_transcript or "").strip() or None
        self._get_prompt_cache(reference_wav, reference_transcript=transcript)
        if progress_cb is not None:
            progress_cb(3)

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
                progress_cb(3 + int((done_chunks / max(total_speech_chunks, 1)) * 95))

        wav = self._concat_audio(generated, sr)
        if not self._audio_is_valid(wav):
            raise ValueError("VoxCPM menghasilkan audio yang tidak valid (NaN/Inf/kosong).")
        has_leading_pause = bool(plan and plan[0][0] == "pause")
        has_trailing_pause = bool(plan and plan[-1][0] == "pause")
        if trim_silence and not (has_leading_pause and has_trailing_pause):
            wav = self._trim_edge_silence(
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
