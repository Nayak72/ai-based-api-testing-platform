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


def corpus_content_version(documents: list[KnowledgeDocument]) -> str:
    """Version of the knowledge *content* only, independent of chunking or embedder."""
    material = "\n".join(
        f"{doc.document_id}:{doc.content_hash}" for doc in sorted(documents, key=lambda d: d.document_id))
    return "corpus-" + hashlib.sha256(material.encode()).hexdigest()[:16]


def corpus_version(documents: list[KnowledgeDocument]) -> str:
    """Version of the knowledge *content* and chunking, independent of the embedder."""
    material = CHUNKING_VERSION + "\n" + "\n".join(
        f"{doc.document_id}:{doc.content_hash}" for doc in sorted(documents, key=lambda d: d.document_id))
    return "kb-" + hashlib.sha256(material.encode()).hexdigest()[:16]


def compute_vector_index_version(
    corpus_content_ver: str,
    chunking_cfg_ver: str,
    embedding_cfg_ver: str,
    distance_space: str = "cosine",
) -> str:
    """Composite version identity for the derived vector index."""
    material = "|".join([corpus_content_ver, chunking_cfg_ver, embedding_cfg_ver, distance_space])
    return "vidx-" + hashlib.sha256(material.encode()).hexdigest()[:16]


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
    chunking_configuration_version: str | None = None


@dataclass
class KnowledgeManifest:
    embedding_model: str | None = None
    embedding_configuration_version: str | None = None
    chunking_version: str = CHUNKING_VERSION
    chunking_configuration_version: str | None = None
    corpus_content_version: str | None = None
    vector_index_version: str | None = None
    knowledge_version: str | None = None
    active_revision: int = 0
    active_collections: dict[str, str] = field(default_factory=lambda: {c: c for c in PUBLIC_COLLECTIONS})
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
            active_cols = raw.get("active_collections") or {c: c for c in PUBLIC_COLLECTIONS}
            return cls(embedding_model=raw.get("embedding_model"),
                       embedding_configuration_version=raw.get("embedding_configuration_version"),
                       chunking_version=raw.get("chunking_version", CHUNKING_VERSION),
                       chunking_configuration_version=raw.get("chunking_configuration_version"),
                       corpus_content_version=raw.get("corpus_content_version"),
                       vector_index_version=raw.get("vector_index_version"),
                       knowledge_version=raw.get("knowledge_version"),
                       active_revision=int(raw.get("active_revision", 0) or 0),
                       active_collections=dict(active_cols),
                       documents=documents,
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
        return {"knowledge_version": self.knowledge_version,
                "corpus_content_version": self.corpus_content_version,
                "chunking_configuration_version": self.chunking_configuration_version,
                "embedding_model": self.embedding_model,
                "embedding_configuration_version": self.embedding_configuration_version,
                "vector_index_version": self.vector_index_version,
                "active_revision": self.active_revision,
                "active_collections": dict(self.active_collections),
                "chunking_version": self.chunking_version, "documents": len(self.documents),
                "chunks": sum(len(r.chunk_ids) for r in self.documents.values()), "statuses": statuses,
                "updated_at": self.updated_at}
