"""FastAPI backend for private uploads, owner management and browser file access."""

import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
from tempfile import SpooledTemporaryFile
from urllib.parse import parse_qs
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from qrshare.config import BackendConfig, MIB
from qrshare.file_validation import MIME_PREVIEWS, display_name, disposition, safe_filename, validate_file
from qrshare.recipient import SECURITY_HEADERS, byte_range, page, password_page, preview_page
from qrshare.supabase import CHUNK, ServiceUnavailable, Supabase


TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
COOKIE = "qr_proof"
PAGE_SIZE = 20
OWNER_FIELDS = ("id", "original_name", "display_name", "mime_type", "size_bytes", "created_at",
                "expires_at", "revoked_at", "download_count", "max_downloads", "state")


class UploadOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    filename: str = Field(min_length=1, max_length=360)
    display_name: str = Field(default="", max_length=160)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    expires_in_hours: int | None = Field(default=None, ge=1, le=8760)
    max_downloads: int | None = Field(default=None, ge=1, le=1_000_000)
    upload_limit_mib: int = Field(ge=1, le=50)


def now():
    return datetime.now(timezone.utc)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def share_status(row: dict) -> str:
    if row["state"] != "ready":
        return row["state"]
    if row["revoked_at"]:
        return "revoked"
    if row["expires_at"] and datetime.fromisoformat(row["expires_at"]) <= now():
        return "expired"
    if row["max_downloads"] is not None and row["download_count"] >= row["max_downloads"]:
        return "limit reached"
    return "active"


def repo(request: Request) -> Supabase:
    return request.app.state.supabase


def ip_for(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def rate(request: Request, scope: str, subject: str, count: int, seconds: int):
    retry = await repo(request).rpc("qr_rate_limit", {
        "p_key": digest(f"{scope}:{subject}"), "p_limit": count, "p_seconds": seconds,
    })
    if retry:
        raise HTTPException(429, "Too many requests. Wait a moment and try again.", headers={"Retry-After": str(retry)})


async def owner(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 8192:
        raise HTTPException(401, "Sign in to manage shared files.", headers={"WWW-Authenticate": "Bearer"})
    return await repo(request).owner(token)


def owner_data(request: Request, row: dict) -> dict:
    return {**{field: row[field] for field in OWNER_FIELDS}, "status": share_status(row),
            "password_protected": bool(row["password_hash"]),
            "share_url": f"{repo(request).config.public_url}/s/{row['share_token']}" if row["state"] == "ready" else None}


async def owned_file(request: Request, file_id: UUID, owner_id: str) -> dict:
    rows = await repo(request).files(id=f"eq.{file_id}", owner_id=f"eq.{owner_id}", limit=1)
    if not rows:
        raise HTTPException(404, "File not found.")
    return rows[0]


async def public_file(request: Request, token: str) -> dict:
    await rate(request, "share-open", ip_for(request), 90, 60)
    if not TOKEN.fullmatch(token):
        raise HTTPException(404, "This sharing link is unavailable.")
    rows = await repo(request).files(share_token=f"eq.{token}", limit=1)
    if not rows:
        raise HTTPException(404, "This sharing link is unavailable.")
    row = rows[0]
    if share_status(row) != "active":
        raise HTTPException(410, "This sharing link has expired, was revoked, or has reached its download limit.")
    return row


async def password_operation(request: Request, operation, *args):
    async with request.app.state.hash_slots:
        return await run_in_threadpool(operation, *args)


async def issue_grant(request: Request, row: dict) -> RedirectResponse:
    grant_id, proof = str(uuid4()), secrets.token_urlsafe(32)
    await repo(request).grant({"id": grant_id, "file_id": row["id"], "proof_hash": digest(proof)})
    path = f"/access/{grant_id}"
    response = RedirectResponse(path if MIME_PREVIEWS[row["mime_type"]] else f"{path}/file?download=1", 303)
    response.set_cookie(COOKIE, proof, max_age=1800, path=path, httponly=True, samesite="lax",
                        secure=repo(request).config.public_url.startswith("https://"))
    return response


async def grant_file(request: Request, grant_id: UUID) -> tuple[dict, dict]:
    await rate(request, "file-access", ip_for(request), 240, 60)
    proof = request.cookies.get(COOKIE, "")
    if not TOKEN.fullmatch(proof):
        raise HTTPException(404, "Open the original sharing link to access this file.")
    args = {"p_id": str(grant_id), "p_proof": digest(proof), "p_consume": False}
    file_id = await repo(request).rpc("qr_authorize_access", args)
    if file_id is None:
        raise HTTPException(410, "This file session is unavailable. Try the original sharing link.")
    rows = await repo(request).files(id=f"eq.{file_id}", state="eq.ready", limit=1)
    if not rows:
        raise HTTPException(410, "This file is unavailable.")
    return rows[0], args


async def serve(request: Request, row: dict, download: bool, grant: dict | None = None):
    size = row["size_bytes"]
    interval = byte_range(request.headers.get("Range"), size)
    start, end = interval or (0, size - 1)
    length = end - start + 1
    attachment = download or MIME_PREVIEWS[row["mime_type"]] is None
    headers = {"Content-Type": row["mime_type"], "Accept-Ranges": "bytes", "Content-Length": str(length),
               "Content-Disposition": disposition(row["original_name"], attachment)}
    if interval:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    status = 206 if interval else 200
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers)

    source = await repo(request).open_object(row["id"], f"bytes={start}-{end}" if interval else None)
    try:
        if source.status_code == 206 and (not interval or source.headers.get("Content-Range") != headers["Content-Range"]):
            raise ServiceUnavailable
        if grant and await repo(request).rpc("qr_authorize_access", {**grant, "p_consume": True}) is None:
            raise HTTPException(410, "This sharing link is no longer available.")
    except BaseException:
        await source.aclose()
        raise

    async def data():
        # Some Storage gateways answer Range with a full 200 response. Slice it while streaming.
        skip = start if source.status_code == 200 else 0
        remaining = length
        try:
            async for chunk in source.aiter_raw(CHUNK):
                if skip >= len(chunk):
                    skip -= len(chunk)
                    continue
                part = chunk[skip:skip + remaining]
                skip = 0
                yield part
                remaining -= len(part)
                if not remaining:
                    break
        finally:
            await source.aclose()

    return StreamingResponse(data(), status_code=status, headers=headers, background=BackgroundTask(source.aclose))


def create_app(config: BackendConfig | None = None, transport=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        settings = config or BackendConfig.from_env()
        async with httpx.AsyncClient(base_url=settings.supabase_url, transport=transport,
                                     timeout=httpx.Timeout(120.0, connect=10.0), trust_env=False) as client:
            app.state.supabase = Supabase(settings, client)
            app.state.hash_slots = asyncio.Semaphore(4)
            yield

    app = FastAPI(title="QR Share", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def protect_response(request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, error):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": error.detail}, status_code=error.status_code, headers=error.headers)
        response = page(str(error.detail), "", error.status_code)
        response.headers.update(error.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, _error):
        return await http_error(request, HTTPException(422, "Check the file or sharing settings and try again."))

    @app.exception_handler(ServiceUnavailable)
    async def service_error(request, _error):
        return await http_error(request, HTTPException(503, "File storage is temporarily unavailable. Try again shortly."))

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    @app.get("/api/files")
    async def list_files(request: Request, offset: int = 0, user: str = Depends(owner)):
        if offset < 0:
            raise HTTPException(422, "Invalid page offset.")
        rows = await repo(request).files(owner_id=f"eq.{user}", order="created_at.desc,id.asc",
                                        limit=PAGE_SIZE + 1, offset=offset)
        return {"files": [owner_data(request, row) for row in rows[:PAGE_SIZE]],
                "next_offset": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None}

    @app.post("/api/files", status_code=201)
    async def create_file(request: Request, user: str = Depends(owner)):
        await rate(request, "upload", user, 12, 3600)
        try:
            encoded = request.headers.get("X-Upload-Options", "")
            if len(encoded) > 4096:
                raise ValueError
            options = UploadOptions.model_validate_json(base64.b64decode(encoded, altchars=b"-_", validate=True))
            size = int(request.headers.get("Content-Length", "-1"))
        except (ValueError, ValidationError):
            raise HTTPException(422, "Check the upload settings. Passwords need at least eight characters.") from None
        cap = min(repo(request).config.max_upload_mib, options.upload_limit_mib) * MIB
        if size > cap:
            raise HTTPException(413, "The file exceeds the upload size limit.")
        if size < 1:
            raise HTTPException(422, "Choose a non-empty file with a known size.")

        store = repo(request)
        with SpooledTemporaryFile(max_size=MIB) as stream:
            received = 0
            try:
                async with asyncio.timeout(120):
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > cap or received > size:
                            raise HTTPException(413, "The file exceeds its declared size or upload limit.")
                        await run_in_threadpool(stream.write, chunk)
            except TimeoutError:
                raise HTTPException(408, "The upload timed out. Try again.") from None
            except ClientDisconnect:
                raise HTTPException(400, "The upload was interrupted. Try again.") from None
            if received != size:
                raise HTTPException(422, "The upload was incomplete. Try again.")
            stream.seek(0)
            try:
                name = safe_filename(options.filename)
                kind = await run_in_threadpool(validate_file, stream, name)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            password_hash = await password_operation(request, HASHER.hash, options.password) if options.password else None
            file_id = str(uuid4())
            expires = now() + timedelta(hours=options.expires_in_hours) if options.expires_in_hours else None
            row = {"id": file_id, "owner_id": user, "share_token": secrets.token_urlsafe(32),
                   "original_name": name, "display_name": display_name(options.display_name, name),
                   "mime_type": kind.mime, "size_bytes": size, "password_hash": password_hash,
                   "expires_at": expires.isoformat() if expires else None, "max_downloads": options.max_downloads}
            await store.add_file(row)
            try:
                await store.put_object(file_id, stream, size, kind.mime)
            except ServiceUnavailable:
                # Keep a recoverable staging row when cleanup cannot be confirmed.
                try:
                    await store.delete_object(file_id)
                    await store.remove_file(file_id, user, "staging")
                except ServiceUnavailable:
                    pass
                raise
        rows = await store.update_files({"state": "ready"}, id=f"eq.{file_id}", owner_id=f"eq.{user}", state="eq.staging")
        if not rows:
            raise ServiceUnavailable
        return owner_data(request, rows[0])

    @app.api_route("/api/files/{file_id}/content", methods=["GET", "HEAD"])
    async def owner_content(request: Request, file_id: UUID, user: str = Depends(owner)):
        await rate(request, "owner-content", user, 120, 60)
        row = await owned_file(request, file_id, user)
        if row["state"] != "ready":
            raise HTTPException(404, "This file is unavailable.")
        return await serve(request, row, download=True)

    @app.post("/api/files/{file_id}/revoke")
    async def revoke(request: Request, file_id: UUID, user: str = Depends(owner)):
        row = await owned_file(request, file_id, user)
        if row["state"] != "ready":
            raise HTTPException(409, "This file has no active sharing link.")
        await repo(request).update_files({"revoked_at": now().isoformat()}, id=f"eq.{file_id}", owner_id=f"eq.{user}",
                                         state="eq.ready", revoked_at="is.null")
        return {"status": "revoked"}

    @app.delete("/api/files/{file_id}", status_code=204)
    async def delete(request: Request, file_id: UUID, user: str = Depends(owner)):
        row = await owned_file(request, file_id, user)
        if row["state"] == "staging" and datetime.fromisoformat(row["created_at"]) > now() - timedelta(minutes=15):
            raise HTTPException(409, "An unfinished upload can be deleted 15 minutes after it started.")
        store = repo(request)
        await store.update_files({"state": "deleting", "revoked_at": now().isoformat()}, id=f"eq.{file_id}",
                                 owner_id=f"eq.{user}")
        await store.delete_object(str(file_id))
        await store.remove_file(str(file_id), user, "deleting")
        return Response(status_code=204)

    @app.get("/s/{token}")
    async def share(request: Request, token: str):
        row = await public_file(request, token)
        return password_page(row, token) if row["password_hash"] else await issue_grant(request, row)

    @app.post("/s/{token}")
    async def unlock(request: Request, token: str):
        origin = request.headers.get("Origin")
        fetch_site = request.headers.get("Sec-Fetch-Site")
        # A same-origin form with a no-referrer policy may send a null Origin.
        private_form = origin == "null" and fetch_site == "same-origin"
        if fetch_site in {"same-site", "cross-site"} or (origin and origin != repo(request).config.public_url and not private_form):
            raise HTTPException(403, "Open the sharing link before entering its password.")
        row = await public_file(request, token)
        if not row["password_hash"]:
            return await issue_grant(request, row)
        await rate(request, "password-ip", ip_for(request), 20, 900)
        await rate(request, "password-share", token, 80, 900)
        body = bytearray()
        try:
            async with asyncio.timeout(15):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 4096:
                        raise HTTPException(413, "This password is too long.")
                    body.extend(chunk)
        except (ClientDisconnect, TimeoutError):
            raise HTTPException(408, "The password request was interrupted. Try again.") from None
        try:
            values = parse_qs(body.decode("ascii"), max_num_fields=1, errors="strict")
            password = values["password"][0]
        except (KeyError, ValueError):
            return password_page(row, token, True)
        if len(password) > 128:
            return password_page(row, token, True)
        try:
            await password_operation(request, HASHER.verify, row["password_hash"], password)
        except VerifyMismatchError:
            return password_page(row, token, True)
        return await issue_grant(request, row)

    @app.get("/access/{grant_id}")
    async def recipient_preview(request: Request, grant_id: UUID):
        row, _ = await grant_file(request, grant_id)
        path = f"/access/{grant_id}"
        kind = MIME_PREVIEWS[row["mime_type"]]
        return preview_page(row, path, kind) if kind else RedirectResponse(f"{path}/file?download=1", 303)

    @app.api_route("/access/{grant_id}/file", methods=["GET", "HEAD"])
    async def recipient_download(request: Request, grant_id: UUID, download: bool = False):
        row, grant = await grant_file(request, grant_id)
        return await serve(request, row, download, grant)

    return app


app = create_app()
