"""
codesage.agent
----------------
The core plan -> act -> observe loop. Given a natural-language task,
the agent talks to an LLM that can call tools (read_file, write_file,
run_shell, search_codebase) and keeps iterating — feeding tool results
back in — until it decides the task is done (replies with plain text,
no tool call) or a max-step guardrail is hit.

This is intentionally provider-agnostic: it only talks to the
`LLMClient` interface from `codesage.llm`, so switching from a local
Ollama model to a hosted API later doesn't require touching this file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from codesage.llm import get_client, LLMResponse
from codesage.tools import TOOL_SCHEMAS, ToolExecutor

SYSTEM_PROMPT = """You are CodeSage, an autonomous coding agent working inside a single repository.
You can call tools to read/write files, run shell commands, and semantically search the codebase.

Rules:
- Call ONE tool at a time. After calling a tool, wait and look at its real result before deciding your next action — never guess a file path for a second call before seeing the first call's output.
- Never describe what a function's code does until you have called read_file on it and are looking at the real output — guessing from the function name alone is not allowed.
- Writing corrected code in your explanation is NOT the same as saving it. If a task requires a code change, you must actually call write_file with the new content — do not move on to testing or finishing until you have done so.
- If you're not sure where relevant code lives, call search_codebase first.
- search_codebase only returns file names and locations, not code content — call read_file to see the actual code before describing it.
- Make the smallest change that correctly accomplishes the task.
- After writing code, use run_shell to run relevant tests if any exist in the repo.
- When the task is fully done, reply with plain text (no tool call) summarizing what you changed and why. Do not call any tool once the task is complete.
- If you get stuck after a few attempts, explain what you tried and what's blocking you, instead of repeating the same failing action.
"""

REVIEW_SYSTEM_PROMPT = """You are CodeSage, acting as a senior code reviewer. In this mode you can
ONLY read files and search the codebase — you have no write_file or run_shell tool available, so you
cannot change anything. Do not suggest tool calls for tools you don't have.

Rules:
- Call ONE tool at a time and look at its real result before your next action.
- Read enough of the codebase (search_codebase, then read_file on the files that matter) to give a
  grounded, specific review — never critique code you have not actually read.
- When you have enough context, reply with plain text (no tool call): a structured review covering
  strengths, weaknesses/risks, and concrete, actionable suggestions.
"""

MAX_STEPS = 12
MAX_RETRIES_PER_STEP = 3

# Called as on_step(step_number, tool_name, arguments) right before a tool runs.
StepCallback = Callable[[int, str, dict], None]


def _looks_like_fake_tool_call(text: str | None) -> bool:
    """Heuristic: smaller local models sometimes fail a tool-calling turn
    in one of two ways instead of emitting a real tool_call:
    (1) narrating a fake call as embedded JSON (e.g. `{"name": "...",
        "parameters": {...}}`) inside otherwise plain text, or
    (2) announcing intent without ever calling anything — e.g. "Now I
        will call read_file on auth.py" and then just stopping.
    Both are worth retrying rather than trusting as a genuine final
    answer; catching only pattern (1) let pattern (2) slip through as
    a silently "successful" but ungrounded response."""
    if not text:
        return False
    has_json_blob = '"name"' in text and ('"parameters"' in text or '"arguments"' in text)
    text_lower = text.lower()
    intent_phrases = ("i will call", "i'll call", "let me call", "now i will call", "going to call", "need to call")
    tool_names = ("read_file", "write_file", "run_shell", "search_codebase")
    has_unfulfilled_intent = (
        any(phrase in text_lower for phrase in intent_phrases)
        and any(tool in text_lower for tool in tool_names)
    )
    return has_json_blob or has_unfulfilled_intent


def _run(
    repo_path: str,
    task: str,
    system_prompt: str,
    tool_schemas: list[dict],
    on_step: StepCallback | None = None,
) -> tuple[str, ToolExecutor]:
    """Shared plan -> act -> observe loop. `tool_schemas` controls which
    tools the model is even offered — this is how review mode enforces
    read-only access at the tool level, not just via prompt wording."""
    repo_root = Path(repo_path).resolve()
    executor = ToolExecutor(repo_root)
    client = get_client()
    allowed_names = {t["function"]["name"] for t in tool_schemas}

    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": task},
    ]

    for step in range(1, MAX_STEPS + 1):
        response: LLMResponse = client.chat(messages, tools=tool_schemas)

        retries = 0
        while (
            not response.tool_calls
            and _looks_like_fake_tool_call(response.text)
            and retries < MAX_RETRIES_PER_STEP
        ):
            retries += 1
            if on_step:
                on_step(step, "[retry]", {"reason": "model narrated a fake tool call as text"})
            response = client.chat(messages, tools=tool_schemas)

        if response.tool_calls:
            messages.append(response.raw["message"])
            for tc in response.tool_calls:
                if tc.name not in allowed_names:
                    result = f"[error] Tool '{tc.name}' is not available in this mode."
                else:
                    if on_step:
                        on_step(step, tc.name, tc.arguments)
                    result = executor.execute(tc.name, tc.arguments)
                messages.append({
                    "role": "tool",
                    "name": tc.name,
                    "content": result,
                })
            continue

        return response.text or "(the model returned an empty response)", executor

    return (
        f"[stopped] Reached the {MAX_STEPS}-step limit without the agent "
        f"signaling completion. Inspect the repo for partial changes, or "
        f"try breaking the task into smaller steps."
    ), executor


def run_task(repo_path: str, task: str, on_step: StepCallback | None = None) -> tuple[str, ToolExecutor]:
    """Runs the full read/write agent loop (`codesage do`)."""
    return _run(repo_path, task, SYSTEM_PROMPT, TOOL_SCHEMAS, on_step)


def run_review(repo_path: str, task: str, on_step: StepCallback | None = None) -> tuple[str, ToolExecutor]:
    """Runs a read-only review loop (`codesage review`) — write_file and
    run_shell are not offered to the model at all in this mode."""
    review_tools = [t for t in TOOL_SCHEMAS if t["function"]["name"] in ("read_file", "search_codebase")]
    return _run(repo_path, task, REVIEW_SYSTEM_PROMPT, review_tools, on_step)