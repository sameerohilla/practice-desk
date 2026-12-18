"""Practice Desk HTTP API and static application."""

import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import accounts, search, store
from .extract import render
from .worker import WorkerPool


@asynccontextmanager
async def lifespan(app):
    store.initialize()
    app.state.pool = WorkerPool()
    app.state.pool.start()
    try:
        yield
    finally:
        await run_in_threadpool(app.state.pool.close)


app = FastAPI(title="Practice Desk", version="1.0.0", lifespan=lifespan)
STATIC = store.ROOT / "desk" / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
actor = Depends(accounts.identity)


@app.middleware("http")
async def security(request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc.casefold() != request.headers.get("host", "").casefold():
            return JSONResponse({"detail": "Cross-origin write denied"}, status_code=403)
        length = request.headers.get("content-length")
        if request.headers.get("content-type", "").startswith("multipart/form-data"):
            if not length or not length.isdigit():
                return JSONResponse({"detail": "A known upload size is required."}, 411)
            if int(length) > store.MAX_BATCH + 128 * 1024:
                return JSONResponse({"detail": "A batch must be 60 MiB or smaller."}, 413)
        elif length and length.isdigit() and int(length) > 32 * 1024:
            return JSONResponse({"detail": "This request must be 32 KiB or smaller."}, 413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    )
    if request.url.path.startswith("/api/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-store"
    return response


class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)
    invite: str | None = Field(default=None, max_length=150)


class Registration(Credentials):
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=10, max_length=128)
    firm: str | None = Field(default=None, max_length=100)


class Name(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class Invite(BaseModel):
    email: str = Field(max_length=254)
    role: str
    workspace: str | None = None


class Assignment(BaseModel):
    workspace: str


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    document_id: str | None = Field(default=None, max_length=48)


def clean_name(name):
    result = " ".join(name.split())
    if not result:
        raise HTTPException(422, "A name is required.")
    return result


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    with store.db() as connection:
        connection.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/api/config")
def public_config():
    return {"demo": store.DEMO}


@app.post("/api/auth/signup", status_code=201)
def signup(request: Request, response: Response, body: Registration):
    accounts.limit(request, "signup", 12)
    email = accounts.email_address(body.email)
    if email.endswith("@demo.invalid"):
        raise HTTPException(422, "Use a non-demo email address.")
    user = store.uid()
    name, password = clean_name(body.name), accounts.password_hash(body.password)
    with store.db(write=True) as connection:
        if connection.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise HTTPException(409, "An account already exists for this email.")
        connection.execute("INSERT INTO users VALUES (?,?,?,?)", (user, email, name, password))
        if body.invite:
            accounts.accept_invitation(connection, body.invite, user, email)
        else:
            firm = store.uid()
            connection.execute("INSERT INTO firms(id,name) VALUES (?,?)",
                               (firm, clean_name(body.firm or f"{name}'s Practice")))
            connection.execute("INSERT INTO members VALUES (?,?,'owner')", (firm, user))
        value = accounts.new_session(connection, user)
    accounts.set_cookie(response, accounts.SESSION, value, accounts.DURATION)
    return {"id": user}


@app.post("/api/auth/login")
def login(request: Request, response: Response, body: Credentials):
    accounts.limit(request, "login", 35)
    email = accounts.email_address(body.email)
    with store.db() as connection:
        row = connection.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    verified = accounts.valid_password(body.password, row["password"] if row else accounts.DUMMY_HASH)
    if not row or not verified or email.endswith("@demo.invalid"):
        raise HTTPException(401, "Incorrect email or password.")
    with store.db(write=True) as connection:
        if body.invite:
            accounts.accept_invitation(connection, body.invite, row["id"], email)
        value = accounts.new_session(connection, row["id"])
    accounts.set_cookie(response, accounts.SESSION, value, accounts.DURATION)
    return {"id": row["id"]}


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    token = request.cookies.get(accounts.SESSION)
    if token:
        with store.db(write=True) as connection:
            connection.execute("DELETE FROM sessions WHERE token=?", (store.digest(token.encode()),))
    response.delete_cookie(accounts.SESSION)


@app.post("/api/demo/{profile}")
def demo(profile: str, request: Request, response: Response):
    if not store.DEMO or profile not in accounts.PROFILES:
        raise HTTPException(404, "Demo profile not found")
    token = request.cookies.get(accounts.DEMO_COOKIE, "")
    now = time.time()
    with store.db(write=True) as connection:
        row = connection.execute("SELECT user_id,expires FROM demos WHERE token=? AND profile=? AND expires>?",
                                 (store.digest(token.encode()), profile, now)).fetchone()
        if row:
            user, remaining = row["user_id"], max(1, int(row["expires"] - now))
        else:
            accounts.limit(request, "demo", 5, 3600)
            token = secrets.token_urlsafe(32)
            user = accounts.setup_demo(connection, token)[profile]
            remaining = accounts.DEMO_DURATION
        value = accounts.new_session(connection, user, remaining)
    app.state.pool.signal.set()
    accounts.set_cookie(response, accounts.DEMO_COOKIE, token, remaining)
    accounts.set_cookie(response, accounts.SESSION, value, remaining)
    return {"id": user}


@app.get("/api/me")
def me(user: str = actor):
    with store.db() as connection:
        profile = dict(connection.execute("SELECT id,email,name FROM users WHERE id=?", (user,)).fetchone())
        firms = connection.execute("""
            SELECT f.id,f.name,m.role FROM members m JOIN firms f ON f.id=m.firm_id
            WHERE m.user_id=? ORDER BY f.name
        """, (user,)).fetchall()
        workspaces = connection.execute("""
            SELECT w.id,w.name,w.firm_id,w.revision FROM workspaces w JOIN members m ON m.firm_id=w.firm_id
            WHERE m.user_id=? AND (m.role IN ('owner','admin') OR EXISTS (
                SELECT 1 FROM assignments a WHERE a.workspace_id=w.id AND a.user_id=m.user_id))
            ORDER BY CASE WHEN w.name='Juniper Transit' THEN 0 ELSE 1 END,w.name
        """, (user,)).fetchall()
        demo_row = connection.execute("SELECT profile FROM demos WHERE user_id=? AND expires>?",
                                      (user, time.time())).fetchone()
    return profile | {"firms": [dict(firm) for firm in firms], "workspaces": [dict(w) for w in workspaces],
                      "demo_profiles": accounts.PROFILES if demo_row else {},
                      "demo_profile": demo_row["profile"] if demo_row else None}


@app.post("/api/firms", status_code=201)
def create_firm(body: Name, user: str = actor):
    firm = store.uid()
    with store.db(write=True) as connection:
        connection.execute("INSERT INTO firms(id,name) VALUES (?,?)", (firm, clean_name(body.name)))
        connection.execute("INSERT INTO members VALUES (?,?,'owner')", (firm, user))
    return {"id": firm}


@app.post("/api/firms/{firm}/workspaces", status_code=201)
def create_workspace(firm: str, body: Name, user: str = actor):
    workspace = store.uid()
    with store.db(write=True) as connection:
        store.admin(connection, user, firm)
        connection.execute("INSERT INTO workspaces(id,firm_id,name) VALUES (?,?,?)",
                           (workspace, firm, clean_name(body.name)))
    return {"id": workspace}


@app.get("/api/firms/{firm}/members")
def members(firm: str, user: str = actor):
    with store.db() as connection:
        store.admin(connection, user, firm)
        people = connection.execute("""
            SELECT u.id,u.name,u.email,m.role FROM members m JOIN users u ON u.id=m.user_id
            WHERE m.firm_id=? ORDER BY u.name
        """, (firm,)).fetchall()
        assigned = connection.execute("""
            SELECT a.user_id,w.id,w.name FROM assignments a JOIN workspaces w ON w.id=a.workspace_id
            WHERE w.firm_id=? ORDER BY w.name
        """, (firm,)).fetchall()
    return [dict(person) | {"workspaces": [dict(w) for w in assigned if w["user_id"] == person["id"]]}
            for person in people]


@app.post("/api/firms/{firm}/invitations", status_code=201)
def invite(firm: str, body: Invite, user: str = actor):
    email = accounts.email_address(body.email)
    if body.role not in {"admin", "accountant", "client"}:
        raise HTTPException(422, "Choose admin, accountant, or client.")
    if body.role in {"accountant", "client"} and not body.workspace:
        raise HTTPException(422, "Select a client workspace for this role.")
    token = secrets.token_urlsafe(32)
    with store.db(write=True) as connection:
        store.admin(connection, user, firm)
        if body.workspace:
            scope = store.workspace(connection, user, body.workspace)
            if scope["firm_id"] != firm:
                raise HTTPException(404, "Client workspace not found")
        connection.execute("INSERT INTO invitations VALUES (?,?,?,?,?,?,0)",
                           (store.digest(token.encode()), firm, body.workspace, email, body.role, time.time() + 86400))
    return {"invite_url": f"/?invite={token}", "expires_in_seconds": 86400}


def change_assignment(firm, member, body, user, remove=False):
    with store.db(write=True) as connection:
        store.admin(connection, user, firm)
        scope = store.workspace(connection, user, body.workspace)
        member_role = store.role(connection, member, firm)
        if scope["firm_id"] != firm or member_role not in {"accountant", "client"}:
            raise HTTPException(422, "Select a scoped member and a client in this firm.")
        if remove:
            connection.execute("DELETE FROM assignments WHERE workspace_id=? AND user_id=?", (body.workspace, member))
        elif member_role == "client" and connection.execute("""
            SELECT 1 FROM assignments a JOIN workspaces w ON w.id=a.workspace_id
            WHERE a.user_id=? AND w.firm_id=? AND a.workspace_id<>?
        """, (member, firm, body.workspace)).fetchone():
            raise HTTPException(409, "Client accounts are limited to one workspace per firm.")
        else:
            connection.execute("INSERT OR IGNORE INTO assignments VALUES (?,?)", (body.workspace, member))


@app.put("/api/firms/{firm}/members/{member}/assignments", status_code=204)
def assign(firm: str, member: str, body: Assignment, user: str = actor):
    change_assignment(firm, member, body, user)


@app.delete("/api/firms/{firm}/members/{member}/assignments", status_code=204)
def unassign(firm: str, member: str, body: Assignment, user: str = actor):
    change_assignment(firm, member, body, user, remove=True)


@app.post("/api/invitations/accept", status_code=204)
def join(body: Name, user: str = actor):
    with store.db(write=True) as connection:
        email = connection.execute("SELECT email FROM users WHERE id=?", (user,)).fetchone()["email"]
        accounts.accept_invitation(connection, body.name, user, email)


@app.get("/api/workspaces/{workspace}/documents")
def documents(workspace: str, user: str = actor):
    with store.db(snapshot=True) as connection:
        scope = store.workspace(connection, user, workspace)
        rows = connection.execute(f"""
            SELECT {store.DOC_FIELDS} FROM documents WHERE workspace_id=? ORDER BY created DESC,id
        """, (workspace,)).fetchall()
    return {"documents": [dict(row) for row in rows], "index_revision": scope["revision"]}


def enqueue_uploads(user, workspace, accepted):
    with store.db(write=True) as connection:
        store.workspace(connection, user, workspace)
        results = []
        for name, media, content in accepted:
            try:
                results.append(store.enqueue(connection, workspace, name, media, content, time.time()))
            except HTTPException as exc:
                results.append({"name": name, "error": exc.detail})
    app.state.pool.signal.set()
    return results


@app.post("/api/workspaces/{workspace}/documents", status_code=202)
async def upload(workspace: str, request: Request, user: str = actor):
    with store.db() as connection:
        store.workspace(connection, user, workspace)
    async with request.form(max_files=20, max_fields=0) as form:
        files = form.getlist("files")
        if not files or not all(isinstance(file, UploadFile) for file in files):
            raise HTTPException(400, "Provide up to 20 files under the 'files' field.")
        accepted, rejected = [], []
        for file in files:
            name = re.sub(r"[\x00-\x1f\x7f]", "", (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1])[:200]
            content = await file.read(store.MAX_FILE + 1)
            try:
                if not content or len(content) > store.MAX_FILE:
                    raise HTTPException(413, "Each file must be nonempty and at most 20 MiB.")
                accepted.append((name, accounts.upload_media(name, content), content))
            except HTTPException as exc:
                rejected.append({"name": name, "error": exc.detail})
    return {"results": await run_in_threadpool(enqueue_uploads, user, workspace, accepted) + rejected}


@app.post("/api/workspaces/{workspace}/samples/{sample}", status_code=202)
def sample_upload(workspace: str, sample: str, user: str = actor):
    if not store.DEMO or sample not in accounts.SAMPLES:
        raise HTTPException(404, "Sample not found")
    path = store.ROOT / "fixtures" / accounts.SAMPLES[sample]
    content = path.read_bytes()
    name = path.name
    if sample == "recovery":
        # PDF comments are ignored by parsers. Distinct bytes let both demos coexist in a workspace.
        content += b"\n% Practice Desk retry demonstration\n"
        name = "recoverable_text_invoice.pdf"
    with store.db(write=True) as connection:
        store.workspace(connection, user, workspace)
        if not connection.execute("SELECT 1 FROM demos WHERE user_id=? AND expires>?", (user, time.time())).fetchone():
            raise HTTPException(403, "Sample uploads require an active demo profile.")
        row = store.enqueue(connection, workspace, name, accounts.upload_media(name, content), content,
                            time.time(), fault=sample == "recovery")
    app.state.pool.signal.set()
    return row


@app.get("/api/workspaces/{workspace}/documents/{document}")
def document_status(workspace: str, document: str, user: str = actor):
    with store.db() as connection:
        _, row = store.document(connection, user, workspace, document, store.DOC_FIELDS)
        return dict(row)


@app.post("/api/workspaces/{workspace}/documents/{document}/retry", status_code=202)
def retry(workspace: str, document: str, user: str = actor):
    with store.db(write=True) as connection:
        _, row = store.document(connection, user, workspace, document, store.DOC_FIELDS)
        if row["status"] != "failed" or not row["retryable"] or row["attempts"] >= store.ATTEMPTS:
            raise HTTPException(409, "This job is not eligible for retry.")
        connection.execute("UPDATE documents SET status='queued',retryable=0,error=NULL,updated=? WHERE id=?",
                           (time.time(), document))
    app.state.pool.signal.set()
    return {"id": document, "status": "queued"}


@app.get("/api/workspaces/{workspace}/documents/{document}/extraction")
def extraction(workspace: str, document: str, download: bool = False, user: str = actor):
    with store.db() as connection:
        _, row = store.document(connection, user, workspace, document, "id,status,stage,output")
        if row["status"] != "ready":
            raise HTTPException(409, "Extraction is available after the document is Ready.")
        headers = {"Content-Disposition": f'attachment; filename="{row["id"]}.json"'} if download else {}
        return Response(row["output"], media_type="application/json", headers=headers)


@app.get("/api/workspaces/{workspace}/documents/{document}/original")
def original(workspace: str, document: str, user: str = actor):
    with store.db() as connection:
        _, row = store.document(connection, user, workspace, document, "name,media")
        content = connection.execute("SELECT content FROM originals WHERE document_id=?", (document,)).fetchone()[0]
    return Response(content, media_type=row["media"],
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(row['name'], safe='')}"})


@app.get("/api/workspaces/{workspace}/documents/{document}/pages/{page}")
def page_image(workspace: str, document: str, page: int, user: str = actor):
    with store.db() as connection:
        _, row = store.document(connection, user, workspace, document, "status,output,media")
        if row["status"] != "ready":
            raise HTTPException(409, "Pages are available after indexing.")
        if not 1 <= page <= len(json.loads(row["output"])["pages"]):
            raise HTTPException(404, "Page not found")
        preview = connection.execute("SELECT content FROM previews WHERE document_id=? AND page=?",
                                     (document, page)).fetchone()
        if preview:
            return Response(preview["content"], media_type="image/jpeg")
        data = connection.execute("SELECT content FROM originals WHERE document_id=?", (document,)).fetchone()[0]
    try:
        return Response(render(data, page - 1), media_type="image/jpeg")
    except Exception as exc:
        raise HTTPException(422, "The page could not be rendered. Download the original to verify the anchor.") from exc


@app.get("/api/workspaces/{workspace}/chat")
def chat(workspace: str, user: str = actor):
    with store.db(snapshot=True) as connection:
        scope = store.workspace(connection, user, workspace)
        rows = connection.execute("""
            SELECT query,filter,result,created,revision FROM chat WHERE workspace_id=? AND user_id=?
            ORDER BY created DESC LIMIT 50
        """, (workspace, user)).fetchall()
    return {"index_revision": scope["revision"], "messages": [
        {"question": row["query"], "document_id": row["filter"], "created": row["created"],
         "historical": row["revision"] != scope["revision"], **json.loads(row["result"])}
        for row in reversed(rows)]}


@app.post("/api/workspaces/{workspace}/chat")
def ask(workspace: str, body: Question, user: str = actor):
    query = body.question.strip()
    if len(query) < 3:
        raise HTTPException(422, "Enter a question of at least three characters.")
    for _ in range(3):
        with store.db(snapshot=True) as connection:
            scope = store.workspace(connection, user, workspace)
            if body.document_id:
                _, item = store.document(connection, user, workspace, body.document_id, "status")
                if item["status"] != "ready":
                    raise HTTPException(409, "The selected document is still unavailable for search.")
            result = search.ask(connection, scope, query, body.document_id)
        now = time.time()
        with store.db(write=True) as connection:
            current = store.workspace(connection, user, workspace)
            if current["revision"] != result["index_revision"]:
                continue
            connection.execute("INSERT INTO chat VALUES (?,?,?,?,?,?,?,?)",
                               (store.uid(), workspace, user, query, body.document_id, result["index_revision"],
                                json.dumps(result, ensure_ascii=False), now))
            connection.execute("""
                DELETE FROM chat WHERE workspace_id=? AND user_id=? AND id NOT IN (
                  SELECT id FROM chat WHERE workspace_id=? AND user_id=? ORDER BY created DESC LIMIT 50)
            """, (workspace, user, workspace, user))
        return {"question": query, "document_id": body.document_id, "created": now,
                "historical": False, **result}
    raise HTTPException(503, "The workspace index is updating. Ask again in a moment.")
