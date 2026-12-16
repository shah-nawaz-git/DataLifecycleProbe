from urllib.parse import urlparse

from data_lifecycle_probe.config.models import S3ObjectAssertStep
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.variables import render_str
from data_lifecycle_probe.reporting.models import AssertionResult, StepResult


def execute_s3(step: S3ObjectAssertStep, ctx: StepContext) -> StepResult:
    endpoint = render_str(step.endpoint_url, ctx.scope)
    access_key = render_str(step.access_key, ctx.scope)
    secret_key = render_str(step.secret_key, ctx.scope)
    bucket = render_str(step.bucket, ctx.scope)
    key = render_str(step.key, ctx.scope)
    ctx.redactor.add(secret_key)
    ctx.policy.check_url(endpoint)
    observed = ctx.s3.object_exists(endpoint, access_key, secret_key, step.region, bucket, key)
    passed = observed == step.exists
    return StepResult(
        id=step.id,
        type=step.type,
        status="passed" if passed else "failed",
        assertions=[
            AssertionResult(
                id=f"{step.id}:exists",
                description="S3 object existence matches expectation",
                status="passed" if passed else "failed",
                expected=step.exists,
                actual=observed,
                message=None if passed else "value mismatch",
            )
        ],
        evidence={
            "endpoint_host": urlparse(endpoint).hostname,
            "bucket": bucket,
            "key": key,
            "exists": observed,
        },
    )
