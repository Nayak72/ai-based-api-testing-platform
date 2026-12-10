"""Section-aware chunking for knowledge documents and optional private specifications.

Chunk sizes are *estimated* tokens, not tokenizer tokens: ``ceil(words / 0.75)``.
That heuristic is close enough for English technical prose to keep chunks inside
the 300-500 token band without loading a tokenizer on an ordinary laptop.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field

CHUNKING_VERSION = "section-v1"


def chunking_configuration_version(max_tokens: int = 450, overlap_tokens: int = 60, min_tokens: int = 40) -> str:
    """Explicit identity for chunking algorithm and parameters."""
    return f"{CHUNKING_VERSION}:size={int(max_tokens)}:overlap={int(overlap_tokens)}:min={int(min_tokens)}"
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_URL = re.compile(r"https?://[^\s)>\]]+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def estimate_tokens(text: str) -> int:
    words = len(text.split())
    return math.ceil(words / 0.75) if words else 0


@dataclass
class _Section:
    path: list[str]
    paragraphs: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(self.paragraphs)


def _sections(text: str) -> tuple[str | None, list[_Section]]:
    """Split markdown into heading-scoped sections, keeping paragraphs intact."""
    title = None
    stack: list[str] = []
    sections: list[_Section] = [_Section(path=[])]
    paragraph: list[str] = []
    in_code = False

    def flush_paragraph() -> None:
        if paragraph:
            block = "\n".join(paragraph).strip()
            if block:
                sections[-1].paragraphs.append(block)
            paragraph.clear()

    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
            paragraph.append(line)
            continue
        match = None if in_code else _HEADING.match(line)
        if match:
            flush_paragraph()
            level, heading = len(match.group(1)), match.group(2).strip()
            if level == 1 and title is None:
                title = heading
                stack = []
                sections.append(_Section(path=[]))
                continue
            depth = max(0, level - 2)
            stack = stack[:depth] + [heading]
            sections.append(_Section(path=list(stack)))
        elif not line.strip() and not in_code:
            flush_paragraph()
        else:
            paragraph.append(line)
    flush_paragraph()
    return title, [section for section in sections if section.paragraphs]


def _split_oversized(paragraph: str, max_tokens: int) -> list[str]:
    """Split one paragraph on sentence, then word, boundaries."""
    if estimate_tokens(paragraph) <= max_tokens:
        return [paragraph]
    pieces: list[str] = []
    current: list[str] = []
    for sentence in _SENTENCE.split(paragraph):
        candidate = " ".join(current + [sentence])
        if current and estimate_tokens(candidate) > max_tokens:
            pieces.append(" ".join(current))
            current = []
        if estimate_tokens(sentence) > max_tokens:
            words = sentence.split()
            step = max(1, int(max_tokens * 0.75))
            pieces.extend(" ".join(words[i:i + step]) for i in range(0, len(words), step))
            continue
        current.append(sentence)
    if current:
        pieces.append(" ".join(current))
    return pieces


def _merge_paths(first: list[str], second: list[str]) -> list[str]:
    """Name a merged unit after both sections while keeping their common parents."""
    if not first:
        return second
    if not second or first == second:
        return first
    common = 0
    while common < min(len(first), len(second)) - 1 and first[common] == second[common]:
        common += 1
    return first[:common] + [f"{first[-1]} + {second[-1]}"]


def _overlap_tail(text: str, overlap_tokens: int) -> str:
    if overlap_tokens <= 0:
        return ""
    words = text.split()
    keep = max(1, int(overlap_tokens * 0.75))
    return " ".join(words[-keep:]) if len(words) > keep else ""


def chunk_markdown(
    text: str,
    *,
    document_id: str,
    category: str,
    document_version: str,
    max_tokens: int = 450,
    overlap_tokens: int = 60,
    min_tokens: int = 40,
) -> list[dict]:
    """Return bounded, section-scoped chunks that together cover the full document.

    Each heading section becomes its own chunk(s) so retrieval can return the
    relevant section rather than a whole file. Sections shorter than
    ``min_tokens`` are merged with the following section of the same document.
    Overlap is applied only between consecutive pieces of one oversized section.
    """
    if max_tokens < 50:
        raise ValueError("max_tokens must be at least 50")
    overlap_tokens = max(0, min(overlap_tokens, max_tokens // 2))
    title, sections = _sections(text)
    title = title or document_id.replace("_", " ")
    source_url = next(iter(_URL.findall(text)), "")

    units: list[tuple[list[str], str]] = []
    carry: tuple[list[str], str] | None = None
    for position, section in enumerate(sections):
        path, body = section.path, section.text
        if carry is not None:
            body = carry[1] + "\n\n" + body
            path = _merge_paths(carry[0], path)
            carry = None
        if estimate_tokens(body) < min_tokens and position < len(sections) - 1:
            carry = (path, body)
            continue
        units.append((path, body))

    chunks: list[dict] = []
    for path, body in units:
        header = " > ".join([title] + path)
        budget = max(50, max_tokens - estimate_tokens(header))
        paragraphs = [piece for paragraph in body.split("\n\n") for piece in _split_oversized(paragraph, budget)]
        current: list[str] = []
        pieces: list[str] = []
        for paragraph in paragraphs:
            if current and estimate_tokens("\n\n".join(current + [paragraph])) > budget:
                pieces.append("\n\n".join(current))
                tail = _overlap_tail(pieces[-1], overlap_tokens)
                current = [tail] if tail and estimate_tokens(tail + " " + paragraph) <= budget else []
            current.append(paragraph)
        if current:
            pieces.append("\n\n".join(current))
        for piece in pieces:
            index = len(chunks)
            content = f"{header}\n\n{piece}"
            digest = hashlib.sha256(content.encode()).hexdigest()
            chunks.append({
                "id": f"kb:{document_id}:{index:03d}:{digest[:10]}",
                "text": content,
                "metadata": {
                    "kind": "kb", "document_id": document_id, "document_title": title,
                    "section": path[-1] if path else title, "section_path": " > ".join(path) or title,
                    "chunk_index": index, "category": category, "document_version": document_version,
                    "source_url": source_url, "chunking_version": CHUNKING_VERSION,
                    "estimated_tokens": estimate_tokens(content), "content_hash": digest[:16],
                },
            })
    return chunks


def chunk_spec(spec: dict, spec_id: str, *, user_id: str | None = None, spec_hash: str | None = None) -> list[dict]:
    """Convert a parsed OpenAPI spec into private, owner-scoped embeddable chunks.

    Examples are redacted and credential-bearing fields never reach the text.
    Every chunk carries ``user_id``, ``spec_id`` and ``spec_hash`` so a query
    can only be answered inside an explicitly authorized scope.
    """
    from app.safety.redaction import redact

    scope = {"spec_id": spec_id}
    if user_id:
        scope["user_id"] = user_id
    if spec_hash:
        scope["spec_hash"] = spec_hash
    chunks: list[dict] = []

    for path, methods in spec.get("paths", {}).items():
        if not isinstance(methods, dict):
            continue
        for method, operation in methods.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete", "head", "options") or not isinstance(operation, dict):
                continue
            endpoint_id = f"{method.lower()}_{path.replace('/', '_').strip('_')}"
            parts = [
                f"Endpoint: {method.upper()} {path}",
                f"Summary: {operation.get('summary', '')}",
                f"Description: {operation.get('description', '')}",
            ]
            params = operation.get("parameters", [])
            if params:
                parts.append("Parameters: " + json.dumps(redact(params), default=str)[:600])
            req_body = operation.get("requestBody", {})
            if req_body:
                parts.append("Request Body: " + json.dumps(redact(req_body), default=str)[:600])
            responses = operation.get("responses", {})
            if responses:
                parts.append("Responses: " + json.dumps(redact(responses), default=str)[:600])
            security = operation.get("security", [])
            if security:
                parts.append("Security: " + json.dumps(security))
            tags = operation.get("tags", [])
            text = "\n".join(p for p in parts if p.strip())
            chunk_id = hashlib.sha256(f"{user_id}:{spec_id}:{spec_hash}:{endpoint_id}".encode()).hexdigest()[:20]
            chunks.append({"id": chunk_id, "text": text, "metadata": {
                **scope, "endpoint_id": endpoint_id, "kind": "endpoint", "path": path,
                "method": method.upper(), "tags": ",".join(tags)}})

    for schema_name, schema_def in spec.get("components", {}).get("schemas", {}).items():
        text = f"Schema: {schema_name}\n" + json.dumps(redact(schema_def), default=str)[:900]
        chunk_id = hashlib.sha256(f"{user_id}:{spec_id}:{spec_hash}:schema:{schema_name}".encode()).hexdigest()[:20]
        chunks.append({"id": chunk_id, "text": text,
                       "metadata": {**scope, "kind": "schema", "schema_name": schema_name}})
    return chunks
