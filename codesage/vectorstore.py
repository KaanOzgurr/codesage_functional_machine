"""
codesage.vectorstore
---------------------
A thin layer that writes chunks into a persistent Chroma collection and
queries that collection. We compute embeddings via the
`codesage.embeddings` module and hand Chroma *ready-made vectors*
(bypassing Chroma's own default download mechanism) — so the pipeline
works fully offline even in restricted network environments. Later on,
swapping `codesage.embeddings.embed_texts` for an LLM-based embedding
service requires no changes to this file at all.
"""

from __future__ import annotations

from pathlib import Path

import chromadb

from codesage import embeddings
from codesage.chunking import Chunk

COLLECTION_NAME = "codebase"


def _index_dir(repo_root: Path) -> Path:
    return repo_root / ".codesage" / "index"


def get_client(repo_root: Path) -> chromadb.ClientAPI:
    index_dir = _index_dir(repo_root)
    index_dir.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(path=str(index_dir))


def get_collection(repo_root: Path):
    client = get_client(repo_root)
    return client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )


def _embedding_text(chunk: Chunk) -> str:
    """Builds the text that gets embedded: name + docstring + code.
    Putting the name and docstring first strengthens semantic matching
    for natural-language queries (e.g. 'where do we validate user
    login')."""
    parts = [f"{chunk.kind}: {chunk.name}"]
    if chunk.parent:
        parts.append(f"class: {chunk.parent}")
    if chunk.docstring:
        parts.append(chunk.docstring)
    parts.append(chunk.code)
    return "\n".join(parts)


def upsert_chunks(repo_root: Path, chunks: list[Chunk]) -> None:
    if not chunks:
        return
    collection = get_collection(repo_root)
    texts = [_embedding_text(c) for c in chunks]
    collection.upsert(
        ids=[c.id for c in chunks],
        embeddings=embeddings.embed_texts(texts),
        documents=texts,
        metadatas=[c.to_metadata() for c in chunks],
    )


def reset_index(repo_root: Path) -> None:
    client = get_client(repo_root)
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass


def search(repo_root: Path, query: str, top_k: int = 5) -> list[dict]:
    collection = get_collection(repo_root)
    if collection.count() == 0:
        return []
    query_embedding = embeddings.embed_text(query)
    result = collection.query(
        query_embeddings=[query_embedding],
        n_results=min(top_k, collection.count()),
    )

    hits = []
    ids = result["ids"][0]
    docs = result["documents"][0]
    metas = result["metadatas"][0]
    dists = result["distances"][0]
    for id_, doc, meta, dist in zip(ids, docs, metas, dists):
        hits.append({
            "id": id_,
            "document": doc,
            "metadata": meta,
            "distance": dist,
        })
    return hits