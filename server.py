"""ASGI entry point for Vercel and other hosts that run FastAPI."""

from contextlib import asynccontextmanager
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
import streamlit as st

from backend import create_app
from qrshare.config import BackendConfig, upload_cap


load_dotenv()
on_vercel = os.getenv("VERCEL") == "1"
if on_vercel:
    domain = os.getenv("VERCEL_PROJECT_PRODUCTION_URL") or os.getenv("VERCEL_URL")
    if domain:
        os.environ.setdefault("PUBLIC_SHARE_BASE_URL", f"https://{domain}")
    # Keep room for the multipart overhead on Streamlit's HTTP uploads.
    body_cap = 19 if os.getenv("VERCEL_SUPPORT_LARGE_REQUEST_BODY") == "1" else 4
    os.environ["MAX_UPLOAD_MIB"] = str(min(body_cap, upload_cap(os.getenv("MAX_UPLOAD_MIB", "25"))))

ui = st.App(Path(__file__).with_name("app.py"))
file_settings = ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SERVICE_ROLE_KEY", "PUBLIC_SHARE_BASE_URL")
if all(os.getenv(name) for name in file_settings):
    config = BackendConfig.from_env()
    os.environ.setdefault("SHARE_API_URL", config.public_url)
    app = create_app(config)
    backend_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with backend_lifespan(application), ui.lifespan()(application):
            yield

    app.router.lifespan_context = lifespan
else:
    app = FastAPI(title="QR Share", docs_url=None, redoc_url=None, openapi_url=None, lifespan=ui.lifespan())

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

app.mount("/", ui)
