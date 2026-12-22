"""Validate service configuration at startup."""

from dataclasses import dataclass
import os
from urllib.parse import urlsplit

from dotenv import load_dotenv


MIB = 1024 ** 2
HARD_MAX_MIB = 50


def origin(value: str) -> str:
    value = value.rstrip("/")
    parts = urlsplit(value)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parts.netloc or not parts.hostname or parts.username is not None
            or parts.path or parts.query or parts.fragment or parts.port == 0
            or (parts.scheme != "https" and not (local and parts.scheme == "http"))):
        raise ValueError("Service URLs must be HTTPS origins. Localhost may use HTTP for testing.")
    return value


def upload_cap(value: str | int) -> int:
    limit = int(value)
    if not 1 <= limit <= HARD_MAX_MIB:
        raise ValueError(f"MAX_UPLOAD_MIB must be between 1 and {HARD_MAX_MIB}.")
    return limit


@dataclass(frozen=True)
class BackendConfig:
    supabase_url: str
    publishable_key: str
    service_key: str
    public_url: str
    max_upload_mib: int = 25

    @classmethod
    def from_env(cls):
        load_dotenv()
        try:
            return cls(origin(os.environ["SUPABASE_URL"]), os.environ["SUPABASE_PUBLISHABLE_KEY"],
                       os.environ["SUPABASE_SERVICE_ROLE_KEY"], origin(os.environ["PUBLIC_SHARE_BASE_URL"]),
                       upload_cap(os.getenv("MAX_UPLOAD_MIB", "25")))
        except KeyError as error:
            raise RuntimeError(f"Set {error.args[0]} for the file-sharing backend.") from None
