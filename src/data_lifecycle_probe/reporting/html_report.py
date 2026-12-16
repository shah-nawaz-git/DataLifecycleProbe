import json
from pathlib import Path

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from .models import Report

_ENV = Environment(
    loader=PackageLoader("data_lifecycle_probe.reporting", "templates"),
    autoescape=select_autoescape(default=True, default_for_string=True),
    undefined=StrictUndefined,
)


def render_html_report(report: Report) -> str:
    template = _ENV.get_template("report.html.j2")
    return template.render(
        report=report, evidence_json=lambda value: json.dumps(value, indent=2, default=str)
    )


def write_html_report(report: Report, path: Path) -> None:
    path.write_text(render_html_report(report), encoding="utf-8")
