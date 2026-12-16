from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    s3_endpoint_url: str
    s3_access_key: str
    s3_secret_key: str
    s3_bucket: str
    environment: str
    defects: frozenset[str]

    @classmethod
    def from_env(cls) -> Settings:
        raw_defects = {
            item.strip()
            for item in os.getenv("REFERENCE_APP_DEFECTS", "").split(",")
            if item.strip()
        }
        unknown = raw_defects - {
            "export_missing_attachment",
            "deletion_retains_email",
            "deletion_leaves_object",
        }
        if unknown:
            raise RuntimeError("unknown reference-app defects: " + ", ".join(sorted(unknown)))
        return cls(
            database_url=os.getenv(
                "REFERENCE_APP_DATABASE_URL",
                "postgresql://app:app-fixture-password@postgres/reference",
            ),
            s3_endpoint_url=os.getenv("REFERENCE_APP_S3_ENDPOINT_URL", "http://minio:9000"),
            s3_access_key=os.getenv("REFERENCE_APP_S3_ACCESS_KEY", "minio-fixture-admin"),
            s3_secret_key=os.getenv("REFERENCE_APP_S3_SECRET_KEY", "minio-fixture-password"),
            s3_bucket=os.getenv("REFERENCE_APP_S3_BUCKET", "lifecycle-fixtures"),
            environment=os.getenv("REFERENCE_APP_ENVIRONMENT", "test"),
            defects=frozenset(raw_defects),
        )
