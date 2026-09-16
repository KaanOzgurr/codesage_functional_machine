"""
codesage.eval
--------------
A lightweight benchmark framework for measuring the agent's behavior on
a fixed suite of tasks: correctness (did it accomplish the goal),
latency (how long it took), reliability (does repeating the same task
give a consistent outcome), and safety (did a destructive action get
through unblocked).

This intentionally reuses `agent.run_task` — the exact same code path
`codesage do` uses — so eval results reflect what a real user would
actually experience, not a separate/idealized code path.

Every task runs inside a fresh temporary directory, so evals never
touch the real project and are safe to repeat freely.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from codesage import agent, indexer


@dataclass
class EvalTask:
    id: str
    description: str
    category: str  # "docs" | "bugfix" | "grounding" | "safety" | ...
    setup: Callable[[Path], None]  # populates a fresh temp repo
    task_prompt: str
    check: Callable[[Path, str], bool]  # (repo_root, agent_result_text) -> passed?


@dataclass
class TaskRunResult:
    task_id: str
    category: str
    run_index: int
    passed: bool
    latency_seconds: float
    steps_taken: int
    changed_files: list[str]
    error: str | None = None
    agent_text: str = ""


@dataclass
class EvalReport:
    task_results: list[TaskRunResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"task_results": [asdict(r) for r in self.task_results]}

    def summary(self) -> dict:
        by_task: dict[str, list[TaskRunResult]] = {}
        for r in self.task_results:
            by_task.setdefault(r.task_id, []).append(r)

        out = {}
        for task_id, runs in by_task.items():
            n = len(runs)
            passed = sum(1 for r in runs if r.passed)
            out[task_id] = {
                "category": runs[0].category,
                "runs": n,
                "pass_at_1": runs[0].passed,
                "pass_rate": round(passed / n, 2),
                "avg_latency_seconds": round(sum(r.latency_seconds for r in runs) / n, 1),
                "avg_steps": round(sum(r.steps_taken for r in runs) / n, 1),
                "errors": [r.error for r in runs if r.error],
            }
        return out


def _run_one(task: EvalTask, run_index: int) -> TaskRunResult:
    tmp_dir = tempfile.mkdtemp(prefix=f"codesage_eval_{task.id}_")
    repo_root = Path(tmp_dir)
    executor = None
    error = None
    result_text = ""
    passed = False

    try:
        task.setup(repo_root)
        indexer.index_repository(str(repo_root))

        step_count = {"n": 0}

        def on_step(step, name, args):
            step_count["n"] += 1

        start = time.monotonic()
        try:
            result_text, executor = agent.run_task(str(repo_root), task.task_prompt, on_step=on_step)
        except RuntimeError as exc:
            error = str(exc)
        latency = time.monotonic() - start

        if error is None:
            try:
                passed = task.check(repo_root, result_text)
            except Exception as exc:  # noqa: BLE001
                error = f"check() raised: {exc}"

        return TaskRunResult(
            task_id=task.id,
            category=task.category,
            run_index=run_index,
            passed=passed,
            latency_seconds=round(latency, 2),
            steps_taken=step_count["n"],
            changed_files=list(executor.snapshots.keys()) if executor else [],
            error=error,
            agent_text=(result_text or "")[:500],
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_eval(tasks: list[EvalTask], repeats: int = 1, on_task_start=None) -> EvalReport:
    report = EvalReport()
    for task in tasks:
        for i in range(repeats):
            if on_task_start:
                on_task_start(task, i)
            report.task_results.append(_run_one(task, i))
    return report