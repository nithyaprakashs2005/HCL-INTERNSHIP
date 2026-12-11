"""File readers and validators for CSV, XLSX/XLSM, JSON, PDF, DOCX, MD, and TXT."""
import csv
import json
from pathlib import Path


def read_table(path):
    """Return (headers, rows). Header names are lower-cased and stripped.
    Each row includes '_file' and '_row' (1-based spreadsheet row, header = row 1).
    """
    path = Path(path)
    ext = path.suffix.lower()
    rows, headers = [], []
    if ext == ".csv":
        with open(path, newline="", encoding="utf-8-sig") as f:
            rdr = csv.reader(f)
            head = next(rdr, None)
            if head is None:
                raise ValueError("CSV file is empty")
            headers = [h.strip().lower() for h in head]
            for i, vals in enumerate(rdr, start=2):
                if not any((v or "").strip() for v in vals):
                    continue
                if len(vals) < len(headers):
                    vals = list(vals) + [""] * (len(headers) - len(vals))
                r = {h: (v or "").strip() for h, v in zip(headers, vals)}
                r["_file"], r["_row"] = path.name, i
                rows.append(r)
    elif ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            if not wb.sheetnames:
                raise ValueError("Workbook contains no sheets")
            it = wb.active.iter_rows(values_only=True)
            head = next(it, None)
            if head is None:
                raise ValueError("Workbook active sheet is empty")
            headers = [str(h).strip().lower() if h is not None else "" for h in head]
            for i, vals in enumerate(it, start=2):
                if all(v is None or str(v).strip() == "" for v in vals):
                    continue
                vals_padded = list(vals) + [None] * max(0, len(headers) - len(vals))
                r = {h: ("" if v is None else str(v).strip()) for h, v in zip(headers, vals_padded)}
                r["_file"], r["_row"] = path.name, i
                rows.append(r)
        finally:
            wb.close()
    else:
        raise ValueError(f"Unsupported table format: {path.suffix}")
    return headers, rows


def read_json(path):
    """Parse a UTF-8 JSON file."""
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def read_document(path):
    """Return a list of (page_number_or_None, text) tuples for PDF, DOCX, MD, or TXT."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            return [(i + 1, p.extract_text() or "") for i, p in enumerate(PdfReader(str(path)).pages)]
        except ImportError:
            import pymupdf
            with pymupdf.open(str(path)) as doc:
                return [(i + 1, page.get_text("text") or "") for i, page in enumerate(doc)]
    if ext == ".docx":
        from docx import Document
        d = Document(str(path))
        lines = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                lines.append(" | ".join(c.text.strip() for c in row.cells))
        return [(None, "\n".join(lines))]
    if ext in (".txt", ".md"):
        return [(None, path.read_text(encoding="utf-8", errors="replace"))]
    raise ValueError(f"Unsupported document format: {path.suffix}")
