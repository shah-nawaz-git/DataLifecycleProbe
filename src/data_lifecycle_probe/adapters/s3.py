import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError

from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.errors import ExecutionError


class S3Adapter:
    def __init__(self, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor()

    def object_exists(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        region: str,
        bucket: str,
        key: str,
    ) -> bool:
        try:
            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                region_name=region,
                config=Config(
                    connect_timeout=5,
                    read_timeout=15,
                    retries={"max_attempts": 2},
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                ),
            )
            client.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
            minio_code = str(headers.get("x-minio-error-code", ""))
            if code == "NoSuchBucket" or minio_code == "NoSuchBucket":
                raise ExecutionError("S3 bucket does not exist") from exc
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            if code in {"403", "AccessDenied"}:
                raise ExecutionError("access denied while checking S3 object") from exc
            raise ExecutionError(self.redactor.redact_text(str(exc))) from exc
        except (EndpointConnectionError, BotoCoreError) as exc:
            raise ExecutionError(self.redactor.redact_text(str(exc))) from exc
