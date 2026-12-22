import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient
import httpx
import pytest

from backend import create_app
from qrshare.config import BackendConfig
from qrshare.file_validation import disposition, safe_filename, validate_file
from tests.fake_supabase import FakeSupabase, PUBLISHABLE, SERVICE


OWNER_HEADERS = {"Authorization": "Bearer owner-token"}
OTHER_HEADERS = {"Authorization": "Bearer other-token"}
CONTENTS = b"File sharing verification\nPreserve the exact bytes.\n"


@pytest.fixture
def service():
    fake = FakeSupabase()
    settings = BackendConfig("http://localhost:55501", PUBLISHABLE, SERVICE, "http://testserver")
    app = create_app(settings, httpx.ASGITransport(app=fake.app))
    with TestClient(app) as client:
        yield client, fake


def upload(client, data=CONTENTS, headers=OWNER_HEADERS, **settings):
    options = {"filename": "sample.txt", "upload_limit_mib": 1, **settings}
    return client.post("/api/files", content=data, headers={**headers, "X-Upload-Options":
                       base64.urlsafe_b64encode(json.dumps(options).encode()).decode()})


def test_protected_share_preview_download_ranges_and_ownership(service):
    client, fake = service
    response = upload(client, filename="../café.txt", display_name="<script>alert(1)</script>",
                      password="sample passphrase", max_downloads=1, expires_in_hours=3)
    assert response.status_code == 201, response.text
    row = response.json()
    file_id = row["id"]
    assert fake.objects[file_id] == CONTENTS
    assert fake.files[file_id]["password_hash"].startswith("$argon2id$")
    assert "password_hash" not in row and "owner_id" not in row
    assert row["original_name"] == "café.txt"
    path = row["share_url"]
    assert client.get("/api/files").status_code == 401
    assert client.get("/api/files", headers=OTHER_HEADERS).json()["files"] == []
    for suffix, method in [("/content", "GET"), ("/revoke", "POST"), ("", "DELETE")]:
        assert client.request(method, f"/api/files/{file_id}{suffix}", headers=OTHER_HEADERS).status_code == 404
    assert client.get(f"/api/files/{file_id}/content", headers=OWNER_HEADERS).content == CONTENTS
    assert fake.files[file_id]["download_count"] == 0

    gate = client.get(path)
    assert "&lt;script&gt;" in gate.text and "<script>" not in gate.text
    assert client.post(path, data={"password": "wrong password"}).status_code == 403
    assert client.post(path, data={"password": "sample passphrase"}, headers={"Origin": "https://other.test"}).status_code == 403
    grant = client.post(path, data={"password": "sample passphrase"}, follow_redirects=False)
    assert grant.status_code == 303 and "HttpOnly" in grant.headers["Set-Cookie"]
    ticket = grant.headers["Location"]
    other = httpx.Cookies(client.cookies)
    client.cookies.clear()
    assert client.get(f"{ticket}/file").status_code == 404
    client.cookies.update(other)
    assert 'Download file' in client.get(ticket).text
    assert client.head(f"{ticket}/file").headers["Content-Length"] == str(len(CONTENTS))
    assert client.get(f"{ticket}/file", headers={"Range": "bytes=50000-"}).status_code == 416
    assert fake.files[file_id]["download_count"] == 0
    part = client.get(f"{ticket}/file", headers={"Range": "bytes=4-10"})
    assert part.status_code == 206 and part.content == CONTENTS[4:11]
    assert part.headers["Content-Range"] == f"bytes 4-10/{len(CONTENTS)}"
    tail = client.get(f"{ticket}/file", headers={"Range": "bytes=-5"})
    assert tail.content == CONTENTS[-5:]
    download = client.get(f"{ticket}/file?download=1")
    assert download.content == CONTENTS
    assert download.headers["Content-Disposition"].startswith("attachment;")
    assert "caf%C3%A9.txt" in download.headers["Content-Disposition"]
    assert fake.files[file_id]["download_count"] == 1
    assert client.get(path).status_code == 410

    assert client.post(f"/api/files/{file_id}/revoke", headers=OWNER_HEADERS).status_code == 200
    assert client.get(f"{ticket}/file").status_code == 410
    assert client.delete(f"/api/files/{file_id}", headers=OWNER_HEADERS).status_code == 204
    assert file_id not in fake.files and file_id not in fake.objects


def test_expiration_rate_limit_and_storage_failure(service):
    client, fake = service
    row = upload(client).json()
    path = row["share_url"]
    ticket = client.get(path, follow_redirects=False).headers["Location"]
    fake.storage_failure = True
    assert client.get(f"{ticket}/file").status_code == 503
    assert fake.files[row["id"]]["download_count"] == 0
    fake.storage_failure = False
    fake.files[row["id"]]["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    assert client.get(path).status_code == 410
    assert client.get(f"{ticket}/file").status_code == 410
    fake.rate.clear()
    for _ in range(12):
        assert upload(client, b"").status_code == 422
    limited = upload(client)
    assert limited.status_code == 429 and "Retry-After" in limited.headers


def test_upload_validation_and_attachment(service):
    client, _ = service
    assert upload(client, b"<html>x</html>", filename="test.pdf").status_code == 422
    assert upload(client, b"x", filename="test.html").status_code == 422
    assert upload(client, b"x" * (1024 ** 2 + 1)).status_code == 413
    assert upload(client, password="tiny").status_code == 422
    archive = BytesIO()
    with ZipFile(archive, "w") as output:
        output.writestr("readme.txt", "Example")
    assert upload(client, archive.getvalue(), filename="sample.xlsx").status_code == 422
    response = upload(client, archive.getvalue(), filename="sample.zip")
    assert response.status_code == 201
    download = client.get(response.json()["share_url"])
    assert download.headers["Content-Disposition"].startswith('attachment; filename="sample.zip"')
    assert download.content == archive.getvalue()


def test_safe_names_and_supported_file_signatures():
    assert safe_filename("C:\\somewhere\\COM1.docx") == "_COM1.docx"
    assert '\r' not in disposition("abc\r\n.txt", True)
    files = {
        "report.pdf": b"%PDF-1.7\n%%EOF\n",
        "eyes.txt": "Hello 👀".encode(),
        "tone.wav": b"RIFF\x00\x00\x00\x00WAVEfmt ",
        "media.mp4": b"\x00\x00\x00\x10ftypmp42\x00\x00\x00\x00",
    }
    for name, content in files.items():
        assert validate_file(BytesIO(content), name).preview
    for extension, entry in {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}.items():
        archive = BytesIO()
        with ZipFile(archive, "w") as output:
            output.writestr("[Content_Types].xml", "<Types/>")
            output.writestr(entry, "<document/>")
        assert validate_file(BytesIO(archive.getvalue()), f"example.{extension}").preview is None
