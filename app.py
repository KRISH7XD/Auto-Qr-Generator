"""Streamlit entry point. Run with `streamlit run app.py`."""

from datetime import datetime, timezone
import hashlib
import re
import time
from uuid import uuid4

import streamlit as st

from qrshare.config import MIB
from qrshare.customization import Style
from qrshare.exports import pdf, png, safe_stem, svg
from qrshare.file_validation import MIME_PREVIEWS, TYPES
from qrshare.frontend_media import media
from qrshare.frontend_services import FileServices, FrontendError
from qrshare.qr import generate_qr
from qrshare.url_validation import validate_url


DESIGN_CSS = """
<style>
.stMainBlockContainer{max-width:72rem;padding-top:3rem;padding-bottom:3rem}
.qr-brand{display:flex;align-items:center;gap:.6rem;color:#205747;font-weight:760;letter-spacing:.015em}
.qr-mark{display:inline-grid;grid-template-columns:repeat(2,.42rem);gap:.14rem;padding:.38rem;border-radius:.45rem;background:#205747}
.qr-mark i{height:.42rem;width:.42rem;border:1px solid white;border-radius:1px}.qr-mark i:last-child{background:white}
.st-key-masthead h1{font-size:clamp(2rem,5vw,3.25rem);line-height:1.1;letter-spacing:-.045em;padding:.4rem 0}
.st-key-masthead p{color:#3b594c;font-size:1.03rem;margin-bottom:.35rem}
.qr-empty{display:grid;min-height:17rem;place-items:center;text-align:center;border:1px dashed #9fb6a7;border-radius:.8rem;
background:#f4f7f2;color:#395248;padding:1.2rem;margin:.25rem 0 .15rem}
.qr-empty strong{font-size:1.02rem}.qr-empty p{margin:.25rem 0 0;font-size:.9rem}
.st-key-file_status [data-testid="stMarkdownContainer"] p{margin-bottom:.2rem}
@media(max-width:640px){.stMainBlockContainer{padding-top:2.75rem}.qr-empty{min-height:11rem}}
</style>
"""


def reset():
    for key in list(st.session_state):
        if key.startswith(("design_", "input_url_", "upload_")) or key in {"link_target", "file_target", "qr_artifact"}:
            st.session_state.pop(key, None)
    st.session_state.upload_revision = uuid4().hex
    st.session_state.reset_version = uuid4().hex


def options():
    version = st.session_state.get("reset_version", 0)
    with st.sidebar:
        st.header("Customize QR code")
        left, right = st.columns(2)
        foreground = left.color_picker("Foreground", "#142820", key=f"design_foreground_{version}")
        background = right.color_picker("Background", "#FFFFFF", key=f"design_background_{version}")
        resolution = st.slider("Image resolution (px)", 256, 4096, 1024, 64, key=f"design_resolution_{version}")
        border = st.slider("Border (modules)", 4, 16, 4, key=f"design_border_{version}")
        logo = st.file_uploader("Center logo · optional", type=["png", "jpg", "jpeg", "webp"], max_upload_size=2,
                                key=f"design_logo_{version}")
        levels = {"L": "L · Low", "M": "M · Medium", "Q": "Q · Quartile", "H": "H · High"}
        correction = st.selectbox("Error correction", levels, index=1, format_func=levels.get,
                                  disabled=bool(logo), key=f"design_correction_{version}")
        if logo:
            st.caption("The logo uses level H automatically.")
        transparent = st.toggle("Transparent background", key=f"design_transparent_{version}")
        if transparent:
            st.caption("Place the QR code on a solid light surface with the border area clear.")
        filename = st.text_input("Download filename", "qr-code", max_chars=100, key=f"design_filename_{version}")
        st.button("Reset", on_click=reset, width="stretch")
    return Style(foreground, background, resolution, border, correction, transparent), logo.getvalue() if logo else None, filename


def link_panel():
    version = st.session_state.get("reset_version", 0)
    with st.container(border=True):
        st.subheader("Link to share")
        with st.form(f"link_form_{version}", border=False):
            original = st.text_input("URL", placeholder="https://drive.google.com/…", max_chars=8192,
                                     key=f"input_url_{version}", autocomplete="off")
            submitted = st.form_submit_button("Generate QR Code", type="primary", width="stretch")
        if submitted:
            try:
                st.session_state.link_target = validate_url(original)
            except ValueError as error:
                st.session_state.pop("link_target", None)
                st.error(str(error))
        st.caption("Use a Drive, Dropbox, OneDrive, or any other HTTP or HTTPS link.")
    with st.container(border=True):
        st.markdown("**Check your sharing permissions**")
        st.caption("The QR code opens the original link directly. Check that recipients already have access. "
                   "The code stays valid as long as the link works.")


def clear_account():
    for key in list(st.session_state):
        if key.startswith(("auth_", "manage_", "upload_")) or key in {"file_target", "qr_artifact"}:
            st.session_state.pop(key, None)


def show_error(error: FrontendError):
    if error.status == 401 and "auth_session" in st.session_state:
        clear_account()
        st.session_state.auth_notice = str(error)
        st.rerun()
    st.error(str(error))


def account(services: FileServices) -> dict | None:
    session = st.session_state.get("auth_session")
    if session and session["expires_at"] <= time.time() + 45:
        try:
            session = services.authenticate("refresh", refresh_token=session["refresh_token"])
            st.session_state.auth_session = session
        except FrontendError as error:
            clear_account()
            session = None
            st.error(str(error))
    if session:
        st.caption(f"Signed in as {session['email']}")
        if st.button("Sign out", key="auth_signout"):
            try:
                services.logout(session)
            except FrontendError:
                pass
            clear_account()
            st.rerun()
        return session

    if notice := st.session_state.pop("auth_notice", None):
        st.info(notice)
    st.subheader("Sign in to share a file")
    st.caption("An account lets you manage your uploads. Anyone with permission can open your shared file without an account.")
    mode = st.radio("Account", ["Sign in", "Create account"], horizontal=True, label_visibility="collapsed", key="auth_mode")
    with st.form("account_form", border=False, clear_on_submit=True):
        email = st.text_input("Email", autocomplete="email", max_chars=254)
        password = st.text_input("Account password", type="password", max_chars=128,
                                 autocomplete="new-password" if mode == "Create account" else "current-password")
        submitted = st.form_submit_button(mode, type="primary", width="stretch")
    if submitted:
        if not email.strip() or not password or (mode == "Create account" and len(password) < 8):
            st.error("Enter your email and password. New passwords need at least eight characters.")
        else:
            try:
                session = services.authenticate("sign-up" if mode == "Create account" else "sign-in",
                                                email=email.strip(), password=password)
                if session:
                    st.session_state.auth_session = session
                    st.rerun()
                st.success("Check your email for a confirmation link, then return here to sign in.")
            except FrontendError as error:
                show_error(error)
    return None


def size_label(size: int) -> str:
    if size < 1024:
        return f"{size:,} B"
    if size < MIB:
        return f"{size / 1024:,.1f} KiB"
    return f"{size / MIB:,.1f} MiB"


def upload_panel(services: FileServices, session: dict):
    st.subheader("File to share")
    allowed = services.max_upload_mib
    if allowed == 1:
        st.caption("Maximum upload size is 1 MiB.")
    else:
        allowed = st.select_slider("Maximum file upload size (MiB)", list(range(1, allowed + 1)),
                                   value=allowed, key="upload_limit")
    file = st.file_uploader("Upload a file", type=list(TYPES), max_upload_size=allowed,
                            key=f"upload_file_{st.session_state.get('upload_revision', 0)}")
    if file:
        extension = file.name.rsplit(".", 1)[-1].upper()
        st.text(f"{file.name} · {extension} · {size_label(file.size)}")
    with st.form(f"share_form_{st.session_state.get('reset_version', 0)}", border=False, clear_on_submit=True):
        with st.expander("Sharing settings"):
            name = st.text_input("File display name · optional", max_chars=160)
            expiration = st.selectbox("Link expiration", ["Never", "1 hour", "1 day", "7 days", "30 days", "Custom"])
            hours = st.number_input("Custom expiration (hours)", 1, 8760, 48,
                                    help="Applies when Link expiration is set to Custom.")
            password = st.text_input("Share password · optional", type="password", max_chars=128, autocomplete="new-password")
            limit = st.number_input("Download limit", 0, 1_000_000, 0, help="Use 0 for unlimited downloads.")
        submitted = st.form_submit_button("Upload and generate QR Code", type="primary", width="stretch")
    if not submitted:
        return
    if not file or not 0 < file.size <= allowed * MIB:
        st.error("Choose a non-empty file within the upload size limit.")
        return
    if password and len(password) < 8:
        st.error("Use at least eight characters for the share password.")
        return
    durations = {"Never": None, "1 hour": 1, "1 day": 24, "7 days": 168, "30 days": 720, "Custom": int(hours)}
    progress = st.progress(0.0, text="Sending file to the sharing server…")

    def update_progress(sent, total):
        text = "Validating and saving to private storage…" if sent == total else f"Uploading {size_label(sent)} of {size_label(total)}"
        progress.progress(float(sent) / total, text=text)

    try:
        row = services.upload(file, {"filename": file.name, "display_name": name, "password": password or None,
                                     "expires_in_hours": durations[expiration], "max_downloads": int(limit) or None,
                                     "upload_limit_mib": allowed}, session, update_progress)
    except FrontendError as error:
        progress.empty()
        show_error(error)
        return
    progress.empty()
    st.session_state.file_target = row["share_url"]
    st.session_state.upload_notice = "File uploaded. Your sharing link is ready."
    st.session_state.upload_revision = uuid4().hex
    st.session_state.manage_offset = 0
    st.rerun()


def date_label(value: str | None) -> str:
    if not value:
        return "Never"
    return datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


@st.dialog("Permanently delete file?")
def confirm_delete(services: FileServices, session: dict, row: dict):
    st.text(row["original_name"])
    st.write("This removes the stored file and disables its sharing link.")
    if st.button("Permanently delete", type="primary"):
        try:
            services.request("DELETE", f"/api/files/{row['id']}", session)
        except FrontendError as error:
            show_error(error)
        else:
            if st.session_state.get("file_target") == row["share_url"]:
                st.session_state.pop("file_target", None)
            st.session_state.manage_notice = "File permanently deleted."
            st.rerun()


def manage_panel(services: FileServices, session: dict):
    with st.container(border=True):
        st.subheader("My Shared Files")
        if notice := st.session_state.pop("manage_notice", None):
            st.success(notice)
        offset = st.session_state.get("manage_offset", 0)
        try:
            result = services.request("GET", f"/api/files?offset={offset}", session).json()
        except FrontendError as error:
            show_error(error)
            return
        if not result["files"]:
            st.caption("Your uploads will appear here.")
        for row in result["files"]:
            file_id = row["id"]
            label = re.sub(r"([\\`*_[\]<>!~])", r"\\\1", row["display_name"])
            with st.expander(f"{label} · {row['status'].capitalize()}"):
                st.text(row["original_name"])
                quota = f" / {row['max_downloads']:,}" if row["max_downloads"] else ""
                st.caption(f"{size_label(row['size_bytes'])} · {row['download_count']:,}{quota} downloads")
                st.caption(f"Uploaded {date_label(row['created_at'])} · Expires {date_label(row['expires_at'])}")
                if row["password_protected"]:
                    st.caption("Password protected")
                if row["status"] == "active":
                    st.code(row["share_url"], language=None, wrap_lines=True)
                    if st.button("Regenerate QR code", key=f"manage_qr_{file_id}"):
                        st.session_state.file_target = row["share_url"]
                        st.rerun()
                    if st.button("Revoke link", key=f"manage_revoke_{file_id}"):
                        try:
                            services.request("POST", f"/api/files/{file_id}/revoke", session)
                            if st.session_state.get("file_target") == row["share_url"]:
                                st.session_state.pop("file_target", None)
                            st.session_state.manage_notice = "Sharing link revoked."
                            st.rerun()
                        except FrontendError as error:
                            show_error(error)
                if row["state"] == "ready" and st.button("Preview or download file", key=f"manage_preview_{file_id}"):
                    try:
                        data = services.request("GET", f"/api/files/{file_id}/content", session).content
                        media([(row["original_name"], row["mime_type"], "Download original", data)],
                              preview=MIME_PREVIEWS[row["mime_type"]], key=f"owner_media_{file_id}", alt=row["original_name"])
                    except FrontendError as error:
                        show_error(error)
                if st.button("Delete file", key=f"manage_delete_{file_id}"):
                    confirm_delete(services, session, row)
        if offset and st.button("Previous files"):
            st.session_state.manage_offset = max(0, offset - 20)
            st.rerun()
        if result["next_offset"] is not None and st.button("More files"):
            st.session_state.manage_offset = result["next_offset"]
            st.rerun()


def preview(target: str | None, style: Style, logo: bytes | None, name: str, is_file: bool):
    with st.container(border=True, key="preview_panel"):
        st.subheader("QR preview")
        if not target:
            st.html('<div class="qr-empty"><div><strong>Your QR code will appear here</strong></div></div>')
            return
        fingerprint = (target, style, hashlib.sha256(logo).digest() if logo else None)
        saved = st.session_state.get("qr_artifact")
        try:
            if not saved or saved[0] != fingerprint:
                with st.spinner("Generating and checking the QR code…"):
                    design = generate_qr(target, style, logo)
                    saved = fingerprint, (png(design), svg(design), pdf(design))
                    st.session_state.qr_artifact = saved
        except ValueError as error:
            st.error(str(error))
            if is_file:
                st.code(target, language=None, wrap_lines=True)
            return
        except Exception:
            st.error("The QR code could not be generated. Try again or reset the design settings.")
            return
        stem = safe_stem(name)
        formats = (("png", "image/png"), ("svg", "image/svg+xml"), ("pdf", "application/pdf"))
        media([(f"{stem}.{ext}", mime, f"Download {ext.upper()}", content)
               for (ext, mime), content in zip(formats, saved[1])], key="qr_media", preview="qr",
              alt="Scannable QR code for the URL shown below", background=style.background)
        st.success("QR code generated and decoded successfully.")
        st.caption("Sharing link" if is_file else "Original URL")
        st.code(target, language=None, wrap_lines=True)


def main():
    st.set_page_config(page_title="QR Share", page_icon="▦", layout="wide", initial_sidebar_state="auto")
    st.html(DESIGN_CSS)
    with st.container(key="masthead"):
        st.html('<div class="qr-brand"><span aria-hidden="true" class="qr-mark"><i></i><i></i><i></i><i></i></span>QR Share</div>')
        st.title("Share with a QR code")
        st.markdown("Create a scannable code for a link or share a file from your device.")
    style, logo, filename = options()
    mode = st.segmented_control("Sharing mode", ["Share a Link", "Share a File"], default="Share a Link",
                                label_visibility="collapsed", key="sharing_mode")
    left, right = st.columns([1, 1], gap="large")
    is_file = mode == "Share a File"
    services, session = None, None
    with left:
        if not is_file:
            link_panel()
        else:
            with st.container(border=True):
                try:
                    services = FileServices.load()
                except ValueError:
                    st.error("The file-sharing configuration is invalid.")
                if services:
                    session = account(services)
                else:
                    st.info("File sharing needs a configured Supabase project and file access server.")
                if services and session:
                    st.divider()
                    if notice := st.session_state.pop("upload_notice", None):
                        st.success(notice)
                    upload_panel(services, session)
    with right:
        preview(st.session_state.get("file_target" if is_file else "link_target"), style, logo, filename, is_file)
    if services and session:
        manage_panel(services, session)


if __name__ == "__main__":
    main()
