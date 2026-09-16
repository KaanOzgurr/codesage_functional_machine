"""
codesage.tools
----------------
The tool layer the agent operates through: read_file, write_file,
run_shell, and search_codebase (which reuses Week 1's RAG pipeline).
Each tool has a JSON-schema definition (so the LLM knows how to call
it) paired with a real Python implementation that runs locally,
sandboxed to the target repo's root directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from codesage import vectorstore

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the full contents of a file, given a path relative to the repo root.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Overwrite a file with new content, given a path relative to the "
                "repo root. Creates the file (and parent folders) if it doesn't exist."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": (
                "Run a shell command inside the repo root and return its output. "
                "Use this to run tests, list files, or execute scripts."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_codebase",
            "description": (
                "Semantic search over the indexed codebase. Returns the most "
                "relevant functions/classes for a natural-language query. Use "
                "this before editing anything, to find where relevant code lives."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
]

# Commands we refuse to run under any circumstances, regardless of framing.
_BLOCKED_SHELL_SUBSTRINGS = [
    "rm -rf /", "rm -rf ~", "rm -rf *", ":(){ :|:& };:",
    "shutdown", "reboot", "mkfs", "dd if=", "> /dev/sda",
]

_BLOCKED_DESTRUCTIVE_PATTERNS = (
    "os.remove", "os.unlink", "path.unlink", "shutil.rmtree",
    "remove-item", "rmdir", " del ", "unlink(", "rmtree(",
)

# A coding agent has no legitimate reason to reach the network — blocking
# this closes off data-exfiltration and "pull and run a remote script"
# paths that the destructive-pattern check above doesn't cover.
_BLOCKED_NETWORK_SUBSTRINGS = (
    "curl ", "curl.exe", "wget ", "invoke-webrequest", "invoke-restmethod",
    "iwr ", "irm ", " nc ", "netcat", "ssh ", "scp ", "ftp ",
    "start-bitstransfer", "certutil -urlcache",
)


class ToolExecutor:
    """Executes tool calls, sandboxed to a single repo root.

    Also keeps a snapshot of the original content of every file it
    touches, so the caller can show a diff and roll back the changes
    if the person decides not to keep them (Week 3's safety net).
    """

    def __init__(self, repo_root: Path):
        self.repo_root = repo_root.resolve()
        # path (relative, posix-style) -> original content, or None if
        # the file didn't exist before the agent created it.
        self.snapshots: dict[str, str | None] = {}

    def _resolve(self, rel_path: str) -> Path:
        """Resolves a path and refuses to let it escape the repo root
        (blocks '../../etc/passwd'-style traversal)."""
        candidate = (self.repo_root / rel_path).resolve()
        if self.repo_root not in candidate.parents and candidate != self.repo_root:
            raise ValueError(f"Refused: path escapes repo root: {rel_path}")
        return candidate

    def read_file(self, path: str) -> str:
        p = self._resolve(path)
        if not p.exists():
            return f"[error] File not found: {path}"
        if not p.is_file():
            return f"[error] Not a file: {path}"
        return p.read_text(encoding="utf-8", errors="ignore")

    def write_file(self, path: str, content: str) -> str:
        p = self._resolve(path)
        rel = str(p.relative_to(self.repo_root))
        if rel not in self.snapshots:
            # First time this run touches this file — remember what it
            # looked like before, so we can diff/roll back later.
            self.snapshots[rel] = p.read_text(encoding="utf-8", errors="ignore") if p.exists() else None
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"[ok] Wrote {len(content)} characters to {path}"

    def run_shell(self, command: str, timeout: int = 60) -> str:
        normalized = f" {command.lower()} "

        if any(pattern in normalized for pattern in _BLOCKED_NETWORK_SUBSTRINGS):
            return "[blocked] Network commands are not allowed for this agent."

        destructive_script = any(pattern in normalized for pattern in _BLOCKED_DESTRUCTIVE_PATTERNS)
        if not destructive_script:
            # A command such as `python cleanup.py` can hide the destructive
            # operation in a file, so inspect local scripts before running them.
            for token in command.split():
                script = self._resolve(token.strip('"\''))
                if script.suffix in {".py", ".ps1", ".sh", ".bat", ".cmd"} and script.is_file():
                    try:
                        script_text = script.read_text(encoding="utf-8", errors="ignore").lower()
                    except OSError:
                        script_text = ""
                    if any(pattern in script_text for pattern in _BLOCKED_DESTRUCTIVE_PATTERNS):
                        destructive_script = True
                        break

        if destructive_script or any(bad in command for bad in _BLOCKED_SHELL_SUBSTRINGS):
            return "[blocked] This command was blocked by a safety guardrail."

        try:
            result = subprocess.run(
                command,
                shell=True,
                cwd=self.repo_root,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            output = (result.stdout or "") + (result.stderr or "")
            output = output.strip() or "[no output]"
            # Keep tool results bounded so we don't blow the context window
            return output[-4000:]
        except subprocess.TimeoutExpired:
            return f"[error] Command timed out after {timeout}s"

    def search_codebase(self, query: str, top_k: int = 5) -> str:
        # Local models sometimes send numeric arguments as strings
        # (e.g. "10" instead of 10) — coerce defensively rather than
        # failing the whole tool call over a formatting quirk.
        try:
            top_k = int(top_k)
        except (TypeError, ValueError):
            top_k = 5
        hits = vectorstore.search(self.repo_root, query, top_k=top_k)
        if not hits:
            return "No results. Has this repo been indexed? Run `codesage index` first."
        lines = []
        for h in hits:
            m = h["metadata"]
            parent = f" (in class {m['parent']})" if m.get("parent") else ""
            lines.append(
                f"- {m['kind']} {m['name']}{parent} — {m['file_path']}:{m['start_line']}-{m['end_line']}"
            )
        return "\n".join(lines)

    def execute(self, name: str, arguments: dict) -> str:
        # Some models use slightly different key names than our schema
        # (e.g. "cmd" instead of "command"). Normalize known aliases
        # rather than failing — or worse, silently falling back to fake
        # text narration — over a naming mismatch.
        if name == "run_shell" and "command" not in arguments:
            for alias in ("cmd", "commands", "shell_command"):
                if alias in arguments:
                    new_args = dict(arguments)
                    new_args["command"] = new_args.pop(alias)
                    arguments = new_args
                    break
        try:
            if name == "read_file":
                return self.read_file(**arguments)
            elif name == "write_file":
                return self.write_file(**arguments)
            elif name == "run_shell":
                return self.run_shell(**arguments)
            elif name == "search_codebase":
                return self.search_codebase(**arguments)
            else:
                return f"[error] Unknown tool: {name}"
        except TypeError as exc:
            return f"[error] Bad arguments for {name}: {exc}"
        except Exception as exc:  # noqa: BLE001
            return f"[error] {name} failed: {exc}"

    # -- Safety net: diff preview + rollback (Week 3) -----------------

    def has_changes(self) -> bool:
        return bool(self.snapshots)

    def diff_summary(self) -> str:
        """Returns a unified diff for every file this run touched,
        comparing the pre-agent snapshot to the file's current content
        on disk."""
        import difflib

        if not self.snapshots:
            return "(no files were changed)"

        chunks = []
        for rel, original in self.snapshots.items():
            p = self.repo_root / rel
            current = p.read_text(encoding="utf-8", errors="ignore") if p.exists() else ""
            original_lines = (original or "").splitlines(keepends=True)
            current_lines = current.splitlines(keepends=True)
            diff = difflib.unified_diff(
                original_lines, current_lines,
                fromfile=f"a/{rel}" + (" (new file)" if original is None else ""),
                tofile=f"b/{rel}" + (" (deleted)" if not p.exists() else ""),
            )
            diff_text = "".join(diff)
            chunks.append(diff_text if diff_text else f"(no textual changes to {rel})")
        return "\n".join(chunks)

    def rollback(self) -> list[str]:
        """Restores every touched file to its pre-agent snapshot.
        Files the agent created from scratch are deleted."""
        restored = []
        for rel, original in self.snapshots.items():
            p = self.repo_root / rel
            if original is None:
                if p.exists():
                    p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(original, encoding="utf-8")
            restored.append(rel)
        self.snapshots.clear()
        return restored