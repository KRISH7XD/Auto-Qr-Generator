# QR Share

QR Share is a Streamlit app for making QR codes from links and sharing files. **Share a Link** works without an account or external service. **Share a File** uses Supabase Auth, PostgreSQL, and a private Storage bucket. FastAPI serves shared files through links that enforce the owner's access settings.

## Start the QR generator

Use Python 3.12. From the folder containing `app.py`, run these commands in your Python environment.

```bash
pip install -r requirements.txt
streamlit run app.py
```

Choose **Share a Link**, paste an HTTP or HTTPS URL, and click **Generate QR Code**. Query strings, token values, percent escapes, and fragments are encoded as entered. Leading and trailing whitespace from a paste is trimmed. The app checks URL syntax without visiting the destination. Recipients still need whatever sharing permissions the destination requires.

Use the sidebar to change colors, resolution, border, correction level, logo, background, and download filename. Changes to the design update the existing preview. Logos use level H and leave the alignment patterns clear. Transparent codes need a solid light surface, including around the quiet zone. An independent decoder checks the rendered code before exports become available. Long URLs use more modules and may require a larger resolution or a lower correction level. QR capacity still applies.

PNG uses the selected pixel resolution and includes 300 DPI metadata. SVG and PDF use vector modules. The PDF is a 4-inch square and can be scaled for printing. For dense codes, print a test at the intended size and scan it before printing a batch. [DENSO WAVE QR Code reference](https://www.denso-wave.com/fsys/en/adcd/download/category/catalog/autoid_products/DENSOWAVE_AUTO-ID_2407_en.pdf#page=46)

## Enable file sharing

1. Create a Supabase project with the Data API, Storage, and email/password Auth enabled. Use a publishable key for Auth and a secret key for the FastAPI server. Legacy `anon` and `service_role` keys also work in their respective settings. Configure the Auth **Site URL** to return users to your Streamlit app after email confirmation. For public signup with email confirmation, configure SMTP. [API keys](https://supabase.com/docs/guides/getting-started/api-keys), [password authentication](https://supabase.com/docs/guides/auth/passwords)
2. Apply the migration in `supabase/migrations/`. It creates the private `qr-private-files` bucket, adds a restrictive policy for client roles, and sets up metadata, session grants, and rate limits. For a new project you can run the migration in the SQL editor, or use the Supabase CLI to record it in migration history. Pick one method for the initial apply. [Supabase migrations](https://supabase.com/docs/guides/deployment/database-migrations)
3. Copy `.env.example` to `.env` for local development and fill in the URLs and keys. Keep the service key in the **backend environment** when deploying. The Streamlit configuration needs only `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SHARE_API_URL`, and optionally `MAX_UPLOAD_MIB`.
4. Start FastAPI from the project root and leave it running. Start Streamlit in another terminal.

```bash
uvicorn backend:app --host 127.0.0.1 --port 8000 --no-access-log
streamlit run app.py
```

For a local Supabase stack, run `supabase start` with Docker running. Use its loopback API origin and the Auth and admin keys from `supabase status`. The included local Auth config disables email confirmation for development. Use a verified account or confirm email on the hosted project. [Supabase local development](https://supabase.com/docs/guides/local-development)

### Environment settings

| Name | Used by | Value |
| --- | --- | --- |
| `SUPABASE_URL` | Both services | Supabase project origin |
| `SUPABASE_PUBLISHABLE_KEY` | Both services | Supabase publishable or legacy anon key |
| `SUPABASE_SERVICE_ROLE_KEY` | FastAPI | Supabase secret or legacy service-role key |
| `PUBLIC_SHARE_BASE_URL` | FastAPI | Public HTTPS origin used in file QR codes |
| `SHARE_API_URL` | Streamlit | FastAPI origin reachable from the Streamlit server |
| `MAX_UPLOAD_MIB` | Both services | Maximum size from 1 to 50 MiB, default 25. Keep settings aligned and within the Supabase project limit. |

HTTP origins are accepted for loopback testing. To scan from another device, deploy FastAPI to a public HTTPS origin and set `PUBLIC_SHARE_BASE_URL` accordingly. Keep that origin available for links you've already distributed.

### Sharing and managing files

Sign in under **Share a File** and drag a file into the upload area. The app shows the filename, type, size, upload progress, and storage status. Supported extensions include PDF, Word, Excel, PowerPoint, PNG, JPEG, GIF, WebP, AVIF, BMP, MP3, WAV, Ogg audio, FLAC, M4A, MP4, MOV, WebM, ZIP, TXT, CSV, and Markdown. Text uploads must be UTF-8. The backend checks size, extension, and the file's signature or container. The original bytes and safe filename are used for downloads.

Use **Sharing settings** to set a display name, expiration, password, or download limit. Recipients scan the QR code to open a browser preview for supported media or receive a download for other formats. A download action is always available on preview pages. Browser and codec support determine which media can play inline.

**My Shared Files** shows your uploads, access status, dates, sizes, and download counts. Expand a file to copy its active sharing link from the code box, regenerate and export its QR, preview or download the original, revoke sharing, or permanently delete it. Revocation, expiry, and download limits affect recipient access. Owners can still open their own stored files after revocation or expiry. Expiration and revocation retain the private file until it is deleted.

A download is counted when a recipient session first starts receiving file bytes, including bytes used for a preview. The same browser session can preview, save, or make byte-range requests for up to 30 minutes under the same count. A link revisit starts a new session. Revocation and expiry block subsequent requests, including requests from existing sessions. Already delivered bytes can still be used. File passwords are stored as Argon2id hashes. [OWASP password storage guidance](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)

## Deploy to Streamlit Community Cloud

1. Apply the Supabase migration. Set the Storage project upload limit to at least `MAX_UPLOAD_MIB`. Keep the `qr-private-files` bucket private. [Private buckets](https://supabase.com/docs/guides/storage/buckets/fundamentals), [Storage size limits](https://supabase.com/docs/guides/storage/uploads/file-limits)
2. Deploy the FastAPI server to a separate hosting service that provides HTTPS. Use the included `Dockerfile`, or install `requirements-backend.txt` and run `uvicorn backend:app --host 0.0.0.0 --port 8000 --no-access-log` with the host's assigned port. Set the backend environment variables from the table and point the host's health check at `/healthz`. If there's a reverse proxy, trust forwarding headers only from that proxy so per-IP rate limits see the recipient's actual address. Set the proxy request body limit to at least `MAX_UPLOAD_MIB`. Turn off access logging of `/s/` and `/access/` paths at the proxy and hosting layer to avoid recording bearer links or session identifiers. [FastAPI behind a proxy](https://fastapi.tiangolo.com/advanced/behind-a-proxy/)
3. Push the project root to GitHub. On Streamlit Community Cloud, create an app using `app.py`, select Python 3.12, and paste the values from `.streamlit/secrets.example.toml` in **Advanced settings → Secrets**. Use the public HTTPS FastAPI origin for `SHARE_API_URL`. Keep the backend service key out of Streamlit Cloud and Git. [Community Cloud deployment](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
4. Set the Supabase Auth Site URL to the deployed Streamlit URL. Create a test account, verify it if required, then upload and download a test file. Non-expiring file links continue to work across server restarts while the backend origin, storage object, and metadata remain available.

## Deploy to Vercel

Import the repository in Vercel using the FastAPI preset and the repository root. `server.py` mounts Streamlit as an ASGI app. No build command or output directory override is needed. For local verification of the combined entry point, run `uvicorn server:app --port 8501 --no-access-log`. [Vercel FastAPI deployment](https://vercel.com/docs/frameworks/backend/fastapi), [Streamlit ASGI integration](https://docs.streamlit.io/develop/concepts/architecture/asgi-and-fastapi)

Link sharing runs without environment variables. To enable file sharing, apply the Supabase migration and add `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and `SUPABASE_SERVICE_ROLE_KEY` as Vercel environment variables. Set the Supabase Auth Site URL to the production Vercel origin. The server uses the Vercel production domain for file links by default. Set `PUBLIC_SHARE_BASE_URL` to your public HTTPS origin if you want to use a custom domain. Make sure recipients can visit the production deployment without Vercel authentication.

Vercel's standard request limit caps uploads at 4 MiB in the app. With Vercel's large-body beta enabled, the app caps them at 19 MiB. `MAX_UPLOAD_MIB` can lower either limit. Streamlit sessions use an in-memory WebSocket and can reset when a Vercel Function reaches its duration limit. [Vercel request limits](https://vercel.com/docs/functions/limitations#request-body-size), [Vercel WebSockets](https://vercel.com/docs/functions/websockets)

## API and data flow

| Route | Purpose |
| --- | --- |
| `GET /healthz` | Process health |
| `GET /api/files?offset=0` | Paginated owner files |
| `POST /api/files` | Authenticated raw file bytes with a `Content-Length` and Base64URL JSON metadata in `X-Upload-Options` |
| `GET /api/files/{id}/content` | Authenticated owner access to the original bytes |
| `POST /api/files/{id}/revoke` | Revoke the owner's sharing link |
| `DELETE /api/files/{id}` | Remove the owner's object and metadata |
| `GET /s/{token}`, `POST /s/{token}` | Open a sharing link or submit the share password |
| `GET /access/{id}`, `GET /access/{id}/file` | Preview or stream bytes with a path-scoped HTTP-only session cookie |

The `/api/` routes use `Authorization: Bearer <Supabase access token>`. The upload accepts `filename`, optional `display_name`, `password`, `expires_in_hours`, and `max_downloads`, plus `upload_limit_mib`. The file endpoint accepts `?download=1` and single HTTP byte ranges. `HEAD` on content routes returns headers without consuming a download grant.

The link generator keeps the active URL and QR exports in Streamlit session memory. It never fetches the link or passes it to a QR service. File mode sends explicit uploads through FastAPI to the private bucket. Only the backend can use the Storage service key. Recipients receive file bytes from FastAPI. The database serializes quota checks, tracks attempts across API instances, and expires browser grants. File bytes are validated before upload and large requests can spool to temporary disk during processing. Interrupted uploads or deletions can leave a management entry visible for cleanup. An unfinished upload can be deleted after 15 minutes.

## Verification

```bash
pip install -r requirements-test.txt
python -m pytest -q
```

The default suite checks exact decoding of cloud links and long URLs, validation, logos, colors, transparent output, PNG, SVG, and PDF, as well as ownership, passwords, range requests, expiration, limits, and revocation.

For the browser test, install Chromium with `python -m playwright install chromium`, or set `PLAYWRIGHT_CHROMIUM_CHANNEL=chrome` to use installed Chrome. Set `RUN_BROWSER_TESTS=1` and run `python -m pytest -q tests/test_browser.py`. It starts Streamlit and FastAPI, signs in, uploads a sample, downloads and decodes its QR, restarts the API, opens the decoded link in a separate browser context, and compares the downloaded bytes. It checks revocation and deletion and renders an exported SVG in Chromium for decoding.

The browser test uses an isolated Supabase HTTP test double by default. To exercise real Auth, PostgREST, and Storage, start a disposable local Supabase stack with the project migration and local email confirmation disabled. Set `TEST_SUPABASE_URL`, `TEST_SUPABASE_PUBLISHABLE_KEY`, and `TEST_SUPABASE_SERVICE_KEY` from its local CLI status before running the browser test. This mode creates a sample account and deletes the uploaded file at the end.

To verify migration permissions and concurrent downloads against PostgreSQL, set `TEST_POSTGRES_DSN` to a disposable **local** PostgreSQL cluster with a superuser. Run `python -m pytest -q tests/test_postgres.py`. The test creates Supabase-compatible fixture roles and a disposable database, applies the real migration, and removes the test database afterward.

For an end-to-end check against your Supabase project, upload a small test file using the deployed app. Download its PNG, scan the code in a private browser or on a separate device, and check the bytes against the original. Confirm that a password-protected link requests a password and that revoking the link blocks subsequent access.

## Source layout

- `app.py` and `qrshare/frontend_*.py` contain the Streamlit interface and account, upload, and preview logic.
- `qrshare/url_validation.py`, `customization.py`, `qr.py`, and `exports.py` validate links, render QR codes, and export files.
- `backend.py` serves the private file access and management API. `qrshare/file_validation.py`, `supabase.py`, and `recipient.py` handle file checks, persistence, and recipient pages.
- `supabase/migrations/` contains the PostgreSQL and Storage setup. `tests/` contains automated tests.
