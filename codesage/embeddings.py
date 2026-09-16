"""
codesage.embeddings
---------------------
A fully local, offline embedding function. Since external model
downloads (HuggingFace, S3, etc.) aren't always available in
sandbox/CI environments, we use a simple but deterministic
feature-hashing representation instead: code-aware tokenization
(splitting camelCase/snake_case) + TF weighting + L2 normalization.

This is not as powerful as a real semantic embedding model, but it
works surprisingly well at the lexical/substring level and is good
enough to test the rest of the retrieval pipeline (chunking, storage,
ranking, eval). As long as we keep the `embed_texts` interface, this
function can be swapped out for a real LLM embedding service (e.g.
Voyage AI's `voyage-code-2`) in a later week with a single-file change.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

DIMENSIONS = 384

# Splits camelCase, snake_case, kebab-case, and plain words
_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def _tokenize(text: str) -> list[str]:
    raw_tokens = re.split(r"[^A-Za-z0-9]+", text)
    tokens: list[str] = []
    for raw in raw_tokens:
        if not raw:
            continue
        parts = _TOKEN_RE.findall(raw) or [raw]
        tokens.extend(p.lower() for p in parts if len(p) > 1)
    return tokens


def _hash_index(token: str, dim: int = DIMENSIONS) -> int:
    digest = hashlib.md5(token.encode("utf-8")).hexdigest()
    return int(digest, 16) % dim


def embed_text(text: str, dim: int = DIMENSIONS) -> list[float]:
    tokens = _tokenize(text)
    if not tokens:
        return [0.0] * dim

    counts = Counter(tokens)
    vector = [0.0] * dim
    for token, count in counts.items():
        idx = _hash_index(token, dim)
        # Log-scaled TF: prevents heavily repeated tokens from dominating
        # the vector, while still giving some weight to one-off tokens.
        vector[idx] += 1.0 + math.log(count)

    norm = math.sqrt(sum(v * v for v in vector))
    if norm > 0:
        vector = [v / norm for v in vector]
    return vector


def embed_texts(texts: list[str], dim: int = DIMENSIONS) -> list[list[float]]:
    return [embed_text(t, dim) for t in texts]