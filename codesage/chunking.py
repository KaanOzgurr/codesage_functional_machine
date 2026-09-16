"""
codesage.chunking
------------------
Splits a codebase into meaningful pieces (Chunk) at the function/class
(AST) level rather than at the file level. Parsing with tree-sitter and
walking the resulting syntax tree — instead of naively splitting by
lines — is a core design decision that directly improves retrieval
quality: we always end up with a whole, compilable unit instead of a
chunk cut off in the middle of a function.

Only Python is supported for now; adding a new extension to
EXT_TO_LANGUAGE (plus a corresponding entry in _LANGUAGE_MODULES) is
enough to support other languages (JS/TS/Go, etc.), as long as the
matching `tree-sitter-<lang>` package is installed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_python as tspython
from tree_sitter import Language, Parser

# Supported file extensions -> tree-sitter language name
EXT_TO_LANGUAGE = {
    ".py": "python",
}

# Language name -> the module that provides its compiled grammar.
# Adding support for another language (e.g. JS/TS/Go) means installing
# its `tree-sitter-<lang>` package and adding one entry here.
_LANGUAGE_MODULES = {
    "python": tspython,
}

_parser_cache: dict[str, Parser] = {}


def get_parser(language: str) -> Parser:
    """Returns a cached tree-sitter Parser for the given language name."""
    if language not in _parser_cache:
        module = _LANGUAGE_MODULES[language]
        lang = Language(module.language())
        _parser_cache[language] = Parser(lang)
    return _parser_cache[language]


# Directories we avoid scanning
IGNORED_DIRS = {
    ".git", "__pycache__", "venv", ".venv", "node_modules",
    "dist", "build", ".mypy_cache", ".pytest_cache", "site-packages",
}

# Node types we extract as chunks (for Python)
CHUNK_NODE_TYPES = {"function_definition", "class_definition"}


@dataclass
class Chunk:
    """A self-contained unit extracted from the codebase."""

    id: str
    file_path: str
    language: str
    kind: str          # "function" | "class" | "module"
    name: str
    start_line: int
    end_line: int
    code: str
    docstring: str | None = None
    parent: str | None = None  # enclosing class name (for methods)

    def to_metadata(self) -> dict:
        return {
            "file_path": self.file_path,
            "language": self.language,
            "kind": self.kind,
            "name": self.name,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "parent": self.parent or "",
        }


def _make_id(file_path: str, start_line: int, name: str) -> str:
    raw = f"{file_path}:{start_line}:{name}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _extract_docstring(node, source: bytes) -> str | None:
    """If the first statement in a function/class body is a string
    literal, treat it as the docstring (Python convention)."""
    body = node.child_by_field_name("body")
    if body is None or body.child_count == 0:
        return None
    first_stmt = body.children[0]
    if first_stmt.type == "expression_statement" and first_stmt.child_count > 0:
        expr = first_stmt.children[0]
        if expr.type == "string":
            text = source[expr.start_byte:expr.end_byte].decode("utf-8", "ignore")
            return text.strip("\"'").strip()
    return None


def _walk(node, source: bytes, file_path: str, language: str,
          parent_name: str | None, chunks: list[Chunk]) -> None:
    for child in node.children:
        if child.type in CHUNK_NODE_TYPES:
            name_node = child.child_by_field_name("name")
            name = source[name_node.start_byte:name_node.end_byte].decode("utf-8") \
                if name_node else "<anonymous>"
            code = source[child.start_byte:child.end_byte].decode("utf-8", "ignore")
            kind = "class" if child.type == "class_definition" else "function"
            chunk = Chunk(
                id=_make_id(file_path, child.start_point[0] + 1, name),
                file_path=file_path,
                language=language,
                kind=kind,
                name=name,
                start_line=child.start_point[0] + 1,
                end_line=child.end_point[0] + 1,
                code=code,
                docstring=_extract_docstring(child, source),
                parent=parent_name,
            )
            chunks.append(chunk)
            # Also capture methods inside classes as separate chunks
            new_parent = name if kind == "class" else parent_name
            _walk(child, source, file_path, language, new_parent, chunks)
        else:
            _walk(child, source, file_path, language, parent_name, chunks)


def chunk_file(path: Path, repo_root: Path) -> list[Chunk]:
    """Parses a single file and returns a list of Chunks."""
    language = EXT_TO_LANGUAGE.get(path.suffix)
    if language is None:
        return []

    source = path.read_bytes()
    parser = get_parser(language)
    tree = parser.parse(source)

    rel_path = str(path.relative_to(repo_root))
    chunks: list[Chunk] = []
    _walk(tree.root_node, source, rel_path, language, None, chunks)

    # If the file has no functions/classes at all (e.g. a plain script),
    # add the whole module as a single chunk so we don't lose information.
    if not chunks and source.strip():
        chunks.append(Chunk(
            id=_make_id(rel_path, 1, "<module>"),
            file_path=rel_path,
            language=language,
            kind="module",
            name=path.name,
            start_line=1,
            end_line=source.count(b"\n") + 1,
            code=source.decode("utf-8", "ignore"),
        ))

    return chunks


def chunk_repository(repo_root: Path) -> list[Chunk]:
    """Scans every supported file in a repo and returns a list of Chunks."""
    repo_root = repo_root.resolve()
    all_chunks: list[Chunk] = []

    for path in repo_root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.suffix not in EXT_TO_LANGUAGE:
            continue
        try:
            all_chunks.extend(chunk_file(path, repo_root))
        except Exception as exc:  # noqa: BLE001 - keep going on parse errors
            print(f"[warning] failed to parse {path}: {exc}")

    return all_chunks