from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response
from psycopg.errors import UniqueViolation
from pydantic import BaseModel

from . import db, lifecycle, storage
from .settings import Settings

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


class UserInput(BaseModel):
    email: str
    name: str


class OrderInput(BaseModel):
    sku: str
    quantity: int
    total_cents: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    db.initialize(settings.database_url)
    s3 = storage.client(settings.s3_endpoint_url, settings.s3_access_key, settings.s3_secret_key)
    storage.ensure_bucket(s3, settings.s3_bucket)
    app.state.settings = settings
    app.state.s3 = s3
    yield


app = FastAPI(title="DataLifecycleProbe reference fixture", lifespan=lifespan)


def state() -> tuple[Settings, Any]:
    return app.state.settings, app.state.s3


@app.get("/health")
def health() -> dict[str, Any]:
    settings, _ = state()
    return {
        "status": "ok",
        "environment": settings.environment,
        "defects": sorted(settings.defects),
    }


@app.post("/users", status_code=201)
def create_user(payload: UserInput) -> dict[str, Any]:
    settings, _ = state()
    try:
        with db.connection(settings.database_url) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO users(email, name) VALUES (%s, %s) RETURNING id, email, name",
                    (payload.email, payload.name),
                )
                result = cursor.fetchone()
            conn.commit()
            return result
    except UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="duplicate email") from exc


@app.post("/users/{user_id}/orders", status_code=201)
def create_order(user_id: int, payload: OrderInput) -> dict[str, Any]:
    settings, _ = state()
    with db.connection(settings.database_url) as conn:
        user = db.fetch_one(conn, "SELECT * FROM users WHERE id = %s", (user_id,))
        if user is None:
            raise HTTPException(status_code=404, detail="user not found")
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO orders(original_user_id, customer_email, customer_name, sku, "
                "quantity, total_cents) VALUES (%s, %s, %s, %s, %s, %s) "
                "RETURNING id, original_user_id AS user_id, sku, quantity, total_cents",
                (
                    user_id,
                    user["email"],
                    user["name"],
                    payload.sku,
                    payload.quantity,
                    payload.total_cents,
                ),
            )
            result = cursor.fetchone()
        conn.commit()
        return result


@app.post("/users/{user_id}/files", status_code=201)
async def upload_file(user_id: int, file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
    settings, s3 = state()
    with db.connection(settings.database_url) as conn:
        if db.fetch_one(conn, "SELECT id FROM users WHERE id = %s", (user_id,)) is None:
            raise HTTPException(status_code=404, detail="user not found")
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="file too large")
        filename = file.filename or "upload.bin"
        key = f"users/{user_id}/{uuid4().hex}/{filename}"
        storage.put(s3, settings.s3_bucket, key, content, filename)
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO files(user_id, object_key, filename, size_bytes) "
                "VALUES (%s, %s, %s, %s) RETURNING id, object_key, filename, size_bytes",
                (user_id, key, filename, len(content)),
            )
            result = cursor.fetchone()
        conn.commit()
        return result


@app.post("/users/{user_id}/exports", status_code=202)
def request_export(user_id: int) -> dict[str, Any]:
    settings, s3 = state()
    job_id = uuid4().hex
    with db.connection(settings.database_url) as conn:
        if db.fetch_one(conn, "SELECT id FROM users WHERE id = %s", (user_id,)) is None:
            raise HTTPException(status_code=404, detail="user not found")
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO export_jobs(id, user_id, status) VALUES (%s, %s, 'processing')",
                (job_id, user_id),
            )
        conn.commit()
    lifecycle.process_export(settings, s3, job_id, user_id)
    return {"job_id": job_id, "status": "completed"}


@app.get("/exports/{job_id}")
def export_status(job_id: str) -> dict[str, Any]:
    settings, _ = state()
    with db.connection(settings.database_url) as conn:
        job = db.fetch_one(conn, "SELECT * FROM export_jobs WHERE id = %s", (job_id,))
    if job is None:
        raise HTTPException(status_code=404, detail="export not found")
    return {
        "job_id": job_id,
        "status": job["status"],
        "download_url": f"/exports/{job_id}/download" if job["status"] == "completed" else None,
    }


@app.get("/exports/{job_id}/download")
def download_export(job_id: str) -> Response:
    settings, _ = state()
    with db.connection(settings.database_url) as conn:
        job = db.fetch_one(conn, "SELECT * FROM export_jobs WHERE id = %s", (job_id,))
    if job is None or job["status"] != "completed" or job["archive"] is None:
        raise HTTPException(status_code=404, detail="export unavailable")
    return Response(bytes(job["archive"]), media_type="application/zip")


@app.delete("/users/{user_id}", status_code=202)
def delete_user(user_id: int) -> dict[str, Any]:
    settings, s3 = state()
    job_id = uuid4().hex
    with db.connection(settings.database_url) as conn:
        if db.fetch_one(conn, "SELECT id FROM users WHERE id = %s", (user_id,)) is None:
            raise HTTPException(status_code=404, detail="user not found")
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO deletion_jobs(id, user_id, status) VALUES (%s, %s, 'processing')",
                (job_id, user_id),
            )
        conn.commit()
    lifecycle.process_deletion(settings, s3, job_id, user_id)
    return {"job_id": job_id, "status": "completed"}


@app.get("/deletions/{job_id}")
def deletion_status(job_id: str) -> dict[str, Any]:
    settings, _ = state()
    with db.connection(settings.database_url) as conn:
        job = db.fetch_one(conn, "SELECT * FROM deletion_jobs WHERE id = %s", (job_id,))
    if job is None:
        raise HTTPException(status_code=404, detail="deletion not found")
    return {"job_id": job_id, "status": job["status"]}
