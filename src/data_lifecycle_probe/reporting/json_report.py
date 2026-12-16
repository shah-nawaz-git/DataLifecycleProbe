from pathlib import Path

from .models import Report


def write_json_report(report: Report, path: Path) -> None:
    path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")


def read_json_report(path: Path) -> Report:
    return Report.model_validate_json(path.read_text(encoding="utf-8"))
