"""Local test double for the Supabase HTTP contract. Never used by the app itself."""

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


SERVICE = "sb_secret_localtest"
PUBLISHABLE = "sb_publishable_localtest"
OWNER = "1da1211f-90fe-4974-9006-688d9f11e4cc"
OTHER = "1c9fc31b-a8d8-4862-9491-88bdf4c7ffcf"
EMAIL = "owner@example.test"
PASSWORD = "example test password"


class FakeSupabase:
    def __init__(self):
        self.files = {}
        self.grants = {}
        self.objects = {}
        self.rate = {}
        self.storage_failure = False
        self.app = FastAPI()
        self.app.add_api_route("/{path:path}", self.request, methods=["GET", "POST", "PATCH", "DELETE"])

    async def request(self, path: str, request: Request):
        method, headers, filters = request.method, request.headers, request.query_params
        if path.startswith("auth/v1/"):
            if headers.get("apikey") != PUBLISHABLE:
                return Response(status_code=401)
            auth = headers.get("Authorization")
            if path == "auth/v1/user":
                owner = {"Bearer owner-token": OWNER, "Bearer other-token": OTHER}.get(auth)
                return JSONResponse({"id": owner}) if owner else Response(status_code=401)
            if path == "auth/v1/logout":
                return Response(status_code=204)
            data = await request.json()
            if path == "auth/v1/token" and ((data.get("email") == EMAIL and data.get("password") == PASSWORD)
                                           or data.get("refresh_token") == "refresh-token"):
                return JSONResponse({"access_token": "owner-token", "refresh_token": "refresh-token", "expires_in": 3600,
                                     "user": {"id": OWNER, "email": EMAIL}})
            return Response(status_code=400)

        if headers.get("apikey") != SERVICE:
            return Response(status_code=403)
        if path == "rest/v1/rpc/qr_rate_limit":
            data = await request.json()
            key = data["p_key"]
            self.rate[key] = self.rate.get(key, 0) + 1
            return JSONResponse(30 if self.rate[key] > data["p_limit"] else 0)
        if path == "rest/v1/rpc/qr_authorize_access":
            data = await request.json()
            grant = self.grants.get(data["p_id"])
            now = datetime.now(timezone.utc)
            if not grant or grant["proof_hash"] != data["p_proof"] or grant["expires_at"] <= now:
                return JSONResponse(None)
            row = self.files.get(grant["file_id"])
            if (not row or row["state"] != "ready" or row["revoked_at"]
                    or (row["expires_at"] and datetime.fromisoformat(row["expires_at"]) <= now)):
                return JSONResponse(None)
            if not grant["started"]:
                if row["max_downloads"] and row["download_count"] >= row["max_downloads"]:
                    return JSONResponse(None)
                if data["p_consume"]:
                    row["download_count"] += 1
                    grant["started"] = True
            return JSONResponse(row["id"])
        if path == "rest/v1/qr_access_grants" and method == "POST":
            data = await request.json()
            self.grants[data["id"]] = {**data, "started": False, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}
            return Response(status_code=201)
        if path == "rest/v1/qr_shared_files":
            if method == "POST":
                row = await request.json()
                self.files[row["id"]] = {**row, "created_at": datetime.now(timezone.utc).isoformat(),
                                         "revoked_at": None, "download_count": 0, "state": "staging"}
                return Response(status_code=201)
            matches = [row for row in reversed(list(self.files.values())) if all(
                row[field] == value[3:] if value.startswith("eq.") else row[field] is None
                for field, value in filters.items() if field not in {"order", "limit", "offset"}
            )]
            start = int(filters.get("offset", 0))
            matches = matches[start:start + int(filters.get("limit", len(matches)))]
            if method == "PATCH":
                patch = await request.json()
                for row in matches:
                    row.update(patch)
            if method == "DELETE":
                for row in matches:
                    del self.files[row["id"]]
                return Response(status_code=204)
            return JSONResponse(matches)
        if path.startswith("storage/v1/object/"):
            file_id = path.rsplit("/", 1)[-1]
            if self.storage_failure:
                return Response(status_code=503)
            if method == "POST":
                self.objects[file_id] = await request.body()
                return JSONResponse({"Key": file_id}, status_code=200)
            if method == "DELETE":
                for prefix in (await request.json())["prefixes"]:
                    self.objects.pop(prefix, None)
                return JSONResponse([])
            if file_id in self.objects:
                # Deliberately ignore Range so the API's streaming slice is exercised.
                return Response(self.objects[file_id], media_type="application/octet-stream")
        return Response(status_code=404)
