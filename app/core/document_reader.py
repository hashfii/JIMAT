import codecs
import csv
from html.parser import HTMLParser
import io
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib

SUPPORTED_DOCUMENT_EXTENSIONS: set[str] = {
    ".docx", ".docm", ".doc",
    ".odt", ".ods",
    ".xlsx", ".xlsm",
    ".csv", ".tsv",
    ".rtf",
    ".pdf",
    ".srt", ".vtt", ".ass", ".ssa", ".sbv", ".lrc",
    ".json", ".jsonl",
    ".yaml", ".yml",
    ".html", ".htm", ".xml",
    ".txt", ".md", ".markdown", ".log",
}

FILE_DIALOG_FILTER = (
    "Semua Format Didukung ("
    "*.docx *.docm *.doc *.odt *.ods *.xlsx *.xlsm *.csv *.tsv *.rtf *.pdf "
    "*.srt *.vtt *.ass *.ssa *.sbv *.lrc *.json *.jsonl *.yaml *.yml "
    "*.html *.htm *.xml *.txt *.md *.markdown *.log);;"
    "Dokumen Word & Office (*.docx *.docm *.doc *.odt *.rtf *.pdf);;"
    "Spreadsheet & Tabel (*.xlsx *.xlsm *.ods *.csv *.tsv);;"
    "Subtitle & Timestamp (*.srt *.vtt *.ass *.ssa *.sbv *.lrc);;"
    "Data Terstruktur (*.json *.jsonl *.yaml *.yml *.html *.xml);;"
    "Teks & Markdown (*.txt *.md *.markdown *.log);;"
    "Semua File (*.*)"
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_P = f"{{{_W_NS}}}p"
_W_T = f"{{{_W_NS}}}t"
_W_TAB = f"{{{_W_NS}}}tab"
_W_BR = f"{{{_W_NS}}}br"
_W_CR = f"{{{_W_NS}}}cr"
_W_TBL = f"{{{_W_NS}}}tbl"
_W_TR = f"{{{_W_NS}}}tr"
_W_TC = f"{{{_W_NS}}}tc"
_W_BODY = f"{{{_W_NS}}}body"


def read_plain_bytes(raw_bytes: bytes) -> str:
    """Decode raw bytes cleanly across UTF-8 BOM, UTF-16, UTF-8, CP1252, and Latin-1."""
    if not raw_bytes:
        return ""
    if raw_bytes.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return raw_bytes.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def read_plain_text(path: str | Path) -> str:
    return read_plain_bytes(Path(path).read_bytes())


def _extract_w_paragraph(p_elem: ET.Element) -> str:
    parts: list[str] = []
    for elem in p_elem.iter():
        if elem.tag == _W_T and elem.text:
            parts.append(elem.text)
        elif elem.tag == _W_TAB:
            parts.append("\t")
        elif elem.tag in (_W_BR, _W_CR):
            parts.append("\n")
    return "".join(parts)


def read_docx_text(path: str | Path) -> str:
    """Extract paragraphs AND tables in document order from .docx/.docm via stdlib."""
    docx_path = Path(path)
    with zipfile.ZipFile(docx_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))

    body = root.find(_W_BODY)
    container = body if body is not None else root
    lines: list[str] = []

    for child in container:
        if child.tag == _W_P:
            lines.append(_extract_w_paragraph(child))
        elif child.tag == _W_TBL:
            for tr in child.findall(_W_TR):
                cells: list[str] = []
                for tc in tr.findall(_W_TC):
                    cell_paras = [_extract_w_paragraph(p).strip() for p in tc.findall(_W_P)]
                    cell_txt = " ".join(cp for cp in cell_paras if cp).strip()
                    cells.append(cell_txt)
                if any(cells):
                    lines.append(" | ".join(cells))
        else:
            for p_elem in child.iter(_W_P):
                lines.append(_extract_w_paragraph(p_elem))

    return "\n".join(lines).strip()


def read_odt_ods_text(path: str | Path) -> str:
    """Extract text and tables from OpenDocument (.odt / .ods) via stdlib ZIP+XML."""
    with zipfile.ZipFile(Path(path), "r") as zf:
        if "content.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("content.xml"))

    lines: list[str] = []
    table_ns = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
    text_ns = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    office_ns = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"

    t_row = f"{{{table_ns}}}table-row"
    t_cell = f"{{{table_ns}}}table-cell"
    t_p = f"{{{text_ns}}}p"
    t_h = f"{{{text_ns}}}h"
    attr_time = f"{{{office_ns}}}time-value"
    attr_val = f"{{{office_ns}}}value"

    visited_p: set[int] = set()
    for elem in root.iter():
        if elem.tag == t_row:
            cells: list[str] = []
            for cell in elem.findall(t_cell):
                p_texts = []
                for p in cell.iter():
                    if p.tag in (t_p, t_h):
                        visited_p.add(id(p))
                        txt = "".join(p.itertext()).strip()
                        if txt:
                            p_texts.append(txt)
                cell_val = " ".join(p_texts).strip()
                if not cell_val:
                    cell_val = cell.attrib.get(attr_time) or cell.attrib.get(attr_val) or ""
                if cell_val:
                    cells.append(cell_val)
            if cells:
                lines.append(" | ".join(cells))
        elif elem.tag in (t_p, t_h) and id(elem) not in visited_p:
            txt = "".join(elem.itertext()).strip()
            if txt:
                lines.append(txt)

    return "\n".join(lines).strip()


def _format_excel_value(val) -> str:
    if val is None:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%H:%M:%S")
    if hasattr(val, "total_seconds"):
        total = max(0, int(round(val.total_seconds())))
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    return str(val).strip()


def read_xlsx_text(path: str | Path) -> str:
    """Extract spreadsheet rows from .xlsx/.xlsm (uses openpyxl if available, else pure stdlib)."""
    p = Path(path)
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        lines: list[str] = []
        try:
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    cells = [_format_excel_value(c) for c in row]
                    if any(cells):
                        lines.append(" | ".join(c for c in cells if c))
        finally:
            wb.close()
        return "\n".join(lines).strip()
    except Exception:
        pass

    # Pure stdlib fallback
    with zipfile.ZipFile(p, "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    shared_strings.append("".join(
                        t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"
                    ))

        sheet_names = sorted(
            n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n, re.IGNORECASE)
        )
        lines = []
        for sname in sheet_names:
            sroot = ET.fromstring(zf.read(sname))
            for row in sroot.iter():
                if not (row.tag.endswith("}row") or row.tag == "row"):
                    continue
                row_vals: list[str] = []
                for cell in row:
                    if not (cell.tag.endswith("}c") or cell.tag == "c"):
                        continue
                    ctype = cell.attrib.get("t", "")
                    val_txt = ""
                    if ctype == "inlineStr":
                        val_txt = "".join(
                            t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t"
                        )
                    else:
                        v_elem = None
                        for ch in cell:
                            if ch.tag.endswith("}v") or ch.tag == "v":
                                v_elem = ch
                                break
                        if v_elem is not None and v_elem.text is not None:
                            raw_v = v_elem.text.strip()
                            if ctype == "s" and raw_v.isdigit():
                                idx = int(raw_v)
                                val_txt = shared_strings[idx] if 0 <= idx < len(shared_strings) else raw_v
                            else:
                                val_txt = raw_v
                    if val_txt.strip():
                        row_vals.append(val_txt.strip())
                if row_vals:
                    lines.append(" | ".join(row_vals))
        return "\n".join(lines).strip()


def read_csv_tsv_text(path: str | Path) -> str:
    """Read CSV/TSV cleanly using stdlib csv Sniffer."""
    raw = read_plain_text(path)
    if not raw.strip():
        return ""
    sample = raw[:4096]
    delimiter = "\t" if str(path).lower().endswith(".tsv") else ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except Exception:
        if "\t" in sample and "," not in sample:
            delimiter = "\t"
        elif ";" in sample and "," not in sample:
            delimiter = ";"

    lines: list[str] = []
    reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
    for row in reader:
        cells = [c.strip() for c in row]
        if any(cells):
            lines.append(" | ".join(cells) if len(cells) > 1 else cells[0])
    return "\n".join(lines).strip()


def read_rtf_text(path_or_bytes: str | Path | bytes) -> str:
    """Pure-Python RTF text extractor supporting \\uN Unicode, \\'xx CP1252, and groups."""
    raw_bytes = path_or_bytes if isinstance(path_or_bytes, (bytes, bytearray)) else Path(path_or_bytes).read_bytes()
    text = raw_bytes.decode("latin-1", errors="ignore")

    skip_destinations = {
        "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
        "header", "footer", "headerl", "headerr", "headerf", "footerl",
        "footerr", "footerf", "footnote", "fldinst", "listtable",
        "listoverridetable", "revtbl", "rsidtbl", "xmlnstbl", "datastore",
        "themedata", "colorschememapping", "latentstyles",
    }

    stack: list[tuple[int, bool]] = []
    uc_skip = 1
    ignorable = False
    skip_chars = 0
    out: list[str] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if skip_chars > 0 and ch not in "{}\\":
            skip_chars -= 1
            i += 1
            continue

        if ch == "{":
            stack.append((uc_skip, ignorable))
            i += 1
        elif ch == "}":
            if stack:
                uc_skip, ignorable = stack.pop()
            skip_chars = 0
            i += 1
        elif ch == "\\":
            i += 1
            if i >= n:
                break
            nxt = text[i]
            if nxt in ("\\", "{", "}"):
                if not ignorable:
                    out.append(nxt)
                i += 1
            elif nxt == "*":
                ignorable = True
                i += 1
            elif nxt == "~":
                if not ignorable:
                    out.append(" ")
                i += 1
            elif nxt == "-":
                i += 1
            elif nxt == "_":
                if not ignorable:
                    out.append("-")
                i += 1
            elif nxt == "'":
                hex_part = text[i + 1:i + 3]
                if len(hex_part) == 2 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
                    if not ignorable:
                        out.append(bytes([int(hex_part, 16)]).decode("cp1252", errors="replace"))
                    i += 3
                else:
                    i += 1
            elif nxt in ("\r", "\n"):
                if not ignorable:
                    out.append("\n")
                i += 1
            else:
                m = re.match(r"([a-zA-Z]+)(-?\d+)? ?", text[i:])
                if not m:
                    i += 1
                    continue
                word = m.group(1)
                param = m.group(2)
                i += m.end()

                if word in skip_destinations:
                    ignorable = True
                elif word == "uc" and param is not None:
                    uc_skip = max(0, int(param))
                elif word == "u" and param is not None:
                    code = int(param)
                    if code < 0:
                        code += 65536
                    if not ignorable:
                        out.append(chr(code))
                    skip_chars = uc_skip
                elif not ignorable:
                    if word in ("par", "line"):
                        out.append("\n")
                    elif word == "tab":
                        out.append("\t")
                    elif word == "emdash":
                        out.append("—")
                    elif word == "endash":
                        out.append("–")
                    elif word in ("lquote", "rquote"):
                        out.append("'")
                    elif word in ("ldblquote", "rdblquote"):
                        out.append('"')
        elif ch in ("\r", "\n"):
            i += 1
        else:
            if not ignorable:
                out.append(ch)
            i += 1

    cleaned = "".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class _ReadableHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip_depth = 0
        self._in_tr = False
        self._row_cells: list[str] = []
        self._cell_buf: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "head", "noscript"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "tr":
            self._in_tr = True
            self._row_cells = []
        elif t in ("td", "th") and self._in_tr:
            self._cell_buf = []
        elif t == "br":
            if self._cell_buf is not None:
                self._cell_buf.append(" ")
            else:
                self.parts.append("\n")
        elif t in ("p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote"):
            if self._cell_buf is None:
                self.parts.append("\n")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "head", "noscript"):
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in ("td", "th") and self._cell_buf is not None:
            cell_txt = re.sub(r"\s+", " ", "".join(self._cell_buf)).strip()
            self._row_cells.append(cell_txt)
            self._cell_buf = None
        elif t == "tr" and self._in_tr:
            if any(self._row_cells):
                self.parts.append("\n" + " | ".join(self._row_cells) + "\n")
            self._in_tr = False
            self._row_cells = []
        elif t in ("p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote"):
            if self._cell_buf is None:
                self.parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        if self._cell_buf is not None:
            self._cell_buf.append(data)
        else:
            self.parts.append(data)


def read_html_text(path_or_bytes: str | Path | bytes) -> str:
    raw = read_plain_bytes(path_or_bytes) if isinstance(path_or_bytes, (bytes, bytearray)) else read_plain_text(path_or_bytes)
    parser = _ReadableHTMLParser()
    parser.feed(raw)
    parser.close()
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in "".join(parser.parts).splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def read_xml_text(path_or_bytes: str | Path | bytes) -> str:
    raw = read_plain_bytes(path_or_bytes) if isinstance(path_or_bytes, (bytes, bytearray)) else read_plain_text(path_or_bytes)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return raw
    ts_attrs = ("start", "end", "begin", "stop", "dur", "in", "out", "time", "t")
    lines: list[str] = []
    for elem in root.iter():
        attr_bits = [f"{k}={elem.attrib[k]}" for k in ts_attrs if k in elem.attrib]
        txt = (elem.text or "").strip()
        if attr_bits and txt:
            lines.append(" | ".join(attr_bits) + f" | {txt}")
        elif attr_bits:
            lines.append(" | ".join(attr_bits))
        elif txt:
            lines.append(txt)
    return "\n".join(lines).strip()


def _decode_pdf_literal(raw_inner: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(raw_inner)
    esc_map = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while i < n:
        b = raw_inner[i]
        if b == 92 and i + 1 < n:  # backslash
            nxt = raw_inner[i + 1]
            if nxt in esc_map:
                out.append(esc_map[nxt])
                i += 2
            elif 48 <= nxt <= 55:  # octal \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < n and len(oct_digits) < 3 and 48 <= raw_inner[j] <= 55:
                    oct_digits += bytes([raw_inner[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
            elif nxt in (10, 13):
                i += 2
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def _decode_pdf_token_bytes(raw: bytes, is_hex: bool, cmap: dict[int, str]) -> str:
    data = raw
    if is_hex:
        hex_clean = re.sub(rb"\s+", b"", raw)
        if len(hex_clean) % 2 == 1:
            hex_clean += b"0"
        try:
            data = bytes.fromhex(hex_clean.decode("ascii"))
        except Exception:
            return ""
    if cmap:
        if len(data) >= 2 and len(data) % 2 == 0:
            mapped = []
            ok = True
            for i in range(0, len(data), 2):
                code = (data[i] << 8) | data[i + 1]
                if code in cmap:
                    mapped.append(cmap[code])
                else:
                    ok = False
                    break
            if ok and mapped:
                return "".join(mapped)
        mapped1 = [cmap[b] for b in data if b in cmap]
        if len(mapped1) == len(data) and mapped1:
            return "".join(mapped1)
    if data.startswith((b"\xfe\xff", b"\xff\xfe")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="ignore")


def _extract_pdf_cmap(stream_bytes: bytes) -> dict[int, str]:
    cmap: dict[int, str] = {}
    if b"beginbfchar" not in stream_bytes and b"beginbfrange" not in stream_bytes:
        return cmap
    text = stream_bytes.decode("latin-1", errors="ignore")
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src_h, dst_h in re.findall(r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>", block):
            try:
                cmap[int(src_h, 16)] = bytes.fromhex(dst_h).decode("utf-16-be", errors="ignore")
            except Exception:
                pass
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for s_h, e_h, d_h in re.findall(r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>", block):
            try:
                start_c, end_c, dst_c = int(s_h, 16), int(e_h, 16), int(d_h, 16)
                for offset in range(min(256, end_c - start_c + 1)):
                    cmap[start_c + offset] = chr(dst_c + offset)
            except Exception:
                pass
    return cmap


def read_pdf_text(path: str | Path) -> str:
    """Extract text from PDF using pypdf/PyMuPDF/pdfplumber if installed, else stdlib FlateDecode parser."""
    p = Path(path)
    for lib in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(lib)
            reader = mod.PdfReader(str(p))
            return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
        except Exception:
            pass
    try:
        import fitz  # type: ignore

        with fitz.open(str(p)) as doc:
            return "\n".join(page.get_text("text") for page in doc).strip()
    except Exception:
        pass
    try:
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(p)) as pdf:
            return "\n".join((page.extract_text() or "") for page in pdf.pages).strip()
    except Exception:
        pass

    # Pure stdlib PDF text stream extractor
    raw = p.read_bytes()
    streams: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        chunk = m.group(1)
        try:
            chunk = zlib.decompress(chunk)
        except Exception:
            pass
        streams.append(chunk)

    cmap: dict[int, str] = {}
    for st in streams:
        cmap.update(_extract_pdf_cmap(st))

    out_lines: list[str] = []
    for st in streams:
        if b"BT" not in st or (b"Tj" not in st and b"TJ" not in st):
            continue
        for bt_block in re.findall(rb"BT(.*?)ET", st, re.S):
            cur_line: list[str] = []
            # Walk text & line positioning tokens
            tok_re = re.compile(
                rb"\((?:\\.|[^\\)])*\)\s*(?:Tj|'|\"|\b)|"
                rb"<[0-9a-fA-F\s]+>\s*Tj|"
                rb"\[(.*?)\]\s*TJ|"
                rb"(?:Td|TD|T\*|Tm)\b",
                re.S,
            )
            for tm in tok_re.finditer(bt_block):
                tok = tm.group(0)
                if tok.endswith((b"Td", b"TD", b"T*", b"Tm")):
                    joined = "".join(cur_line).strip()
                    if joined:
                        out_lines.append(joined)
                    cur_line = []
                elif tok.endswith(b"TJ"):
                    inner = tm.group(1) or b""
                    for piece in re.finditer(rb"\(((?:\\.|[^\\)])*)\)|<([0-9a-fA-F\s]+)>", inner, re.S):
                        if piece.group(1) is not None:
                            cur_line.append(_decode_pdf_token_bytes(_decode_pdf_literal(piece.group(1)), False, cmap))
                        elif piece.group(2) is not None:
                            cur_line.append(_decode_pdf_token_bytes(piece.group(2), True, cmap))
                elif tok.startswith(b"("):
                    end_paren = tok.rfind(b")")
                    if end_paren > 0:
                        cur_line.append(_decode_pdf_token_bytes(_decode_pdf_literal(tok[1:end_paren]), False, cmap))
                elif tok.startswith(b"<"):
                    end_ang = tok.rfind(b">")
                    if end_ang > 0:
                        cur_line.append(_decode_pdf_token_bytes(tok[1:end_ang], True, cmap))
            joined = "".join(cur_line).strip()
            if joined:
                out_lines.append(joined)

    return "\n".join(out_lines).strip()


def read_doc_legacy_text(path: str | Path) -> str:
    """Read legacy .doc (or misnamed RTF/HTML/XML/DOCX disguised as .doc) using stdlib."""
    p = Path(path)
    raw = p.read_bytes()
    if raw.startswith(b"PK\x03\x04"):
        return read_docx_text(p)
    stripped = raw.lstrip()
    if stripped.startswith(b"{\\rtf"):
        return read_rtf_text(raw)
    if stripped.lower().startswith((b"<html", b"<!doctype html")):
        return read_html_text(raw)
    if stripped.startswith(b"<?xml"):
        return read_xml_text(raw)

    # OLE2 / binary .doc: extract UTF-16LE and CP1252 printable runs, filtering OLE metadata
    noise_re = re.compile(
        r"^(?:Root Entry|WordDocument|1Table|0Table|SummaryInformation|"
        r"DocumentSummaryInformation|CompObj|MsoDataStore|Normal|"
        r"Default Paragraph Font|Times New Roman|Calibri|Cambria|Arial|"
        r"Heading \d+|Table Normal|Microsoft (?:Office )?Word.*)$",
        re.IGNORECASE,
    )
    utf16_runs: list[str] = []
    for m in re.finditer(rb"(?:[\x20-\x7e\r\n\t]\x00){4,}", raw):
        txt = m.group(0).decode("utf-16-le", errors="ignore")
        for line in re.split(r"[\r\n\x0b\x07]+", txt):
            ln = line.strip()
            if len(ln) >= 3 and not noise_re.match(ln):
                utf16_runs.append(ln)

    if utf16_runs:
        return "\n".join(utf16_runs).strip()

    ascii_runs: list[str] = []
    for m in re.finditer(rb"[\x20-\x7e\r\n\t]{5,}", raw):
        txt = m.group(0).decode("cp1252", errors="ignore")
        for line in re.split(r"[\r\n]+", txt):
            ln = line.strip()
            if len(ln) >= 4 and not noise_re.match(ln):
                ascii_runs.append(ln)
    return "\n".join(ascii_runs).strip()


def read_document(path: str | Path) -> tuple[str, str]:
    """Read any document/timestamp file into (text, detected_format) using magic-bytes + extension."""
    p = Path(path)
    ext = p.suffix.lower()
    head = p.read_bytes()[:64] if p.is_file() else b""
    head_l = head.lstrip().lower()

    # 1. Magic-byte sniffing for ZIP / PDF / RTF containers
    if head.startswith(b"%PDF-"):
        return read_pdf_text(p), "PDF"
    if head.lstrip().startswith(b"{\\rtf"):
        return read_rtf_text(p), "RTF"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(p, "r") as zf:
                names = set(zf.namelist())
            if "word/document.xml" in names:
                return read_docx_text(p), "DOCX"
            if "xl/workbook.xml" in names or any(n.startswith("xl/worksheets/") for n in names):
                return read_xlsx_text(p), "XLSX"
            if "content.xml" in names:
                return read_odt_ods_text(p), "ODT/ODS"
        except Exception:
            pass

    # 2. Extension dispatch
    if ext in (".docx", ".docm"):
        return read_docx_text(p), ext.lstrip(".").upper()
    if ext == ".doc":
        return read_doc_legacy_text(p), "DOC"
    if ext in (".odt", ".ods"):
        return read_odt_ods_text(p), ext.lstrip(".").upper()
    if ext in (".xlsx", ".xlsm"):
        return read_xlsx_text(p), ext.lstrip(".").upper()
    if ext in (".csv", ".tsv"):
        return read_csv_tsv_text(p), ext.lstrip(".").upper()
    if ext == ".rtf":
        return read_rtf_text(p), "RTF"
    if ext == ".pdf":
        return read_pdf_text(p), "PDF"
    if ext in (".html", ".htm") or head_l.startswith((b"<html", b"<!doctype")):
        return read_html_text(p), "HTML"
    if ext == ".xml" or head_l.startswith(b"<?xml"):
        return read_xml_text(p), "XML"
    if ext in (".srt", ".vtt", ".ass", ".ssa", ".sbv", ".lrc", ".json", ".jsonl", ".yaml", ".yml"):
        return read_plain_text(p), ext.lstrip(".").upper()

    return read_plain_text(p), (ext.lstrip(".").upper() if ext else "TEXT")
