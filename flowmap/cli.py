"""
FlowMap CLI entry point.

  flowmap serve <project-path> [--port 4000] [--no-open]
"""

from __future__ import annotations

import os
import sys
import webbrowser
from pathlib import Path

import click
from rich.console import Console
from rich.panel import Panel

console = Console()


@click.group()
def main():
    """FlowMap — interactive flow explorer for Java Spring Boot projects."""


@main.command()
@click.argument("project_path", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--port", default=4000, show_default=True, help="Port for the web UI")
@click.option("--no-open", is_flag=True, default=False, help="Don't open browser automatically")
@click.option("--no-cache", is_flag=True, default=False, help="Force re-parse even if cache is valid")
@click.option(
    "--analyzer",
    type=click.Choice(["ast", "regex"]),
    default="ast",
    show_default=True,
    help="Static analyzer: 'ast' uses JavaParser+SymbolSolver (recommended), 'regex' uses the legacy parser.",
)
@click.option(
    "--indexer-jar",
    type=click.Path(),
    default=None,
    help="Path to flowmap-indexer.jar. Defaults to flowmap-indexer/target/flowmap-indexer.jar.",
)
def serve(project_path: str, port: int, no_open: bool, no_cache: bool, analyzer: str, indexer_jar: str | None):
    """Parse PROJECT_PATH and start the flow explorer web UI."""
    import uvicorn
    from .server.app import create_app
    from . import cache as cache_mod

    project_path = str(Path(project_path).resolve())

    if no_cache:
        cache_dir = Path.home() / ".flowmap" / "cache"
        import shutil, hashlib
        key = hashlib.md5(project_path.encode()).hexdigest()
        for suffix in ("", "-ast", "-regex"):
            target = cache_dir / (key + suffix)
            if target.exists():
                shutil.rmtree(target)
        console.print("[yellow]Cache cleared.[/yellow]")

    console.print(Panel(
        f"[bold]FlowMap[/bold]\n"
        f"Project:  [cyan]{project_path}[/cyan]\n"
        f"Analyzer: [magenta]{analyzer}[/magenta]\n"
        f"URL:      [green]http://localhost:{port}[/green]",
        title="[bold blue]Starting[/bold blue]",
        expand=False,
    ))

    app = create_app(project_path, port=port, analyzer=analyzer, indexer_jar=indexer_jar)

    if not no_open:
        import threading
        def _open():
            import time
            time.sleep(1.5)
            webbrowser.open(f"http://localhost:{port}")
        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")


@main.command()
@click.argument("project_path", default=".", type=click.Path(exists=True, file_okay=False))
def stats(project_path: str):
    """Print quick stats about a project without starting the server."""
    from .parser.scanner import scan_project
    from .parser.endpoint_extractor import extract_endpoints
    from .parser.entity_extractor import extract_entities

    project_path = str(Path(project_path).resolve())
    console.print(f"Scanning [cyan]{project_path}[/cyan] ...")

    index = scan_project(project_path)
    endpoints = extract_endpoints(index)
    entities = extract_entities(index)
    multi = sum(1 for e in entities for f in e.fields if f.is_multi_use)

    console.print(f"  Classes:           [green]{len(index)}[/green]")
    console.print(f"  Endpoints:         [green]{len(endpoints)}[/green]")
    console.print(f"  Entities:          [green]{len(entities)}[/green]")
    console.print(f"  Multi-use fields:  [yellow]{multi}[/yellow]")


if __name__ == "__main__":
    main()
