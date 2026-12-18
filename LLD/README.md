# Practice Desk low-level design

## Data model and boundaries

| Entity | Scope and key |
| --- | --- |
| Users and sessions | User ID and unique normalized email. Scrypt password hash with random salt. Sessions store SHA-256 of a random cookie and an expiry. Demo identities use the demo flow. |
| Firms and memberships | Firm ID and user ID. Roles are owner, admin, accountant and client. Signup creates a new firm unless the user redeems a matching invitation. |
| Workspaces and assignments | Client ID owns a firm ID and search revision. Owners and admins can manage that firm's clients. Accountants and clients require an explicit client assignment. Client-role assignments are limited to one workspace per firm. |
| Invitations | Single-use hashed token with firm, email, role, optional workspace and 24-hour expiry. Redemption and membership assignment share a transaction. |
| Documents and originals | Opaque ID links to a workspace. Unique workspace and SHA-256 of exact bytes. Original BLOB and Queued job commit together. OCR previews use document plus 1-based page. |
| Passages | SQLite FTS5 with document ID, page, start and end line, parent heading, passage and nearby lines. Search joins the authorized workspace and requires Ready. |
| Chat | User and workspace own each turn. Stores query, optional file filter, cited answer and index revision. The latest 50 turns persist per user/workspace. |

Each workspace lookup combines firm membership with role or assignment in one SQL predicate. Each document read adds a document-to-workspace constraint. The scope applies to status, retry, transcription, original downloads, page images, JSON export, search and citation URLs. Unauthorized workspace and document lookups use 404. Chat reads and writes also filter by user. A citation URL identifies the client, document, page and line. Each underlying call goes through the same server-side access check.

## HTTP API

FastAPI serves interactive OpenAPI at /docs and the schema at /openapi.json.

| Method and path | Contract |
| --- | --- |
| POST /api/auth/signup | JSON name, email, password, optional firm or invite token. Creates a session and returns user ID. |
| POST /api/auth/login | JSON email, password and optional invite token. Returns an HttpOnly session cookie. |
| POST /api/auth/logout | Deletes current session. |
| POST /api/demo/{profile} | Creates or switches a synthetic account. The demo-pack cookie isolates each browser's fixtures. |
| GET /api/me | Identity, firm roles and accessible client workspaces. |
| POST /api/firms | JSON name. Creates an independent practice. |
| POST /api/firms/{firm}/workspaces | Firm admin, JSON name. |
| GET /api/firms/{firm}/members | Firm admin, members and client assignments. |
| POST /api/firms/{firm}/invitations | Firm admin, JSON email, role and workspace for scoped roles. Returns an invite link. |
| POST /api/invitations/accept | Signed-in account, JSON name containing the invitation token. Invited signup can redeem inline. |
| PUT or DELETE /api/firms/{firm}/members/{user}/assignments | Firm admin, JSON workspace. Adds or removes access. |
| GET /api/workspaces/{w}/documents | Document inventory, statuses and index revision. |
| POST /api/workspaces/{w}/documents | Multipart with repeated files field. Returns 202 with per-file status, stable ID and duplicate flag or a named file error. |
| GET /api/workspaces/{w}/documents/{d} | Single document status, stage, attempts and error. |
| POST /api/workspaces/{w}/documents/{d}/retry | Requeues eligible failure. Returns 202 with original document ID. |
| GET /api/workspaces/{w}/documents/{d}/extraction | Ready extraction. Add ?download=true for attachment. |
| GET /api/workspaces/{w}/documents/{d}/original | Original bytes as an attachment. |
| GET /api/workspaces/{w}/documents/{d}/pages/{page} | Page JPEG. OCR passes use the oriented page image used by the model. |
| POST /api/workspaces/{w}/chat | JSON question, optional document_id. Returns answer, citations, index_revision, cache and historical flag. |
| GET /api/workspaces/{w}/chat | Current user's last 50 questions in this client. Historical flags identify older revisions. |
| POST /api/workspaces/{w}/samples/{sample} | Synthetic text, scan, rotation, damaged-file or simulated indexing-failure sample. |

Uploads allow 20 files and 60 MiB per batch, 20 MiB per file, 50 PDFs and 50 images per workspace, 60 pages per PDF, 16 OCR pages per PDF and 24 megapixels per image. Empty, unsupported and oversized files receive per-file errors. A damaged file with a PDF signature reaches extraction and receives a stable failed job. Password protection, no readable content and excessive page counts are permanent failures. A 409 signals a resource is unavailable in its current state or a workspace has reached capacity.

## Processing and publication

~~~mermaid
sequenceDiagram
    participant C as Browser
    participant A as API
    participant D as SQLite
    participant W as Fair worker pool
    participant O as Extraction subprocess
    C->>A: Upload bytes with client scope
    A->>D: Authorize and write original plus Queued job
    A-->>C: 202 with document ID
    W->>D: Claim eligible job and mark Processing
    W->>O: Run extraction with deadline
    C->>A: Query existing Ready documents
    A->>D: Scoped search at current revision
    O-->>W: Anchored transcription and structured output
    W->>D: Persist extraction and advance to Indexing
    W->>D: Publish passages, Ready and revision atomically
    C->>A: Poll status and ask again
    A-->>C: Newly searchable evidence with page links
~~~

The scheduler uses a short write transaction to claim work. One active job per firm and oldest last-dispatch time give other firms access to available slots. Extraction runs in a subprocess with a hard deadline. Requeuing an indexing failure reuses saved extraction and replaces passages transactionally. A simulated fault rolls back midway through publication. Readers see the prior index until the complete commit. A process restart requeues interrupted jobs below the three-attempt limit and records a final failure at the limit. Graceful shutdown stops claiming jobs and waits for active attempts. Deploy one API process per SQLite database.

## Extraction contract and citations

Extraction uses schema_version 1. A page has a 1-based page number, method, ordered lines and full transcription. A line has a stable 1-based line number, text and optional normalized box. OCR lines also carry source cell boxes and confidence. Scan boxes are [left, top, right, bottom] relative to the oriented page from the page endpoint. Each extracted field, structured row, annotation and warning includes a source with document_id, page, optional line and verifiable anchor. OCR excludes low-confidence regions from indexed transcription and flags them for review. Text-layer sources use anchors visible in the transcription alongside the original page. Field values and numbers are strings or null. Decimal arithmetic uses the printed rows and available adjustments, keeps source totals intact, and flags a computed difference.

Search builds line or short clause passages with a parent heading and nearby context. FTS selects candidates from Ready documents. Term coverage, exact wording and deadline relevance determine ranking within the selected scope. Invoice questions use seller, manufacturer and registration roles and retain independent citations. Search keys include firm, workspace, revision, document filter, normalized query and ranking version. The process cache holds at most 256 entries for up to five minutes. An index commit advances the revision and bypasses previous keys for that workspace. Reuse status is visible in the API and chat.
