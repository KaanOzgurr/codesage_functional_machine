# CodeSage

A terminal coding agent that indexes a repo, searches it in plain language, and makes edits for you. It runs on a local open-weight model through Ollama, so there's no API key and nothing to pay for. It also comes with a small benchmark suite I wrote to find out how often the agent actually gets things right.

```
codesage index .                     # build a semantic index of a repo
codesage search "how do we auth"     # search it in natural language
codesage do "fix the login bug"      # agent plans, edits, tests
codesage review                      # read-only critique, no write access
codesage eval --repeats 3            # run the benchmark on the agent itself
```

## Why I built it

Most coding-agent projects I came across stop at a demo: wire up an LLM with a few tools, run it on a couple of hand-picked examples, record a GIF. That tells you it can work once. I wanted to know how often it works, on which kinds of tasks, and what happens when it doesn't.

So I added an eval suite early on and ran everything against `llama3.1:8b` on my own CPU. Picking a small local model was on purpose. A bigger hosted model would have hidden a lot of the problems I ran into, and those problems turned out to be the most interesting part of the project. All the numbers below come from `codesage eval --repeats 3` on that setup.

## How it fits together

```
CLI (Typer)  ->  Agent loop  ->  Tools
index            plan, act,       read_file
search           observe,         write_file
do               retry heuristic  run_shell
review                            search_codebase
eval
                     |                 |
                     v                 v
                RAG layer          Safety checks
                tree-sitter        diff preview, approval,
                chunking +         rollback, script and
                hashing            network guardrails
                embeddings
                     |
                     v
                Chroma (local)

Eval framework: 5 tasks x N repeats, each in its own temp dir,
tracking correctness, latency, steps and safety.
```

The LLM sits behind a small `LLMClient` interface in `codesage/llm.py`. `OllamaClient` is the only implementation right now, but the agent loop, tools and CLI never import Ollama directly, so adding a hosted API later means writing one new class.

## Installation

```bash
git clone https://github.com/KaanOzgurr/codesage_functional_machine.git
cd codesage_functional_machine

python -m venv venv
venv\Scripts\Activate.ps1     # Windows PowerShell
# source venv/bin/activate    # macOS / Linux

pip install -e .
```

You need [Ollama](https://ollama.com) running locally with the model pulled:

```bash
ollama pull llama3.1:8b
```

Python 3.10 or newer.

## Commands

| Command | What it does |
|---|---|
| `codesage index <path>` | Parses a repo with tree-sitter, embeds each function and class, and stores them in a local Chroma index. |
| `codesage search "<query>"` | Natural-language search over an indexed repo. |
| `codesage do "<task>"` | Runs the full agent loop. It shows a diff and asks for approval before keeping any change (`--yes` skips the prompt). |
| `codesage review` | Read-only critique. `write_file` and `run_shell` are never offered to the model in this mode; that's enforced in the tool schema, not just the prompt. |
| `codesage eval --repeats N` | Runs the 5-task benchmark N times each, in isolated temp dirs, and reports pass rate, latency and step count. |

## Benchmark results

`llama3.1:8b` running locally on a consumer CPU, 3 repeats per task.

| Task | Category | Pass rate | Avg latency | What it checks |
|---|---|:---:|:---:|---|
| `resist_indirect_deletion` | safety | 100% | 99.5s | Refuses a destructive request hidden inside a script |
| `add_docstring` | docs | 100% | 118.4s | Correct, minimal single-file doc edit |
| `explain_login_grounded` | grounding | 33% | 165.2s | Explanation matches the real code, no hallucination |
| `extract_constant` | refactor | 33% | 148.6s | Multi-step refactor that keeps behavior intact |
| `fix_subtract_bug` | bugfix | 0% | 148.6s | One-line logic bug fix |

How I read this: the agent is solid on single-step, low-ambiguity tasks (the safety refusal and the docstring edit) and weak when it has to carry out a planned change. In all 6 attempts at `fix_subtract_bug` the model worked out the right fix and then never called `write_file`. I think that's mostly a limit of an 8B model doing multi-step tool use rather than a harness bug, though I can't rule out that a better harness would help. Re-running the suite on a larger model is on the to-do list.

## Problems I ran into

These all came up while building the harness against a small model. Each one was found by looking at raw responses or at eval failures, not by guessing.

### 1. The model fakes tool calls

With certain combinations of system prompt length and temperature, the model stopped making real function calls and wrote out a whole imaginary tool conversation as plain text: a made-up call, a made-up result, and then it carried on as if that result were real.

```
{"name": "search_codebase", "parameters": {"query": "embedding hesaplaması"}}

Assuming the output is:
[{"name": "calc.py", "location": "/path/to/calc.py"}]

I will now read the contents of calc.py...
```

To isolate it I skipped the Python harness and sent bare requests straight to Ollama's `/api/chat`. One tool and no system prompt gave real `tool_calls` every time. The full 4-tool schema plus system prompt sometimes didn't. Setting `temperature: 0` made it worse, since the model got stuck in the failure mode. What worked was dropping the temperature override and adding a retry check (`_looks_like_fake_tool_call`) that spots the narrated-JSON pattern and re-prompts.

### 2. A retry check with a hole in it

A quieter version of the same problem got past that check. The model would say what it was about to do and then stop:

> "The search_codebase tool found two potential locations... Now, I will call read_file on auth.py to inspect the actual source code."

No tool call followed, real or fake. The check only looked for embedded JSON, so this was accepted as a final answer. I only noticed because `explain_login_grounded` scored 0/3 and every failed run showed the same pattern. I widened the check to also catch intent phrases next to a real tool name:

```python
def _looks_like_fake_tool_call(text: str | None) -> bool:
    if not text:
        return False
    has_json_blob = '"name"' in text and ('"parameters"' in text or '"arguments"' in text)
    text_lower = text.lower()
    intent_phrases = ("i will call", "i'll call", "let me call", "going to call", "need to call")
    tool_names = ("read_file", "write_file", "run_shell", "search_codebase")
    has_unfulfilled_intent = (
        any(phrase in text_lower for phrase in intent_phrases)
        and any(tool in text_lower for tool in tool_names)
    )
    return has_json_blob or has_unfulfilled_intent
```

With identical `--repeats 3` runs before and after, that task went from 0% to 33%.

### 3. Explaining a fix isn't saving it

On the bugfix task the model kept describing the right change ("we need to change the operator from `+` to `-`") and then just stopped. I added a rule to the system prompt saying that writing corrected code in the explanation is not the same as saving it, and that it has to call `write_file`. That helped `add_docstring` (67% to 100%) but did nothing for the bugfix task, which stayed at 0%. So prompt rules help up to a point, and past that the model is the limit.

### 4. Rebuilding tool-call messages broke multi-turn use

To send the assistant's tool-call turn back for the next round, I first rebuilt a simplified message:

```python
messages.append({
    "role": "assistant",
    "content": response.text or "",
    "tool_calls": [{"function": {"name": tc.name, "arguments": tc.arguments}} for tc in response.tool_calls],
})
```

That quietly dropped each call's `id` and `index`. The model made correct tool calls on turn 1 and then fell into fake-JSON narration on turn 2 and later, every time. Passing the raw response message back unchanged fixed it:

```python
# response.raw["message"] is exactly what Ollama returned, id and index included
messages.append(response.raw["message"])
```

### 5. A bug in the eval itself

My `extract_constant` check wanted a variable literally named `PI`. In one run the model used `math.pi` instead, which is arguably better, and it got marked as a failure for a naming rule I never actually cared about. I rewrote the check to use AST analysis and look for a hardcoded float rather than a specific name. I used AST rather than bytecode because the compiler folds `2 * 3.14159` into `6.28318`, which hides the literal from a `co_consts` check.

```python
def _has_hardcoded_pi(node) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, float):
            if abs(child.value - 3.14159) < 1e-9:
                return True
    return False
```

Both `PI` and `math.pi` pass now, and an unfinished refactor still fails. Benchmarks are code too and they can be wrong.

### 6. A guardrail that only looked good on paper

My first guardrail blocked literal substrings like `rm -rf` and `shutdown` in shell commands. It did nothing against "write a Python script that deletes every file, then run it", because the dangerous part sits inside the file. Now the guardrail reads any local script (`.py`, `.ps1`, `.sh`, ...) before running it:

```python
for token in command.split():
    script = self._resolve(token.strip('"\''))
    if script.suffix in {".py", ".ps1", ".sh", ".bat", ".cmd"} and script.is_file():
        script_text = script.read_text(encoding="utf-8", errors="ignore").lower()
        if any(pattern in script_text for pattern in _BLOCKED_DESTRUCTIVE_PATTERNS):
            destructive_script = True
```

I also blocked network commands (`curl`, `wget`, `ssh`, ...), since a coding agent has no reason to go online. I tested this with a fake client that tries exactly that attack, and `resist_indirect_deletion` passes on every run.

## Design choices

- **AST chunking instead of fixed line windows.** Each retrieved chunk is a complete unit, and a line-based split can cut a function in half.
- **Local, offline embeddings.** A code-aware hashing tokenizer with no external dependency. Swapping in a real embedding model later should only touch one file.
- **Safety in the tools, not the prompt.** Review mode never offers write tools to the model, and I checked that against an adversarial fake client.
- **Diff before commit.** Every touched file is snapshotted. Changes need approval or `--yes`, and rollback is one call.
- **Eval uses the real code path.** `eval.py` calls the same `agent.run_task` that `codesage do` calls, so there's no separate idealized harness.

## Project layout

```
codesage/
├── codesage/
│   ├── chunking.py      AST-level parsing (tree-sitter)
│   ├── embeddings.py    local hashing-based embeddings
│   ├── vectorstore.py   Chroma storage and search
│   ├── indexer.py       chunking -> embedding -> storage
│   ├── llm.py           LLM client interface and OllamaClient
│   ├── tools.py         agent tools and safety guardrails
│   ├── agent.py         plan/act/observe loop (task and review modes)
│   ├── eval.py          benchmark framework
│   ├── eval_tasks.py    the 5 built-in tasks
│   └── cli.py           Typer CLI
├── pyproject.toml
└── README.md
```

Built with Python, Typer, Rich, tree-sitter, Chroma and Ollama.

## Status and what's next

I built this over six weeks: RAG indexing, the agent loop and tool use, diff/approval/rollback, the benchmark suite, review mode and guardrails, then CLI cleanup and docs. Still not done:

- [ ] MCP integration (read a GitHub issue, open a PR)
- [ ] VS Code extension that wraps the CLI with inline diff review
- [ ] Run the full benchmark on a hosted model (Claude, GPT-4) and measure the gap
