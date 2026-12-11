import argparse
import csv
from dataclasses import dataclass, asdict
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.asset_loader import (
    get_default_capcut_root,
    get_shared_assets_dir,
    list_script_files,
    list_video_files,
    load_script_with_format,
)
from core.crash_guard import write_json_atomic, write_text_atomic

TIMESTAMP_RE = re.compile(r"\[(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d+))?\]")
COLON_TS_BODY = r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d+))?"
SMPTE_TS_BODY = r"(\d{1,3}):(\d{2}):(\d{2}):(\d{2})"
DOT_TS_BODY = r"(?:(\d{1,3})\.)?(\d{1,2})\.(\d{2})"
NAT_TS_BODY = (
    r"(?:(\d{1,3})\s*(?:h|hr|hrs|hour|hours|jam)\s*)?"
    r"(?:(\d{1,3})\s*(?:m|min|mins|minute|minutes|menit)\s*)?"
    r"(\d{1,2}(?:[.,]\d+)?)\s*(?:s|sec|secs|second|seconds|detik|dtk)\b"
)

ANY_TS_TOKEN = (
    r"(?:"
    r"\d{1,3}:\d{2}:\d{2}:\d{2}"
    r"|(?:\d{1,3}:)?\d{1,2}:\d{2}(?:[.,]\d+)?"
    r"|(?:\d{1,3}\s*(?:h|hr|hrs|hour|hours|jam)\s*)?(?:\d{1,3}\s*(?:m|min|mins|minute|minutes|menit)\s*)?\d{1,2}(?:[.,]\d+)?\s*(?:s|sec|secs|second|seconds|detik|dtk)\b"
    r")"
)
DOT_TS_TOKEN = r"(?:\d{1,3}\.)?\d{1,2}\.\d{2}"

RANGE_SEP = r"(?:-->|->|→|—|–|-|~|\bs/d\b|\bsd\b|\bs\.d\.|\bsampai\b|\bhingga\b|\bto\b|\buntil\b)"
BRACKET_OPEN = r"[\[\(\{<]?"
BRACKET_CLOSE = r"[\]\)\}>]?"

RANGE_RE = re.compile(
    rf"{BRACKET_OPEN}\s*({ANY_TS_TOKEN})\s*{BRACKET_CLOSE}\s*{RANGE_SEP}\s*{BRACKET_OPEN}\s*({ANY_TS_TOKEN})\s*{BRACKET_CLOSE}",
    re.IGNORECASE,
)
DOT_RANGE_RE = re.compile(
    rf"{BRACKET_OPEN}\s*({DOT_TS_TOKEN})\s*{BRACKET_CLOSE}\s*(?:-->|->|→|—|–|-|~|\bs/d\b|\bto\b|\bsampai\b)\s*{BRACKET_OPEN}\s*({DOT_TS_TOKEN})\s*{BRACKET_CLOSE}",
    re.IGNORECASE,
)
SINGLE_TS_RE = re.compile(rf"{BRACKET_OPEN}\s*({ANY_TS_TOKEN})\s*{BRACKET_CLOSE}", re.IGNORECASE)

EDITOR_NOTE_RE = re.compile(
    r"^\s*(?:[-—–]\s*)?(?:keluarin|keluarkan|keluar|visual|dialog|kalimat|catatan|note|editor|visual tambahan)\b.*$",
    re.IGNORECASE,
)
INLINE_EDITOR_NOTE_RE = re.compile(
    r"\s*[-—–]\s*(?:keluarin|keluarkan|catatan|note|editor|visual tambahan|visual(?:nya)?|dialog(?:nya)?|kalimat(?:nya)?)\b[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
PART_STEM_RE = re.compile(r"\bPart[_\s-]*0*(\d+)(?:[_\s-]*(VISUAL))?\b", re.IGNORECASE)
VISUAL_TAG_RE = re.compile(
    r"\[?\b(?:VISUAL|UTUH|FULL|VISUAL_GAP|KELUARIN|DIALOG)\b\]?",
    re.IGNORECASE,
)


def _strip_md_wrappers(text: str) -> str:
    """Remove Markdown emphasis/code wrappers like **00:28 - 03:20** or `00:28`."""
    s = re.sub(r"[*_`]+", "", str(text or ""))
    return s.strip()


def clean_narration(text: str) -> str:
    """Clean markdown headings, timestamps, and editor directives from narration text."""
    text = re.sub(r"^\s*[*#_]+\s*", "", str(text or ""), flags=re.MULTILINE)
    text = INLINE_EDITOR_NOTE_RE.sub("", text)

    lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if EDITOR_NOTE_RE.match(s):
            continue
        if TIMESTAMP_RE.fullmatch(s):
            continue
        s = TIMESTAMP_RE.sub("", s).strip()
        if s:
            lines.append(s)
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def parse_timestamp_to_seconds(
    ts: str | int | float,
    allow_dot: bool = False,
    allow_numeric: bool = False,
    fps: float = 30.0,
) -> float | None:
    """Parse MM:SS, H:MM:SS, HH:MM:SS(.ms|,ms), HH:MM:SS:FF, natural language (1m 25s),
    or optional dot-format (00.28) / numeric seconds into float seconds."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        if allow_numeric and ts >= 0:
            return float(ts)
        return None

    raw = _strip_md_wrappers(str(ts or "")).strip()
    if not raw:
        return None
    if len(raw) >= 2 and raw[0] in "[({<" and raw[-1] in "])}>":
        raw = raw[1:-1].strip()

    # 1) SMPTE HH:MM:SS:FF
    sm = re.fullmatch(SMPTE_TS_BODY, raw)
    if sm:
        hh, mm, ss, ff = int(sm.group(1)), int(sm.group(2)), int(sm.group(3)), int(sm.group(4))
        if mm >= 60 or ss >= 60 or ff >= 60 or hh < 0:
            return None
        return float(hh * 3600 + mm * 60 + ss) + (ff / max(fps, 1.0))

    # 2) Standard colon timestamp (MM:SS or H:MM:SS(.ms|,ms))
    cm = re.fullmatch(COLON_TS_BODY, raw)
    if cm:
        h_str, m_str, s_str, ms_str = cm.group(1), cm.group(2), cm.group(3), cm.group(4)
        minutes = int(m_str)
        seconds = int(s_str)
        if seconds >= 60 or minutes < 0 or seconds < 0:
            return None
        if h_str is not None:
            hours = int(h_str)
            if hours < 0 or minutes >= 60:
                return None
        else:
            hours = 0
        total = float(hours * 3600 + minutes * 60 + seconds)
        if ms_str:
            total += float(f"0.{ms_str}")
        return total

    # 3) Natural language (1h 04m 17s / 3m 20s / 28s / 1 jam 4 menit 17 detik)
    nm = re.fullmatch(NAT_TS_BODY, raw, re.IGNORECASE)
    if nm:
        h_s, m_s, s_s = nm.group(1), nm.group(2), nm.group(3)
        hours = int(h_s) if h_s else 0
        minutes = int(m_s) if m_s else 0
        seconds = float(s_s.replace(",", "."))
        if seconds >= 60 and (h_s or m_s):
            return None
        if minutes >= 60 and h_s:
            return None
        return float(hours * 3600 + minutes * 60) + seconds

    # 4) Dot-separated MM.SS / H.MM.SS (only when explicitly enabled in range context)
    if allow_dot:
        dm = re.fullmatch(DOT_TS_BODY, raw)
        if dm:
            h_str, m_str, s_str = dm.group(1), dm.group(2), dm.group(3)
            minutes = int(m_str)
            seconds = int(s_str)
            if seconds >= 60 or minutes < 0:
                return None
            if h_str is not None:
                hours = int(h_str)
                if hours < 0 or minutes >= 60:
                    return None
            else:
                hours = 0
            return float(hours * 3600 + minutes * 60 + seconds)

    # 5) Raw numeric seconds (e.g. JSON/CSV fields)
    if allow_numeric and re.fullmatch(r"\d+(?:[.,]\d+)?", raw):
        val = float(raw.replace(",", "."))
        return val if val >= 0 else None

    return None


def format_seconds(sec: float) -> str:
    """Format non-negative seconds as HH:MM:SS (or HH:MM:SS.mmm when fractional)."""
    if sec < 0:
        sec = 0.0
    whole = int(sec)
    frac = sec - whole
    if frac >= 0.9995:
        whole += 1
        frac = 0.0
    hours = whole // 3600
    minutes = (whole % 3600) // 60
    seconds = whole % 60
    base = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    if frac >= 0.001:
        ms = f"{frac:.3f}"[1:].rstrip("0")
        return base + ms
    return base


def normalize_timestamp(
    ts: str | int | float,
    allow_dot: bool = False,
    allow_numeric: bool = False,
) -> str | None:
    """Normalize any supported timestamp into HH:MM:SS(.ms), or None if invalid."""
    sec = parse_timestamp_to_seconds(ts, allow_dot=allow_dot, allow_numeric=allow_numeric)
    if sec is None:
        return None
    return format_seconds(sec)


@dataclass
class TimestampSegment:
    part_number: int
    kind: str = "narration"   # "narration" | "visual_gap"
    cut_mode: str = "310"     # "310" | "full"
    start: str = ""
    end: str = ""
    enabled: bool = True
    text: str = ""
    editor_note: str = ""
    source_line: int = 0
    status: str = "MENUNGGU"
    output_video: str = ""
    error: str = ""

    @property
    def file_stem(self) -> str:
        if self.kind == "visual_gap":
            return f"Part_{self.part_number:03d}_VISUAL"
        return f"Part_{self.part_number:03d}"

    @property
    def label(self) -> str:
        if self.kind == "visual_gap":
            return f"PART {self.part_number:03d} [VISUAL/DIALOG]"
        return f"PART {self.part_number:03d}"

    @property
    def start_seconds(self) -> float | None:
        return parse_timestamp_to_seconds(self.start)

    @property
    def end_seconds(self) -> float | None:
        return parse_timestamp_to_seconds(self.end)

    @property
    def duration_seconds(self) -> float:
        s, e = self.start_seconds, self.end_seconds
        if s is None or e is None or e <= s:
            return 0.0
        return e - s

    @property
    def word_count(self) -> int:
        return len(re.findall(r"\S+", self.text or ""))

    def estimated_clip_seconds(self, take_sec: float = 3.0, skip_sec: float = 10.0) -> float:
        s, e = self.start_seconds, self.end_seconds
        if s is None or e is None or e <= s:
            return 0.0
        if self.cut_mode == "full":
            return e - s
        take = max(0.5, float(take_sec))
        skip = max(0.0, float(skip_sec))
        step = take + skip
        total = 0.0
        pos = s
        while pos < e:
            dur = min(take, e - pos)
            if dur >= 0.25:
                total += dur
            pos += step
        return total

    def estimated_vo_seconds(self, speed: float = 1.0) -> float:
        if self.kind != "narration" or self.word_count == 0:
            return 0.0
        return self.word_count / 2.7 / max(float(speed), 0.1)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "TimestampSegment":
        valid_fields = {
            "part_number", "kind", "cut_mode", "start", "end", "enabled",
            "text", "editor_note", "source_line", "status", "output_video", "error",
        }
        filtered = {k: v for k, v in dict(data).items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class ValidationIssue:
    severity: str       # "error" | "warning"
    segment_index: int  # 0-based index in segments list, or -1 for global
    part_label: str
    code: str
    message: str


@dataclass
class ValidationResult:
    is_valid: bool
    errors: list[ValidationIssue]
    warnings: list[ValidationIssue]
    summary: str


@dataclass
class ExtractionResult:
    segments: list[TimestampSegment]
    outro_text: str
    detected_format: str
    warnings: list[str]


def _clean_editor_note(raw_tail: str) -> str:
    return re.sub(r"^\s*[-—–:]+\s*", "", str(raw_tail or "")).strip()


VISUAL_CUE_RE = re.compile(
    r"\b(?:keluarin|keluarkan|keluar|visual|dialog|kalimat|tampilkan|munculkan|full|utuh)\b",
    re.IGNORECASE,
)


def _attach_visual_gaps(
    segments: list[TimestampSegment],
    require_visual_cue: bool = False,
) -> list[TimestampSegment]:
    """Insert intact visual_gap segments between narration sections when an editor note exists."""
    result: list[TimestampSegment] = []
    narration_only = [s for s in segments if s.kind == "narration"]
    narration_pos = 0
    for seg in segments:
        result.append(seg)
        if seg.kind != "narration":
            continue
        if narration_pos + 1 < len(narration_only):
            nxt = narration_only[narration_pos + 1]
            e_sec = seg.end_seconds
            ns_sec = nxt.start_seconds
            has_note = bool(seg.editor_note)
            if has_note and require_visual_cue:
                has_note = bool(VISUAL_CUE_RE.search(seg.editor_note))
            if has_note and e_sec is not None and ns_sec is not None and ns_sec > e_sec:
                result.append(
                    TimestampSegment(
                        part_number=seg.part_number,
                        kind="visual_gap",
                        cut_mode="full",
                        start=seg.end,
                        end=nxt.start,
                        enabled=True,
                        text="",
                        editor_note=seg.editor_note,
                        source_line=seg.source_line,
                    )
                )
        narration_pos += 1
    return result


def extract_from_script(raw_text: str, include_visual_gaps: bool = True) -> tuple[list[TimestampSegment], str]:
    """Extract narration sections and optional visual-gap clips from a recap script.

    Supports both single-paragraph `[START] ... [END]` and multi-line `[START]\\n...\\n[END]` spans.
    Returns (segments, outro_text).
    """
    text_str = str(raw_text or "")
    paragraphs = [p.strip() for p in text_str.splitlines() if p.strip()]
    base_segments: list[TimestampSegment] = []
    last_ts_para_idx = -1

    two_ts_paras = sum(1 for p in paragraphs if len(list(TIMESTAMP_RE.finditer(p))) >= 2)
    all_matches = list(TIMESTAMP_RE.finditer(text_str))

    # Multi-line script layout where opening and closing timestamps sit on separate lines
    if two_ts_paras == 0 and len(all_matches) >= 2:
        for pair_idx in range(0, len(all_matches) - 1, 2):
            first_m = all_matches[pair_idx]
            last_m = all_matches[pair_idx + 1]
            start_ts = normalize_timestamp(first_m.group(0)) or first_m.group(0).strip("[]")
            end_ts = normalize_timestamp(last_m.group(0)) or last_m.group(0).strip("[]")
            body = clean_narration(text_str[first_m.end():last_m.start()])
            tail_end = text_str.find("\n", last_m.end())
            tail_slice = text_str[last_m.end():] if tail_end == -1 else text_str[last_m.end():tail_end]
            note = _clean_editor_note(tail_slice)
            base_segments.append(
                TimestampSegment(
                    part_number=len(base_segments) + 1,
                    kind="narration",
                    cut_mode="310",
                    start=start_ts,
                    end=end_ts,
                    enabled=True,
                    text=body,
                    editor_note=note,
                    source_line=text_str[:first_m.start()].count("\n") + 1,
                )
            )

        if len(all_matches) % 2 == 1:
            odd_m = all_matches[-1]
            start_ts = normalize_timestamp(odd_m.group(0)) or odd_m.group(0).strip("[]")
            body = clean_narration(text_str[odd_m.end():])
            base_segments.append(
                TimestampSegment(
                    part_number=len(base_segments) + 1,
                    kind="narration",
                    cut_mode="310",
                    start=start_ts,
                    end="",
                    enabled=True,
                    text=body,
                    editor_note="",
                    source_line=text_str[:odd_m.start()].count("\n") + 1,
                )
            )
            outro_text = ""
        else:
            last_close = all_matches[-1]
            nl_pos = text_str.find("\n", last_close.end())
            after = text_str[nl_pos + 1:] if nl_pos != -1 else ""
            outro_lines = [clean_narration(p) for p in after.splitlines() if clean_narration(p)]
            outro_text = "\n\n".join(outro_lines).strip()

        if include_visual_gaps:
            return _attach_visual_gaps(base_segments), outro_text
        return base_segments, outro_text

    # Standard per-paragraph layout: `[START] narration... [END] — note`
    for idx, para in enumerate(paragraphs):
        ms = list(TIMESTAMP_RE.finditer(para))
        if not ms:
            continue
        last_ts_para_idx = idx
        part_num = len(base_segments) + 1
        if len(ms) >= 2:
            first_m, last_m = ms[0], ms[-1]
            start_ts = normalize_timestamp(first_m.group(0)) or first_m.group(0).strip("[]")
            end_ts = normalize_timestamp(last_m.group(0)) or last_m.group(0).strip("[]")
            body = clean_narration(para[first_m.end():last_m.start()])
            note = _clean_editor_note(para[last_m.end():])
            base_segments.append(
                TimestampSegment(
                    part_number=part_num,
                    kind="narration",
                    cut_mode="310",
                    start=start_ts,
                    end=end_ts,
                    enabled=True,
                    text=body,
                    editor_note=note,
                    source_line=idx + 1,
                )
            )
        else:
            only_m = ms[0]
            start_ts = normalize_timestamp(only_m.group(0)) or only_m.group(0).strip("[]")
            body = clean_narration(para[only_m.end():])
            base_segments.append(
                TimestampSegment(
                    part_number=part_num,
                    kind="narration",
                    cut_mode="310",
                    start=start_ts,
                    end="",
                    enabled=True,
                    text=body,
                    editor_note="",
                    source_line=idx + 1,
                )
            )

    outro_lines = []
    if last_ts_para_idx >= 0:
        for para in paragraphs[last_ts_para_idx + 1:]:
            cleaned = clean_narration(para)
            if cleaned:
                outro_lines.append(cleaned)
    outro_text = "\n\n".join(outro_lines).strip()

    if include_visual_gaps:
        return _attach_visual_gaps(base_segments), outro_text
    return base_segments, outro_text


def _looks_like_full_recap_script(raw_text: str) -> bool:
    two_ts_long = 0
    for line in str(raw_text or "").splitlines():
        ms = list(TIMESTAMP_RE.finditer(line))
        if len(ms) >= 2:
            between = line[ms[0].end():ms[-1].start()].strip()
            if len(between.split()) > 8:
                two_ts_long += 1
    if two_ts_long >= 1:
        return True
    # Also detect multi-line `[ts] long narration...\n... [ts]`
    all_ms = list(TIMESTAMP_RE.finditer(str(raw_text or "")))
    if len(all_ms) >= 2 and len(all_ms) % 2 == 0:
        first_between = str(raw_text or "")[all_ms[0].end():all_ms[1].start()].strip()
        if len(first_between.split()) > 12:
            return True
    return False


def _strip_leading_range_tokens(text: str) -> str:
    return re.sub(r"^\s*[-—–:|•*]+\s*", "", text).strip()


def _apply_existing_context(
    segments: list[TimestampSegment],
    existing_segments: list[TimestampSegment] | None,
) -> list[TimestampSegment]:
    if not existing_segments:
        return segments
    existing_text: dict[int, str] = {}
    existing_note: dict[int, str] = {}
    for seg in existing_segments:
        if seg.kind == "narration":
            if seg.text and seg.part_number not in existing_text:
                existing_text[seg.part_number] = seg.text
            if seg.editor_note and seg.part_number not in existing_note:
                existing_note[seg.part_number] = seg.editor_note
    for seg in segments:
        if seg.kind == "narration":
            if not seg.text and seg.part_number in existing_text:
                seg.text = existing_text[seg.part_number]
            if not seg.editor_note and seg.part_number in existing_note:
                seg.editor_note = existing_note[seg.part_number]
    return segments


def _parse_fenced_blocks(text: str) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    for m in re.finditer(r"```([a-zA-Z0-9_-]*)\s*\n(.*?)```", text, re.S):
        lang = m.group(1).strip().lower()
        body = m.group(2).strip()
        if body:
            blocks.append((lang, body))
    return blocks


def _collect_json_dicts(obj) -> list[dict]:
    found: list[dict] = []
    if isinstance(obj, list):
        for item in obj:
            found.extend(_collect_json_dicts(item))
    elif isinstance(obj, dict):
        keys_l = {str(k).lower(): k for k in obj.keys()}
        has_start = any(k in keys_l for k in ("start", "start_time", "starttime", "from", "mulai", "awal", "begin", "in", "time_start"))
        has_end = any(k in keys_l for k in ("end", "end_time", "endtime", "to", "selesai", "akhir", "stop", "out", "time_end"))
        has_range = any(k in keys_l for k in ("timestamp", "timestamps", "range", "time_range", "waktu", "interval"))
        if (has_start and has_end) or has_range:
            found.append(obj)
        else:
            for v in obj.values():
                found.extend(_collect_json_dicts(v))
    return found


def _parse_json_or_jsonl(text: str) -> list[TimestampSegment] | None:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    items: list[dict] = []
    try:
        loaded = json.loads(stripped)
        items = _collect_json_dicts(loaded)
    except Exception:
        # Try JSONL line by line
        for line in stripped.splitlines():
            ln = line.strip()
            if not ln or ln[0] not in "{[":
                continue
            try:
                items.extend(_collect_json_dicts(json.loads(ln)))
            except Exception:
                pass
    if not items:
        return None

    segments: list[TimestampSegment] = []
    nar_counter = 0
    last_part = 1
    for idx, raw_item in enumerate(items, start=1):
        d = {str(k).lower(): v for k, v in raw_item.items()}
        start_val = next((d[k] for k in ("start", "start_time", "starttime", "from", "mulai", "awal", "begin", "in", "time_start") if k in d), None)
        end_val = next((d[k] for k in ("end", "end_time", "endtime", "to", "selesai", "akhir", "stop", "out", "time_end") if k in d), None)
        start_ts = ""
        end_ts = ""
        if start_val is not None and end_val is not None:
            start_ts = normalize_timestamp(start_val, allow_dot=True, allow_numeric=True) or str(start_val)
            end_ts = normalize_timestamp(end_val, allow_dot=True, allow_numeric=True) or str(end_val)
        else:
            rng_val = next((d[k] for k in ("timestamp", "timestamps", "range", "time_range", "waktu", "interval") if k in d), "")
            rm = RANGE_RE.search(str(rng_val)) or DOT_RANGE_RE.search(str(rng_val))
            if rm:
                allow_dot = "." in rm.group(1) and ":" not in rm.group(1)
                start_ts = normalize_timestamp(rm.group(1), allow_dot=allow_dot) or rm.group(1)
                end_ts = normalize_timestamp(rm.group(2), allow_dot=allow_dot) or rm.group(2)
        if not start_ts and not end_ts:
            continue

        note = str(next((d[k] for k in ("editor_note", "note", "catatan", "visual_note", "keterangan") if k in d and d[k]), "") or "").strip()
        body = str(next((d[k] for k in ("text", "narration", "narasi", "script", "content", "dialog") if k in d and d[k]), "") or "").strip()
        mode_raw = str(next((d[k] for k in ("cut_mode", "mode", "type", "kind") if k in d and d[k]), "") or "").lower()
        stem_raw = str(next((d[k] for k in ("file_stem", "stem", "part", "part_number", "id", "no") if k in d and d[k]), "") or "")

        is_visual = any(tok in mode_raw for tok in ("visual", "full", "utuh")) or ("visual" in stem_raw.lower())
        kind = "visual_gap" if is_visual else "narration"
        cut_mode = "full" if is_visual else "310"

        pnum = None
        if isinstance(raw_item.get("part_number"), int):
            pnum = raw_item["part_number"]
        else:
            sm = PART_STEM_RE.search(stem_raw)
            if sm:
                pnum = int(sm.group(1))
            elif stem_raw.isdigit():
                pnum = int(stem_raw)

        if pnum is None:
            if kind == "visual_gap":
                pnum = last_part
            else:
                nar_counter += 1
                pnum = nar_counter
                last_part = pnum
        elif kind == "narration":
            nar_counter = max(nar_counter, pnum)
            last_part = pnum

        segments.append(
            TimestampSegment(
                part_number=pnum,
                kind=kind,
                cut_mode=cut_mode,
                start=start_ts,
                end=end_ts,
                enabled=bool(d.get("enabled", True)),
                text=body,
                editor_note=note,
                source_line=idx,
            )
        )
    return segments or None


def _parse_srt_vtt(text: str) -> list[TimestampSegment] | None:
    cue_re = re.compile(
        rf"^\s*({COLON_TS_BODY})\s*-->\s*({COLON_TS_BODY})(?:\s+.*)?$"
    )
    lines = text.splitlines()
    if not any(cue_re.match(ln) for ln in lines):
        return None

    segments: list[TimestampSegment] = []
    i = 0
    n = len(lines)
    while i < n:
        m = cue_re.match(lines[i])
        if not m:
            i += 1
            continue
        start_ts = normalize_timestamp(m.group(1)) or m.group(1)
        end_ts = normalize_timestamp(m.group(6)) or m.group(6)
        cue_line = i + 1
        i += 1
        caption_lines: list[str] = []
        while i < n and lines[i].strip():
            if cue_re.match(lines[i]):
                break
            caption_lines.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
            i += 1
        caption = " ".join(c for c in caption_lines if c).strip()
        is_vis = bool(VISUAL_TAG_RE.search(caption))
        segments.append(
            TimestampSegment(
                part_number=len(segments) + 1,
                kind="visual_gap" if is_vis else "narration",
                cut_mode="full" if is_vis else "310",
                start=start_ts,
                end=end_ts,
                enabled=True,
                text="" if is_vis else caption,
                editor_note=caption if is_vis else "",
                source_line=cue_line,
            )
        )
    return segments or None


def _parse_ass_ssa(text: str) -> list[TimestampSegment] | None:
    if "Dialogue:" not in text:
        return None
    segments: list[TimestampSegment] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if not line.lstrip().startswith("Dialogue:"):
            continue
        payload = line.split(":", 1)[1].strip()
        parts = payload.split(",", 9)
        if len(parts) < 10:
            continue
        start_ts = normalize_timestamp(parts[1].strip())
        end_ts = normalize_timestamp(parts[2].strip())
        if not start_ts or not end_ts:
            continue
        body = re.sub(r"\{[^}]*\}", "", parts[9])
        body = body.replace("\\N", " ").replace("\\n", " ").strip()
        segments.append(
            TimestampSegment(
                part_number=len(segments) + 1,
                kind="narration",
                cut_mode="310",
                start=start_ts,
                end=end_ts,
                enabled=True,
                text=body,
                editor_note="",
                source_line=idx,
            )
        )
    return segments or None


def _parse_sbv(text: str) -> list[TimestampSegment] | None:
    sbv_re = re.compile(rf"^\s*({COLON_TS_BODY})\s*,\s*({COLON_TS_BODY})\s*$")
    lines = text.splitlines()
    if not any(sbv_re.match(ln) for ln in lines):
        return None
    segments: list[TimestampSegment] = []
    i = 0
    n = len(lines)
    while i < n:
        m = sbv_re.match(lines[i])
        if not m:
            i += 1
            continue
        start_ts = normalize_timestamp(m.group(1)) or m.group(1)
        end_ts = normalize_timestamp(m.group(6)) or m.group(6)
        cue_line = i + 1
        i += 1
        cap = []
        while i < n and lines[i].strip() and not sbv_re.match(lines[i]):
            cap.append(lines[i].strip())
            i += 1
        segments.append(
            TimestampSegment(
                part_number=len(segments) + 1,
                kind="narration",
                cut_mode="310",
                start=start_ts,
                end=end_ts,
                enabled=True,
                text=" ".join(cap).strip(),
                source_line=cue_line,
            )
        )
    return segments or None


def _parse_lrc(text: str) -> list[TimestampSegment] | None:
    lrc_re = re.compile(r"^\s*\[(\d{1,3}:\d{2}(?:[.,]\d+)?)\]\s*(.*)$")
    cues: list[tuple[int, str, str]] = []
    for idx, ln in enumerate(text.splitlines(), start=1):
        s = ln.strip()
        if not s:
            continue
        # Never confuse recap scripts (`[00:28] narasi... [03:20]`) with LRC lyrics
        if len(list(TIMESTAMP_RE.finditer(s))) >= 2:
            return None
        m = lrc_re.match(s)
        if m and not re.fullmatch(r"(?:ti|ar|al|by|offset)\s*:.*", m.group(1), re.IGNORECASE):
            ts = normalize_timestamp(m.group(1))
            if ts:
                cues.append((idx, ts, m.group(2).strip()))
    if len(cues) < 2:
        return None
    segments: list[TimestampSegment] = []
    for i in range(len(cues) - 1):
        line_no, start_ts, body = cues[i]
        end_ts = cues[i + 1][1]
        if start_ts == end_ts:
            continue
        segments.append(
            TimestampSegment(
                part_number=len(segments) + 1,
                kind="narration",
                cut_mode="310",
                start=start_ts,
                end=end_ts,
                enabled=True,
                text=body,
                source_line=line_no,
            )
        )
    return segments or None


def _parse_yaml_or_kv_blocks(text: str) -> list[TimestampSegment] | None:
    start_key_re = re.compile(r"^\s*(?:-\s*)?(?:start|start_time|mulai|awal|dari|from|in)\s*[:=]\s*(.+)$", re.IGNORECASE)
    end_key_re = re.compile(r"^\s*(?:-\s*)?(?:end|end_time|selesai|akhir|sampai|hingga|to|out)\s*[:=]\s*(.+)$", re.IGNORECASE)
    note_key_re = re.compile(r"^\s*(?:-\s*)?(?:note|catatan|editor_note|keterangan|visual|mode)\s*[:=]\s*(.+)$", re.IGNORECASE)
    text_key_re = re.compile(r"^\s*(?:-\s*)?(?:text|narration|narasi|script|isi)\s*[:=]\s*(.+)$", re.IGNORECASE)

    blocks: list[dict] = []
    cur: dict = {}
    for idx, raw_ln in enumerate(text.splitlines(), start=1):
        ln = _strip_md_wrappers(raw_ln)
        sm = start_key_re.match(ln)
        em = end_key_re.match(ln)
        nm = note_key_re.match(ln)
        tm = text_key_re.match(ln)
        if sm:
            if "start" in cur and "end" in cur:
                blocks.append(cur)
                cur = {}
            val = normalize_timestamp(sm.group(1), allow_dot=True)
            if val:
                cur["start"] = val
                cur["line"] = idx
        elif em:
            val = normalize_timestamp(em.group(1), allow_dot=True)
            if val:
                cur["end"] = val
                cur.setdefault("line", idx)
        elif nm:
            cur["note"] = (cur.get("note", "") + " " + nm.group(1).strip()).strip()
        elif tm:
            cur["text"] = tm.group(1).strip()
        elif not ln.strip() and "start" in cur and "end" in cur:
            blocks.append(cur)
            cur = {}
    if "start" in cur and "end" in cur:
        blocks.append(cur)

    if not blocks:
        return None

    segments: list[TimestampSegment] = []
    for b in blocks:
        note = b.get("note", "")
        is_vis = bool(VISUAL_TAG_RE.search(note))
        segments.append(
            TimestampSegment(
                part_number=len(segments) + 1,
                kind="visual_gap" if is_vis else "narration",
                cut_mode="full" if is_vis else "310",
                start=b["start"],
                end=b["end"],
                enabled=True,
                text=b.get("text", ""),
                editor_note=note,
                source_line=b.get("line", 0),
            )
        )
    return segments or None


def _parse_range_lines(text: str) -> list[TimestampSegment]:
    parsed: list[TimestampSegment] = []
    narration_counter = 0
    last_part_num = 1

    for line_idx, raw_line in enumerate(text.splitlines(), start=1):
        line = _strip_md_wrappers(raw_line)
        if not line or line.startswith("#"):
            continue
        if re.fullmatch(r"[\|\s:\-]+", line):
            continue

        # 1) Canonical manifest format: STEM | MODE | START - END | NOTE
        if "|" in line and not line.startswith("|"):
            cols = [c.strip() for c in line.split("|")]
            if len(cols) >= 3:
                rm = RANGE_RE.search(cols[2]) or DOT_RANGE_RE.search(cols[2])
                if rm:
                    allow_dot = "." in rm.group(1) and ":" not in rm.group(1)
                    stem_m = PART_STEM_RE.search(cols[0])
                    if stem_m:
                        pnum = int(stem_m.group(1))
                        is_vis = bool(stem_m.group(2))
                    else:
                        narration_counter += 1
                        pnum = narration_counter
                        is_vis = False
                    mode_col = cols[1].lower()
                    if "full" in mode_col or "utuh" in mode_col or "visual" in mode_col:
                        cut_mode = "full"
                        kind = "visual_gap" if (is_vis or "visual" in mode_col) else "narration"
                    else:
                        cut_mode = "310"
                        kind = "visual_gap" if is_vis else "narration"
                    if kind == "narration":
                        narration_counter = max(narration_counter, pnum)
                        last_part_num = pnum
                    start_ts = normalize_timestamp(rm.group(1), allow_dot=allow_dot) or rm.group(1)
                    end_ts = normalize_timestamp(rm.group(2), allow_dot=allow_dot) or rm.group(2)
                    note = cols[3] if len(cols) >= 4 else ""
                    parsed.append(
                        TimestampSegment(
                            part_number=pnum,
                            kind=kind,
                            cut_mode=cut_mode,
                            start=start_ts,
                            end=end_ts,
                            enabled=True,
                            text="",
                            editor_note=note,
                            source_line=line_idx,
                        )
                    )
                    continue

        # 2) Pipe-delimited / Markdown table / CSV row
        if "|" in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            joined = " ".join(cells)
            rm = RANGE_RE.search(joined) or DOT_RANGE_RE.search(joined)
            if not rm:
                ts_cells = []
                for i, c in enumerate(cells):
                    c_val = re.sub(r"^[a-zA-Z_]+\s*=\s*", "", c).strip()
                    nt = normalize_timestamp(c_val, allow_dot=True)
                    ts_cells.append((i, nt))
                valid_ts = [(i, t) for i, t in ts_cells if t is not None]
                if len(valid_ts) >= 2:
                    start_ts = valid_ts[0][1]
                    end_ts = valid_ts[1][1]
                    used_idxs = {valid_ts[0][0], valid_ts[1][0]}
                    note_cells = [
                        c for i, c in enumerate(cells)
                        if i not in used_idxs and not re.fullmatch(r"\d+", c)
                    ]
                    raw_meta = " ".join(note_cells)
                else:
                    continue
            else:
                allow_dot = "." in rm.group(1) and ":" not in rm.group(1)
                start_ts = normalize_timestamp(rm.group(1), allow_dot=allow_dot) or rm.group(1)
                end_ts = normalize_timestamp(rm.group(2), allow_dot=allow_dot) or rm.group(2)
                raw_meta = (joined[:rm.start()] + " " + joined[rm.end():]).strip()
        else:
            # 3) General AI / prose line with range
            rm = RANGE_RE.search(line)
            allow_dot = False
            if not rm:
                rm = DOT_RANGE_RE.search(line)
                allow_dot = True
            if not rm:
                continue
            start_ts = normalize_timestamp(rm.group(1), allow_dot=allow_dot) or rm.group(1)
            end_ts = normalize_timestamp(rm.group(2), allow_dot=allow_dot) or rm.group(2)
            raw_meta = (line[:rm.start()] + " " + line[rm.end():]).strip()

        stem_m = PART_STEM_RE.search(raw_meta)
        is_visual_tag = bool(
            re.search(r"\[?\b(?:VISUAL|UTUH|FULL|VISUAL_GAP)\b\]?", raw_meta, re.IGNORECASE)
            or (stem_m and stem_m.group(2))
        )

        if stem_m:
            pnum = int(stem_m.group(1))
            if not is_visual_tag:
                narration_counter = max(narration_counter, pnum)
                last_part_num = pnum
        elif is_visual_tag:
            pnum = last_part_num
        else:
            narration_counter += 1
            pnum = narration_counter
            last_part_num = pnum

        note_clean = re.sub(r"\[?\b(?:VISUAL|UTUH|FULL|3/10|310|VISUAL_GAP)\b\]?", "", raw_meta, flags=re.IGNORECASE)
        note_clean = PART_STEM_RE.sub("", note_clean)
        note_clean = re.sub(r"^\s*(?:Bagian|Part|Segmen|Clip|Scene)?\s*\d+\s*[:.)-]?\s*", "", note_clean, flags=re.IGNORECASE)
        note_clean = _strip_leading_range_tokens(note_clean)

        kind = "visual_gap" if is_visual_tag else "narration"
        cut_mode = "full" if is_visual_tag else "310"
        parsed.append(
            TimestampSegment(
                part_number=pnum,
                kind=kind,
                cut_mode=cut_mode,
                start=start_ts,
                end=end_ts,
                enabled=True,
                text="",
                editor_note=note_clean,
                source_line=line_idx,
            )
        )

    return parsed


def _parse_chapter_list(text: str) -> list[TimestampSegment] | None:
    """Pair sequential single-timestamp chapter lines (e.g. `00:28 Intro\\n03:20 Scene 2`)."""
    chapters: list[tuple[int, str, str]] = []
    for idx, raw_ln in enumerate(text.splitlines(), start=1):
        ln = _strip_md_wrappers(raw_ln)
        if not ln:
            continue
        m = SINGLE_TS_RE.search(ln)
        if not m:
            continue
        ts = normalize_timestamp(m.group(1))
        if not ts:
            continue
        label = (ln[:m.start()] + " " + ln[m.end():]).strip()
        label = _strip_leading_range_tokens(re.sub(r"^\d+\.\s*", "", label))
        chapters.append((idx, ts, label))

    if len(chapters) < 2:
        return None

    segments: list[TimestampSegment] = []
    for i in range(len(chapters) - 1):
        line_no, start_ts, label = chapters[i]
        end_ts = chapters[i + 1][1]
        if start_ts == end_ts:
            continue
        is_vis = bool(VISUAL_TAG_RE.search(label))
        segments.append(
            TimestampSegment(
                part_number=len(segments) + 1,
                kind="visual_gap" if is_vis else "narration",
                cut_mode="full" if is_vis else "310",
                start=start_ts,
                end=end_ts,
                enabled=True,
                text="",
                editor_note=label,
                source_line=line_no,
            )
        )
    return segments or None


def extract_timestamps_auto(
    raw_text: str,
    source_format: str = "",
    existing_segments: list[TimestampSegment] | None = None,
    include_visual_gaps: bool = True,
) -> ExtractionResult:
    """Auto-detect and extract timestamps from ANY file format or AI output format."""
    text = str(raw_text or "").strip()
    if not text:
        return ExtractionResult([], "", source_format or "KOSONG", [])

    # 1. Unwrap Markdown fenced code blocks if present (e.g. Claude/GPT responses)
    fenced = _parse_fenced_blocks(text)
    if fenced:
        for lang, block_body in fenced:
            res = extract_timestamps_auto(
                block_body,
                source_format=lang.upper() or source_format,
                existing_segments=existing_segments,
                include_visual_gaps=include_visual_gaps,
            )
            if res.segments:
                return res

    # 2. JSON / JSONL
    json_segs = _parse_json_or_jsonl(text)
    if json_segs:
        segs = _apply_existing_context(json_segs, existing_segments)
        if include_visual_gaps and not any(s.kind == "visual_gap" for s in segs):
            segs = _attach_visual_gaps(segs, require_visual_cue=True)
        return ExtractionResult(segs, "", source_format or "JSON", [])

    # 3. Subtitles: SRT/VTT, ASS/SSA, SBV (and LRC only when not a recap script)
    for fmt_name, fn in (("SRT/VTT", _parse_srt_vtt), ("ASS/SSA", _parse_ass_ssa), ("SBV", _parse_sbv)):
        sub_segs = fn(text)
        if sub_segs:
            segs = _apply_existing_context(sub_segs, existing_segments)
            if include_visual_gaps and not any(s.kind == "visual_gap" for s in segs):
                segs = _attach_visual_gaps(segs, require_visual_cue=True)
            return ExtractionResult(segs, "", fmt_name, [])

    # 4. Full recap script ([START] narasi... [END])
    if _looks_like_full_recap_script(text):
        segs, outro = extract_from_script(text, include_visual_gaps=include_visual_gaps)
        return ExtractionResult(segs, outro, source_format or "SKRIP RECAP", [])

    # 4b. LRC lyric timestamps
    lrc_segs = _parse_lrc(text)
    if lrc_segs:
        segs = _apply_existing_context(lrc_segs, existing_segments)
        return ExtractionResult(segs, "", "LRC", [])

    # 5. Range lines (manifest, tables, CSV/Excel pipes, AI prose, bold/dot/natural-lang)
    range_segs = _parse_range_lines(text)
    if range_segs:
        segs = _apply_existing_context(range_segs, existing_segments)
        if include_visual_gaps and not any(s.kind == "visual_gap" for s in segs):
            segs = _attach_visual_gaps(segs, require_visual_cue=True)
        return ExtractionResult(segs, "", source_format or "RENTANG AI/TABEL", [])

    # 6. YAML / Key-Value multi-line blocks (`Start: ...` / `End: ...`)
    kv_segs = _parse_yaml_or_kv_blocks(text)
    if kv_segs:
        segs = _apply_existing_context(kv_segs, existing_segments)
        if include_visual_gaps and not any(s.kind == "visual_gap" for s in segs):
            segs = _attach_visual_gaps(segs, require_visual_cue=True)
        return ExtractionResult(segs, "", source_format or "YAML/KEY-VALUE", [])

    # 7. Sequential single-timestamp chapter list
    chap_segs = _parse_chapter_list(text)
    if chap_segs:
        segs = _apply_existing_context(chap_segs, existing_segments)
        return ExtractionResult(segs, "", source_format or "CHAPTER LIST", ["Diekstrak berurutan dari daftar chapter tunggal."])

    # 8. Fallback to script extractor (catches single incomplete bracket timestamp for repair)
    segs, outro = extract_from_script(text, include_visual_gaps=include_visual_gaps)
    return ExtractionResult(segs, outro, source_format or "TEKS", [])


def extract_from_claude_gpt_text(
    raw_text: str,
    existing_segments: list[TimestampSegment] | None = None,
    include_visual_gaps: bool = True,
) -> list[TimestampSegment]:
    """Backward-compatible wrapper delegating to extract_timestamps_auto."""
    return extract_timestamps_auto(
        raw_text=raw_text,
        existing_segments=existing_segments,
        include_visual_gaps=include_visual_gaps,
    ).segments


def validate_segments(
    segments: list[TimestampSegment],
    video_duration_sec: float | None = None,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
) -> ValidationResult:
    """Validate extracted/edited timestamp segments against format, order, overlap, and bounds."""
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    enabled_items = [(idx, seg) for idx, seg in enumerate(segments) if seg.enabled]
    if not enabled_items:
        errors.append(
            ValidationIssue(
                severity="error",
                segment_index=-1,
                part_label="GLOBAL",
                code="NO_SEGMENTS",
                message="Belum ada segmen timestamp yang aktif.",
            )
        )
        return ValidationResult(False, errors, warnings, "Tidak ada segmen aktif.")

    if video_duration_sec is None:
        warnings.append(
            ValidationIssue(
                severity="warning",
                segment_index=-1,
                part_label="GLOBAL",
                code="NO_VIDEO_DURATION",
                message="Durasi video belum terbaca (ffprobe tidak tersedia atau video belum dipilih); batas akhir durasi tidak dicek.",
            )
        )

    prev_end: float | None = None
    prev_label = ""
    visual_parts = {seg.part_number for _, seg in enabled_items if seg.kind == "visual_gap"}
    enabled_narrations = [(idx, seg) for idx, seg in enabled_items if seg.kind == "narration"]
    last_narration_idx = enabled_narrations[-1][0] if enabled_narrations else -1

    for idx, seg in enabled_items:
        s_sec = seg.start_seconds
        e_sec = seg.end_seconds

        if s_sec is None or e_sec is None:
            errors.append(
                ValidationIssue(
                    severity="error",
                    segment_index=idx,
                    part_label=seg.label,
                    code="INVALID_FORMAT",
                    message=f"{seg.label}: format timestamp tidak valid (Start='{seg.start}', End='{seg.end}'). Gunakan MM:SS atau HH:MM:SS.",
                )
            )
            continue

        if s_sec >= e_sec:
            errors.append(
                ValidationIssue(
                    severity="error",
                    segment_index=idx,
                    part_label=seg.label,
                    code="START_GE_END",
                    message=f"{seg.label}: Start ({seg.start}) harus lebih kecil dari End ({seg.end}).",
                )
            )

        if video_duration_sec is not None and e_sec > video_duration_sec + 1.0:
            errors.append(
                ValidationIssue(
                    severity="error",
                    segment_index=idx,
                    part_label=seg.label,
                    code="EXCEEDS_VIDEO",
                    message=f"{seg.label}: End ({seg.end}) melebihi durasi video ({format_seconds(video_duration_sec)}).",
                )
            )

        if prev_end is not None and s_sec < prev_end - 1e-6:
            errors.append(
                ValidationIssue(
                    severity="error",
                    segment_index=idx,
                    part_label=seg.label,
                    code="OVERLAP",
                    message=f"{seg.label}: Start ({seg.start}) bertumpukan / mundur sebelum End {prev_label} ({format_seconds(prev_end)}).",
                )
            )

        dur = e_sec - s_sec
        if seg.kind == "narration" and dur < take_sec:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    segment_index=idx,
                    part_label=seg.label,
                    code="SHORT_SEGMENT",
                    message=f"{seg.label}: durasi sumber ({dur:.1f}s) lebih pendek dari nilai Take ({take_sec:.0f}s).",
                )
            )
        elif seg.kind == "visual_gap" and dur < 2.0:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    segment_index=idx,
                    part_label=seg.label,
                    code="SHORT_SEGMENT",
                    message=f"{seg.label}: klip visual/dialog sangat pendek ({dur:.1f}s).",
                )
            )

        if seg.kind == "visual_gap" and dur > 120.0:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    segment_index=idx,
                    part_label=seg.label,
                    code="LONG_VISUAL_GAP",
                    message=f"{seg.label}: celah visual/dialog berdurasi {dur:.0f}s ({seg.start} -> {seg.end}); cek apakah perlu dipangkas.",
                )
            )

        if seg.kind == "narration" and seg.cut_mode == "310" and seg.word_count > 0:
            est_clip = seg.estimated_clip_seconds(take_sec=take_sec, skip_sec=skip_sec)
            est_vo = seg.estimated_vo_seconds()
            if est_clip < est_vo * 0.75:
                warnings.append(
                    ValidationIssue(
                        severity="warning",
                        segment_index=idx,
                        part_label=seg.label,
                        code="VIDEO_SHORTER_THAN_VO",
                        message=f"{seg.label}: estimasi klip 3/10 (~{est_clip:.0f}s) lebih pendek dari estimasi VO (~{est_vo:.0f}s).",
                    )
                )

        if idx == last_narration_idx and seg.editor_note and seg.part_number not in visual_parts:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    segment_index=idx,
                    part_label=seg.label,
                    code="TAIL_NOTE_NO_END",
                    message=f"{seg.label}: memiliki catatan '{seg.editor_note}' setelah End ({seg.end}), namun tidak ada timestamp penutup berikutnya.",
                )
            )

        prev_end = e_sec
        prev_label = seg.label

    is_valid = len(errors) == 0
    narration_count = sum(1 for _, s in enabled_items if s.kind == "narration")
    visual_count = sum(1 for _, s in enabled_items if s.kind == "visual_gap")
    if is_valid:
        summary = (
            f"VALID — {len(enabled_items)} segmen aktif "
            f"({narration_count} narasi 3/10, {visual_count} klip visual/dialog UTUH), "
            f"{len(warnings)} peringatan."
        )
    else:
        summary = (
            f"TIDAK VALID — {len(errors)} error ditemukan pada {len(enabled_items)} segmen aktif. "
            f"Perbaiki timestamp sebelum memotong video."
        )
    return ValidationResult(is_valid=is_valid, errors=errors, warnings=warnings, summary=summary)


def auto_fix_segments(
    segments: list[TimestampSegment],
    video_duration_sec: float | None = None,
) -> list[TimestampSegment]:
    """Normalize valid timestamps, swap inverted start/end, clamp to video duration, and sort."""
    cleaned: list[TimestampSegment] = []
    for seg in segments:
        if not seg.start.strip() and not seg.end.strip() and not seg.text.strip():
            continue
        copy_seg = TimestampSegment.from_dict(seg.to_dict())
        s_sec = copy_seg.start_seconds
        e_sec = copy_seg.end_seconds

        if s_sec is not None and e_sec is not None:
            if s_sec > e_sec:
                s_sec, e_sec = e_sec, s_sec
            if video_duration_sec is not None and e_sec > video_duration_sec:
                e_sec = max(0.0, float(video_duration_sec))
            copy_seg.start = format_seconds(s_sec)
            copy_seg.end = format_seconds(e_sec)
        elif s_sec is not None:
            copy_seg.start = format_seconds(s_sec)
        elif e_sec is not None:
            if video_duration_sec is not None and e_sec > video_duration_sec:
                e_sec = max(0.0, float(video_duration_sec))
            copy_seg.end = format_seconds(e_sec)

        cleaned.append(copy_seg)

    def sort_key(item: tuple[int, TimestampSegment]):
        orig_idx, seg = item
        s_sec = seg.start_seconds
        kind_order = 0 if seg.kind == "narration" else 1
        return (
            0 if s_sec is not None else 1,
            s_sec if s_sec is not None else 1e12,
            seg.part_number,
            kind_order,
            orig_idx,
        )

    return [seg for _, seg in sorted(enumerate(cleaned), key=sort_key)]


def format_manifest_txt(segments: list[TimestampSegment]) -> str:
    """Serialize segments to human-editable manifest text."""
    lines = [
        "# Format: FILE_STEM | MODE (310/full) | HH:MM:SS - HH:MM:SS | CATATAN",
        "# Hapus atau beri awalan # untuk menonaktifkan baris.",
    ]
    for seg in segments:
        if not seg.enabled:
            continue
        note = seg.editor_note.replace("|", "/").strip()
        lines.append(f"{seg.file_stem} | {seg.cut_mode} | {seg.start} - {seg.end} | {note}")
    return "\n".join(lines) + "\n"


def parse_manifest_txt(
    text: str,
    existing_segments: list[TimestampSegment] | None = None,
) -> list[TimestampSegment]:
    """Parse edited manifest text back into TimestampSegment list, preserving narration text."""
    return extract_timestamps_auto(
        text,
        existing_segments=existing_segments,
        include_visual_gaps=False,
    ).segments


def export_segments_srt(segments: list[TimestampSegment]) -> str:
    """Export active segments as SubRip (.srt) subtitle/cue text."""
    def _srt_ts(sec: float) -> str:
        whole = int(sec)
        ms = int(round((sec - whole) * 1000))
        if ms >= 1000:
            whole += 1
            ms = 0
        h, rem = divmod(whole, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    blocks: list[str] = []
    idx = 1
    for seg in segments:
        if not seg.enabled:
            continue
        s_sec, e_sec = seg.start_seconds, seg.end_seconds
        if s_sec is None or e_sec is None:
            continue
        label = f"[{seg.file_stem}] " + (seg.editor_note or seg.text[:120] or seg.label)
        blocks.append(f"{idx}\n{_srt_ts(s_sec)} --> {_srt_ts(e_sec)}\n{label.strip()}\n")
        idx += 1
    return "\n".join(blocks)


def export_segments_csv(segments: list[TimestampSegment]) -> str:
    """Export segments to CSV text."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Aktif", "File_Stem", "Tipe", "Mode", "Start", "End", "Durasi_Detik", "Catatan_Editor", "Teks_Narasi"])
    for seg in segments:
        writer.writerow([
            "YA" if seg.enabled else "TIDAK",
            seg.file_stem,
            seg.kind,
            seg.cut_mode,
            seg.start,
            seg.end,
            f"{seg.duration_seconds:.2f}",
            seg.editor_note,
            seg.text,
        ])
    return buf.getvalue()


def save_manifest(
    project_dir: str | Path,
    segments: list[TimestampSegment],
    validation: ValidationResult,
    script_path: str = "",
    video_path: str = "",
    video_duration_sec: float | None = None,
    include_visual_gaps: bool = True,
    outro_text: str = "",
) -> tuple[Path, Path]:
    """Write timestamps_validated.json and timestamps_validated.txt into project_dir."""
    out_dir = Path(project_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "timestamps_validated.json"
    txt_path = out_dir / "timestamps_validated.txt"

    payload = {
        "schema_version": 1,
        "script_path": str(script_path or ""),
        "video_path": str(video_path or ""),
        "video_duration_sec": video_duration_sec,
        "include_visual_gaps": bool(include_visual_gaps),
        "is_valid": bool(validation.is_valid),
        "summary": validation.summary,
        "outro_text": outro_text,
        "errors": [asdict(e) for e in validation.errors],
        "warnings": [asdict(w) for w in validation.warnings],
        "segments": [s.to_dict() for s in segments],
    }
    write_json_atomic(json_path, payload)
    write_text_atomic(txt_path, format_manifest_txt(segments), encoding="utf-8")
    return json_path, txt_path


def load_manifest(manifest_path: str | Path) -> dict:
    """Load timestamps_validated.json and deserialize segments."""
    p = Path(manifest_path)
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Format manifest tidak valid di {p.name}.")
    raw_segs = data.get("segments", [])
    if not isinstance(raw_segs, list):
        raise ValueError(f"Daftar segmen manifest rusak di {p.name}.")
    data["segments"] = [TimestampSegment.from_dict(item) for item in raw_segs if isinstance(item, dict)]
    return data


def _probe_duration_local(video_path: str | Path) -> float | None:
    try:
        from core.video_cutter import probe_video_duration
        return probe_video_duration(video_path)
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JIMAT TIMESTAMP - Ekstraksi & Validasi Timestamp Universal")
    parser.add_argument("--input", "--assets", dest="input_dir", help="Folder input 01_INPUT (default: auto-detect)")
    parser.add_argument("--script", help="Path file skrip/timestamp (semua format)")
    parser.add_argument("--video", help="Path file video (.mp4)")
    parser.add_argument("--output-dir", help="Folder project CapCut target")
    parser.add_argument("--no-visual-gaps", action="store_true", help="Jangan ekstrak celah catatan editor")
    parser.add_argument("--auto-fix", action="store_true", help="Jalankan auto-perbaikan format/urutan")
    parser.add_argument("--interactive-repair", action="store_true", help="Buka Notepad jika ada error untuk diperbaiki")
    parser.add_argument("--dry-run", action="store_true", help="Simulasi tanpa menulis file output")
    args = parser.parse_args(argv)

    input_dir = Path(args.input_dir) if args.input_dir else get_shared_assets_dir()
    scripts = [Path(args.script)] if args.script else list_script_files(input_dir)
    videos = [Path(args.video)] if args.video else list_video_files(input_dir)

    if not scripts or not scripts[0].exists():
        print(f"[ERROR] File skrip/timestamp tidak ditemukan di folder 01_INPUT: {input_dir}")
        return 1

    script_path = scripts[0]
    video_path = videos[0] if videos and videos[0].exists() else None
    project_dir = Path(args.output_dir) if args.output_dir else get_default_capcut_root(video_path)

    raw_text, file_fmt = load_script_with_format(script_path)
    include_gaps = not args.no_visual_gaps
    ext_res = extract_timestamps_auto(raw_text, source_format=file_fmt, include_visual_gaps=include_gaps)
    segments = ext_res.segments
    outro_text = ext_res.outro_text
    video_dur = _probe_duration_local(video_path) if video_path else None

    if args.auto_fix:
        segments = auto_fix_segments(segments, video_duration_sec=video_dur)

    result = validate_segments(segments, video_duration_sec=video_dur)

    def _print_report(res: ValidationResult):
        print(f"[SCRIPT] {script_path} (Format: {ext_res.detected_format})")
        print(f"[VIDEO]  {video_path if video_path else 'Tidak ditemukan'}")
        if video_dur is not None:
            print(f"[DURASI] {format_seconds(video_dur)} ({video_dur:.1f}s)")
        print(f"[STATUS] {res.summary}")
        if res.errors:
            print("\n[ERROR]")
            for err in res.errors:
                print(f"  - {err.message}")
        if res.warnings:
            print("\n[PERINGATAN]")
            for warn in res.warnings:
                print(f"  - {warn.message}")

    _print_report(result)

    if args.dry_run:
        nar_count = sum(1 for s in segments if s.enabled and s.kind == "narration")
        vis_count = sum(1 for s in segments if s.enabled and s.kind == "visual_gap")
        print(f"\n[DRY-RUN] Total segmen: {len(segments)} ({nar_count} narasi 3/10, {vis_count} visual/dialog UTUH)")
        print(f"[DRY-RUN] Target manifest: {project_dir / 'timestamps_validated.json'}")
        return 0 if result.is_valid else 2

    json_path, txt_path = save_manifest(
        project_dir=project_dir,
        segments=segments,
        validation=result,
        script_path=str(script_path),
        video_path=str(video_path or ""),
        video_duration_sec=video_dur,
        include_visual_gaps=include_gaps,
        outro_text=outro_text,
    )

    if args.interactive_repair:
        while not result.is_valid:
            print(f"\nMembuka {txt_path} untuk perbaikan manual...")
            print("Simpan dan tutup Notepad setelah memperbaiki timestamp, atau tekan Ctrl+C untuk batal.")
            try:
                subprocess.run(["notepad.exe", str(txt_path)], check=False)
            except Exception as exc:
                print(f"[ERROR] Gagal membuka Notepad: {exc}")
                break
            edited_txt = txt_path.read_text(encoding="utf-8-sig")
            segments = parse_manifest_txt(edited_txt, existing_segments=segments)
            result = validate_segments(segments, video_duration_sec=video_dur)
            json_path, txt_path = save_manifest(
                project_dir=project_dir,
                segments=segments,
                validation=result,
                script_path=str(script_path),
                video_path=str(video_path or ""),
                video_duration_sec=video_dur,
                include_visual_gaps=include_gaps,
                outro_text=outro_text,
            )
            print("\n--- VALIDASI ULANG ---")
            _print_report(result)

    print(f"\n[SAVED] {json_path}")
    print(f"[SAVED] {txt_path}")
    return 0 if result.is_valid else 2


if __name__ == "__main__":
    raise SystemExit(main())
