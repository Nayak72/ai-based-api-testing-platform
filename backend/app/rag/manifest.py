"""Knowledge corpus discovery, versioning and the persisted indexing manifest."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.rag.chunker import CHUNKING_VERSION

KB_DIR = Path(__file__).parent / "kb"
MANIFEST_NAME = "knowledge_manifest.json"

# folder -> (collection, knowledge category)
COLLECTION_MAP = {
    "owasp_api_top10_2023": ("owasp_kb", "owasp_api_top10_2023"),
    "http_kb": ("http_kb", "http_semantics"),
}
PUBLIC_COLLECTIONS = tuple(collection for collection, _ in COLLECTION_MAP.values())
SPEC_COLLECTION = "spec_chunks"


@dataclass(frozen=True)
class KnowledgeDocument:
    document_id: str
    path: Path
    collection: str
    category: str
    text: str
    content_hash: str

    @property
    def document_version(self) -> str:
        return self.content_hash[:12]


def load_corpus(kb_dir: Path = KB_DIR) -> list[KnowledgeDocument]:
    documents = []
    for folder, (collection, category) in COLLECTION_MAP.items():
        for path in sorted((kb_dir / folder).glob("*.md")):
            text = path.read_text(encoding="utf-8")
            documents.append(KnowledgeDocument(
                document_id=f"{folder}/{path.stem}", path=path, collection=collection, category=category, text=text,
                content_hash=hashlib.sha256(text.encode()).hexdigest()))
    return documents


def corpus_version(documents: list[KnowledgeDocument]) -> str:
    """Version of the knowledge *content* and chunking, independent of the embedder."""
    material = CHUNKING_VERSION + "\n" + "\n".join(
        f"{doc.document_id}:{doc.content_hash}" for doc in sorted(documents, key=lambda d: d.document_id))
    return "kb-" + hashlib.sha256(material.encode()).hexdigest()[:16]


@dataclass
class DocumentRecord:
    document_id: str
    content_hash: str
    document_version: str
    collection: str
    chunk_ids: list[str]
    embedding_model: str
    embedding_configuration_version: str
    chunking_version: str
    indexing_status: str
    indexed_at: str


@dataclass
class KnowledgeManifest:
    embedding_model: str | None = None
    embedding_configuration_version: str | None = None
    chunking_version: str = CHUNKING_VERSION
    knowledge_version: str | None = None
    documents: dict[str, DocumentRecord] = field(default_factory=dict)
    updated_at: str | None = None

    @classmethod
    def load(cls, directory: str | os.PathLike) -> KnowledgeManifest:
        path = Path(directory) / MANIFEST_NAME
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            documents = {key: DocumentRecord(**value) for key, value in (raw.get("documents") or {}).items()}
            return cls(embedding_model=raw.get("embedding_model"),
                       embedding_configuration_version=raw.get("embedding_configuration_version"),
                       chunking_version=raw.get("chunking_version", CHUNKING_VERSION),
                       knowledge_version=raw.get("knowledge_version"), documents=documents,
                       updated_at=raw.get("updated_at"))
        except (ValueError, TypeError, OSError):
            # A damaged manifest only costs a rebuild of derived vectors.
            return cls()

    def save(self, directory: str | os.PathLike) -> None:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        self.updated_at = datetime.now(UTC).isoformat()
        payload = asdict(self)
        tmp = path / (MANIFEST_NAME + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path / MANIFEST_NAME)

    def summary(self) -> dict:
        statuses: dict[str, int] = {}
        for record in self.documents.values():
            statuses[record.indexing_status] = statuses.get(record.indexing_status, 0) + 1
        return {"knowledge_version": self.knowledge_version, "embedding_model": self.embedding_model,
                "embedding_configuration_version": self.embedding_configuration_version,
                "chunking_version": self.chunking_version, "documents": len(self.documents),
                "chunks": sum(len(r.chunk_ids) for r in self.documents.values()), "statuses": statuses,
                "updated_at": self.updated_at}
