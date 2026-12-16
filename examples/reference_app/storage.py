from __future__ import annotations

from io import BytesIO
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


def client(endpoint: str, access_key: str, secret_key: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )


def ensure_bucket(s3: Any, bucket: str) -> None:
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in {"404", "NoSuchBucket"}:
            raise
        try:
            s3.create_bucket(Bucket=bucket)
        except ClientError as create_error:
            create_code = str(create_error.response.get("Error", {}).get("Code", ""))
            if create_code != "BucketAlreadyOwnedByYou":
                raise


def put(s3: Any, bucket: str, key: str, content: bytes, filename: str) -> None:
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=BytesIO(content),
        ContentType="application/octet-stream",
        Metadata={"filename": filename},
    )


def get(s3: Any, bucket: str, key: str) -> bytes:
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def delete(s3: Any, bucket: str, key: str) -> None:
    s3.delete_object(Bucket=bucket, Key=key)
