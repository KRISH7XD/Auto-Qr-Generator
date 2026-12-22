"""Server-only adapter for Supabase Auth, PostgREST and Storage."""

from typing import BinaryIO

from fastapi import HTTPException
import httpx
from starlette.concurrency import run_in_threadpool

from .config import BackendConfig


BUCKET = "qr-private-files"
FILES = "/rest/v1/qr_shared_files"
GRANTS = "/rest/v1/qr_access_grants"
CHUNK = 128 * 1024


class ServiceUnavailable(Exception):
    """The backing service did not complete a request."""


class Supabase:
    def __init__(self, config: BackendConfig, client: httpx.AsyncClient):
        self.client = client
        self.config = config
        self.privileged = {"apikey": config.service_key}
        if not config.service_key.startswith("sb_secret_"):
            self.privileged["Authorization"] = f"Bearer {config.service_key}"

    async def owner(self, bearer: str) -> str:
        response = await self._request("GET", "/auth/v1/user", allow=(400, 401, 403), headers={
            "apikey": self.config.publishable_key, "Authorization": f"Bearer {bearer}"
        })
        if response.status_code != 200:
            raise HTTPException(401, "Your session has expired. Sign in again.")
        try:
            from uuid import UUID

            return str(UUID(response.json()["id"]))
        except (ValueError, KeyError, TypeError):
            raise ServiceUnavailable from None

    async def _request(self, method, path, *, allow=(), headers=None, **options):
        try:
            response = await self.client.request(method, path, headers=self.privileged if headers is None else headers,
                                                 **options)
        except httpx.HTTPError:
            raise ServiceUnavailable from None
        if not response.is_success and response.status_code not in allow:
            raise ServiceUnavailable
        return response

    async def rpc(self, name: str, arguments: dict):
        response = await self._request("POST", f"/rest/v1/rpc/{name}", json=arguments)
        return response.json() if response.content else None

    async def files(self, **filters) -> list[dict]:
        return (await self._request("GET", FILES, params=filters)).json()

    async def add_file(self, row: dict):
        await self._request("POST", FILES, json=row)

    async def update_files(self, patch: dict, **filters) -> list[dict]:
        response = await self._request("PATCH", FILES, json=patch, params=filters,
                                       headers={**self.privileged, "Prefer": "return=representation"})
        return response.json()

    async def remove_file(self, file_id: str, owner_id: str, state: str):
        await self._request("DELETE", FILES, params={"id": f"eq.{file_id}", "owner_id": f"eq.{owner_id}",
                                                       "state": f"eq.{state}"})

    async def grant(self, row: dict):
        await self._request("POST", GRANTS, json=row)

    async def put_object(self, object_id: str, stream: BinaryIO, size: int, mime: str):
        async def chunks():
            while chunk := await run_in_threadpool(stream.read, CHUNK):
                yield chunk

        await self._request("POST", f"/storage/v1/object/{BUCKET}/{object_id}", content=chunks(), headers={
            **self.privileged, "Content-Length": str(size), "Content-Type": mime.split(";", 1)[0],
            "x-upsert": "false", "Cache-Control": "no-store",
        })

    async def delete_object(self, object_id: str):
        await self._request("DELETE", f"/storage/v1/object/{BUCKET}", json={"prefixes": [object_id]})

    async def open_object(self, object_id: str, range_header: str | None) -> httpx.Response:
        headers = {**self.privileged, "Accept-Encoding": "identity"}
        if range_header:
            headers["Range"] = range_header
        request = self.client.build_request("GET", f"/storage/v1/object/authenticated/{BUCKET}/{object_id}",
                                            headers=headers)
        try:
            response = await self.client.send(request, stream=True)
        except httpx.HTTPError:
            raise ServiceUnavailable from None
        if response.status_code not in {200, 206}:
            await response.aclose()
            raise ServiceUnavailable
        return response
