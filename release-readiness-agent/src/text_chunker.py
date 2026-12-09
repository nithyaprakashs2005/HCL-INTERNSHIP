import re


_SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


def _split_into_sentences(text):
    """Split text into complete sentences while keeping short lines intact."""
    text = text.strip()
    if not text:
        return []

    parts = []
    for line in text.splitlines():
        cleaned = " ".join(line.split()).strip()
        if not cleaned:
            continue
        sentences = _SENTENCE_SPLIT_PATTERN.split(cleaned)
        for sentence in sentences:
            sentence = sentence.strip()
            if sentence:
                parts.append(sentence)
    return parts


def _split_oversized_sentence(sentence, chunk_size):
    """Fallback word-boundary splitter only when a single sentence exceeds chunk_size."""
    words = sentence.split()
    if not words:
        return []

    pieces = []
    current = []
    current_len = 0

    for word in words:
        added_len = len(word) if not current else len(word) + 1
        if current and current_len + added_len > chunk_size:
            pieces.append(" ".join(current))
            current = [word]
            current_len = len(word)
        else:
            current.append(word)
            current_len += added_len

    if current:
        pieces.append(" ".join(current))
    return pieces


def _expand_units(text, chunk_size):
    """Break text into paragraph/sentence units small enough to fit chunk_size."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    units = []

    for paragraph in paragraphs:
        normalized_para = "\n".join(
            " ".join(line.split()).strip()
            for line in paragraph.splitlines()
            if line.strip()
        ).strip()

        if len(normalized_para) <= chunk_size:
            units.append((normalized_para, "\n\n"))
            continue

        # Preserve line/row structure first if multi-line
        lines = [
            " ".join(line.split()).strip()
            for line in normalized_para.splitlines()
            if line.strip()
        ]
        for line in lines:
            if len(line) <= chunk_size:
                units.append((line, "\n"))
                continue

            sentences = _split_into_sentences(line)
            for sentence in sentences:
                if len(sentence) <= chunk_size:
                    units.append((sentence, " "))
                else:
                    for piece in _split_oversized_sentence(sentence, chunk_size):
                        units.append((piece, " "))

    return units


def _select_overlap_units(current_units, overlap):
    """Select trailing complete units up to overlap characters."""
    if overlap <= 0 or not current_units:
        return []

    selected = []
    total_len = 0
    for unit_text, sep in reversed(current_units):
        candidate_len = total_len + len(unit_text) + (len(sep) if selected else 0)
        if candidate_len > overlap:
            break
        selected.insert(0, (unit_text, sep))
        total_len = candidate_len

    return selected


def _join_units(units):
    """Join (text, separator) units cleanly."""
    if not units:
        return ""
    result = units[0][0]
    for unit_text, sep in units[1:]:
        result += sep + unit_text
    return result.strip()


def split_text(text, chunk_size=800, overlap=120):
    """
    Split text into chunks preserving paragraphs and complete sentences
    with sentence/paragraph-level overlap.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be non-negative and smaller than chunk_size")

    if not text or not text.strip():
        return []

    units = _expand_units(text, chunk_size)
    if not units:
        return []

    chunks = []
    current_units = []

    for unit_text, sep in units:
        candidate = current_units + [(unit_text, sep)]
        candidate_text = _join_units(candidate)

        if current_units and len(candidate_text) > chunk_size:
            chunks.append(_join_units(current_units))
            overlap_units = _select_overlap_units(current_units, overlap)

            # Only carry overlap if the new unit still fits alongside it
            if overlap_units and len(_join_units(overlap_units + [(unit_text, sep)])) <= chunk_size:
                current_units = overlap_units + [(unit_text, sep)]
            else:
                current_units = [(unit_text, sep)]
        else:
            current_units = candidate

    if current_units:
        final_chunk = _join_units(current_units)
        if final_chunk and (not chunks or final_chunk != chunks[-1]):
            chunks.append(final_chunk)

    return chunks


def create_chunks(documents, chunk_size=800, overlap=120):
    """
    Convert extracted documents into section-aware chunks while preserving
    document name, page number, section heading, version, and file hash metadata.
    """
    all_chunks = []

    for document in documents:
        source = document.get("source", "unknown")
        page = document.get("page")
        doc_version = document.get("document_version", "Unknown")
        file_hash = document.get("file_hash", "")
        sections = document.get("sections")

        if not sections:
            sections = [{
                "heading": document.get("section_heading", "Document Overview"),
                "text": document.get("text", ""),
            }]

        page_chunk_index = 0
        for section in sections:
            heading = (section.get("heading") or "Document Overview").strip()
            sec_text = (section.get("text") or "").strip()
            if not sec_text:
                continue

            # Reserve space for the section heading prefix if we prepend it
            heading_prefix = ""
            if heading and heading != "Document Overview" and not sec_text.startswith(heading):
                heading_prefix = f"{heading}\n"

            effective_size = max(120, chunk_size - len(heading_prefix))
            effective_overlap = min(overlap, effective_size - 1) if effective_size > 1 else 0

            text_chunks = split_text(
                sec_text,
                chunk_size=effective_size,
                overlap=effective_overlap,
            )

            for chunk_body in text_chunks:
                page_chunk_index += 1
                full_text = f"{heading_prefix}{chunk_body}".strip() if heading_prefix else chunk_body
                all_chunks.append({
                    "chunk_id": f"{source}-page-{page}-chunk-{page_chunk_index}",
                    "text": full_text,
                    "source": source,
                    "page": page if page is not None else 0,
                    "section_heading": heading,
                    "document_version": doc_version,
                    "file_hash": file_hash,
                })

    return all_chunks
