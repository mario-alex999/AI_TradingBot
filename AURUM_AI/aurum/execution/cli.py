"""Module 09 CLI: python -m aurum.cli execution status | run | requests | account. There is no command that places an
order directly: ``run`` processes Module 07's hand-offs exactly as the worker does, with every check."""
from __future__ import annotations

import json
from typing import Any

import typer

execution_app = typer.Typer(help="Module 09 trade execution (DEMO accounts only). No command places an order directly.",
                            no_args_is_help=True)


def _svc() -> Any:
    from aurum.config import get_settings
    from aurum.database.connection import engine_from_settings
    from aurum.execution.service import ExecutionService
    s = get_settings()
    return ExecutionService(engine_from_settings(s), s)


def _print(obj: Any) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


@execution_app.command("status")
def status() -> None:
    """Mode, kill switches, problems and today's numbers."""
    svc = _svc()
    _print({"health": svc.health(), "protection": svc.protection(), "statistics": svc.statistics()})


@execution_app.command("run")
def run() -> None:
    """One pass: take hand-offs, check them, send (EXECUTION_MODE=demo only), reconcile, sync positions."""
    _print(_svc().run_once())


@execution_app.command("requests")
def requests(limit: int = typer.Option(20, help="How many, newest first.")) -> None:
    _print(_svc().requests(limit=limit))


@execution_app.command("account")
def account() -> None:
    """The execution account as the broker reports it (read-only; the login is masked)."""
    _print(_svc().account_overview())
