from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from typing import Any

from . import db, storage
from .settings import Settings


def _iso(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def process_export(settings: Settings, s3: Any, job_id: str, user_id: int) -> None:
    with db.connection(settings.database_url) as conn:
        user = db.fetch_one(conn, "SELECT * FROM users WHERE id = %s", (user_id,))
        orders = []
        files = []
        if user:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM orders WHERE original_user_id = %s ORDER BY id", (user_id,)
                )
                orders = cursor.fetchall()
                cursor.execute("SELECT * FROM files WHERE user_id = %s ORDER BY id", (user_id,))
                files = cursor.fetchall()
        entries = ["manifest.json", "profile.json", "orders.json"]
        attachment_contents: dict[str, bytes] = {}
        for item in files:
            entry = f"attachments/{item['filename']}"
            if "export_missing_attachment" not in settings.defects:
                attachment_contents[entry] = storage.get(s3, settings.s3_bucket, item["object_key"])
                entries.append(entry)
        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "export_id": job_id,
                        "user_id": user_id,
                        "generated_at": datetime.now(UTC).isoformat(),
                        "entries": entries,
                    }
                ),
            )
            if user:
                archive.writestr(
                    "profile.json",
                    json.dumps(
                        {
                            "id": user["id"],
                            "email": user["email"],
                            "name": user["name"],
                            "created_at": _iso(user["created_at"]),
                        }
                    ),
                )
            else:
                archive.writestr("profile.json", "{}")
            archive.writestr(
                "orders.json",
                json.dumps(
                    [
                        {
                            **item,
                            "created_at": _iso(item["created_at"]),
                        }
                        for item in orders
                    ]
                ),
            )
            for entry, content in attachment_contents.items():
                archive.writestr(entry, content)
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE export_jobs SET status = 'completed', archive = %s WHERE id = %s",
                (output.getvalue(), job_id),
            )
        conn.commit()


def process_deletion(settings: Settings, s3: Any, job_id: str, user_id: int) -> None:
    with db.connection(settings.database_url) as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT object_key FROM files WHERE user_id = %s", (user_id,))
            objects = cursor.fetchall()
            if "deletion_leaves_object" not in settings.defects:
                for item in objects:
                    storage.delete(s3, settings.s3_bucket, item["object_key"])
            cursor.execute("DELETE FROM files WHERE user_id = %s", (user_id,))
            if "deletion_retains_email" in settings.defects:
                cursor.execute(
                    "UPDATE orders SET customer_name = 'Deleted User' WHERE original_user_id = %s",
                    (user_id,),
                )
            else:
                cursor.execute(
                    "UPDATE orders SET customer_name = 'Deleted User', "
                    "customer_email = 'deleted@example.invalid' "
                    "WHERE original_user_id = %s",
                    (user_id,),
                )
            cursor.execute("DELETE FROM export_jobs WHERE user_id = %s", (user_id,))
            cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
            cursor.execute(
                "INSERT INTO audit_events(event_type, deletion_job_id) VALUES (%s, %s)",
                ("account_deleted", job_id),
            )
            cursor.execute("UPDATE deletion_jobs SET status = 'completed' WHERE id = %s", (job_id,))
        conn.commit()
