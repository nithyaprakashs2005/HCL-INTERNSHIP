import hashlib
import re
from pathlib import Path
from statistics import median
import pymupdf
from docx import Document


SUPPORTED_EXTENSIONS = {".pdf", ".docx"}
POLICY_EXTENSIONS = {".pdf"}

_VERSION_PATTERNS = [
    re.compile(r"\bVersion\s*[:\s\n]+v?(\d+(?:\.\d+)+)\b", re.IGNORECASE),
    re.compile(r"\bSSDF\s+VERSION\s+v?(\d+(?:\.\d+)+)\b", re.IGNORECASE),
    re.compile(r"\bver\.?\s*v?(\d+(?:\.\d+)+)\b", re.IGNORECASE),
]

_HEADER_FOOTER_PATTERNS = [
    re.compile(r"^REL-POL-001\s*\|\s*Demonstration sample", re.IGNORECASE),
    re.compile(r"^Page\s+\d+(?:\s+of\s+\d+)?$", re.IGNORECASE),
    re.compile(r"^NIST\s+SP\s+800-218\b", re.IGNORECASE),
    re.compile(r"^SSDF\s+VERSION\s+\d+\.\d+$", re.IGNORECASE),
    re.compile(r"^This publication is available free of charge from:", re.IGNORECASE),
    re.compile(r"^[ivxlcdm]+$", re.IGNORECASE),
    re.compile(r"^\d{1,3}$"),
]

_TABLE_HEADER_TOKENS = {
    "Gate ID",
    "Gate",
    "Pass condition",
    "Failure handling",
    "Severity",
    "Definition",
    "Default release treatment",
    "Rule ID",
    "Requirement",
    "Practices",
    "Tasks",
    "Notional Implementation Examples",
    "References",
}

_ROW_ID_PATTERN = re.compile(
    r"^(?:G-\d+|SEC-EX-\d+|Critical|High|Medium|Low|Policy ID|Status|Owner)\b"
)

_NUMBERED_HEADING_PATTERN = re.compile(
    r"^(?:[1-9]\d?(?:\.\d+)*\.?\s+[A-Z]|Appendix\s+[A-Z]\b)"
)

_PRACTICE_TASK_PATTERN = re.compile(
    r"^(?:[A-Z]{2}\.\d+(?:\.\d+)?)\s*[:(]"
)


def compute_file_hash(file_path):
    """Return the SHA-256 hex digest of a file."""
    path = Path(file_path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _extract_document_version(pdf, page_texts):
    """Extract document version from PDF metadata or initial pages."""
    candidates = []
    title = (pdf.metadata or {}).get("title") or ""
    if title:
        candidates.append(title)
    candidates.extend(page_texts[:3])

    combined = "\n".join(candidates)
    for pattern in _VERSION_PATTERNS:
        match = pattern.search(combined)
        if match:
            return match.group(1)
    return "Unknown"


def _is_header_or_footer(text, y0, y1, page_height):
    """Detect repetitive running headers, footers, and standalone page numbers."""
    stripped = " ".join(text.split()).strip()
    if not stripped:
        return True
    in_margin = y0 < 52 or y1 > (page_height - 52)
    for pattern in _HEADER_FOOTER_PATTERNS:
        if pattern.match(stripped):
            return True
    if in_margin and len(stripped) < 90 and (
        "NIST SP 800-218" in stripped
        or "Demonstration sample" in stripped
        or "https://doi.org/" in stripped
    ):
        return True
    return False


def _estimate_body_font_size(pdf):
    """Estimate the dominant body text font size across the PDF."""
    sizes = []
    for page in pdf:
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "").strip()
                    if len(text) >= 12:
                        sizes.append(round(span.get("size", 10.0), 1))
    return median(sizes) if sizes else 10.0


def _block_style_summary(block):
    """Return cleaned lines, max font size, and whether the block is predominantly bold."""
    lines = []
    weighted_sizes = []
    bold_chars = 0
    total_chars = 0

    for line in block.get("lines", []):
        spans = line.get("spans", [])
        line_text = "".join(span.get("text", "") for span in spans).strip()
        if not line_text:
            continue
        lines.append(line_text)
        for span in spans:
            text = span.get("text", "").strip()
            if not text:
                continue
            char_count = len(text)
            total_chars += char_count
            weighted_sizes.append(round(span.get("size", 10.0), 1))
            is_bold = bool(span.get("flags", 0) & 16) or (
                "bold" in (span.get("font") or "").lower()
            )
            if is_bold:
                bold_chars += char_count

    max_size = max(weighted_sizes) if weighted_sizes else 10.0
    all_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.85
    return lines, max_size, all_bold


def _is_heading_block(lines, max_size, all_bold, body_size, toc_titles):
    """Heuristically identify whether a block is a section heading."""
    if not lines or len(lines) > 3:
        return False

    joined = " ".join(lines).strip()
    if len(joined) > 120 or len(joined) < 3:
        return False

    if joined in _TABLE_HEADER_TOKENS or all(line in _TABLE_HEADER_TOKENS for line in lines):
        return False

    if _ROW_ID_PATTERN.match(joined) or joined.startswith("Example "):
        return False

    if joined in toc_titles:
        return True

    if _NUMBERED_HEADING_PATTERN.match(joined) and not joined.endswith(".") and len(joined) <= 90:
        # Avoid matching street addresses or long numbered sentences
        if not re.search(r"\b\d{5}(?:-\d{4})?\b", joined):
            return True

    if max_size >= body_size + 1.4 and all_bold and not joined.endswith("."):
        return True

    if (
        all_bold
        and len(lines) == 1
        and len(joined.split()) <= 8
        and not joined.endswith((".", ":", ";"))
        and not any(ch.isdigit() for ch in joined[:2]) is False
    ):
        return True

    if all_bold and len(lines) == 1 and len(joined.split()) <= 6 and not joined.endswith((".", ":", ";")):
        return True

    return False


def _format_block_text(lines, x0):
    """Format a block's lines, keeping table rows readable and merging wrapped lines."""
    if not lines:
        return ""

    # Short multi-column row blocks (e.g. release_criteria.pdf tables)
    if len(lines) >= 2 and (
        _ROW_ID_PATTERN.match(lines[0])
        or all(line in _TABLE_HEADER_TOKENS for line in lines)
    ):
        return " | ".join(lines)

    # Filter repetitive table column header lines when mixed into continuation blocks
    filtered_lines = [line for line in lines if line not in _TABLE_HEADER_TOKENS]
    if not filtered_lines:
        return " | ".join(lines)
    lines = filtered_lines

    # NIST Practice / Task / Example cells: join wrapped lines cleanly, keep Example N separated
    formatted_parts = []
    current = []
    for line in lines:
        if re.match(r"^(?:Example\s+\d+:|PO\.\d|PS\.\d|PW\.\d|RV\.\d|[A-Z]{2,}[A-Z0-9]*:)", line):
            if current:
                formatted_parts.append(" ".join(current))
                current = []
        current.append(line)
    if current:
        formatted_parts.append(" ".join(current))

    return "\n".join(formatted_parts)


def _build_toc_page_map(pdf):
    """Map 1-based page numbers to TOC section headings and collect known TOC titles."""
    page_map = {}
    titles = set()
    for entry in pdf.get_toc() or []:
        if len(entry) >= 3:
            _level, title, page_num = entry[0], entry[1].strip(), entry[2]
            if title and isinstance(page_num, int) and page_num >= 1:
                titles.add(title)
                page_map.setdefault(page_num, []).append(title)
    return page_map, titles


def load_pdf(file_path):
    """Extract structured text from a PDF, preserving page numbers, headings, and version."""
    documents = []
    path = Path(file_path)
    file_hash = compute_file_hash(path)

    pdf = pymupdf.open(path)
    try:
        raw_page_texts = [page.get_text("text") or "" for page in pdf]
        doc_version = _extract_document_version(pdf, raw_page_texts)
        body_size = _estimate_body_font_size(pdf)
        toc_page_map, toc_titles = _build_toc_page_map(pdf)

        active_heading = "Document Overview"

        for page_number, page in enumerate(pdf, start=1):
            if page_number in toc_page_map:
                active_heading = toc_page_map[page_number][-1]

            page_height = page.rect.height
            blocks = [
                b for b in page.get_text("dict").get("blocks", []) if b.get("type") == 0
            ]
            blocks.sort(key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1)))

            sections = []
            current_section = {"heading": active_heading, "paragraphs": []}
            prev_paragraph_meta = None

            for block in blocks:
                x0, y0, _x1, y1 = block["bbox"]
                lines, max_size, all_bold = _block_style_summary(block)
                if not lines:
                    continue

                raw_joined = " ".join(lines).strip()
                if _is_header_or_footer(raw_joined, y0, y1, page_height):
                    continue

                if _is_heading_block(lines, max_size, all_bold, body_size, toc_titles):
                    heading_text = " ".join(lines).strip()
                    # Ignore document banner titles on page 1 if they are full cover titles
                    if not (page_number == 1 and max_size >= body_size + 8):
                        active_heading = heading_text
                        if current_section["paragraphs"]:
                            sections.append(current_section)
                        current_section = {"heading": active_heading, "paragraphs": []}
                        prev_paragraph_meta = None
                        continue

                formatted = _format_block_text(lines, x0)
                if not formatted:
                    continue

                # Check if NIST practice/task starts a more specific sub-heading context
                practice_match = _PRACTICE_TASK_PATTERN.match(formatted)
                if practice_match and len(lines) >= 1:
                    # Keep the section text intact while updating active sub-context if needed
                    pass

                is_table_like = " | " in formatted or _ROW_ID_PATTERN.match(formatted)
                can_merge_with_prev = (
                    prev_paragraph_meta is not None
                    and not is_table_like
                    and not prev_paragraph_meta["is_table"]
                    and abs(x0 - prev_paragraph_meta["x0"]) <= 18
                    and (y0 - prev_paragraph_meta["y1"]) <= 12
                    and not formatted.startswith(("Example ", "PO.", "PS.", "PW.", "RV."))
                )

                if can_merge_with_prev and current_section["paragraphs"]:
                    current_section["paragraphs"][-1] = (
                        current_section["paragraphs"][-1].rstrip() + " " + formatted
                    )
                    prev_paragraph_meta["y1"] = y1
                else:
                    current_section["paragraphs"].append(formatted)
                    prev_paragraph_meta = {
                        "x0": x0,
                        "y1": y1,
                        "is_table": bool(is_table_like),
                    }

            if current_section["paragraphs"]:
                sections.append(current_section)

            # Fallback if page had text only in filtered shapes/blocks
            if not sections:
                fallback = raw_page_texts[page_number - 1].strip()
                if fallback:
                    sections = [{"heading": active_heading, "paragraphs": [fallback]}]

            if not sections:
                continue

            structured_sections = []
            page_chunks_text = []
            for sec in sections:
                sec_text = "\n\n".join(sec["paragraphs"]).strip()
                if not sec_text:
                    continue
                structured_sections.append({
                    "heading": sec["heading"],
                    "text": sec_text,
                })
                if sec["heading"] and sec["heading"] != "Document Overview":
                    page_chunks_text.append(f"{sec['heading']}\n{sec_text}")
                else:
                    page_chunks_text.append(sec_text)

            full_page_text = "\n\n".join(page_chunks_text).strip()
            if not full_page_text:
                continue

            documents.append({
                "text": full_page_text,
                "source": path.name,
                "page": page_number,
                "section_heading": structured_sections[0]["heading"],
                "document_version": doc_version,
                "file_hash": file_hash,
                "sections": structured_sections,
            })
    finally:
        pdf.close()

    return documents


def load_docx(file_path):
    """Extract text from a Word document, preserving paragraphs and version."""
    path = Path(file_path)
    file_hash = compute_file_hash(path)
    document = Document(path)

    paragraphs = [
        paragraph.text.strip()
        for paragraph in document.paragraphs
        if paragraph.text.strip()
    ]

    if not paragraphs:
        return []

    text = "\n\n".join(paragraphs)
    version = "Unknown"
    for pattern in _VERSION_PATTERNS:
        match = pattern.search(text[:1500])
        if match:
            version = match.group(1)
            break

    return [{
        "text": text,
        "source": path.name,
        "page": 1,
        "section_heading": "Document Overview",
        "document_version": version,
        "file_hash": file_hash,
        "sections": [{"heading": "Document Overview", "text": text}],
    }]


def load_document(file_path):
    """Load PDF or DOCX based on file extension."""
    path = Path(file_path)

    if not path.exists():
        raise FileNotFoundError(f"Document not found: {path}")

    extension = path.suffix.lower()

    if extension == ".pdf":
        return load_pdf(path)
    elif extension == ".docx":
        return load_docx(path)
    else:
        raise ValueError(f"Unsupported document format: {extension}")


def scan_policy_directory(directory_path="data/policies", supported_extensions=POLICY_EXTENSIONS):
    """Return sorted supported policy file paths and skipped unsupported files."""
    directory = Path(directory_path)
    if not directory.exists():
        raise FileNotFoundError(f"Policy directory not found: {directory}")

    allowed = {ext.lower() for ext in supported_extensions}
    supported_files = []
    unsupported_files = []

    for item in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_file():
            continue
        if item.suffix.lower() in allowed:
            supported_files.append(item)
        else:
            unsupported_files.append(item)

    return supported_files, unsupported_files


def load_policies_from_directory(
    directory_path="data/policies",
    supported_extensions=POLICY_EXTENSIONS,
    return_skipped=False,
):
    """Load all supported policy documents from a directory."""
    supported_files, unsupported_files = scan_policy_directory(
        directory_path=directory_path,
        supported_extensions=supported_extensions,
    )

    documents = []
    for file_path in supported_files:
        documents.extend(load_document(file_path))

    if return_skipped:
        skipped = [
            {"file": p.name, "reason": f"Unsupported document format: {p.suffix or '(none)'}"}
            for p in unsupported_files
        ]
        return documents, skipped

    return documents
