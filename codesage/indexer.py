"""
codesage.indexer
------------------
Orchestration function that wires together the chunking and vectorstore
layers. The CLI calls this module; in later weeks the agent's
tool-layer will also call `vectorstore.search` directly for retrieval.
"""

from __future__ import annotations

from pathlib import Path

from codesage import chunking, vectorstore


def index_repository(repo_path: str, reset: bool = False) -> dict:
    repo_root = Path(repo_path).resolve()
    if not repo_root.exists():
        raise FileNotFoundError(f"Path not found: {repo_root}")

    if reset:
        vectorstore.reset_index(repo_root)

    chunks = chunking.chunk_repository(repo_root)
    vectorstore.upsert_chunks(repo_root, chunks)

    by_kind: dict[str, int] = {}
    files = set()
    for c in chunks:
        by_kind[c.kind] = by_kind.get(c.kind, 0) + 1
        files.add(c.file_path)

    return {
        "repo_root": str(repo_root),
        "file_count": len(files),
        "chunk_count": len(chunks),
        "by_kind": by_kind,
    }