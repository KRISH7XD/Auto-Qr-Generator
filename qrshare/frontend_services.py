"""Streamlit-side clients. Only the API backend uses a Supabase secret key."""

from base64 import urlsafe_b64encode
from dataclasses import dataclass
import json
import os
import time

from dotenv import load_dotenv
import httpx
import streamlit as st

from .config import origin, upload_cap


class FrontendError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class FileServices:
    auth_url: str
    auth_key: str
    api_url: str
    max_upload_mib: int

    @classmethod
    def load(cls):
        load_dotenv()

        def read(name, default=""):
            if name in os.environ:
                return os.environ[name]
            try:
                return st.secrets.get(name, default)
            except (FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
                return default

        auth, key, api = (read(name) for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SHARE_API_URL"))
        if not all((auth, key, api)):
            return None
        return cls(origin(auth), key, origin(api), upload_cap(read("MAX_UPLOAD_MIB", "25")))

    def authenticate(self, action: str, **credentials) -> dict:
        dest = {
            "sign-in": "/token?grant_type=password",
            "sign-up": "/signup",
            "refresh": "/token?grant_type=refresh_token",
        }[action]
        response = self._send("POST", self.auth_url + "/auth/v1" + dest,
                              headers={"apikey": self.auth_key}, json=credentials)
        if not response.is_success:
            messages = {
                "sign-in": "Sign-in failed. Check your email, password, and email confirmation.",
                "sign-up": "Sign-up failed. Check your email and use a password of at least eight characters.",
                "refresh": "Your session has expired. Sign in again.",
            }
            if response.status_code == 429:
                raise FrontendError("Too many authentication requests. Try again in a few minutes.", 429)
            if response.status_code >= 500:
                raise FrontendError("Authentication is temporarily unavailable.", response.status_code)
            raise FrontendError(messages[action], response.status_code)
        result = response.json()
        if not result.get("access_token"):
            return {}
        return {"access_token": result["access_token"], "refresh_token": result["refresh_token"],
                "expires_at": time.time() + result.get("expires_in", 3600), "email": result["user"]["email"]}

    def logout(self, session: dict):
        self._send("POST", self.auth_url + "/auth/v1/logout?scope=local", headers={
            "apikey": self.auth_key, "Authorization": f"Bearer {session['access_token']}",
        })

    def request(self, method: str, path: str, session: dict, **options):
        headers = options.pop("headers", {})
        headers["Authorization"] = f"Bearer {session['access_token']}"
        response = self._send(method, self.api_url + path, headers=headers, **options)
        if not response.is_success:
            try:
                message = response.json().get("detail")
            except (TypeError, ValueError, AttributeError):
                message = None
            raise FrontendError(message if isinstance(message, str) else "The file service is temporarily unavailable.",
                                response.status_code)
        return response

    def upload(self, file, settings: dict, session: dict, progress):
        encoded = urlsafe_b64encode(json.dumps(settings, ensure_ascii=False).encode("utf-8")).decode("ascii")
        total = file.size
        file.seek(0)

        def chunks():
            sent = 0
            while chunk := file.read(128 * 1024):
                yield chunk
                sent += len(chunk)
                progress(sent, total)

        return self.request("POST", "/api/files", session, content=chunks(), headers={
            "X-Upload-Options": encoded, "Content-Length": str(total), "Content-Type": "application/octet-stream",
        }).json()

    @staticmethod
    def _send(method: str, url: str, **options):
        try:
            with httpx.Client(timeout=httpx.Timeout(145.0, connect=10.0), trust_env=False) as client:
                return client.request(method, url, **options)
        except httpx.HTTPError:
            raise FrontendError("The file service could not be reached. Try again shortly.") from None
