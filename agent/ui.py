"""Понятный вывод в консоль (для демо): шаги конвейера, прогресс, предупреждения."""

import sys
import threading
import time

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

try:  # Windows-консоль: принудительно UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

console = Console(highlight=False)
TOTAL_STEPS = 7


def banner(title: str, subtitle: str):
    console.print(Panel.fit(f"[bold]{title}[/bold]\n{subtitle}", border_style="cyan"))


def step(n: int, title: str, who: str = ""):
    tag = f"  [dim]({who})[/dim]" if who else ""
    console.print(f"\n[bold cyan][{n}/{TOTAL_STEPS}][/bold cyan] [bold]{title}[/bold]{tag}")


def info(msg: str):
    console.print(f"   {msg}")


def ok(msg: str):
    console.print(f"   [green]✓[/green] {msg}")


def warn(msg: str):
    console.print(f"   [yellow]![/yellow] {msg}")


def bad(msg: str):
    console.print(f"   [red]✗[/red] {msg}")


_live = threading.Lock()


def wait(msg: str, seconds: float):
    # rich допускает только один живой статус; параллельные агенты ждут с обычной строкой
    if _live.acquire(blocking=False):
        try:
            with console.status(f"[yellow]{msg}[/yellow]"):
                time.sleep(seconds)
        finally:
            _live.release()
    else:
        console.print(f"   [yellow]…[/yellow] {msg}")
        time.sleep(seconds)


def summary_table(rows):
    t = Table(show_header=False, box=None, padding=(0, 2))
    for k, v in rows:
        t.add_row(f"[dim]{k}[/dim]", str(v))
    console.print(t)
