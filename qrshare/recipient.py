"""Mobile-friendly, script-free file access pages and byte-range parsing."""

from html import escape
import re

from fastapi import HTTPException
from fastapi.responses import HTMLResponse


SECURITY_HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; media-src 'self'; "
        "frame-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'self'"
    ),
}


def page(title: str, contents: str, status: int = 200) -> HTMLResponse:
    safe_title = escape(title)
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title} · QR Share</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f6f1;color:#172a21;font:1rem/1.55 system-ui,sans-serif}}
main{{width:min(100% - 2rem, 52rem);margin:clamp(2rem,7vw,5rem) auto;background:#fff;border:1px solid #dae5dc;
border-radius:1rem;padding:clamp(1rem,4vw,2.5rem)}}h1{{line-height:1.15;overflow-wrap:anywhere;font-size:clamp(1.65rem,5vw,2.5rem)}}
.brand{{font-weight:700;color:#205747}}p{{overflow-wrap:anywhere}}label{{font-weight:650;display:block}}
input{{display:block;width:min(100%,22rem);font:inherit;padding:.65rem;border:1px solid #76827b;border-radius:.5rem;margin:.4rem 0 1rem}}
a.button,button{{display:inline-block;font:inherit;font-weight:650;border-radius:.55rem;border:0;background:#205747;color:white;
padding:.65rem 1rem;cursor:pointer;text-decoration:none;margin:.25rem .35rem .25rem 0}}a:focus-visible,button:focus-visible,input:focus-visible{{outline:3px solid #d08328;outline-offset:2px}}
img,video{{max-width:100%;max-height:70vh}}iframe{{width:100%;height:min(68vh,42rem);border:1px solid #dae5dc}}
audio{{width:100%}}.preview{{margin-top:1rem}}.error{{color:#8c1e1e}}
</style></head><body><main><div class="brand">QR Share</div><h1>{safe_title}</h1>{contents}</main></body></html>""", status_code=status)


def password_page(file: dict, token: str, incorrect: bool = False) -> HTMLResponse:
    error = '<p class="error" role="alert">That password did not match. Try again.</p>' if incorrect else ""
    return page(file["display_name"], f"""<p>Enter the password supplied by the file owner.</p>{error}
<form method="post" action="/s/{token}"><label for="password">Share password</label>
<input id="password" name="password" type="password" maxlength="128" autocomplete="current-password" required>
<button>Open file</button></form>""", 403 if incorrect else 200)


def preview_page(file: dict, path: str, kind: str) -> HTMLResponse:
    url = f"{path}/file"
    name = escape(file["original_name"])
    tag = {
        "image": f'<img src="{url}" alt="Preview of {name}">',
        "audio": f'<audio controls src="{url}"></audio>',
        "video": f'<video controls playsinline src="{url}"></video>',
        "document": f'<iframe src="{url}" title="Preview of {name}"></iframe>',
    }[kind]
    return page(file["display_name"], f"""<p>{name} · {file['size_bytes']:,} bytes</p>
<a class="button" href="{url}?download=1">Download file</a>
<div class="preview">{tag}</div>""")


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    if not header:
        return None
    match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", header, re.ASCII)
    if match:
        first, last = match.groups()
        if first and int(first) < size:
            start = int(first)
            end = min(size - 1, int(last)) if last else size - 1
            if end >= start:
                return start, end
        elif not first and last and int(last) > 0:
            return max(0, size - int(last)), size - 1
    raise HTTPException(416, "Requested byte range is unavailable.", headers={"Content-Range": f"bytes */{size}"})
