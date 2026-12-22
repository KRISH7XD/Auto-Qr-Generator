"""Serve preview and download bytes through Streamlit's current WebSocket session."""

from base64 import b64encode

import streamlit as st


_media = st.components.v2.component(
    "qr_share_media",
    html='<div class="wrap"><div class="preview"></div><div class="downloads"></div></div>',
    css="""
    .wrap{font:inherit;color:var(--st-text-color)}
    .preview:not(:empty){margin:0 auto .85rem;text-align:center}
    img,video{max-width:100%;max-height:60vh;border-radius:.45rem;vertical-align:middle}
    audio{width:100%} iframe{width:100%;height:min(62vh,36rem);border:1px solid #d8e2d9;border-radius:.45rem}
    .qr{width:min(100%,330px);image-rendering:pixelated;border:1px solid #d8e2d9}
    .downloads{display:flex;gap:.5rem;flex-wrap:wrap}
    a{flex:1 1 auto;text-align:center;text-decoration:none;font-weight:650;font-size:.9rem;
      border:1px solid #c7d7cb;border-radius:.55rem;color:#205747;background:#f4f8f3;padding:.58rem .7rem;line-height:1.3}
    a:hover{background:#e4eee2;text-decoration:underline}a:focus-visible{outline:3px solid #205747;outline-offset:2px}
    """,
    js="""
    export default function ({data, parentElement}) {
        const preview = parentElement.querySelector('.preview');
        const downloads = parentElement.querySelector('.downloads');
        const objects = [];
        const makeUrl = (file) => {
            const bytes = Uint8Array.fromBase64
                ? Uint8Array.fromBase64(file.bytes)
                : Uint8Array.from(atob(file.bytes), char => char.charCodeAt(0));
            const url = URL.createObjectURL(new Blob([bytes], {type: file.mime}));
            objects.push(url);
            return url;
        };
        preview.replaceChildren();
        downloads.replaceChildren();
        const urls = data.files.map(makeUrl);
        if (data.preview) {
            const kind = data.preview;
            const element = document.createElement(kind === 'qr' || kind === 'image' ? 'img'
                : (kind === 'document' ? 'iframe' : kind));
            element.src = urls[0];
            if (element.tagName === 'IMG') element.alt = data.alt;
            if (element.tagName === 'IFRAME') element.title = data.alt;
            if (kind === 'qr') {
                element.className = 'qr';
                element.style.backgroundColor = data.background;
            }
            if (kind === 'video' || kind === 'audio') element.controls = true;
            if (kind === 'video') element.playsInline = true;
            preview.append(element);
        }
        data.files.forEach((file, index) => {
            const link = document.createElement('a');
            link.href = urls[index];
            link.download = file.name;
            link.textContent = file.label;
            downloads.append(link);
        });
        return () => objects.forEach(url => URL.revokeObjectURL(url));
    }
    """,
)


def media(files, *, key: str, preview: str | None, alt: str, background: str = "#FFFFFF"):
    _media(key=key, data={"files": [
        {"name": name, "mime": mime, "label": label, "bytes": b64encode(content).decode("ascii")}
        for name, mime, label, content in files
    ], "preview": preview, "alt": alt, "background": background})
