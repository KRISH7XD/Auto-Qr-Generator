"""Opt-in browser workflow. The Supabase test double runs on loopback."""

from base64 import b64encode
from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread
import time
from uuid import uuid4

import httpx
from PIL import Image
from playwright.sync_api import TimeoutError as BrowserTimeout, expect, sync_playwright
import pytest
import uvicorn
import zxingcpp

from backend import create_app
from qrshare.config import BackendConfig
from tests.fake_supabase import EMAIL, PASSWORD, PUBLISHABLE, SERVICE, FakeSupabase


pytestmark = pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="Set RUN_BROWSER_TESTS=1")
ROOT = Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        return endpoint.getsockname()[1]


def service_url(port_number):
    return f"http://127.0.0.1:{port_number}"


@contextmanager
def running(app, port_number):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port_number, access_log=False, log_level="warning"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_until(lambda: server.started)
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def wait_until(check, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except httpx.TransportError:
            pass
        time.sleep(0.15)
    raise TimeoutError("A local test service did not start.")


@contextmanager
def streamlit_server(tmp_path, env):
    port_number = port()
    url = service_url(port_number)
    with (tmp_path / "streamlit.log").open("w+", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "app.py", "--server.headless", "true",
                                    "--server.address", "127.0.0.1", "--server.port", str(port_number)],
                                   cwd=ROOT, env={**os.environ, **env}, stdout=log, stderr=log)
        try:
            wait_until(lambda: process.poll() is None and httpx.get(f"{url}/_stcore/health", timeout=1.0).is_success)
            yield url
        except Exception:
            log.seek(0)
            print(log.read()[-3000:])
            raise
        finally:
            process.terminate()
            process.wait(10)


def decode_png(data):
    image = Image.open(BytesIO(data)).convert("RGB")
    result = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.QRCode)
    assert result is not None
    return result.bytes.decode()


def downloaded(page, label):
    with page.expect_download() as event:
        page.get_by_role("link", name=label, exact=True).click()
    value = event.value
    return value.suggested_filename, Path(value.path()).read_bytes()


@contextmanager
def upstream():
    live_origin = os.environ.get("TEST_SUPABASE_URL")
    if live_origin:
        yield live_origin, os.environ["TEST_SUPABASE_PUBLISHABLE_KEY"], os.environ["TEST_SUPABASE_SERVICE_KEY"], None
    else:
        fake = FakeSupabase()
        upstream_port = port()
        with running(fake.app, upstream_port):
            yield service_url(upstream_port), PUBLISHABLE, SERVICE, fake


def test_upload_qr_and_access_in_separate_browser_contexts(tmp_path):
    api_port = port()
    api_url = service_url(api_port)
    channel = os.environ.get("PLAYWRIGHT_CHROMIUM_CHANNEL")
    executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")

    with upstream() as (upstream_url, key, secret, fake):
        config = BackendConfig(upstream_url, key, secret, api_url)
        env = {"SUPABASE_URL": upstream_url, "SUPABASE_PUBLISHABLE_KEY": key, "SHARE_API_URL": api_url}
        browser_workflow(tmp_path, api_port, config, env, fake, channel, executable)


def browser_workflow(tmp_path, api_port, config, env, fake, channel, executable):
    with (streamlit_server(tmp_path, env) as site, sync_playwright() as playwright):
        browser = playwright.chromium.launch(channel=channel, executable_path=executable)
        sender = browser.new_context(accept_downloads=True)
        page = sender.new_page()
        page.set_default_timeout(25_000)
        with running(create_app(config), api_port):
            page.goto(site)
            url = "https://drive.google.com/file/d/Test/view?resourcekey=0-A%2B&x=1#fragment"
            page.get_by_role("textbox", name="URL", exact=True).fill(url)
            page.get_by_role("button", name="Generate QR Code", exact=True).click()
            assert downloaded(page, "Download PNG")[0] == "qr-code.png"
            _, svg_file = downloaded(page, "Download SVG")
            assert downloaded(page, "Download PDF")[1].startswith(b"%PDF-")
            svg_page = sender.new_page()
            svg_page.set_content('<img width="768" height="768" alt="QR" src="data:image/svg+xml;base64,'
                                 + b64encode(svg_file).decode() + '">')
            assert decode_png(svg_page.get_by_alt_text("QR").screenshot()) == url
            svg_page.close()
            reset_button = page.get_by_role("button", name="Reset", exact=True)
            if not reset_button.is_visible():
                page.get_by_test_id("stSidebarCollapsedControl").click()
            reset_button.click()
            expect(page.get_by_role("textbox", name="URL", exact=True)).to_have_value("")
            page.get_by_text("Share a File", exact=True).click()
            action = "Sign in" if fake else "Create account"
            email = EMAIL if fake else f"qa-{uuid4().hex}@example.com"
            if not fake:
                page.get_by_text("Create account", exact=True).click()
            submit = page.get_by_role("button", name=action, exact=True)
            submit.wait_for()
            page.get_by_role("textbox", name="Email", exact=True).fill(email)
            page.get_by_label("Account password", exact=True).fill(PASSWORD if fake else PASSWORD + uuid4().hex)
            submit.click()
            try:
                page.get_by_role("heading", name="File to share").wait_for()
            except BrowserTimeout:
                pytest.fail(f"Account setup stalled. App status: {page.get_by_test_id('stAlert').all_inner_texts()}")
            content = b"Hello from the file sharing smoke test.\n"
            page.locator('input[type="file"]').last.set_input_files({"name": "sample.txt", "mimeType": "text/plain", "buffer": content})
            page.get_by_text("sample.txt · TXT", exact=False).wait_for()
            page.get_by_text("Sharing settings", exact=True).click()
            page.get_by_label("Share password · optional", exact=True).fill("private sample password")
            page.get_by_role("button", name="Upload and generate QR Code").click()
            page.get_by_text("File uploaded. Your sharing link is ready.").wait_for()
            share_url = decode_png(downloaded(page, "Download PNG")[1])
            assert share_url.startswith(config.public_url + "/s/")

        # Restart the API and load the decoded QR URL from a clean mobile-size context.
        with running(create_app(config), api_port):
            recipient = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                            accept_downloads=True)
            view = recipient.new_page()
            assert view.goto(share_url).status == 200
            view.get_by_label("Share password").fill("private sample password")
            with view.expect_response(lambda response: response.request.method == "POST") as unlock:
                view.get_by_role("button", name="Open file").click()
            assert unlock.value.status == 303, unlock.value.text()
            view.frame_locator('iframe[title="Preview of sample.txt"]').get_by_text(content.decode().strip()).wait_for(timeout=10_000)
            assert downloaded(view, "Download file") == ("sample.txt", content)
            assert view.evaluate("document.documentElement.scrollWidth") <= 390
            page.get_by_text("sample.txt · Active", exact=True).click()
            page.get_by_role("button", name="Revoke link", exact=True).click()
            page.get_by_text("Sharing link revoked.").wait_for()
            assert view.goto(share_url).status == 410
            page.get_by_text("sample.txt · Revoked", exact=True).click()
            page.get_by_role("button", name="Delete file", exact=True).click()
            page.get_by_role("button", name="Permanently delete", exact=True).click()
            page.get_by_text("File permanently deleted.").wait_for()
            recipient.close()
        sender.close()
        browser.close()
