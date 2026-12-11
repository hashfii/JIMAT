import json
import os
from pathlib import Path
import re

from core.pause_parser import PAUSE_RE

APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GLOSSARY_PATH = APP_ROOT / ".jimat_glossary.json"

_ONES = (
    "",
    "satu",
    "dua",
    "tiga",
    "empat",
    "lima",
    "enam",
    "tujuh",
    "delapan",
    "sembilan",
)

_DIGIT_WORDS = (
    "nol",
    "satu",
    "dua",
    "tiga",
    "empat",
    "lima",
    "enam",
    "tujuh",
    "delapan",
    "sembilan",
)

_ABBREVIATIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<!\w)Prof\.(?!\w)", re.IGNORECASE), "profesor"),
    (re.compile(r"(?<!\w)Mrs\.(?!\w)", re.IGNORECASE), "misis"),
    (re.compile(r"(?<!\w)Mr\.(?!\w)", re.IGNORECASE), "mister"),
    (re.compile(r"(?<!\w)Ms\.(?!\w)", re.IGNORECASE), "mis"),
    (re.compile(r"(?<!\w)Dr\.(?!\w)", re.IGNORECASE), "dokter"),
    (re.compile(r"(?<!\w)vs\.?(?!\w)", re.IGNORECASE), "versus"),
    (re.compile(r"(?<!\w)yg(?!\w)", re.IGNORECASE), "yang"),
    (re.compile(r"(?<!\w)tdk(?!\w)", re.IGNORECASE), "tidak"),
    (re.compile(r"(?<!\w)gk(?!\w)", re.IGNORECASE), "tidak"),
    (re.compile(r"(?<!\w)dgn(?!\w)", re.IGNORECASE), "dengan"),
    (re.compile(r"(?<!\w)utk(?!\w)", re.IGNORECASE), "untuk"),
    (re.compile(r"(?<!\w)krn(?!\w)", re.IGNORECASE), "karena"),
    (re.compile(r"(?<!\w)sdh(?!\w)", re.IGNORECASE), "sudah"),
    (re.compile(r"(?<!\w)blm(?!\w)", re.IGNORECASE), "belum"),
    (re.compile(r"(?<!\w)dlm(?!\w)", re.IGNORECASE), "dalam"),
    (re.compile(r"(?<!\w)trs(?!\w)", re.IGNORECASE), "terus"),
]

_SCALE_WORDS = r"(?:ribu|juta|miliar|milyar|triliun)"
_RP_SCALE_RE = re.compile(
    rf"(?<!\w)(?:Rp|IDR)\.?\s*(\d+(?:[.,]\d+)?)\s+({_SCALE_WORDS})(?!\w)",
    re.IGNORECASE,
)
_RP_RE = re.compile(
    r"(?<!\w)(?:Rp|IDR)\.?\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?(?:\s*,-)?(?!\w)",
    re.IGNORECASE,
)
_USD_SCALE_RE = re.compile(
    rf"(?<!\w)(?:US)?\$\s*(\d+(?:[.,]\d+)?)\s+({_SCALE_WORDS})(?!\w)",
    re.IGNORECASE,
)
_USD_RE = re.compile(
    r"(?<!\w)(?:US)?\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?!\w)",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(
    r"(?<!\w)(\d{1,3}(?:\.\d{3})+|\d+)(?:([.,])(\d+))?\s*%"
)
_THOUSAND_DOT_DEC_RE = re.compile(r"(?<!\w)(\d{1,3}(?:\.\d{3})+)(?:,(\d+))?(?!\w)")
_DECIMAL_RE = re.compile(r"(?<!\w)(\d+)[.,](\d+)(?!\w)")
_INTEGER_RE = re.compile(r"(?<!\w)(\d+)(?!\w)")


def _int_to_indonesian_words(n: int) -> str:
    """Convert a non-negative integer (0..999_999_999_999) into Indonesian words."""
    if n < 0:
        return "minus " + _int_to_indonesian_words(-n)
    if n == 0:
        return "nol"
    if n < 10:
        return _ONES[n]
    if n == 10:
        return "sepuluh"
    if n == 11:
        return "sebelas"
    if n < 20:
        return f"{_ONES[n - 10]} belas"
    if n < 100:
        tens, rem = divmod(n, 10)
        base = f"{_ONES[tens]} puluh"
        return f"{base} {_int_to_indonesian_words(rem)}" if rem else base
    if n < 200:
        rem = n - 100
        return f"seratus {_int_to_indonesian_words(rem)}" if rem else "seratus"
    if n < 1000:
        hundreds, rem = divmod(n, 100)
        base = f"{_ONES[hundreds]} ratus"
        return f"{base} {_int_to_indonesian_words(rem)}" if rem else base
    if n < 2000:
        rem = n - 1000
        return f"seribu {_int_to_indonesian_words(rem)}" if rem else "seribu"
    if n < 1_000_000:
        thousands, rem = divmod(n, 1000)
        base = f"{_int_to_indonesian_words(thousands)} ribu"
        return f"{base} {_int_to_indonesian_words(rem)}" if rem else base
    if n < 1_000_000_000:
        millions, rem = divmod(n, 1_000_000)
        base = f"{_int_to_indonesian_words(millions)} juta"
        return f"{base} {_int_to_indonesian_words(rem)}" if rem else base
    if n <= 999_999_999_999:
        billions, rem = divmod(n, 1_000_000_000)
        base = f"{_int_to_indonesian_words(billions)} miliar"
        return f"{base} {_int_to_indonesian_words(rem)}" if rem else base
    return " ".join(_DIGIT_WORDS[int(ch)] for ch in str(n))


def _fraction_to_words(frac: str) -> str:
    return " ".join(_DIGIT_WORDS[int(ch)] for ch in frac)


def _number_token_to_words(token: str) -> str:
    if "," in token:
        whole_str, frac_str = token.split(",", 1)
        whole = int(whole_str.replace(".", "") or "0")
        return f"{_int_to_indonesian_words(whole)} koma {_fraction_to_words(frac_str)}"
    if "." in token:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", token):
            return _int_to_indonesian_words(int(token.replace(".", "")))
        whole_str, frac_str = token.split(".", 1)
        return f"{_int_to_indonesian_words(int(whole_str))} koma {_fraction_to_words(frac_str)}"
    return _int_to_indonesian_words(int(token))


def apply_glossary(text: str, glossary: dict[str, str] | None) -> str:
    """Apply case-insensitive word-boundary glossary replacements without corrupting neighbors."""
    if not text or not glossary:
        return text
    cleaned: dict[str, str] = {}
    for k, v in glossary.items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if ks and vs:
            cleaned[ks.lower()] = vs
    if not cleaned:
        return text

    keys_sorted = sorted(cleaned.keys(), key=len, reverse=True)
    pattern = re.compile(
        "|".join(rf"(?<!\w){re.escape(k)}(?!\w)" for k in keys_sorted),
        re.IGNORECASE,
    )
    return pattern.sub(lambda m: cleaned[m.group(0).lower()], text)


def _normalize_speech_segment(text: str, glossary: dict[str, str] | None = None) -> str:
    out = apply_glossary(text, glossary)

    def _rp_scale_sub(m: re.Match[str]) -> str:
        return f"{_number_token_to_words(m.group(1))} {m.group(2).lower()} rupiah"

    def _rp_sub(m: re.Match[str]) -> str:
        whole = int(m.group(1).replace(".", ""))
        frac = m.group(2)
        words = _int_to_indonesian_words(whole)
        if frac and int(frac) != 0:
            words = f"{words} koma {_fraction_to_words(frac)}"
        return f"{words} rupiah"

    def _usd_scale_sub(m: re.Match[str]) -> str:
        return f"{_number_token_to_words(m.group(1))} {m.group(2).lower()} dolar"

    def _usd_sub(m: re.Match[str]) -> str:
        whole = int(m.group(1).replace(",", ""))
        frac = m.group(2)
        words = _int_to_indonesian_words(whole)
        if frac and int(frac) != 0:
            words = f"{words} koma {_fraction_to_words(frac)}"
        return f"{words} dolar"

    def _pct_sub(m: re.Match[str]) -> str:
        raw_num = m.group(1)
        sep = m.group(2)
        frac = m.group(3)
        whole = int(raw_num.replace(".", ""))
        words = _int_to_indonesian_words(whole)
        if sep and frac:
            words = f"{words} koma {_fraction_to_words(frac)}"
        return f"{words} persen"

    out = _RP_SCALE_RE.sub(_rp_scale_sub, out)
    out = _RP_RE.sub(_rp_sub, out)
    out = _USD_SCALE_RE.sub(_usd_scale_sub, out)
    out = _USD_RE.sub(_usd_sub, out)
    out = _PERCENT_RE.sub(_pct_sub, out)

    for pat, rep in _ABBREVIATIONS:
        out = pat.sub(rep, out)

    def _thousand_dot_sub(m: re.Match[str]) -> str:
        whole = int(m.group(1).replace(".", ""))
        frac = m.group(2)
        words = _int_to_indonesian_words(whole)
        if frac:
            words = f"{words} koma {_fraction_to_words(frac)}"
        return words

    def _decimal_sub(m: re.Match[str]) -> str:
        whole = int(m.group(1))
        frac = m.group(2)
        return f"{_int_to_indonesian_words(whole)} koma {_fraction_to_words(frac)}"

    def _integer_token_to_words(tok: str) -> str:
        if len(tok) >= 2 and tok.startswith("0"):
            return " ".join(_DIGIT_WORDS[int(ch)] for ch in tok)
        return _int_to_indonesian_words(int(tok))

    out = _THOUSAND_DOT_DEC_RE.sub(_thousand_dot_sub, out)
    out = _DECIMAL_RE.sub(_decimal_sub, out)
    out = _INTEGER_RE.sub(lambda m: _integer_token_to_words(m.group(1)), out)
    return re.sub(r" {2,}", " ", out)


def normalize_indonesian_tts(text: str, glossary: dict[str, str] | None = None) -> str:
    """Normalize Indonesian narration text for TTS while keeping [PAUSE:x] markers intact."""
    raw = str(text or "")
    if not raw.strip():
        return ""

    parts: list[str] = []
    pos = 0
    for m in PAUSE_RE.finditer(raw):
        if m.start() > pos:
            seg = raw[pos:m.start()]
            if seg.strip():
                lead_ws = " " if seg[:1].isspace() else ""
                trail_ws = " " if seg[-1:].isspace() else ""
                norm = _normalize_speech_segment(seg.strip(), glossary=glossary)
                parts.append(f"{lead_ws}{norm}{trail_ws}")
            elif parts:
                parts.append(" ")
        parts.append(m.group(0))
        pos = m.end()

    if pos < len(raw):
        tail = raw[pos:]
        if tail.strip():
            lead_ws = " " if tail[:1].isspace() else ""
            trail_ws = " " if tail[-1:].isspace() else ""
            norm = _normalize_speech_segment(tail.strip(), glossary=glossary)
            parts.append(f"{lead_ws}{norm}{trail_ws}")

    return re.sub(r" {2,}", " ", "".join(parts)).strip()


def load_glossary(path: str | Path | None = None) -> dict[str, str]:
    """Load custom pronunciation glossary from JSON file."""
    target = Path(path) if path is not None else DEFAULT_GLOSSARY_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in data.items()
            if str(k).strip() and str(v).strip()
        }
    except Exception:
        return {}


def save_glossary(data: dict[str, str], path: str | Path | None = None) -> Path:
    """Atomically save custom pronunciation glossary to JSON file."""
    target = Path(path) if path is not None else DEFAULT_GLOSSARY_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    cleaned = {
        str(k).strip(): str(v).strip()
        for k, v in (data or {}).items()
        if str(k).strip() and str(v).strip()
    }
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target
