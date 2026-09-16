# Building a Local Coding Agent — and Finding Out Exactly Where It Breaks

*A 6-week deep dive into agentic workflows, harness engineering, and why benchmarks matter more than demos.*

## The setup

I wanted to build something that touched every part of the "AI-powered developer tools" stack: retrieval over a codebase, an agent that can actually edit files, a safety layer for when it inevitably tries something dumb, and — the part almost everyone skips — a way to *measure* whether any of it actually works.

The constraint that made this interesting: **no paid API**. Everything runs against `llama3.1:8b` through Ollama, on a single consumer machine, completely offline. That constraint turned out to be the best decision I made, because it meant every failure mode was real, reproducible, and mine to diagnose — not smoothed over by a much larger model's forgiving capabilities.

## What "agentic" actually costs you

The RAG pipeline (AST-level chunking with tree-sitter, local embeddings, Chroma) came together in a day and mostly just worked. The agent loop is where things got interesting.

The first time I wired up tool-calling, the model would occasionally stop calling tools altogether and instead **narrate an entire fake conversation as plain text** — inventing a tool call, inventing its result, and confidently building on a result that never happened. It looked like a bug in my code. It wasn't. A raw, minimal request to the same model with the same tools worked fine; the failure only showed up with a longer system prompt and a longer conversation history.

That sent me down a diagnostic path I didn't expect for a "just call the API" task: isolating variables with raw HTTP requests outside my own code, discovering that reconstructing the assistant's tool-call message in a slightly different shape than Ollama's own format was silently corrupting the model's sense of the conversation, and eventually landing on a retry heuristic that detects "this looks like a fake tool call" and re-prompts rather than trusting it.

## The lesson that mattered most: build the eval before you trust the demo

It's easy to run an agent five times, watch it succeed three times, and walk away thinking it works. I built a small benchmark suite instead — five tasks, each repeated three times, run in isolated temp directories — and measured pass rate, latency, and step count per task.

The result was humbling in a useful way:

- A safety-refusal task and a simple doc-edit task: **100% reliable.**
- A one-line bug fix task: **0% reliable across 6 total attempts.** Not once did the model actually save the fix it correctly described in its own reasoning.

That gap is the real finding. It's not that the agent "doesn't work" — it's that its reliability is *task-shape-dependent* in a way that only shows up when you force yourself to count. A demo where you cherry-pick the one task that happens to go well would never have surfaced this.

Along the way the eval framework caught its own bugs, too — one of my correctness checks required a variable literally named `PI`, and penalized the model for using `math.pi` instead, which was arguably the better answer. Fixing that wasn't just fixing a test; it was a small reminder that an automated grader is itself something you have to keep honest.

## What's next

The natural comparison I didn't get to yet: rerun the same five-task benchmark against a larger, hosted model and see exactly how much of that 0%-on-bugfix gap closes. My guess is most of it — but "my guess" is precisely the kind of claim this whole project was built to replace with a number.

---

*Code: [github.com/yourname/codesage](#) — full architecture notes, engineering findings, and benchmark results in the README.*
