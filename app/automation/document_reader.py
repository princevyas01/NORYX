"""Local read-only document (PDF, DOCX, TXT/MD, XLSX/CSV) inspector & grounded query support (Stage 6)."""

from __future__ import annotations

from dataclasses import dataclass, field
import csv
import io
import os
from pathlib import Path
import re
import statistics
import xml.etree.ElementTree as ET
import zipfile
import zlib
from typing import Dict, List, Optional, Sequence

from app.security.policy_engine import is_path_within_roots, is_sensitive_path


@dataclass(frozen=True)
class DocumentContent:
    """Extracted text, sheets/tables, and limitations from a local permitted file."""

    ok: bool
    file_path: str
    file_name: str
    file_type: str
    title: str
    full_text: str
    sections: List[str] = field(default_factory=list)
    tables_summary: str = ""
    sheet_names: List[str] = field(default_factory=list)
    page_count: int = 0
    limitation: str = ""
    error: str = ""


def _decode_pdf_literal(raw: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 0x5C and i + 1 < n:  # backslash escape
            nxt = raw[i + 1]
            esc_map = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12, ord("("): 40, ord(")"): 41, ord("\\"): 92}
            if nxt in esc_map:
                out.append(esc_map[nxt])
                i += 2
                continue
            if 48 <= nxt <= 55:
                oct_digits = raw[i + 1 : min(n, i + 4)]
                m_oct = re.match(rb"[0-7]{1,3}", oct_digits)
                if m_oct:
                    out.append(int(m_oct.group(0), 8) & 0xFF)
                    i += 1 + len(m_oct.group(0))
                    continue
        out.append(b)
        i += 1
    if out.startswith(b"\xfe\xff"):
        return out[2:].decode("utf-16-be", errors="ignore")
    return out.decode("cp1252", errors="ignore")


def _extract_tounicode_map(streams: Sequence[bytes]) -> Dict[str, str]:
    cmap: Dict[str, str] = {}
    for st in streams:
        if b"begincmap" not in st and b"beginbfchar" not in st and b"beginbfrange" not in st:
            continue
        for blk in re.finditer(rb"beginbfchar\s*(.*?)\s*endbfchar", st, re.S):
            for m in re.finditer(rb"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>", blk.group(1)):
                k = m.group(1).decode("ascii").lower()
                raw_u = bytes.fromhex(m.group(2).decode("ascii"))
                cmap[k] = raw_u.decode("utf-16-be" if len(raw_u) % 2 == 0 else "latin1", errors="ignore")
        for blk in re.finditer(rb"beginbfrange\s*(.*?)\s*endbfrange", st, re.S):
            for m in re.finditer(rb"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>", blk.group(1)):
                s_val = int(m.group(1), 16)
                e_val = int(m.group(2), 16)
                dst = int(m.group(3), 16)
                w = len(m.group(1))
                if 0 <= (e_val - s_val) <= 256:
                    for off in range(e_val - s_val + 1):
                        cmap[f"{s_val + off:0{w}x}"] = chr(dst + off)
    return cmap


def _extract_pdf_text(path: Path, max_chars: int = 24000) -> tuple[str, int, str]:
    data = path.read_bytes()
    streams: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", data, re.S):
        raw = m.group(1)
        try:
            raw = zlib.decompress(raw)
        except Exception:
            pass
        streams.append(raw)

    cmap = _extract_tounicode_map(streams)
    page_count = len(re.findall(rb"/Type\s*/Page\b(?!s)", data)) or max(1, len(streams) // 2)
    chunks: list[str] = []

    def _decode_hex(hex_bytes: bytes) -> str:
        hx = re.sub(rb"[^0-9a-fA-F]", b"", hex_bytes).decode("ascii").lower()
        if not hx:
            return ""
        if len(hx) % 2 == 1:
            hx += "0"
        if cmap:
            step = 4 if (len(next(iter(cmap))) == 4 and len(hx) % 4 == 0) else 2
            res = []
            for j in range(0, len(hx), step):
                code = hx[j : j + step]
                res.append(cmap.get(code, chr(int(code, 16)) if int(code, 16) >= 32 else ""))
            return "".join(res)
        raw_b = bytes.fromhex(hx)
        if len(raw_b) >= 2 and raw_b.startswith(b"\xfe\xff"):
            return raw_b[2:].decode("utf-16-be", errors="ignore")
        return raw_b.decode("cp1252", errors="ignore")

    for st in streams:
        if b"BT" not in st and b"Tj" not in st and b"TJ" not in st:
            continue
        for bt in re.finditer(rb"BT(.*?)ET", st, re.S):
            blk = bt.group(1)
            for op in re.finditer(rb"(\[(?:.*?)\]\s*TJ|\((?:[^()\\]|\\.)*\)\s*(?:Tj|')|<[0-9a-fA-F\s]+>\s*(?:Tj|'))", blk, re.S):
                token = op.group(1)
                if token.endswith(b"TJ"):
                    parts: list[str] = []
                    for sub in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)|<([0-9a-fA-F\s]+)>|(-?\d+)", token):
                        if sub.group(1) is not None:
                            parts.append(_decode_pdf_literal(sub.group(1)))
                        elif sub.group(2) is not None:
                            parts.append(_decode_hex(sub.group(2)))
                        elif sub.group(3) is not None and int(sub.group(3)) < -180:
                            parts.append(" ")
                    txt = "".join(parts).strip()
                    if txt:
                        chunks.append(txt)
                elif token.startswith(b"("):
                    lit = re.match(rb"\((.*)\)\s*(?:Tj|')$", token, re.S)
                    if lit:
                        t = _decode_pdf_literal(lit.group(1)).strip()
                        if t:
                            chunks.append(t)
                elif token.startswith(b"<"):
                    hx = re.match(rb"<([0-9a-fA-F\s]+)>\s*(?:Tj|')$", token, re.S)
                    if hx:
                        t = _decode_hex(hx.group(1)).strip()
                        if t:
                            chunks.append(t)

    text = re.sub(r"\s+", " ", " ".join(chunks)).strip()[:max_chars]
    lim = ""
    if len(text) < 40:
        lim = "This PDF contains little selectable text (it may be scanned images or use custom compressed glyph streams)."
    return text, page_count, lim


def _extract_docx_text(path: Path, max_chars: int = 24000) -> str:
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paras: list[str] = []
    for p in root.findall(".//w:p", ns):
        runs = [t.text for t in p.findall(".//w:t", ns) if t.text]
        line = "".join(runs).strip()
        if line:
            paras.append(line)
    return "\n".join(paras)[:max_chars]


def _extract_xlsx_data(path: Path, max_rows: int = 80) -> tuple[List[str], str, str]:
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot:
                txt = "".join(el.text or "" for el in si.iter() if el.tag.rsplit("}", 1)[-1] == "t")
                shared.append(txt)

        sheet_names: list[str] = []
        if "xl/workbook.xml" in names:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wb.iter():
                if sh.tag.rsplit("}", 1)[-1] == "sheet" and "name" in sh.attrib:
                    sheet_names.append(sh.attrib["name"])

        sheet_files = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        lines: list[str] = []
        numeric_cols: dict[str, list[float]] = {}
        for idx, sf in enumerate(sheet_files[:4]):
            sname = sheet_names[idx] if idx < len(sheet_names) else Path(sf).stem
            lines.append(f"[Sheet: {sname}]")
            sroot = ET.fromstring(zf.read(sf))
            headers: list[str] = []
            row_count = 0
            for row in sroot.iter():
                if row.tag.rsplit("}", 1)[-1] != "row":
                    continue
                vals: list[str] = []
                for c in row:
                    if c.tag.rsplit("}", 1)[-1] != "c":
                        continue
                    ctype = c.attrib.get("t", "")
                    val = ""
                    if ctype == "inlineStr":
                        val = "".join(el.text or "" for el in c.iter() if el.tag.rsplit("}", 1)[-1] == "t")
                    else:
                        v_el = next((el for el in c if el.tag.rsplit("}", 1)[-1] == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            if ctype == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                                val = shared[int(v_el.text)]
                            else:
                                val = v_el.text
                    vals.append(val.strip())
                if any(vals):
                    if row_count == 0:
                        headers = vals
                    else:
                        for ci, v in enumerate(vals):
                            try:
                                fval = float(v.replace(",", ""))
                                h = headers[ci] if ci < len(headers) and headers[ci] else f"Col{ci+1}"
                                numeric_cols.setdefault(f"{sname}.{h}", []).append(fval)
                            except Exception:
                                pass
                    lines.append(" | ".join(vals[:12]))
                    row_count += 1
                if row_count >= max_rows:
                    break

        stats_parts: list[str] = []
        for k, arr in list(numeric_cols.items())[:8]:
            if arr:
                stats_parts.append(f"{k}: count={len(arr)}, sum={sum(arr):.2f}, avg={statistics.mean(arr):.2f}")
        return sheet_names, "\n".join(lines)[:16000], "; ".join(stats_parts)


def read_local_document(file_path: str, roots: Sequence[Path], *, max_chars: int = 24000) -> DocumentContent:
    """Safely inspect and extract readable contents from a permitted local file (read-only)."""
    raw_p = (file_path or "").strip()
    if not raw_p:
        return DocumentContent(False, "", "", "", "", "", error="No file path supplied.")
    if is_sensitive_path(raw_p):
        return DocumentContent(False, raw_p, Path(raw_p).name, "", "", "", error="Access to sensitive paths is blocked.")
    if not roots or not is_path_within_roots(raw_p, roots):
        return DocumentContent(False, raw_p, Path(raw_p).name, "", "", "", error="File lies outside permitted folders.")

    p = Path(os.path.expandvars(raw_p)).resolve(strict=False)
    if not p.is_file():
        return DocumentContent(False, str(p), p.name, "", "", "", error=f"File not found: {p.name}")

    ext = p.suffix.lower()
    try:
        if ext in {".txt", ".md", ".log", ".json", ".py", ".xml", ".html", ".htm"}:
            txt = p.read_text(encoding="utf-8", errors="replace")[:max_chars]
            secs = [s.strip() for s in re.split(r"\n{2,}", txt) if s.strip()][:40]
            return DocumentContent(True, str(p), p.name, ext, p.stem, txt, sections=secs, page_count=1)

        if ext == ".csv":
            raw_txt = p.read_text(encoding="utf-8", errors="replace")[:max_chars]
            rows = list(csv.reader(io.StringIO(raw_txt)))
            headers = rows[0] if rows else []
            num_cols: dict[str, list[float]] = {}
            for r in rows[1:200]:
                for ci, val in enumerate(r):
                    try:
                        fv = float(val.replace(",", ""))
                        h = headers[ci] if ci < len(headers) and headers[ci] else f"Col{ci+1}"
                        num_cols.setdefault(h, []).append(fv)
                    except Exception:
                        pass
            tsum = "; ".join(f"{k}: count={len(v)}, sum={sum(v):.2f}, avg={statistics.mean(v):.2f}" for k, v in list(num_cols.items())[:8])
            formatted = "\n".join(" | ".join(r[:12]) for r in rows[:60])
            return DocumentContent(True, str(p), p.name, ext, p.stem, formatted, sections=[formatted], tables_summary=tsum, sheet_names=["CSV"], page_count=1)

        if ext == ".docx":
            txt = _extract_docx_text(p, max_chars=max_chars)
            secs = [s.strip() for s in txt.splitlines() if s.strip()][:40]
            return DocumentContent(True, str(p), p.name, ext, p.stem, txt, sections=secs, page_count=1)

        if ext == ".xlsx":
            sheets, txt, tsum = _extract_xlsx_data(p)
            return DocumentContent(True, str(p), p.name, ext, p.stem, txt, sections=[txt], tables_summary=tsum, sheet_names=sheets, page_count=max(1, len(sheets)))

        if ext == ".pdf":
            txt, pg, lim = _extract_pdf_text(p, max_chars=max_chars)
            secs = [s.strip() for s in re.findall(r".{1,900}(?:\.|$)", txt) if s.strip()][:30]
            return DocumentContent(True, str(p), p.name, ext, p.stem, txt, sections=secs, page_count=pg, limitation=lim)

        return DocumentContent(False, str(p), p.name, ext, p.stem, "", error=f"Unsupported document format '{ext}'.")
    except Exception as exc:
        return DocumentContent(False, str(p), p.name, ext, p.stem, "", error=f"Failed reading {p.name}: {exc}")


def create_safe_new_document(folder: Path, filename: str, content: str, roots: Sequence[Path]) -> tuple[bool, str, str]:
    """Create a brand-new local document strictly inside a permitted root (never overwrites existing files)."""
    clean_name = re.sub(r'[<>:"/\\|?*]', "_", (filename or "noryx_report.txt").strip())
    if not clean_name:
        clean_name = "noryx_report.txt"
    if not any(clean_name.lower().endswith(ext) for ext in (".txt", ".md", ".csv")):
        clean_name += ".txt"
    dest = (folder / clean_name).resolve(strict=False)
    if is_sensitive_path(dest) or not is_path_within_roots(dest, roots):
        return False, "Cannot create documents outside your permitted local folders.", "OUTSIDE_SEARCH_ROOT"
    if dest.exists():
        return False, f"{dest.name} already exists; refusing to overwrite existing files without confirmation.", "OVERWRITE_GUARD"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(str(content or ""), encoding="utf-8")
    return True, f"Saved new document {dest.name} in {dest.parent.name}.", str(dest)
