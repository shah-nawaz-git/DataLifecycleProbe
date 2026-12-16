from data_lifecycle_probe.config.models import DownloadStep
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.limits import DOWNLOAD_HARD_MAX_BYTES
from data_lifecycle_probe.engine.variables import render_str, render_tree
from data_lifecycle_probe.reporting.models import ArtifactInfo, StepResult


def execute_download(step: DownloadStep, ctx: StepContext) -> StepResult:
    url = render_str(step.url, ctx.scope)
    headers = render_tree(step.headers, ctx.scope) if step.headers else None
    path = ctx.artifacts_dir / step.output_name
    info = ctx.http.stream_to_file(
        "GET",
        url,
        headers=headers,
        expect_status=_statuses(step.expect_status),
        timeout=30,
        path=path,
        max_bytes=min(step.max_bytes, DOWNLOAD_HARD_MAX_BYTES),
    )
    artifact = ArtifactInfo(
        name=step.output_name,
        path=path.relative_to(ctx.artifacts_dir.parent).as_posix(),
        size_bytes=info.size_bytes,
        sha256=info.sha256,
        content_type=info.content_type,
    )
    ctx.artifacts[step.id] = artifact
    return StepResult(
        id=step.id,
        type=step.type,
        status="passed",
        evidence={
            "url": ctx.redactor.redact_text(url),
            "status_code": info.status_code,
            "content_type": info.content_type,
            "size_bytes": info.size_bytes,
            "sha256": info.sha256,
        },
        artifacts=[artifact],
    )


def _statuses(value: int | list[int]) -> list[int]:
    return value if isinstance(value, list) else [value]
