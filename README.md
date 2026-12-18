# Practice Desk

Practice Desk helps accounting practices review client invoices, scans and agreements, then ask questions with page-level evidence. It supports firm signup, client workspaces, role-based invitations, batch uploads, background extraction, JSON exports and workspace-scoped chat.

## Run locally

Use Python 3.12 and run the commands from this repository. Extraction and search run locally without API keys.

~~~sh
python -m venv .venv
~~~

Activate the environment with `.venv\Scripts\Activate.ps1` in Windows PowerShell or `source .venv/bin/activate` on Linux or macOS. On Windows, `py -3.12 -m venv .venv` can select the interpreter.

~~~sh
python -m pip install -r requirements.txt
python -m uvicorn desk.app:app --host 127.0.0.1 --port 8080 --workers 1 --no-access-log
~~~

Open [Practice Desk](http://127.0.0.1:8080). Select **Open sample practice** for a fresh pack of fictional clients. Create an account to try a blank practice. Interactive API documentation is available at [/docs](http://127.0.0.1:8080/docs). The environment variables in [.env.example](.env.example) are optional and have defaults. Export them in the shell to override those defaults.

## Reviewer walkthrough

1. Open the sample practice. Harbor & Finch has Juniper Transit, Meridian Venue Works and OCR & Recovery Lab. Larkspur Practice has Cedar Fulfilment. Switch identities using **Demo session**. Each browser starts an isolated pack of synthetic documents that are queued normally.
2. In **OCR & Recovery Lab**, add the **Text invoice** and **Scanned invoice** from **Sample files**. Open the scanned invoice and select **Structured data**. Check each row, printed total, OCR annotation and reconciliation warning. Open its source page and download the JSON extraction if desired.
3. In **Juniper Transit**, ask who supplied the steel, timber and safety shoes and request the timber supplier GSTIN. Switch to the Meridian accountant and ask who supplied and manufactured its steel and for the manufacturer's GSTIN. Click the separate invoice and registration references.
4. Copy a Juniper document URL to another tab. Switch to the Meridian accountant, then open that link. Repeat using the Larkspur owner. Both identities receive an access denial for Juniper. For simultaneous sessions, use the same browser pack in two browser contexts by copying its demo cookie locally, or create regular accounts with separate sign-ins and invite through **Team & access**.
5. As the Larkspur owner, ask the suggested delayed temperature-controlled shipment question in Cedar. Open the agreement reference on page 13. Ask for the CFO's mobile number to see an unsupported response.
6. Add **Rotated scan** in the lab, ask a question against already Ready evidence, then ask again once the file becomes Ready. Upload the same sample again to see its duplicate acknowledgement. Add **Damaged PDF** and **Simulated indexing failure**. The damaged file fails at extraction, while the recoverable file fails at indexing and becomes searchable after **Retry**.
7. Repeat a question without changing its scope. Chat labels fresh and reused results. A filter change or a newly Ready document switches to fresh search. The API checks in [Evaluation](EVALUATION.md) reproduce the same scenarios.

## Document behavior

- Supports PDF, PNG and JPEG with matching signatures. Batches can contain up to 20 files and 60 MiB, individual files up to 20 MiB, and scans up to 24 megapixels. A client may store 50 PDFs and 50 images. A PDF can have up to 60 pages and 16 OCR pages. Split larger scan packets before uploading.
- pypdf extracts selectable text in spatial layout mode. PDFium rasterizes scanned PDF pages and serves authorized page previews. Pillow handles image orientation. RapidOCR runs local ONNX detection and recognition for scan pages. Lines retain layout and source anchors. Doubtful regions receive review markers. Dense GST rows are retained separately across repeated invoice numbers.
- The invoice parser uses printed labels, headers and column positions. Missing numbers remain null. Decimal reconciliation compares the printed total with extracted rows and identified adjustments, or with the explicitly labeled printed subtotal when a row amount is unreadable. Structured fields and warnings retain their source.
- SQLite FTS5 indexes lines and clauses. Role-specific questions combine structured fields with source rows. Deadline answers look for a concrete requirement, nearby headings and qualifying notices. Wider questions return relevant excerpts or an explicit no-answer. Chat history is stored independently per user and workspace. Each question runs independently against the currently selected Ready corpus.
- Uploaded content stays inside the service. No external OCR, LLM or email service receives document bytes or questions. Invitations are shareable, single-use links for the designated email. Public demo users should use synthetic files.

## Persistence and deployment

SQLite persists originals, all job states, staging outputs, published index and chat at `runtime/desk.sqlite3` by default. Original files commit with their jobs. Ready and the workspace revision commit with the index. Retry resumes the failed stage, with up to three total attempts. The service requeues interrupted work after a restart. The query cache is in memory and regenerates after restarts.

For Docker with a durable local volume:

~~~sh
docker build -t practice-desk .
docker volume create practice-desk-data
docker run --rm -p 8080:8080 -v practice-desk-data:/data practice-desk
~~~

The hosted entry point is the same image. Set `DESK_SECURE_COOKIES=1` behind HTTPS and keep one web process per database. Mount a persistent volume for durable uploads across service replacement. The included [Render Blueprint](render.yaml) uses a free instance suitable for review with synthetic fixtures. Its filesystem resets after platform restarts, redeploys or idle spin-down. Opening the sample practice recreates the demo pack. [Render free service behavior](https://render.com/docs/free).

## Tests and design

~~~sh
python -m pip install -r requirements-dev.txt
python -m pytest -v
~~~

The tests use a temporary SQLite database, the supplied synthetic fixtures and the application worker. OCR makes the suite take longer than a text-only test. See [HLD](HLD/README.md) for workload assumptions and scaling and [LLD](LLD/README.md) for roles, storage, API and the upload-to-search sequence.

### Limitations

Local OCR can miss characters and spaces in poor scans or ambiguous handwriting. Human review remains necessary, and confidence is a signal rather than a correctness guarantee. Invoice parsing is heuristic and unfamiliar table layouts may remain as page transcription with missing fields. The next extraction improvement would be a review workflow that records corrected, audit-traceable cells without altering the original evidence. Search is lexical with focused answer rules, so long multi-hop questions may need narrower wording.

### Tools used

Implementation used Codex, Python, FastAPI, SQLite FTS5, pypdf, PDFium, Pillow, RapidOCR and ONNX Runtime. The client uses plain HTML, CSS and JavaScript. All bundled documents are the assignment's fictional fixtures.
