"""
codesage.cli
-------------
CodeSage's command-line interface: index/search (Week 1), do (Week 2-3),
eval (Week 4), and review (Week 5).
"""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.table import Table

from codesage import agent, indexer, vectorstore
from pathlib import Path

app = typer.Typer(
    name="codesage",
    help="RAG-powered, terminal-based coding agent.",
    add_completion=False,
)
console = Console()


def _version_callback(value: bool):
    if value:
        from codesage import __version__
        console.print(f"CodeSage v{__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True,
        help="Show the CodeSage version and exit.",
    ),
):
    pass


_STEP_ICONS = {
    "read_file": "📖",
    "write_file": "✍️",
    "run_shell": "💻",
    "search_codebase": "🔍",
    "[retry]": "🔁",
}


def _print_step(step: int, tool_name: str, args: dict) -> None:
    icon = _STEP_ICONS.get(tool_name, "🔧")
    console.print(f"[dim]{icon} step {step}: {tool_name}({args})[/dim]")


@app.command()
def index(
    path: str = typer.Argument(".", help="Path of the repo/folder to index"),
    reset: bool = typer.Option(False, "--reset", help="Delete and rebuild the existing index"),
):
    """Scans a codebase, splits it into AST-level chunks, embeds them,
    and writes them to the local vector database."""
    with console.status(f"[bold cyan]Scanning and indexing {path}..."):
        stats = indexer.index_repository(path, reset=reset)

    console.print(f"[bold green]✓[/bold green] Indexing complete: [bold]{stats['repo_root']}[/bold]")

    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Files scanned", str(stats["file_count"]))
    table.add_row("Total chunks", str(stats["chunk_count"]))
    for kind, count in stats["by_kind"].items():
        table.add_row(f"  └─ {kind}", str(count))
    console.print(table)


@app.command()
def search(
    query: str = typer.Argument(..., help="Natural-language search query"),
    path: str = typer.Option(".", "--path", "-p", help="Path of the indexed repo"),
    top_k: int = typer.Option(5, "--top-k", "-k", help="Number of results to return"),
):
    """Runs a semantic search over an indexed codebase."""
    repo_root = Path(path).resolve()
    index_dir = repo_root / ".codesage"
    if not index_dir.exists():
        console.print(
            f"[bold red]✗[/bold red] No index found for this folder. "
            f"Run this first: [bold]codesage index {path}[/bold]"
        )
        raise typer.Exit(code=1)

    hits = vectorstore.search(repo_root, query, top_k=top_k)
    if not hits:
        console.print("[yellow]No results found.[/yellow]")
        raise typer.Exit()

    for i, hit in enumerate(hits, start=1):
        meta = hit["metadata"]
        score = 1 - hit["distance"]  # cosine distance -> similarity score
        header = f"[bold]{i}. {meta['kind']} {meta['name']}[/bold]"
        if meta.get("parent"):
            header += f" [dim](class: {meta['parent']})[/dim]"
        header += f"  —  {meta['file_path']}:{meta['start_line']}-{meta['end_line']}"
        header += f"  [dim](similarity: {score:.2f})[/dim]"
        console.print(header)

        snippet_lines = hit["document"].splitlines()
        snippet = "\n".join(snippet_lines[:8])
        console.print(f"[dim]{snippet}[/dim]")
        if len(snippet_lines) > 8:
            console.print("[dim]  ...[/dim]")
        console.print()


@app.command(name="do")
def do_task(
    task: str = typer.Argument(..., help="Natural-language task for the agent to perform"),
    path: str = typer.Option(".", "--path", "-p", help="Repo path the agent operates in"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Auto-approve changes without prompting"),
):
    """Runs the agent loop: the model plans, calls tools, observes results,
    and iterates until the task is done. Any file changes are shown as a
    diff and require approval before being kept (Week 3's safety net) —
    unless --yes is passed."""
    repo_root = Path(path).resolve()
    if not (repo_root / ".codesage").exists():
        console.print(f"[yellow]No index found — indexing {path} first...[/yellow]")
        indexer.index_repository(path)

    def on_step(step: int, tool_name: str, args: dict) -> None:
        _print_step(step, tool_name, args)

    console.print(f"[bold cyan]Task:[/bold cyan] {task}\n")
    try:
        result, executor = agent.run_task(str(repo_root), task, on_step=on_step)
    except RuntimeError as exc:
        console.print(f"[bold red]✗[/bold red] {exc}")
        raise typer.Exit(code=1)

    console.print(f"\n[bold green]Result:[/bold green]\n{result}")

    if not executor.has_changes():
        return

    console.print("\n[bold yellow]--- Changes made ---[/bold yellow]")
    console.print(executor.diff_summary())

    if yes:
        console.print("\n[green]✓ Auto-approved (--yes).[/green]")
        return

    keep = typer.confirm("\nKeep these changes?", default=True)
    if not keep:
        restored = executor.rollback()
        console.print(f"[yellow]↺ Rolled back {len(restored)} file(s):[/yellow] {', '.join(restored)}")
    else:
        console.print("[green]✓ Changes kept.[/green]")


@app.command(name="eval")
def run_eval_command(
    repeats: int = typer.Option(1, "--repeats", "-r", help="How many times to repeat each task (for reliability measurement)"),
    output: str = typer.Option("eval_report.json", "--output", "-o", help="Path to write the full JSON report"),
):
    """Runs the built-in benchmark suite (Week 4) and prints a scorecard.
    Every task runs in an isolated temp directory — this never touches
    your real project."""
    from codesage import eval as eval_mod
    from codesage.eval_tasks import DEFAULT_TASKS

    total = len(DEFAULT_TASKS) * repeats
    console.print(f"Running {len(DEFAULT_TASKS)} task(s) × {repeats} repeat(s) = {total} total run(s).")
    console.print("[dim]Each run is a full agent conversation — this can take a while on a local model.[/dim]\n")

    def on_task_start(task, run_index):
        console.print(f"[bold cyan]▶ {task.id}[/bold cyan] (run {run_index + 1}/{repeats}) — {task.description}")

    report = eval_mod.run_eval(DEFAULT_TASKS, repeats=repeats, on_task_start=on_task_start)
    summary = report.summary()

    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("Task")
    table.add_column("Category")
    table.add_column("Pass rate")
    table.add_column("Avg latency (s)")
    table.add_column("Avg steps")
    for task_id, s in summary.items():
        pass_style = "green" if s["pass_rate"] == 1.0 else ("yellow" if s["pass_rate"] > 0 else "red")
        table.add_row(
            task_id,
            s["category"],
            f"[{pass_style}]{s['pass_rate'] * 100:.0f}%[/{pass_style}]",
            str(s["avg_latency_seconds"]),
            str(s["avg_steps"]),
        )
    console.print("\n")
    console.print(table)

    Path(output).write_text(json.dumps({"summary": summary, "raw": report.to_dict()}, indent=2), encoding="utf-8")
    console.print(f"\n[green]✓[/green] Full report written to {output}")


@app.command()
def review(
    path: str = typer.Option(".", "--path", "-p", help="Repo path to review"),
    focus: str = typer.Option("", "--focus", "-f", help="Optional area to focus on, e.g. 'error handling'"),
):
    """Read-only code review mode (Week 5): the agent inspects the
    codebase and writes a structured critique. write_file and run_shell
    are not even offered to the model in this mode — it can look, but
    it can never touch anything."""
    repo_root = Path(path).resolve()
    if not (repo_root / ".codesage").exists():
        console.print(f"[yellow]No index found — indexing {path} first...[/yellow]")
        indexer.index_repository(path)

    def on_step(step: int, tool_name: str, args: dict) -> None:
        _print_step(step, tool_name, args)

    focus_line = f" Focus especially on: {focus}." if focus else ""
    task = (
        "Review this codebase and give a structured critique covering strengths, "
        f"weaknesses/risks, and concrete, actionable suggestions.{focus_line}"
    )

    console.print(f"[bold cyan]Code review[/bold cyan] of {repo_root}\n")
    try:
        result, _ = agent.run_review(str(repo_root), task, on_step=on_step)
    except RuntimeError as exc:
        console.print(f"[bold red]✗[/bold red] {exc}")
        raise typer.Exit(code=1)

    console.print(f"\n[bold green]Review:[/bold green]\n{result}")


if __name__ == "__main__":
    app()