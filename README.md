# ShangHeng SI (商衡SI)

**English** | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

An AI-assisted first-pass reviewer for business documents (contracts, quotations, orders, inquiries and letters), designed to run inside a company LAN.

**V3.9.6 source candidate, not a release.** [Version notes](backend/app/auth/release_notes.json)

The company’s intranet server parses, checks and **redacts documents**. When an external model is used, the gateway rechecks and sends redacted text, not the original files. The server restores names in the results before display. Local retention on Windows determines where originals are kept, not where processing runs.

> ⚠️ This tool performs a **preliminary** review only. Its output does not replace review by legal, compliance or business professionals.

## How it works

```text
Upload → Intranet server parsing & checks → Automatic redaction → User confirmation
       → Cloud LLM review → Intranet restoration & issue list → Follow-up questions & discussion
       → Word report / issue list / annotated copy
```

1. **Upload**: add one or more files. New Workbench and Document Review sessions do not offer an outbound policy switch.
2. **Intranet processing**: parsing into a unified document model, local consistency checks (amounts, totals, dates, currencies), and redaction of company names, people, amounts, accounts, phone numbers and more, replaced by codes such as `客户_A` (Customer A) or `[金额_1]` (Amount 1).
3. **Confirmation**: the user confirms which party is "us", reviews the redaction summary and previews the exact text that will be sent.
4. **AI review**: the LLM gives a verdict on every review requirement and lists issues with locations and verbatim quotes. Quotes are verified on the intranet server.
5. **Results**: issues are shown with real names restored, streamed in as the review progresses. Users can ask follow-up questions (also redacted before sending), discuss individual issues and adopt a discussion draft, and export a Word report, an issue list or an annotated copy. Review replies carry citation anchors; clicking one shows the cited source (knowledge base, history or law) in a popover.

Existing `local_only` tasks run intranet checks without calling an external model. Document cross-checks start on the intranet; if model use is allowed, an external model may locate missing fields in redacted text.

## Modules and highlights

The sidebar is grouped by task (V3.4: one entry per job):

| Module | What it does |
|-|-|
| Workbench | See confirmations by module, with exceptions and invoice events listed separately. Ask about a document and discuss individual findings in one session. |
| Document Review | The document review flow described above (start page `/review`) |
| Contract Compare | Both comparison and Word export upload both drafts to the intranet server for temporary comparison. Neither adds a review history entry. |
| Bid Pre-screening | For the tendering side: compare 3–5 bids against the tender for qualification, compliance and collusion signals (new in V3.4) |
| Meeting Minutes | Transcribe meeting audio locally and generate minutes |
| Translation | Translate documents and pasted text; runs locally |
| Invoice Organizer | Recognize domestic invoices locally, build the list and lay out printing: jobs are grouped by paper (A4 / voucher) and each group waits for confirmation before continuing; save to PDF or export an Excel list. A Windows desktop client, “Shangheng Invoice”, is also available. Batch contents are held in memory and cleared automatically. |
| History | All past review tasks and sessions (called "Review history" before V3.2) |

### What’s changing in the V3.9.6 candidate

- **Enterprise invoice folder**: Check one invoice without adding it to the list. Checks use synced OA records only. No match does not rule out reimbursement. Windows users with a linked folder can see collection status in My invoices, with risk alerts separate from collection records. The web app shows personal history and does not monitor local folders.
- **OA settings**: See sync progress, queue status and retries by company. Administrators can select a sample by reimbursement number to check details and attachments without importing data or starting a sync.
- **Legal texts**: See separate full-text counts for the entire catalogue, laws in force and the current page. Administrators can sync eligible texts in batches and review them before confirming import. Upgrading does not fill gaps automatically.
- **Windows client**: Enterprise builds can include a default server address for PCs without a custom address. Saved addresses and certificate settings take precedence. The standalone invoice printing tool is unchanged.

### V3.9.5 changes

[Plan](docs/v395/PLAN.md) · [Verification by task](docs/v395/TASKS.md)

- **Review and save**: Check which parts were reviewed, which findings you addressed and which edits can go into a copy. Expand grouped findings without losing their original numbers when filtering. If you export only the edits that can be applied, the rest still need review. Starting a browser download does not confirm a local save.
- **Returned drafts**: Choose a reference draft and the edits to check. Compare only passages that can be reliably located in the returned draft. Review additions and exceptions separately. Matching text does not establish compliance or mean the whole document was checked.
- **Pending work and invoices**: The workbench and sidebar share confirmation counts. Beyond the first five items, open the filtered history. Retry a failed section independently. Invoice-only accounts land on an authorized page. Press Ctrl+K and search for “发票” to find available invoice pages.
- **Scope**: Text identified as a header or footer remains available on the intranet and are not sent to external models. Filter your own invoice history by date and reimbursement status across pages. Current-folder filters still apply to the displayed page only. OA status rules are unchanged.
- **Windows client**: Starting with the 3.9.5 client, a newer manual installer can prompt you to download it from the browser login page. This notice never installs software. In-app installation requires a verified signed update and your confirmation.

V3.7.x highlights:

- **Invoice printing (V3.7.0)**: the Invoice Organizer gains an offline print-layout engine. The list and the print layout share the same batch; jobs are grouped by paper (A4 / 240×140 mm voucher paper) and each group continues only after confirmation. Manual paper assignment, binding edge, PDF saving and Excel export are supported. The Windows desktop client “Shangheng Invoice” (Tauri; standard and OCR editions) ships in this repo; V3.7.1 polished both interfaces and V3.7.2 added automatic paper matching and linked preview/selection on the web side.
- **Stronger outbound re-check (V3.7.3)**: the pre-send check for both document reviews and session reviews was exercised end to end — block, locate-and-replace, re-check on its own, enqueue only after explicit confirmation.
- **DOCX table fidelity (V3.7.3)**: redaction, restoration and annotations land back in the original cells of horizontally merged, vertically merged and nested tables.
- V3.7.3 was released on 2026-12-05; the production server was upgraded and field-verified (invoice paper sizes and output on the target printer).

V3.6.0 highlights:

- **Hengxian interface** shows each stage from local processing to redaction, outbound checks, model use and local restoration.
- **Document review** keeps redaction codes stable after the first review and restores each round using its saved mapping.
- **Contract Compare** improves matching across drafts, covers headers, footers and text boxes, and exports the comparison to Word.

V3.5.1 quality fixes:

- Live-recording drafts are isolated per account. Backups verify the originals referenced by the database, and an incomplete package is refused before a restore switches over.
- Bid results and the Word report are published with the same OCR coverage, and opening prices can be corrected on the results page. Annotations follow the files of the selected review round.
- Reopened document reviews return to review, and confirming redaction queues the review in one step. Adding attachments no longer resumes a question automatically. Scanned PDF text can be corrected on the confirmation page.
- Fixes for contract compare, same-amount different-currency documents, stopped translations, history filters, backup space alerts, knowledge-base retries and shared clause readiness.

Highlights of V3.5.0:

- **Clarity interface** with the Hengxian mark, light and dark themes, three font sizes and four motion settings.
- **Document review** compares drafts within a session and can review only changed clauses and unresolved findings. The Word issue list also supports PDFs and scans.
- **Bid pre-screening** lists serious issues with source evidence for opening-day staff. Local screening comes first, with optional model checks for unresolved starred or rejection requirements.
- **Local processing** includes table-header context for redaction, image OCR for tender evidence and new letter-of-credit checks. Review staff can share redacted clauses or bid requirements for future use.

## Security and privacy by design

- **Single egress point**: only `backend/app/llm/gateway.py` may access the internet. The gateway always runs, in order: monthly call limit check → outbound re-scan → send → log to `llm_calls`.
- **Outbound re-scan**: before sending, the text is scanned again for any real value from the redaction map and for unredacted phone numbers, emails, accounts, IDs and amounts. Anything found blocks the call.
- **Text only**: images and original files are never sent to the model.
- **Encryption at rest**: original files, redaction maps and sensitive fields are encrypted with AES-256-GCM using a master key.
- **Strict ownership**: every task endpoint checks the owner. Other users, including administrators, get a 404.
- **Clean logs**: logs never contain document text, real names, amounts or API keys.

## Supported documents

| Type | Examples |
|-|-|
| Contract | Sales contracts, purchase contracts, framework agreements |
| Quotation | Quotations, proforma invoices |
| Order | Purchase orders, supply orders |
| Inquiry | Inquiry letters, RFQs |
| Letter | Supply letters, commitment letters, notices, claims |

Supported formats are DOCX, PDF (text and scanned), XLSX, JPG and PNG. Legacy Office formats are converted locally by the offline converter service (see Architecture).

Review dimensions: wording, logic, legal, compliance & sanctions, and commercial terms.

## Tech stack

| Layer | Choice |
|-|-|
| Frontend | Vue 3, TypeScript, Vite, Element Plus, Pinia, Vue Router |
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic v2 |
| Database & queue | PostgreSQL 16 (also the job queue, via `SELECT … FOR UPDATE SKIP LOCKED`) |
| ORM & migrations | SQLAlchemy 2, Alembic, psycopg 3 |
| Parsing | python-docx + lxml, openpyxl, pdfplumber, RapidOCR (PP-OCRv6 models, onnxruntime, CPU) |
| Desktop client | Tauri 2 + plain HTML/CSS/JS (Shangheng Invoice, `fapiao-print-master/`) |
| Crypto | cryptography (AES-256-GCM), argon2-cffi (argon2id) |
| LLM | Any OpenAI-compatible Chat Completions API (e.g. DeepSeek), called through `httpx` in the gateway only |
| Deployment | Docker Compose v2, Caddy 2 (HTTPS + static files) |

## Architecture

Seven services on a single Ubuntu Server 24.04 VM, defined in `deploy/docker-compose.yml`:

```text
Browser (LAN, HTTPS)
  └─> web     Caddy: frontend static files + /api proxy
        └─> app     FastAPI: all APIs, follow-up chat
              ├─> db      PostgreSQL: data + job queue
              └─> /data/files (encrypted originals, shared volume)
worker    parsing, OCR, local checks, redaction, AI review, backup, cleanup
          └─> cloud LLM API (the only allowed outbound address)
converter / transcriber / translator
          offline helpers with no network access at all (network_mode: none);
          they exchange files with the worker only through a shared /spool volume
          (legacy-format conversion, audio transcription, local translation)
```

## Repository layout

```text
backend/    FastAPI app, worker, Alembic migrations, resources, tests
frontend/   Vue 3 single-page app
fapiao-print-master/  Shangheng Invoice Windows desktop client (Tauri)
converter/  offline legacy-format conversion service (no network)
transcriber/ offline audio transcription service (no network)
translator/ offline local translation service (no network)
deploy/     docker-compose.yml, Caddyfile, .env.example
docs/       SPEC.md (full specification), TASKS.md (task list), open_questions.md, design/,
            per-version folders (v2/ … v373/), acceptance/ (install & upgrade records), ops/
```

## Getting started (development)

Requirements: Docker with Compose v2, and Node.js for frontend development. All backend commands run in Docker. The commands below are for PowerShell; in bash, replace `${PWD}` with `$(pwd)`.

```powershell
# Build the runtime image and generate a development master key (it is never overwritten)
docker build -t aireview-backend:dev --target runtime backend
docker run --rm -v "${PWD}/deploy/secrets:/out" aireview-backend:dev python -m app.cli gen-key --out /out/master_key

# Prepare the environment file, then set POSTGRES_PASSWORD
# (change HTTP_PORT/HTTPS_PORT to 8080/8443 if 80/443 are in use)
copy deploy\.env.example deploy\.env

# Start the stack (the app runs `alembic upgrade head` on startup)
docker compose -f deploy/docker-compose.yml up -d --build
```

Frontend development server (proxies `/api` to the running stack):

```powershell
npm --prefix frontend ci --include=dev
npm --prefix frontend run dev        # http://localhost:5173
```

Run the backend tests:

```powershell
docker build -t aireview-backend-test --target test backend
docker network create aireview-test
docker run -d --name aireview-test-db --network aireview-test -e POSTGRES_PASSWORD=test postgres:16.15
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q
```

`deploy/.env`, `deploy/secrets/` and `deploy/backup/` are not tracked in git.

## Project status

The acceptance branch adds a Windows client sharing the Web UI, server-generated tracked changes in Word, optional local retention with hash-based reattachment, and an enterprise invoice folder with read-only OA integration. Office documents are still processed by the company server. [D-02](docs/v39/reports/V39-D-02.md) and [I-04](docs/v39/reports/V39-I-04.md) distinguish synthetic tests from office-PC and OA pilot checks.

Host operations are optional; signed server upgrades require a separately enabled executor, explicit approval and a Caddy review gate. [O-03](docs/v39/reports/V39-O-03.md) includes a real, disposable Ubuntu VM rehearsal using fictional workloads.

The running server reports its `APP_VERSION` under Settings → Personal → Version updates. Source versions for the [Windows client](desktop/src-tauri/tauri.conf.json) and [standalone invoice printing tool](fapiao-print-master/src-tauri/tauri.conf.json) are 3.9.6 and 3.7.1 respectively. These numbers do not establish which packages are installed. Windows upgrades and file writes on real PCs, live OA integration, extended use on low-memory PCs and user acceptance require separate checks.

## Documentation

- [docs/SPEC.md](docs/SPEC.md): full product and development specification (Chinese)
- [docs/TASKS.md](docs/TASKS.md): task breakdown and progress
- [docs/open_questions.md](docs/open_questions.md): decisions on details not covered by the spec
- `docs/acceptance/`: installation and upgrade records for the production server; `docs/ops/`: operations guide (install, upgrade, backup, restore)
- [ENGINEERING.md](docs/ENGINEERING.md) / [AGENTS.md](AGENTS.md): rules for AI coding assistants working on this repository

## License

This project's source code is dual-licensed under the **GNU Affero General Public License v3.0 only (AGPL-3.0-only)**; see [LICENSE](./LICENSE), with a separate commercial license available:

- You may freely view, use, modify and redistribute this source code under the AGPL-3.0, including deploying it inside your own organization;
- If you offer a modified version to users over a network, the AGPL-3.0 requires you to offer those users the corresponding source code;
- If you do not want to meet the AGPL-3.0 obligations (for example closed-source distribution, closed-source SaaS/hosting, or OEM bundling into a closed-source product), please apply for a commercial license as described in [COMMERCIAL_LICENSE.md](./COMMERCIAL_LICENSE.md);
- The "商衡SI / ShangHengSI" name and logos are not covered by the source code license; see [TRADEMARK.md](./TRADEMARK.md).
