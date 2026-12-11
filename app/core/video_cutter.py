import argparse
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.asset_loader import (
    WORKSPACE_ROOT,
    get_default_capcut_root,
    get_shared_assets_dir,
    list_script_files,
    list_video_files,
    load_script_with_format,
)
from core.crash_guard import prune_directory_cache
from core.timestamp_engine import (
    TimestampSegment,
    extract_timestamps_auto,
    format_seconds,
    load_manifest,
    save_manifest,
    validate_segments,
)

_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_FFMPEG_PROC_FLAGS = (
    _SUBPROCESS_FLAGS | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    if os.name == "nt"
    else 0
)
_PROBE_CACHE: OrderedDict[tuple[str, int, int], dict] = OrderedDict()
_CROP_CACHE: OrderedDict[tuple[str, int, int], str | None] = OrderedDict()
_THUMB_CACHE: OrderedDict[tuple[str, float, int], tuple[int, int, Path]] = OrderedDict()
_GPU_CACHE: list[dict] | None = None
_PROFILE_CACHE: dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()


def _lru_get(cache: OrderedDict, key):
    val = cache.get(key)
    if val is not None or key in cache:
        cache.move_to_end(key)
    return val


def _lru_set(cache: OrderedDict, key, val, max_size: int) -> None:
    cache[key] = val
    cache.move_to_end(key)
    while len(cache) > max_size:
        cache.popitem(last=False)

_HW_ENCODERS = ("h264_nvenc", "h264_amf", "h264_qsv")
_VIRTUAL_GPU_RE = re.compile(
    r"microsoft\s+basic|parsec|virtual|rdp|citrix|vmware|virtualbox|indirect\s+display|spacedesk|mirror",
    re.I,
)
_AMD_DEDICATED_RE = re.compile(
    r"\bRX\s*\d|Radeon\s+Pro|FirePro|\bR[79]\s*\d|\bHD\s*7[789]\d|\bHD\s*8\d{3}|Vega\s*(?:56|64|Frontier)|\bW\d{4}",
    re.I,
)
_AMD_IGPU_RE = re.compile(
    r"Radeon\(TM\)\s+Graphics|\bRadeon\s+Graphics\b|Vega\s*(?:3|6|7|8|9|10|11)\b|Radeon\s+(?:610|660|680|740|760|780|840|860|880|890)M\b|780M|760M|680M|890M",
    re.I,
)
_INTEL_DEDICATED_RE = re.compile(
    r"\bArc\s+[AB]\d{3}|\bArc\s+Pro|\bDG[12]\b|\bSpark",
    re.I,
)
_OUT_TIME_RE = re.compile(r"^(\d+):(\d+):(\d+(?:\.\d+)?)$")


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    exe = f"{name}.exe" if os.name == "nt" else name
    candidates = [
        WORKSPACE_ROOT / "tools" / exe,
        WORKSPACE_ROOT / "tools" / "ffmpeg" / "bin" / exe,
        WORKSPACE_ROOT / "ffmpeg" / "bin" / exe,
        APP_ROOT / "tools" / exe,
        APP_ROOT / "ffmpeg" / "bin" / exe,
    ]
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            winget_root = Path(local_app) / "Microsoft" / "WinGet"
            candidates.append(winget_root / "Links" / exe)
            pkg_root = winget_root / "Packages"
            if pkg_root.is_dir():
                for pkg_dir in sorted(pkg_root.glob("Gyan.FFmpeg*")):
                    for match in pkg_dir.rglob(exe):
                        if match.is_file():
                            return str(match)
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def find_ffmpeg() -> str | None:
    return _find_binary("ffmpeg")


def find_ffprobe() -> str | None:
    return _find_binary("ffprobe")


def classify_gpu_adapter(name: str, compat: str = "", vram_bytes: int = 0) -> dict | None:
    """Classify a display adapter into vendor, tier (1=Dedicated, 2=iGPU), and FFmpeg encoder."""
    raw_name = str(name or "").strip()
    raw_compat = str(compat or "").strip()
    if not raw_name:
        return None
    if _VIRTUAL_GPU_RE.search(raw_name):
        return None

    low = f"{raw_name} {raw_compat}".lower()
    if any(tok in low for tok in ("nvidia", "geforce", "rtx", "gtx", "quadro", "tesla")):
        return {
            "name": raw_name,
            "vendor": "nvidia",
            "tier": 1,
            "tier_label": "GPU Dedikasi",
            "encoder": "h264_nvenc",
            "vram_bytes": int(vram_bytes or 0),
        }
    if any(tok in low for tok in ("amd", "radeon", "advanced micro devices", "ati ")):
        is_igpu_name = bool(_AMD_IGPU_RE.search(raw_name))
        is_dgpu = bool(_AMD_DEDICATED_RE.search(raw_name)) or (
            int(vram_bytes or 0) >= 2_000_000_000 and not is_igpu_name
        )
        return {
            "name": raw_name,
            "vendor": "amd",
            "tier": 1 if is_dgpu else 2,
            "tier_label": "GPU Dedikasi" if is_dgpu else "iGPU",
            "encoder": "h264_amf",
            "vram_bytes": int(vram_bytes or 0),
        }
    if "intel" in low or "iris" in low or "uhd graphics" in low or "hd graphics" in low or "arc" in low:
        is_dgpu = bool(_INTEL_DEDICATED_RE.search(raw_name))
        return {
            "name": raw_name,
            "vendor": "intel",
            "tier": 1 if is_dgpu else 2,
            "tier_label": "GPU Dedikasi" if is_dgpu else "iGPU",
            "encoder": "h264_qsv",
            "vram_bytes": int(vram_bytes or 0),
        }
    return {
        "name": raw_name,
        "vendor": "other",
        "tier": 3,
        "tier_label": "Lainnya",
        "encoder": "libx264",
        "vram_bytes": int(vram_bytes or 0),
    }


def detect_gpu_adapters(force_refresh: bool = False) -> list[dict]:
    """Enumerate physical GPU/iGPU adapters on Windows (cached)."""
    global _GPU_CACHE
    with _CACHE_LOCK:
        if not force_refresh and _GPU_CACHE is not None:
            return [dict(a) for a in _GPU_CACHE]

    adapters: list[dict] = []
    if os.name == "nt":
        ps_cmd = (
            "$ErrorActionPreference='SilentlyContinue'; "
            "Get-CimInstance Win32_VideoController | "
            "Select-Object Name,AdapterCompatibility,AdapterRAM,Status | ConvertTo-Json -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_SUBPROCESS_FLAGS,
                timeout=6,
            )
            raw = (proc.stdout or "").strip()
            if raw:
                parsed = json.loads(raw)
                items = parsed if isinstance(parsed, list) else [parsed]
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    status = str(item.get("Status") or "OK").strip().upper()
                    if status and status not in ("OK", "UNKNOWN"):
                        continue
                    info = classify_gpu_adapter(
                        name=item.get("Name") or "",
                        compat=item.get("AdapterCompatibility") or "",
                        vram_bytes=int(item.get("AdapterRAM") or 0),
                    )
                    if info is not None:
                        adapters.append(info)
        except Exception:
            pass

    adapters.sort(key=lambda a: (a["tier"], {"nvidia": 0, "amd": 1, "intel": 2}.get(a["vendor"], 3)))
    with _CACHE_LOCK:
        _GPU_CACHE = [dict(a) for a in adapters]
    return adapters


def probe_video_info(video_path: str | Path) -> dict | None:
    """Probe video duration, dimensions, fps, and codec via cached single ffprobe call."""
    ffprobe = find_ffprobe()
    if not ffprobe:
        return None
    p = Path(video_path)
    if not p.is_file():
        return None
    try:
        st = p.stat()
        cache_key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

    with _CACHE_LOCK:
        cached = _lru_get(_PROBE_CACHE, cache_key)
        if cached is not None:
            return dict(cached)

    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(p),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_SUBPROCESS_FLAGS,
            timeout=25,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

        dur_raw = fmt.get("duration") or v_stream.get("duration")
        duration = float(dur_raw) if dur_raw is not None else None
        fps_raw = v_stream.get("r_frame_rate") or "0/1"
        fps = 0.0
        if "/" in str(fps_raw):
            num, den = str(fps_raw).split("/", 1)
            if float(den) > 0:
                fps = float(num) / float(den)
        info = {
            "duration": duration,
            "width": int(v_stream.get("width") or 0),
            "height": int(v_stream.get("height") or 0),
            "fps": round(fps, 3),
            "codec": str(v_stream.get("codec_name") or ""),
            "has_audio": a_stream is not None,
        }
        with _CACHE_LOCK:
            _lru_set(_PROBE_CACHE, cache_key, info, max_size=512)
        return dict(info)
    except Exception:
        return None


def probe_video_duration(video_path: str | Path) -> float | None:
    info = probe_video_info(video_path)
    if info and info.get("duration") is not None:
        return float(info["duration"])
    return None


_CROPDETECT_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def detect_crop_box(video_path: str | Path) -> str | None:
    """Detect non-black content crop box (w:h:x:y) via cached multi-point FFmpeg cropdetect union."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    p = Path(video_path)
    if not p.is_file():
        return None
    try:
        st = p.stat()
        cache_key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

    with _CACHE_LOCK:
        if cache_key in _CROP_CACHE:
            return _lru_get(_CROP_CACHE, cache_key)

    info = probe_video_info(p)
    duration = info.get("duration") if info else None
    full_w = int(info.get("width") or 0) if info else 0
    full_h = int(info.get("height") or 0) if info else 0

    if duration is not None and float(duration) >= 10.0:
        dur = float(duration)
        sample_points = [(dur * 0.15, 0.8), (dur * 0.40, 0.8), (dur * 0.70, 0.8)]
    elif duration is not None and float(duration) >= 3.0:
        dur = float(duration)
        sample_points = [(dur * 0.20, 0.6), (dur * 0.60, 0.6)]
    elif duration is not None and float(duration) < 1.5:
        sample_points = [(0.0, max(0.2, min(0.5, float(duration))))]
    elif duration is not None and float(duration) < 2.2:
        sample_points = [(0.5, 0.5)]
    else:
        sample_points = [(1.0, 1.0)]

    boxes: list[tuple[int, int, int, int]] = []
    for seek, probe_dur in sample_points:
        try:
            proc = subprocess.run(
                [
                    ffmpeg, "-nostdin", "-hide_banner",
                    "-ss", f"{seek:.3f}",
                    "-i", str(p),
                    "-t", f"{probe_dur:.3f}",
                    "-vf", "cropdetect=24:16:0",
                    "-f", "null", "-",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_SUBPROCESS_FLAGS,
                timeout=15,
            )
            matches = _CROPDETECT_RE.findall(proc.stderr or "")
            if matches:
                w, h, x, y = (int(v) for v in matches[-1])
                if w >= 16 and h >= 16:
                    boxes.append((x, y, x + w, y + h))
        except Exception:
            continue

    crop_box: str | None = None
    if boxes:
        min_x = min(b[0] for b in boxes)
        min_y = min(b[1] for b in boxes)
        max_x2 = max(b[2] for b in boxes)
        max_y2 = max(b[3] for b in boxes)

        min_x = max(0, min_x - (min_x % 2))
        min_y = max(0, min_y - (min_y % 2))
        if full_w > 0:
            max_x2 = min(full_w, max_x2)
        if full_h > 0:
            max_y2 = min(full_h, max_y2)

        uw = (max_x2 - min_x + 1) & ~1
        uh = (max_y2 - min_y + 1) & ~1
        if full_w > 0 and min_x + uw > full_w:
            uw = (full_w - min_x) & ~1
        if full_h > 0 and min_y + uh > full_h:
            uh = (full_h - min_y) & ~1

        if uw >= 16 and uh >= 16:
            if full_w > 0 and full_h > 0:
                # Ignore <=14px rounding artifacts from cropdetect's round=16 (e.g. 1080->1072, 360->352)
                if (full_w - uw) >= 16 or (full_h - uh) >= 16:
                    crop_box = f"{uw}:{uh}:{min_x}:{min_y}"
            elif min_x > 0 or min_y > 0:
                crop_box = f"{uw}:{uh}:{min_x}:{min_y}"

    with _CACHE_LOCK:
        _lru_set(_CROP_CACHE, cache_key, crop_box, max_size=64)
    return crop_box


def extract_frame_thumbnail(
    video_path: str | Path,
    timestamp_sec: float,
    out_jpg: str | Path,
    width: int = 320,
    stop_event: threading.Event | None = None,
) -> Path | None:
    """Extract a single frame thumbnail atomically at timestamp_sec (cached & pruned)."""
    if stop_event is not None and stop_event.is_set():
        return None
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    p = Path(video_path)
    if not p.is_file():
        return None
    try:
        st = p.stat()
        resolved = str(p.resolve())
    except OSError:
        return None

    ts_raw = max(0.0, float(timestamp_sec))
    w = max(32, int(width))
    key = (resolved, round(ts_raw, 1), w)
    out_p = Path(out_jpg)

    with _CACHE_LOCK:
        cached = _lru_get(_THUMB_CACHE, key)
        if cached is not None:
            c_mtime, c_size, c_path = cached
            if c_mtime == st.st_mtime_ns and c_size == st.st_size and c_path.is_file() and c_path.stat().st_size > 0:
                if c_path.resolve() == out_p.resolve():
                    return out_p
                try:
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(c_path, out_p)
                    return out_p
                except OSError:
                    return c_path

    if stop_event is not None and stop_event.is_set():
        return None

    ts = ts_raw
    info = probe_video_info(p)
    if info and info.get("duration") is not None:
        dur = float(info["duration"])
        if dur > 0:
            ts = min(ts, max(0.0, dur - 0.15))

    tmp_jpg = out_p.with_name(f".{out_p.stem}_{threading.get_ident()}.tmp.jpg")
    try:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            ffmpeg, "-y",
            "-ss", f"{ts:.3f}",
            "-i", str(p),
            "-frames:v", "1",
            "-vf", f"scale={w}:-2",
            "-q:v", "4",
            str(tmp_jpg),
        ]
        _run_ffmpeg(cmd, stop_event=stop_event, stall_timeout_sec=15.0)
        if tmp_jpg.is_file() and tmp_jpg.stat().st_size > 0:
            os.replace(tmp_jpg, out_p)
            with _CACHE_LOCK:
                _lru_set(_THUMB_CACHE, key, (st.st_mtime_ns, st.st_size, out_p), max_size=300)
            prune_directory_cache(out_p.parent, max_files=180, pattern="*.jpg")
            return out_p
    except Exception:
        pass
    finally:
        if tmp_jpg.exists():
            try:
                tmp_jpg.unlink()
            except OSError:
                pass
    return None


def _probe_encoder_fps(ffmpeg: str, encoder: str, preset: str = "fast") -> float | None:
    """Benchmark encoder at real 720p resolution so AMF/QSV/NVENC init reliably and report FPS."""
    enc_args = build_video_encode_args(encoder, crf=23, preset=preset)
    cmd = [
        ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=0.67",
        "-frames:v", "20",
        *enc_args,
        "-f", "null", "-",
    ]
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_SUBPROCESS_FLAGS,
            timeout=10,
        )
        if proc.returncode != 0:
            return None
        elapsed = max(0.01, time.perf_counter() - t0)
        return round(20.0 / elapsed, 1)
    except Exception:
        return None


def get_recommended_workers(encoder: str = "auto") -> int:
    """Return optimal parallel chunk worker count for the active encoder."""
    enc = (encoder or "auto").strip().lower()
    if enc == "auto":
        enc = resolve_video_encoder("auto")
    if enc in _HW_ENCODERS:
        # Hardware video engines saturate cleanly at 2 parallel streams without driver contention
        return 2
    cpus = os.cpu_count() or 4
    return min(4, max(1, cpus // 2))


def detect_encoder_profile(
    force_refresh: bool = False,
    _adapters: list[dict] | None = None,
    _listed_encoders: str | None = None,
    _prober=None,
) -> dict:
    """Detect GPU/iGPU/CPU capabilities, benchmark candidate encoders at 720p, and select the fastest reliable one."""
    custom_probe = _adapters is not None or _listed_encoders is not None or _prober is not None
    ffmpeg = find_ffmpeg()
    if not ffmpeg and not custom_probe:
        return {
            "selected": "libx264",
            "selected_gpu": "CPU",
            "selected_tier": "CPU",
            "reason": "ffmpeg belum ditemukan; fallback ke libx264",
            "available": ["libx264"],
            "benchmarks": {},
            "gpus": [],
            "recommended_workers": get_recommended_workers("libx264"),
        }

    if not custom_probe and not force_refresh:
        with _CACHE_LOCK:
            cached = _PROFILE_CACHE.get(ffmpeg)
            if cached is not None:
                return dict(cached)

    if _listed_encoders is not None:
        listed = _listed_encoders
    else:
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-encoders"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_SUBPROCESS_FLAGS,
                timeout=8,
            )
            listed = proc.stdout or ""
        except Exception:
            listed = ""

    adapters = list(_adapters) if _adapters is not None else detect_gpu_adapters(force_refresh=force_refresh)
    probe_fn = _prober if _prober is not None else (lambda enc: _probe_encoder_fps(ffmpeg, enc))

    # Map installed GPUs by encoder name keeping strongest tier per encoder
    enc_best_adapter: dict[str, dict] = {}
    for ad in adapters:
        enc = ad.get("encoder")
        if enc in _HW_ENCODERS:
            prev = enc_best_adapter.get(enc)
            if prev is None or ad["tier"] < prev["tier"]:
                enc_best_adapter[enc] = ad

    # Build probe order: Tier 1 Dedicated GPUs -> Tier 2 iGPUs -> unlisted HW fallback
    tier1_order: list[str] = []
    tier2_order: list[str] = []
    for enc in _HW_ENCODERS:
        if enc not in listed:
            continue
        ad = enc_best_adapter.get(enc)
        if ad is not None:
            if ad["tier"] == 1:
                tier1_order.append(enc)
            else:
                tier2_order.append(enc)
        elif not adapters:
            # If WMI adapter lookup returned nothing, still probe available HW encoders cautiously
            tier2_order.append(enc)

    verified_hw: list[str] = []
    benchmarks: dict[str, float] = {}

    for enc in tier1_order + tier2_order:
        fps = probe_fn(enc)
        if fps is not None:
            verified_hw.append(enc)
            benchmarks[enc] = float(fps)

    available = list(verified_hw)
    if "libx264" in listed or not available:
        available.append("libx264")

    selected = "libx264"
    selected_gpu = "CPU"
    selected_tier = "CPU"
    reason = "Tidak ada GPU encoder aktif, menggunakan CPU (libx264)"

    chosen_tier1 = next((e for e in tier1_order if e in benchmarks and benchmarks[e] >= 30.0), None)
    if chosen_tier1 is not None:
        ad = enc_best_adapter.get(chosen_tier1, {})
        fps_val = benchmarks[chosen_tier1]
        selected = chosen_tier1
        selected_gpu = ad.get("name", chosen_tier1.upper())
        selected_tier = ad.get("tier_label", "GPU Dedikasi")
        reason = f"Terdeteksi {selected_tier} ({selected_gpu}, ~{fps_val:.0f} fps)"
    else:
        igpu_candidates = [e for e in tier2_order if e in benchmarks]
        if igpu_candidates:
            best_igpu = max(igpu_candidates, key=lambda e: benchmarks[e])
            igpu_fps = benchmarks[best_igpu]
            cpu_fps = probe_fn("libx264")
            if cpu_fps is not None:
                benchmarks["libx264"] = float(cpu_fps)

            ad = enc_best_adapter.get(best_igpu, {})
            gpu_label = ad.get("name", best_igpu.upper())
            if igpu_fps >= 35.0 and (cpu_fps is None or igpu_fps >= cpu_fps * 0.90):
                selected = best_igpu
                selected_gpu = gpu_label
                selected_tier = ad.get("tier_label", "iGPU")
                reason = f"Terdeteksi {selected_tier} ({gpu_label}, ~{igpu_fps:.0f} fps)"
            else:
                cpu_txt = f" vs CPU ~{cpu_fps:.0f} fps" if cpu_fps is not None else ""
                selected = "libx264"
                selected_gpu = "CPU"
                selected_tier = "CPU"
                reason = f"iGPU {gpu_label} lemah (~{igpu_fps:.0f} fps{cpu_txt}), otomatis pakai CPU (libx264)"

    profile = {
        "selected": selected,
        "selected_gpu": selected_gpu,
        "selected_tier": selected_tier,
        "reason": reason,
        "available": available,
        "benchmarks": benchmarks,
        "gpus": adapters,
        "recommended_workers": 2 if selected in _HW_ENCODERS else min(4, max(1, (os.cpu_count() or 4) // 2)),
    }

    if not custom_probe and ffmpeg:
        with _CACHE_LOCK:
            _PROFILE_CACHE[ffmpeg] = dict(profile)
    return profile


def detect_available_encoders(force_refresh: bool = False) -> list[str]:
    """Return verified H.264 encoders (GPU hardware encoders + libx264)."""
    return list(detect_encoder_profile(force_refresh=force_refresh)["available"])


def resolve_video_encoder(preferred: str = "auto") -> str:
    """Resolve preferred encoder ('auto', 'libx264', 'h264_nvenc', 'h264_qsv', 'h264_amf')."""
    pref = (preferred or "auto").strip().lower()
    profile = detect_encoder_profile()
    if pref != "auto" and pref in profile["available"]:
        return pref
    if pref == "auto":
        return str(profile["selected"])
    return "libx264"


def build_video_encode_args(
    encoder: str = "libx264",
    crf: int = 23,
    preset: str = "fast",
    threads_per_worker: int = 0,
) -> list[str]:
    """Build quality-balanced FFmpeg H.264 encode flags with CapCut-safe yuv420p pixel format."""
    enc = (encoder or "libx264").lower()
    q = int(crf)
    p = str(preset or "fast").lower()

    if enc == "h264_nvenc":
        nv_preset = "p2" if p in ("ultrafast", "veryfast") else "p4"
        return ["-c:v", "h264_nvenc", "-preset", nv_preset, "-rc", "vbr", "-cq", str(q), "-b:v", "0", "-pix_fmt", "yuv420p"]
    if enc == "h264_amf":
        amf_q = "speed" if p in ("ultrafast", "veryfast") else "balanced"
        return [
            "-c:v", "h264_amf",
            "-usage", "transcoding",
            "-quality", amf_q,
            "-rc", "cqp",
            "-qp_i", str(q),
            "-qp_p", str(q),
            "-pix_fmt", "yuv420p",
        ]
    if enc == "h264_qsv":
        qsv_p = "veryfast" if p in ("ultrafast", "veryfast") else ("faster" if p == "fast" else "medium")
        return ["-c:v", "h264_qsv", "-preset", qsv_p, "-global_quality", str(q), "-pix_fmt", "yuv420p"]

    args = ["-c:v", "libx264", "-preset", p, "-crf", str(q), "-pix_fmt", "yuv420p"]
    if threads_per_worker > 0:
        args.extend(["-threads", str(int(threads_per_worker))])
    return args


def build_hwaccel_decode_args(encoder: str = "auto", enabled: bool = True) -> list[str]:
    """Return FFmpeg hardware decode flags matching the active encoder on Windows."""
    if not enabled or os.name != "nt":
        return []
    enc = (encoder or "").strip().lower()
    if enc == "h264_nvenc":
        return ["-hwaccel", "cuda"]
    if enc in ("h264_amf", "h264_qsv"):
        return ["-hwaccel", "d3d11va"]
    return []


def build_visual_filter_args(
    video_filters: dict | None,
    video_path: str | Path | None = None,
) -> tuple[list[str], str]:
    """Build FFmpeg -vf or -filter_complex args from visual filter options.

    Returns (ffmpeg_args, mode) where mode is "", "vf", or "filter_complex".
    """
    if not video_filters:
        return [], ""

    pre_filters: list[str] = []
    if video_filters.get("auto_crop_bars") and video_path is not None:
        crop_box = detect_crop_box(video_path)
        if crop_box:
            pre_filters.append(f"crop={crop_box}")

    if video_filters.get("mirror"):
        pre_filters.append("hflip")

    zoom_pct = int(video_filters.get("zoom_pct") or 100)
    if zoom_pct > 100:
        zoom_pct = max(101, min(120, zoom_pct))
        z = zoom_pct / 100.0
        z_str = f"{z:.4f}".rstrip("0").rstrip(".")
        pre_filters.append(
            f"scale=trunc(iw*{z_str}/2)*2:trunc(ih*{z_str}/2)*2,"
            f"crop=trunc(iw/{z_str}/2)*2:trunc(ih/{z_str}/2)*2"
        )

    if video_filters.get("vertical_916"):
        pre_chain = (",".join(pre_filters) + ",") if pre_filters else ""
        graph = (
            f"[0:v]{pre_chain}split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[b];"
            "[fg]scale=1080:-2[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2,setsar=1[vout]"
        )
        return ["-filter_complex", graph, "-map", "[vout]"], "filter_complex"

    if pre_filters:
        return ["-vf", ",".join(pre_filters)], "vf"
    return [], ""


def compute_autofit_take_skip(
    segment: TimestampSegment,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    audio_dir: str | Path | None = None,
    vo_speed: float = 1.0,
    min_skip: float = 0.0,
    audio_index: dict[int, list[Path]] | None = None,
) -> tuple[float, float, bool]:
    """Adjust skip_sec downward via binary search when a 3/10 clip is shorter than its VO."""
    take = max(0.5, float(take_sec))
    skip = max(0.0, float(skip_sec))
    if segment.cut_mode != "310":
        return take, skip, False
    s_sec = segment.start_seconds
    e_sec = segment.end_seconds
    if s_sec is None or e_sec is None or e_sec <= s_sec:
        return take, skip, False

    target_vo = 0.0
    if audio_index is not None or audio_dir:
        try:
            from core.capcut_packager import find_audio_parts_for_segment, read_wav_duration

            parts = (
                audio_index.get(segment.part_number, [])
                if audio_index is not None
                else find_audio_parts_for_segment(segment.part_number, Path(audio_dir))
            )
            if parts:
                durs = [read_wav_duration(p) for p in parts]
                valid = [d for d in durs if d is not None]
                if valid:
                    target_vo = sum(valid)
        except Exception:
            pass
    if target_vo <= 0.0:
        target_vo = segment.estimated_vo_seconds(speed=vo_speed)
    if target_vo <= 0.0:
        return take, skip, False

    seg_dur = e_sec - s_sec
    target_dur = min(seg_dur, target_vo * 1.05)
    cur_dur = sum(d for _, d in compute_310_chunks(s_sec, e_sec, take_sec=take, skip_sec=skip))
    if cur_dur >= target_dur or skip <= min_skip:
        return take, skip, False

    floor_skip = max(0.0, float(min_skip))
    max_steps = max(1, int((skip - floor_skip) / 0.5) + 1)
    lo, hi = 1, max_steps
    best_skip: float | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        eff_skip = max(floor_skip, round(skip - 0.5 * mid, 2))
        est = sum(d for _, d in compute_310_chunks(s_sec, e_sec, take_sec=take, skip_sec=eff_skip))
        if est >= target_dur:
            best_skip = eff_skip
            hi = mid - 1
        else:
            lo = mid + 1

    if best_skip is not None:
        return take, best_skip, best_skip < skip
    return take, floor_skip, floor_skip < skip


def compute_310_chunks(
    start_sec: float,
    end_sec: float,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
) -> list[tuple[float, float]]:
    """Return list of (chunk_start_sec, chunk_duration_sec) inside [start_sec, end_sec]."""
    take = max(0.5, float(take_sec))
    skip = max(0.0, float(skip_sec))
    step = take + skip
    chunks: list[tuple[float, float]] = []
    pos = float(start_sec)
    while pos < float(end_sec):
        dur = min(take, float(end_sec) - pos)
        if dur >= 0.25:
            chunks.append((pos, dur))
        pos += step
    return chunks


def build_cut_plan(
    segments: list[TimestampSegment],
    video_path: str | Path,
    output_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    crf: int = 23,
    preset: str = "fast",
    mute_310_audio: bool = False,
    fast_copy_full: bool = True,
    encoder: str = "auto",
    auto_fit_vo: bool = False,
    audio_dir: str | Path | None = None,
    vo_speed: float = 1.0,
    video_filters: dict | None = None,
    auto_reencode_short_full: bool = True,
) -> list[dict]:
    """Build structured cut plan for all enabled segments."""
    out_dir = Path(output_dir)
    audio_index: dict[int, list[Path]] | None = None
    if auto_fit_vo and audio_dir:
        try:
            from core.capcut_packager import _index_audio_directory

            audio_index = _index_audio_directory(Path(audio_dir))
        except Exception:
            audio_index = None

    plan: list[dict] = []
    for seg in segments:
        if not seg.enabled:
            continue
        s_sec = seg.start_seconds
        e_sec = seg.end_seconds
        if s_sec is None or e_sec is None or e_sec <= s_sec:
            continue
        eff_take, eff_skip, fitted = (float(take_sec), float(skip_sec), False)
        if seg.cut_mode == "full":
            chunk_count = 1
            est_sec = e_sec - s_sec
        else:
            if auto_fit_vo:
                eff_take, eff_skip, fitted = compute_autofit_take_skip(
                    seg,
                    take_sec=take_sec,
                    skip_sec=skip_sec,
                    audio_dir=audio_dir,
                    vo_speed=vo_speed,
                    audio_index=audio_index,
                )
            chunks = compute_310_chunks(s_sec, e_sec, take_sec=eff_take, skip_sec=eff_skip)
            chunk_count = len(chunks)
            est_sec = sum(d for _, d in chunks)
        plan.append(
            {
                "file_stem": seg.file_stem,
                "label": seg.label,
                "kind": seg.kind,
                "cut_mode": seg.cut_mode,
                "start": seg.start,
                "end": seg.end,
                "output_path": str(out_dir / f"{seg.file_stem}.mp4"),
                "chunk_count": chunk_count,
                "estimated_seconds": round(est_sec, 2),
                "effective_take": eff_take,
                "effective_skip": eff_skip,
                "auto_fitted": fitted,
                "editor_note": seg.editor_note,
                "crf": crf,
                "preset": preset,
                "encoder": encoder,
                "mute_310_audio": mute_310_audio,
                "fast_copy_full": fast_copy_full,
                "video_filters": dict(video_filters or {}),
                "auto_reencode_short_full": bool(auto_reencode_short_full),
                "source_video": str(video_path),
            }
        )
    return plan


def _wait_if_paused(pause_event: threading.Event | None, stop_event: threading.Event | None) -> bool:
    if stop_event and stop_event.is_set():
        return False
    while pause_event and pause_event.is_set():
        if stop_event and stop_event.is_set():
            return False
        time.sleep(0.08)
    return not (stop_event and stop_event.is_set())


def _parse_ffmpeg_progress_line(line: str, expected_duration_sec: float) -> int | None:
    if "=" not in line or expected_duration_sec <= 0:
        return None
    k, _, v = line.strip().partition("=")
    sec: float | None = None
    if k in ("out_time_us", "out_time_ms"):
        try:
            sec = max(0.0, float(v) / 1_000_000.0)
        except ValueError:
            return None
    elif k == "out_time":
        m = _OUT_TIME_RE.match(v.strip())
        if m:
            sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    elif k == "progress" and v.strip() == "end":
        return 98
    if sec is None:
        return None
    return min(98, max(5, int((sec / expected_duration_sec) * 95)))


class _CombinedStop:
    """Thread-safe stop flag triggered by either an external stop_event or internal local_stop."""

    def __init__(self, external: threading.Event | None, internal: threading.Event):
        self._external = external
        self._internal = internal

    def is_set(self) -> bool:
        return self._internal.is_set() or (self._external is not None and self._external.is_set())


def _run_ffmpeg(
    cmd: list[str],
    stop_event: threading.Event | None = None,
    expected_duration_sec: float | None = None,
    progress_cb=None,
    stall_timeout_sec: float = 120.0,
) -> None:
    """Execute ffmpeg without pipe deadlocks, with live progress and stall watchdog timeout."""
    full_cmd = list(cmd)
    if full_cmd:
        insert_idx = 1
        if "-nostdin" not in full_cmd:
            full_cmd.insert(insert_idx, "-nostdin")
            insert_idx += 1
        if "-hide_banner" not in full_cmd:
            full_cmd.insert(insert_idx, "-hide_banner")
            insert_idx += 1
        if "-loglevel" not in full_cmd:
            full_cmd[insert_idx:insert_idx] = ["-loglevel", "error"]
            insert_idx += 2

    track_progress = progress_cb is not None and expected_duration_sec is not None and expected_duration_sec > 0
    enable_pipe_heartbeat = track_progress or stall_timeout_sec > 0
    if enable_pipe_heartbeat and "-progress" not in full_cmd:
        pos = 1
        if "-loglevel" in full_cmd:
            pos = full_cmd.index("-loglevel") + 2
        full_cmd[pos:pos] = ["-progress", "pipe:1", "-stats_period", "0.5"]

    proc = subprocess.Popen(
        full_cmd,
        stdout=subprocess.PIPE if enable_pipe_heartbeat else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_FFMPEG_PROC_FLAGS,
    )

    err_lines: deque[str] = deque(maxlen=80)
    threads: list[threading.Thread] = []
    last_activity = [time.monotonic()]

    def _drain_stderr():
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                last_activity[0] = time.monotonic()
                s = line.rstrip()
                if s:
                    err_lines.append(s)
        except Exception:
            pass

    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_err.start()
    threads.append(t_err)

    if enable_pipe_heartbeat and proc.stdout is not None:
        last_pct = -1

        def _read_progress():
            nonlocal last_pct
            try:
                for line in proc.stdout:
                    last_activity[0] = time.monotonic()
                    if track_progress:
                        pct = _parse_ffmpeg_progress_line(line, float(expected_duration_sec))
                        if pct is not None and pct > last_pct:
                            last_pct = pct
                            progress_cb(pct)
            except Exception:
                pass

        t_out = threading.Thread(target=_read_progress, daemon=True)
        t_out.start()
        threads.append(t_out)

    def _terminate_proc():
        proc.terminate()
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                pass

    try:
        while proc.poll() is None:
            if stop_event and stop_event.is_set():
                _terminate_proc()
                raise InterruptedError("Proses dihentikan.")
            if stall_timeout_sec > 0 and (time.monotonic() - last_activity[0]) > stall_timeout_sec:
                _terminate_proc()
                raise RuntimeError(f"ffmpeg macet/timeout > {int(stall_timeout_sec)}s tanpa progres.")
            time.sleep(0.08)
    finally:
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass
        for t in threads:
            t.join(timeout=2.0)

    if proc.returncode != 0:
        tail = "\n".join(err_lines)[-450:] if err_lines else ""
        raise RuntimeError(f"ffmpeg gagal (kode {proc.returncode}): {tail}")


def _run_with_hw_fallback(
    ffmpeg: str,
    src: Path,
    seek_sec: float,
    dur_sec: float,
    active_encoder: str,
    hw_decode: bool,
    crf: int,
    preset: str,
    audio_flags: list[str],
    out_file: Path,
    threads_per_worker: int = 0,
    extra_mux_flags: list[str] | None = None,
    video_filters: dict | None = None,
    stop_event: threading.Event | None = None,
    expected_duration_sec: float | None = None,
    progress_cb=None,
) -> None:
    """Encode a slice with 2-tier safety fallback: HW decode+encode -> CPU decode+HW encode -> libx264."""
    mux_flags = extra_mux_flags or []
    hw_dec = build_hwaccel_decode_args(active_encoder, enabled=hw_decode)
    enc_args = build_video_encode_args(
        active_encoder, crf=crf, preset=preset, threads_per_worker=threads_per_worker
    )
    filter_args, filter_mode = build_visual_filter_args(video_filters, video_path=src)
    eff_audio_flags = list(audio_flags)
    if filter_mode == "filter_complex" and "-an" not in eff_audio_flags:
        eff_audio_flags = ["-map", "0:a?", *eff_audio_flags]

    def _build_cmd(dec_flags: list[str], v_args: list[str]) -> list[str]:
        return [
            ffmpeg, "-y",
            *dec_flags,
            "-ss", f"{seek_sec:.3f}",
            "-i", str(src),
            "-t", f"{dur_sec:.3f}",
            *filter_args,
            *v_args,
            *eff_audio_flags,
            *mux_flags,
            "-avoid_negative_ts", "make_zero",
            str(out_file),
        ]

    try:
        _run_ffmpeg(
            _build_cmd(hw_dec, enc_args),
            stop_event=stop_event,
            expected_duration_sec=expected_duration_sec,
            progress_cb=progress_cb,
        )
    except RuntimeError:
        if hw_dec:
            try:
                _run_ffmpeg(
                    _build_cmd([], enc_args),
                    stop_event=stop_event,
                    expected_duration_sec=expected_duration_sec,
                    progress_cb=progress_cb,
                )
                return
            except RuntimeError:
                pass
        if active_encoder != "libx264":
            cpus = os.cpu_count() or 4
            fb_threads = threads_per_worker if threads_per_worker > 0 else max(2, cpus // 2)
            fb_args = build_video_encode_args(
                "libx264", crf=crf, preset=preset, threads_per_worker=fb_threads
            )
            _run_ffmpeg(
                _build_cmd([], fb_args),
                stop_event=stop_event,
                expected_duration_sec=expected_duration_sec,
                progress_cb=progress_cb,
            )
        else:
            raise


def cut_segment(
    segment: TimestampSegment,
    video_path: str | Path,
    output_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    crf: int = 23,
    preset: str = "fast",
    mute_310_audio: bool = False,
    fast_copy_full: bool = True,
    workers: int = 0,
    encoder: str = "auto",
    auto_fit_vo: bool = False,
    audio_dir: str | Path | None = None,
    vo_speed: float = 1.0,
    hwaccel_decode: bool = True,
    video_filters: dict | None = None,
    auto_reencode_short_full: bool = True,
    pause_event: threading.Event | None = None,
    stop_event: threading.Event | None = None,
    progress_cb=None,
) -> Path:
    """Cut a single segment in either 'full' (UTUH) or parallel '310' (take/skip) mode."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg tidak ditemukan di PATH maupun folder tools/ffmpeg.")

    src = Path(video_path)
    if not src.is_file():
        raise FileNotFoundError(f"File video sumber tidak ditemukan: {src}")

    s_sec = segment.start_seconds
    e_sec = segment.end_seconds
    if s_sec is None or e_sec is None or e_sec <= s_sec:
        raise ValueError(f"{segment.label}: rentang timestamp tidak valid ({segment.start} -> {segment.end}).")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = out_dir / f"{segment.file_stem}.mp4"
    active_encoder = resolve_video_encoder(encoder)
    src_info = probe_video_info(src)
    has_audio = True if src_info is None else bool(src_info.get("has_audio", True))

    if not _wait_if_paused(pause_event, stop_event):
        raise InterruptedError("Proses dihentikan.")

    if progress_cb:
        progress_cb(3)

    if segment.cut_mode == "full":
        dur = e_sec - s_sec
        filter_args, _ = build_visual_filter_args(video_filters, video_path=src)
        needs_reencode = (
            not fast_copy_full
            or bool(filter_args)
            or (auto_reencode_short_full and dur < 5.0)
        )
        tmp_out = out_dir / f".{segment.file_stem}.tmp.mp4"
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
        try:
            if not needs_reencode:
                cmd = [
                    ffmpeg, "-y",
                    "-ss", f"{s_sec:.3f}",
                    "-i", str(src),
                    "-t", f"{dur:.3f}",
                    "-c", "copy",
                    "-movflags", "+faststart",
                    "-avoid_negative_ts", "make_zero",
                    str(tmp_out),
                ]
                _run_ffmpeg(cmd, stop_event=stop_event, expected_duration_sec=dur, progress_cb=progress_cb)
            else:
                full_audio_flags = ["-c:a", "aac"] if has_audio else ["-an"]
                _run_with_hw_fallback(
                    ffmpeg=ffmpeg,
                    src=src,
                    seek_sec=s_sec,
                    dur_sec=dur,
                    active_encoder=active_encoder,
                    hw_decode=hwaccel_decode,
                    crf=crf,
                    preset=preset,
                    audio_flags=full_audio_flags,
                    out_file=tmp_out,
                    extra_mux_flags=["-movflags", "+faststart"],
                    video_filters=video_filters,
                    stop_event=stop_event,
                    expected_duration_sec=dur,
                    progress_cb=progress_cb,
                )

            if not tmp_out.is_file() or tmp_out.stat().st_size <= 256:
                raise RuntimeError(f"Output video kosong atau korup untuk {segment.file_stem}.")
            os.replace(tmp_out, out_mp4)
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass
        if progress_cb:
            progress_cb(100)
        return out_mp4

    # 3/10 mode with optional Auto-Fit >= VO duration and parallel chunk workers
    eff_take, eff_skip = float(take_sec), float(skip_sec)
    if auto_fit_vo:
        eff_take, eff_skip, _ = compute_autofit_take_skip(
            segment, take_sec=take_sec, skip_sec=skip_sec, audio_dir=audio_dir, vo_speed=vo_speed
        )

    chunks = compute_310_chunks(s_sec, e_sec, take_sec=eff_take, skip_sec=eff_skip)
    if not chunks:
        raise ValueError(f"{segment.label}: rentang terlalu pendek untuk pola 3/10.")

    # Pre-warm crop cache once before spawning parallel chunk workers
    if video_filters and video_filters.get("auto_crop_bars"):
        detect_crop_box(src)

    tmp_dir = out_dir / f"_tmp_{segment.file_stem}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_out = out_dir / f".{segment.file_stem}.tmp.mp4"
    if tmp_out.exists():
        try:
            tmp_out.unlink()
        except OSError:
            pass

    max_workers = int(workers) if workers and int(workers) > 0 else get_recommended_workers(active_encoder)
    max_workers = max(1, min(max_workers, len(chunks)))
    cpus = os.cpu_count() or 4
    threads_per_worker = max(2, cpus // max_workers) if (max_workers > 1 and active_encoder == "libx264") else 0
    audio_flags = ["-an"] if (mute_310_audio or not has_audio) else ["-c:a", "aac"]
    local_stop = threading.Event()
    eff_stop = _CombinedStop(stop_event, local_stop)

    def _encode_chunk(idx: int, c_start: float, c_dur: float) -> tuple[int, Path | None]:
        if not _wait_if_paused(pause_event, eff_stop):
            raise InterruptedError("Proses dihentikan.")
        chunk_file = tmp_dir / f"chunk_{idx:04d}.mp4"
        _run_with_hw_fallback(
            ffmpeg=ffmpeg,
            src=src,
            seek_sec=c_start,
            dur_sec=c_dur,
            active_encoder=active_encoder,
            hw_decode=hwaccel_decode,
            crf=crf,
            preset=preset,
            audio_flags=audio_flags,
            out_file=chunk_file,
            threads_per_worker=threads_per_worker,
            video_filters=video_filters,
            stop_event=eff_stop,
        )
        if chunk_file.is_file() and chunk_file.stat().st_size > 0:
            return idx, chunk_file
        return idx, None

    try:
        total_chunks = len(chunks)
        chunk_map: dict[int, Path] = {}
        done_count = 0

        if max_workers == 1:
            for idx, (c_start, c_dur) in enumerate(chunks):
                c_idx, c_path = _encode_chunk(idx, c_start, c_dur)
                if c_path is not None:
                    chunk_map[c_idx] = c_path
                done_count += 1
                if progress_cb:
                    progress_cb(5 + int((done_count / total_chunks) * 87))
        else:
            pool = ThreadPoolExecutor(max_workers=max_workers)
            futures = [
                pool.submit(_encode_chunk, idx, c_start, c_dur)
                for idx, (c_start, c_dur) in enumerate(chunks)
            ]
            try:
                for fut in as_completed(futures):
                    c_idx, c_path = fut.result()
                    if c_path is not None:
                        chunk_map[c_idx] = c_path
                    done_count += 1
                    if progress_cb:
                        progress_cb(5 + int((done_count / total_chunks) * 87))
            except Exception:
                local_stop.set()
                for f in futures:
                    f.cancel()
                pool.shutdown(wait=True, cancel_futures=True)
                raise
            else:
                pool.shutdown(wait=True)

        chunk_paths = [chunk_map[i] for i in sorted(chunk_map)]
        if not chunk_paths:
            raise RuntimeError(f"Tidak ada chunk yang berhasil dibuat untuk {segment.file_stem}.")

        if progress_cb:
            progress_cb(95)

        if len(chunk_paths) == 1:
            _run_ffmpeg([
                ffmpeg, "-y",
                "-i", str(chunk_paths[0]),
                "-c", "copy",
                "-movflags", "+faststart",
                str(tmp_out),
            ], stop_event=stop_event)
        else:
            concat_list = tmp_dir / "concat.txt"
            concat_lines = [f"file '{p.name}'" for p in chunk_paths]
            concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            try:
                _run_ffmpeg([
                    ffmpeg, "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat_list),
                    "-c", "copy",
                    "-movflags", "+faststart",
                    str(tmp_out),
                ], stop_event=stop_event)
            except RuntimeError:
                fb_args = build_video_encode_args("libx264", crf=crf, preset=preset)
                _run_ffmpeg([
                    ffmpeg, "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat_list),
                    *fb_args,
                    *audio_flags,
                    "-movflags", "+faststart",
                    str(tmp_out),
                ], stop_event=stop_event)

        if not tmp_out.is_file() or tmp_out.stat().st_size <= 256:
            raise RuntimeError(f"Gagal menggabungkan klip {segment.file_stem}.")
        os.replace(tmp_out, out_mp4)
        if progress_cb:
            progress_cb(100)
        return out_mp4
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def cut_all_segments(
    segments: list[TimestampSegment],
    video_path: str | Path,
    output_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    crf: int = 23,
    preset: str = "fast",
    mute_310_audio: bool = False,
    fast_copy_full: bool = True,
    workers: int = 0,
    encoder: str = "auto",
    auto_fit_vo: bool = False,
    audio_dir: str | Path | None = None,
    vo_speed: float = 1.0,
    hwaccel_decode: bool = True,
    overwrite: bool = False,
    video_filters: dict | None = None,
    auto_reencode_short_full: bool = True,
    pause_event: threading.Event | None = None,
    stop_event: threading.Event | None = None,
    segment_cb=None,
) -> list[TimestampSegment]:
    """Process all enabled segments sequentially with parallel chunk encoding and pause/stop support."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for seg in segments:
        if not seg.enabled:
            continue
        if stop_event and stop_event.is_set():
            break
        if not _wait_if_paused(pause_event, stop_event):
            break

        expected_out = out_dir / f"{seg.file_stem}.mp4"
        if not overwrite and seg.status == "SELESAI" and expected_out.is_file():
            seg.output_video = str(expected_out)
            if segment_cb:
                segment_cb(seg)
            continue

        seg.status = "PROSES"
        seg.error = ""
        if segment_cb:
            segment_cb(seg)

        try:
            out_path = cut_segment(
                segment=seg,
                video_path=video_path,
                output_dir=out_dir,
                take_sec=take_sec,
                skip_sec=skip_sec,
                crf=crf,
                preset=preset,
                mute_310_audio=mute_310_audio,
                fast_copy_full=fast_copy_full,
                workers=workers,
                encoder=encoder,
                auto_fit_vo=auto_fit_vo,
                audio_dir=audio_dir,
                vo_speed=vo_speed,
                hwaccel_decode=hwaccel_decode,
                video_filters=video_filters,
                auto_reencode_short_full=auto_reencode_short_full,
                pause_event=pause_event,
                stop_event=stop_event,
            )
            seg.output_video = str(out_path)
            seg.status = "SELESAI"
        except InterruptedError:
            seg.status = "STOP"
            if segment_cb:
                segment_cb(seg)
            break
        except Exception as exc:
            seg.status = "GAGAL"
            seg.error = str(exc)

        if segment_cb:
            segment_cb(seg)

    return segments


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JIMAT 310 - Pemotong Video Dual-Mode Berbasis Timestamp")
    parser.add_argument("--input", "--assets", dest="input_dir", help="Folder input 01_INPUT (default: auto-detect)")
    parser.add_argument("--manifest", help="Path file timestamps_validated.json")
    parser.add_argument("--video", help="Path file video sumber (.mp4)")
    parser.add_argument("--output-dir", help="Folder output klip video (default: 02_OUTPUT_CAPCUT/<video>/01_VIDEO_CLIPS)")
    parser.add_argument("--take", type=float, default=3.0, help="Durasi ambil (detik) untuk mode 3/10")
    parser.add_argument("--skip", type=float, default=10.0, help="Durasi skip (detik) untuk mode 3/10")
    parser.add_argument("--crf", type=int, default=23, help="Nilai CRF x264 / CQ")
    parser.add_argument("--preset", default="fast", help="Preset x264")
    parser.add_argument("--workers", type=int, default=0, help="Jumlah worker paralel chunk (0 = otomatis)")
    parser.add_argument("--encoder", default="auto", choices=["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_amf"], help="Encoder video")
    parser.add_argument("--mute-310", action="store_true", help="Bisukan audio asli pada klip mode 3/10")
    parser.add_argument("--reencode-full", action="store_true", help="Re-encode klip UTUH (lebih presisi, lebih lambat)")
    parser.add_argument("--auto-fit-vo", action="store_true", help="Sesuaikan skip 3/10 agar durasi klip cukup menampung VO")
    parser.add_argument("--no-hwaccel-decode", action="store_true", help="Nonaktifkan hardware GPU decode")
    parser.add_argument("--no-visual-gaps", action="store_true", help="Abaikan celah visual/dialog jika ekstraksi ulang")
    parser.add_argument("--overwrite", action="store_true", help="Timpa klip video yang sudah ada")
    parser.add_argument("--mirror", action="store_true", help="Mirror horizontal (hflip) semua klip")
    parser.add_argument("--zoom", type=int, default=100, help="Zoom tipis anti-copyright (100=nonaktif, 101-120)")
    parser.add_argument("--auto-crop", action="store_true", help="Otomatis crop bar hitam (cropdetect)")
    parser.add_argument("--vertical-916", action="store_true", help="Konversi ke format vertikal 9:16 Shorts/Reels")
    parser.add_argument("--no-reencode-short-full", action="store_true", help="Nonaktifkan re-encode otomatis klip UTUH <5s")
    parser.add_argument("--dry-run", action="store_true", help="Tampilkan rencana pemotongan tanpa mengeksekusi ffmpeg")
    args = parser.parse_args(argv)
    video_filters = {
        "mirror": bool(args.mirror),
        "zoom_pct": int(args.zoom),
        "auto_crop_bars": bool(args.auto_crop),
        "vertical_916": bool(args.vertical_916),
    }
    auto_reencode_short_full = not bool(args.no_reencode_short_full)

    input_dir = Path(args.input_dir) if args.input_dir else get_shared_assets_dir()
    videos = [Path(args.video)] if args.video else list_video_files(input_dir)
    if not videos or not videos[0].is_file():
        print(f"[ERROR] File video tidak ditemukan di folder 01_INPUT: {input_dir}")
        return 1
    video_path = videos[0]
    project_dir = get_default_capcut_root(video_path)
    video_out_dir = Path(args.output_dir) if args.output_dir else (project_dir / "01_VIDEO_CLIPS")
    audio_out_dir = project_dir / "02_AUDIO_VO"

    manifest_path = Path(args.manifest) if args.manifest else (project_dir / "timestamps_validated.json")
    script_path = ""
    outro_text = ""

    if manifest_path.is_file():
        data = load_manifest(manifest_path)
        segments = data.get("segments", [])
        script_path = data.get("script_path", "")
        outro_text = data.get("outro_text", "")
        print(f"[MANIFEST] Menggunakan {manifest_path}")
    else:
        scripts = list_script_files(input_dir)
        if not scripts or not scripts[0].is_file():
            print(f"[ERROR] Tidak ada manifest maupun skrip di folder 01_INPUT: {input_dir}")
            return 1
        script_path = str(scripts[0])
        raw, fmt = load_script_with_format(scripts[0])
        ext_res = extract_timestamps_auto(raw, source_format=fmt, include_visual_gaps=not args.no_visual_gaps)
        segments, outro_text = ext_res.segments, ext_res.outro_text
        print(f"[AUTO-EXTRACT] {scripts[0]} (Format: {ext_res.detected_format})")

    video_dur = probe_video_duration(video_path)
    validation = validate_segments(segments, video_duration_sec=video_dur, take_sec=args.take, skip_sec=args.skip)
    profile = detect_encoder_profile()
    eff_encoder = resolve_video_encoder(args.encoder)
    eff_workers = args.workers if args.workers > 0 else get_recommended_workers(eff_encoder)
    print(f"[VIDEO]  {video_path}")
    if video_dur is not None:
        print(f"[DURASI] {format_seconds(video_dur)} ({video_dur:.1f}s)")
    print(f"[ENGINE] Encoder: {eff_encoder} ({profile['reason']}) | Workers paralel: {eff_workers}")
    print(f"[VALIDASI] {validation.summary}")

    if not validation.is_valid:
        print("\n[GATE TERKUNCI] Timestamp belum valid! Jalankan JIMATTIMESTAMP.bat terlebih dahulu untuk memperbaiki:")
        for err in validation.errors:
            print(f"  - {err.message}")
        return 2

    plan = build_cut_plan(
        segments=segments,
        video_path=video_path,
        output_dir=video_out_dir,
        take_sec=args.take,
        skip_sec=args.skip,
        crf=args.crf,
        preset=args.preset,
        mute_310_audio=args.mute_310,
        fast_copy_full=not args.reencode_full,
        encoder=eff_encoder,
        auto_fit_vo=args.auto_fit_vo,
        audio_dir=audio_out_dir,
        video_filters=video_filters,
        auto_reencode_short_full=auto_reencode_short_full,
    )

    n_310 = sum(1 for item in plan if item["cut_mode"] == "310")
    n_full = sum(1 for item in plan if item["cut_mode"] == "full")
    print(f"[RENCANA] {len(plan)} klip ({n_310} mode 3/10, {n_full} mode UTUH visual/dialog)")
    print(f"[OUTPUT]  {video_out_dir}")

    if args.dry_run:
        for idx, item in enumerate(plan, start=1):
            fit_part = f" [AUTO-FIT skip={item['effective_skip']:.1f}s]" if item.get("auto_fitted") else ""
            note_part = f" | {item['editor_note']}" if item["editor_note"] else ""
            print(
                f"  [{idx:02d}] {item['file_stem']}.mp4 | {item['cut_mode'].upper():4s} | "
                f"{item['start']} -> {item['end']} | est ~{item['estimated_seconds']:.1f}s "
                f"({item['chunk_count']} chunk){fit_part}{note_part}"
            )
        print(f"\n[DRY-RUN] Siap memotong {len(plan)} klip video.")
        return 0

    if not find_ffmpeg():
        print("[ERROR] ffmpeg tidak ditemukan di PATH! Install ffmpeg terlebih dahulu lalu ulangi.")
        return 1

    if not manifest_path.is_file():
        save_manifest(
            project_dir=project_dir,
            segments=segments,
            validation=validation,
            script_path=script_path,
            video_path=str(video_path),
            video_duration_sec=video_dur,
            include_visual_gaps=not args.no_visual_gaps,
            outro_text=outro_text,
        )

    def _on_seg(seg: TimestampSegment):
        if seg.status == "PROSES":
            print(f"[CUT] {seg.file_stem}.mp4 ({seg.cut_mode.upper()}) {seg.start} -> {seg.end} ...")
        elif seg.status == "SELESAI":
            print(f"  [OK] {seg.output_video}")
        elif seg.status == "GAGAL":
            print(f"  [GAGAL] {seg.file_stem}: {seg.error}")

    cut_all_segments(
        segments=segments,
        video_path=video_path,
        output_dir=video_out_dir,
        take_sec=args.take,
        skip_sec=args.skip,
        crf=args.crf,
        preset=args.preset,
        mute_310_audio=args.mute_310,
        fast_copy_full=not args.reencode_full,
        workers=eff_workers,
        encoder=eff_encoder,
        auto_fit_vo=args.auto_fit_vo,
        audio_dir=audio_out_dir,
        hwaccel_decode=not args.no_hwaccel_decode,
        overwrite=args.overwrite,
        video_filters=video_filters,
        auto_reencode_short_full=auto_reencode_short_full,
        segment_cb=_on_seg,
    )

    from core.capcut_packager import write_capcut_summary
    summary_path = write_capcut_summary(
        project_dir=project_dir,
        segments=segments,
        video_dir=video_out_dir,
        audio_dir=audio_out_dir,
        script_path=script_path,
        video_path=str(video_path),
        take_sec=args.take,
        skip_sec=args.skip,
    )
    print(f"[CAPCUT] Ringkasan timeline disimpan ke: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
