from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import cast

import typer

from data_lifecycle_probe.config.loader import load_contract, required_environment_variables
from data_lifecycle_probe.engine.redaction import Redactor, truncate
from data_lifecycle_probe.engine.runner import Runner
from data_lifecycle_probe.engine.variables import is_secret_variable, resolve_variables
from data_lifecycle_probe.errors import ContractError, VariableError
from data_lifecycle_probe.reporting.html_report import write_html_report
from data_lifecycle_probe.reporting.json_report import write_json_report
from data_lifecycle_probe.reporting.models import exit_code_for

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
OUTPUT_OPTION = typer.Option(
    Path("./lifecycle-probe-runs"),
    help="Directory that receives one sub-directory per run",
)
_runner_factory: Callable[..., Runner] = Runner  # Test seam for deterministic transports/adapters.


@app.command()
def validate(contract: Path) -> None:
    """Validate a lifecycle contract; no lifecycle actions are executed."""
    try:
        loaded = load_contract(contract)
    except ContractError as exc:
        typer.echo("Contract validation failed:", err=True)
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    names = required_environment_variables(loaded)
    secret_count = sum(is_secret_variable(item) for item in loaded.variables.values())
    typer.echo(f"Contract '{loaded.name}' (version {loaded.version}) is valid.")
    typer.echo(f"Steps: {len(loaded.steps)}")
    typer.echo(f"Variables: {len(loaded.variables)} ({secret_count} secret)")
    typer.echo("Required environment variables: " + (", ".join(names) if names else "none"))


@app.command()
def run(
    contract: Path,
    output: Path = OUTPUT_OPTION,
) -> None:
    """Execute a lifecycle contract."""
    redactor = Redactor()
    try:
        loaded = load_contract(contract)
        values = resolve_variables(loaded, os.environ)
        redactor = Redactor(
            cast(str, value.value)
            for value in values.values()
            if value.secret and value.value is not None
        )
        report = _runner_factory(loaded, contract, output, dict(os.environ)).run()
        run_dir = output / report.run_id
        json_path, html_path = run_dir / "report.json", run_dir / "report.html"
        write_json_report(report, json_path)
        write_html_report(report, html_path)
        typer.echo(redactor.redact_text(f"Run ID: {report.run_id}"))
        typer.echo(redactor.redact_text(f"Run directory: {run_dir}"))
        for step in report.steps:
            duration = f"{step.duration_ms} ms" if step.duration_ms is not None else "—"
            typer.echo(redactor.redact_text(f"  [{step.status:<12}] {step.id} ({duration})"))
        for check in report.preflight.checks:
            if check.status == "safety_refused":
                typer.echo(redactor.redact_text(f"Preflight refusal: {check.message}"))
        typer.echo(
            redactor.redact_text(
                f"Status: {report.status.upper()} — "
                f"{report.summary.assertions_failed} of "
                f"{report.summary.assertions_total} assertions failed"
            )
        )
        typer.echo(f"Reports: {json_path}, {html_path}")
        raise typer.Exit(code=exit_code_for(report.status))
    except typer.Exit:
        raise
    except (ContractError, VariableError) as exc:
        typer.echo("Contract validation failed:", err=True)
        typer.echo(redactor.redact_text(str(exc)), err=True)
        raise typer.Exit(code=2) from exc
    except Exception as exc:
        typer.echo(
            f"Error: {type(exc).__name__}: {truncate(redactor.redact_text(str(exc)), 2000)}",
            err=True,
        )
        raise typer.Exit(code=2) from exc


def main() -> None:
    app()


if __name__ == "__main__":
    main()
