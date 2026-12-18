"""Repeatable checks against the real HTTP entry points and worker."""

import time
from pathlib import Path
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from desk import store, worker
from desk.app import app

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PASSWORD = "local-test-password"


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    original = store.DATABASE
    store.DATABASE = tmp_path_factory.mktemp("desk") / "test.sqlite3"
    try:
        with TestClient(app) as owner:
            yield owner
    finally:
        store.DATABASE = original


def accepted(response, code=200):
    assert response.status_code == code, response.text
    return response.json() if response.content else None


def signup(client, name, firm="Test practice", invite=None):
    return accepted(client.post("/api/auth/signup", json={
        "email": f"{name}@example.test", "name": name,
        "password": PASSWORD, "firm": firm, "invite": invite,
    }), 201)["id"]


def create_workspace(client, name):
    firm = accepted(client.get("/api/me"))["firms"][0]["id"]
    workspace = accepted(client.post(f"/api/firms/{firm}/workspaces", json={"name": name}), 201)["id"]
    return firm, f"/api/workspaces/{workspace}"


def fixture(part):
    return next(FIXTURES.rglob(part))


def send(client, scope, part, *, name=None, suffix=b""):
    file = fixture(part)
    response = client.post(scope + "/documents", files=[
        ("files", (name or file.name, file.read_bytes() + suffix, "application/octet-stream"))
    ])
    return accepted(response, 202)["results"][0]


def wait_job(client, scope, doc, *, target=None):
    until = time.monotonic() + 120
    while time.monotonic() < until:
        job = accepted(client.get(f"{scope}/documents/{doc}"))
        if job["status"] in {"ready", "failed"}:
            assert target is None or target == job["status"], job
            return job
        time.sleep(0.1)
    pytest.fail(f"Timed out waiting for document {doc}")


def question(client, scope, text, document_id=None):
    return accepted(client.post(scope + "/chat", json={"question": text, "document_id": document_id}))


def export(client, scope, doc):
    return accepted(client.get(f"{scope}/documents/{doc}/extraction"))


@pytest.fixture(scope="module")
def samples(service):
    accepted(service.post("/api/demo/owner"))
    primary = {w["name"]: f"/api/workspaces/{w['id']}" for w in accepted(service.get("/api/me"))["workspaces"]}
    other = TestClient(app, cookies=service.cookies)
    accepted(other.post("/api/demo/other"))
    cedar = next(w for w in accepted(other.get("/api/me"))["workspaces"] if w["name"] == "Cedar Fulfilment")
    primary["Cedar Fulfilment"] = f"/api/workspaces/{cedar['id']}"
    yield service, other, primary
    other.close()


def named(client, scope, name):
    return next(row["id"] for row in accepted(client.get(scope + "/documents"))["documents"] if row["name"] == name)


def test_clear_and_scanned_invoices_keep_rows_totals_and_provenance(samples):
    owner, _, workspaces = samples
    scope = workspaces["OCR & Recovery Lab"]
    pdf = fixture("01_text_invoice.pdf")
    scan = fixture("03_scanned_invoice.png")
    records = accepted(owner.post(scope + "/documents", files=[
        ("files", (pdf.name, pdf.read_bytes(), "application/pdf")),
        ("files", (scan.name, scan.read_bytes(), "image/png")),
    ]), 202)["results"]
    assert all(item["status"] == "queued" for item in records)
    for record, vendor, total, diff in zip(records, ("Northbay Supplies", "Quartz Paper Co."),
                                            ("11890.00", "3250.00"), ("0.00", "10.00")):
        doc = record["id"]
        wait_job(owner, scope, doc, target="ready")
        output = export(owner, scope, doc)
        data = output["structured"]
        assert data["fields"]["vendor"]["value"] == vendor
        assert data["fields"]["total"]["value"] == total
        assert len(data["line_items"]) == 3
        assert data["reconciliation"]["difference"] == diff
        assert data["line_items"][0]["source"]["document_id"] == doc
        assert data["line_items"][0]["source"]["page"] == 1
        assert owner.get(f"{scope}/documents/{doc}/pages/1").headers["content-type"] == "image/jpeg"
        if record["media"] == "image/png":
            assert "Recheck freight" in data["annotations"][0]["text"]
            assert "box" in data["annotations"][0]["source"]
            assert any(warning["code"] == "total_mismatch" for warning in output["warnings"])


def test_long_clause_notice_and_unsupported_question(samples):
    _, other, workspaces = samples
    scope = workspaces["Cedar Fulfilment"]
    agreement = named(other, scope, "02_vendor_agreement_24_pages.pdf")
    notice = named(other, scope, "01_cold_chain_service_notice.pdf")
    wait_job(other, scope, notice, target="ready")
    wait_job(other, scope, agreement, target="ready")
    assert len(export(other, scope, agreement)["pages"]) == 24
    query = ("What is the claim deadline for a delayed temperature-controlled shipment? "
             "Does the service notice state a different deadline, or does the agreement supply it?")
    result = question(other, scope, query)
    assert "14 calendar days after the scheduled delivery date" in result["answer"], result
    assert "overrides" in result["answer"] and "notice" in result["answer"]
    assert result["citations"][0]["page"] == 13
    assert result["citations"][0]["document_id"] == agreement
    assert any(item["document_id"] == notice for item in result["citations"])
    assert "Schedule C" in result["citations"][0]["section"]
    assert question(other, scope, query)["cache"] == "hit"
    filtered = question(other, scope, query, agreement)
    assert filtered["cache"] == "miss" and all(x["document_id"] == agreement for x in filtered["citations"])
    unknown = question(other, scope, "What is the CFO's mobile phone number?")
    assert unknown["answer"] == "Not found in the indexed documents." and not unknown["citations"]


def test_distinct_steel_answers_and_all_evidence_endpoints_scoped(samples):
    owner, other, workspaces = samples
    junior = TestClient(app, cookies=owner.cookies)
    accepted(junior.post("/api/demo/meridian"))
    juniper = workspaces["Juniper Transit"]
    meridian = workspaces["Meridian Venue Works"]
    steel_j = named(owner, juniper, "01_steel_tax_invoice.pdf")
    steel_m = named(junior, meridian, "01_steel_distributor_invoice.pdf")
    registration = named(junior, meridian, "03_manufacturer_registration_scan.pdf")
    for client, scope, doc in [(owner, juniper, steel_j), (junior, meridian, steel_m),
                               (junior, meridian, registration)]:
        wait_job(client, scope, doc, target="ready")
    first = question(owner, juniper, "Who supplied our steel?")
    second = question(junior, meridian, "Who supplied our steel?")
    assert "Northforge Steelworks" in first["answer"]
    assert "Rivetlane Metals Distribution" in second["answer"]
    roles = question(junior, meridian, "Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer?")
    assert "Arcbeam Rolling Works" in roles["answer"] and "05DEMOX0105A1ZX" in roles["answer"], roles
    assert {c["document_id"] for c in roles["citations"]} == {steel_m, registration}
    assert "05DEMOX0071R1ZX" not in roles["answer"]
    for client in (junior, other, TestClient(app)):
        expected = 401 if not client.cookies else 404
        for endpoint in ("/documents", "/chat", f"/documents/{steel_j}",
                         f"/documents/{steel_j}/extraction?download=true", f"/documents/{steel_j}/original",
                         f"/documents/{steel_j}/pages/1"):
            assert client.get(juniper + endpoint).status_code == expected
        assert client.post(juniper + "/chat", json={"question": "Who supplied steel?"}).status_code == expected
    assert junior.get(f"{meridian}/documents/{steel_j}/original").status_code == 404
    assert not any(item["question"] == "Who supplied our steel?" for item in
                   accepted(owner.get(meridian + "/chat"))["messages"])
    junior.close()


def test_dense_rows_credit_reference_and_mixed_scan(samples):
    owner, other, workspaces = samples
    meridian = workspaces["Meridian Venue Works"]
    cedar = workspaces["Cedar Fulfilment"]
    register = named(owner, meridian, "04_GST_sectionwise_invoice_register.pdf")
    credit = named(owner, meridian, "02_credit_note_with_original_reference.pdf")
    mixed = named(other, cedar, "03_mixed_packet_handwritten_receiving_log.pdf")
    timber = named(owner, workspaces["Juniper Transit"], "02_timber_handwritten_scan.pdf")
    for client, scope, doc in [(owner, meridian, register), (owner, meridian, credit),
                               (other, cedar, mixed), (owner, workspaces["Juniper Transit"], timber)]:
        wait_job(client, scope, doc, target="ready")
    tax_lines = export(owner, meridian, register)["structured"]["tax_lines"]
    assert len(tax_lines) == 173
    assert tax_lines[0]["cells"]["Document no."] == tax_lines[1]["cells"]["Document no."]
    note = export(owner, meridian, credit)["structured"]
    assert note["fields"]["original_invoice"]["value"] == "RM-071"
    assert note["fields"]["total"]["value"].startswith("-")
    query = "Which invoice does credit note CN-RM-071 reference?"
    credit_answer = question(owner, meridian, query)
    invoice = named(owner, meridian, "01_steel_distributor_invoice.pdf")
    assert "**RM-071**" in credit_answer["answer"]
    assert {item["document_id"] for item in credit_answer["citations"]} == {credit, invoice}
    filtered_credit = question(owner, meridian, query, credit)
    assert {item["document_id"] for item in filtered_credit["citations"]} == {credit}
    output = export(other, cedar, mixed)
    assert [page["method"] for page in output["pages"]] == ["text", "ocr"]
    assert any("Do not invoice yet" in item["text"] for item in output["structured"]["annotations"])
    timber_data = export(owner, workspaces["Juniper Transit"], timber)
    assert timber_data["structured"]["fields"]["vendor_gstin"]["value"] == "05DEMOX0205T1ZX"
    assert len(timber_data["structured"]["line_items"]) == 24
    assert timber_data["structured"]["reconciliation"]["difference"] == "75.00"
    assert any(w["code"] == "total_mismatch" for w in timber_data["warnings"])
    answer = question(owner, workspaces["Juniper Transit"],
                      "Who supplied our steel stock, timber and safety shoes? What GSTIN is listed for the timber supplier?")
    for name in ("Northforge Steelworks", "Cedarline Timber Company", "Dockstep Industrial Footwear", "05DEMOX0205T1ZX"):
        assert name in answer["answer"], answer


def test_pending_work_dedupe_broken_pdf_and_cache_revision(samples, monkeypatch):
    owner, other, scopes = samples
    lab = scopes["OCR & Recovery Lab"]
    cedar = scopes["Cedar Fulfilment"]
    query = "What is the claim deadline for a delayed temperature-controlled shipment?"
    assert question(other, cedar, query)["citations"]
    assert question(other, cedar, query)["cache"] == "hit"
    gate = Event()
    entered = Event()
    extract = worker.extract

    def delayed(job):
        if job["media"] == "image/jpeg":
            entered.set()
            assert gate.wait(15)
        return extract(job)

    monkeypatch.setattr(worker, "extract", delayed)
    rotated = send(owner, lab, "timber_invoice_handwritten_rotated.jpg")
    try:
        assert entered.wait(10)
        assert accepted(owner.get(f"{lab}/documents/{rotated['id']}"))["status"] == "processing"
        assert owner.get(f"{lab}/documents/{rotated['id']}/extraction").status_code == 409
        assert question(other, cedar, query)["cache"] == "hit"
        query_in_lab = "Who is the timber supplier?"
        prior = question(owner, lab, query_in_lab)
        assert prior["answer"].startswith("Not found")
        assert question(owner, lab, query_in_lab)["cache"] == "hit"
        duplicate = send(owner, lab, "timber_invoice_handwritten_rotated.jpg", name="renamed.jpg")
        assert duplicate["duplicate"] and duplicate["id"] == rotated["id"]
        bad = accepted(owner.post(lab + "/samples/bad"), 202)
    finally:
        gate.set()
    wait_job(owner, lab, rotated["id"], target="ready")
    result = question(owner, lab, query_in_lab)
    assert result["cache"] == "miss" and "Cedarline Timber Company" in result["answer"], result
    assert result["index_revision"] > prior["index_revision"]
    assert len({item["document_id"] for item in result["citations"]}) == 1
    damaged = wait_job(owner, lab, bad["id"], target="failed")
    assert damaged["stage"] == "extraction" and not damaged["retryable"]
    assert question(other, cedar, query)["cache"] == "hit"


def test_indexing_retry_rolls_back_and_same_filename_accepts_changed_bytes(samples):
    owner, _, scopes = samples
    lab = scopes["OCR & Recovery Lab"]
    failed_id = accepted(owner.post(lab + "/samples/recovery"), 202)["id"]
    failed = wait_job(owner, lab, failed_id, target="failed")
    assert failed["stage"] == "indexing" and failed["retryable"] and failed["attempts"] == 1
    with store.db() as connection:
        assert connection.execute("SELECT count(*) FROM passages WHERE document_id=?", (failed_id,)).fetchone()[0] == 0
    accepted(owner.post(f"{lab}/documents/{failed_id}/retry"), 202)
    ready = wait_job(owner, lab, failed_id, target="ready")
    assert ready["attempts"] == 2
    with store.db() as connection:
        assert connection.execute("SELECT count(*) FROM passages WHERE document_id=?", (failed_id,)).fetchone()[0] > 0
    assert owner.post(f"{lab}/documents/{failed_id}/retry").status_code == 409
    first = send(owner, lab, "01_text_invoice.pdf", name="same-name.pdf", suffix=b"\n% first version\n")
    second = send(owner, lab, "01_text_invoice.pdf", name="same-name.pdf", suffix=b"\n% second version\n")
    assert first["id"] != second["id"] and not second["duplicate"]
    wait_job(owner, lab, second["id"], target="ready")


def test_self_service_signup_invite_assignment_and_revocation(service):
    owner, invited, unrelated = TestClient(app), TestClient(app), TestClient(app)
    try:
        signup(owner, "owner-test")
        company, scope = create_workspace(owner, "Example client")
        _, second = create_workspace(owner, "Second client")
        signup(unrelated, "unrelated-test")
        assert unrelated.get(scope + "/documents").status_code == 404
        invitation = accepted(owner.post(f"/api/firms/{company}/invitations", json={
            "email": "assigned@example.test", "role": "accountant", "workspace": scope.rsplit("/", 1)[1]
        }), 201)
        token = parse_qs(urlsplit(invitation["invite_url"]).query)["invite"][0]
        member = signup(invited, "assigned", invite=token)
        assert invited.get(scope + "/documents").status_code == 200
        assert invited.get(second + "/documents").status_code == 404
        assignment = {"workspace": second.rsplit("/", 1)[1]}
        endpoint = f"/api/firms/{company}/members/{member}/assignments"
        accepted(owner.put(endpoint, json=assignment), 204)
        assert invited.get(second + "/documents").status_code == 200
        accepted(owner.request("DELETE", endpoint, json=assignment), 204)
        assert invited.get(second + "/chat").status_code == 404
        assert invited.post(f"/api/firms/{company}/workspaces", json={"name": "Forbidden"}).status_code == 403
    finally:
        for client in (owner, invited, unrelated):
            client.close()


def fresh_invoice():
    """Generate an unfamiliar text-layer invoice with an explicitly free item."""
    lines = (
        "Invoice HH-2026-42", "Hilltop Hardware | 04 Dec 2026 | Currency: USD",
        "Description                         Qty       Unit price       Amount",
        "Workshop clamps                     2         0.00             0.00",
        "Bench vise                          1         45.00            45.00",
        "Amount due: USD 45.00",
    )
    content = ("BT /F1 10 Tf 1 0 0 1 48 720 Tm 26 TL " +
               " T* ".join(f"({line}) Tj" for line in lines) + " ET").encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    ]
    result = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, item in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode() + item + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    result.extend(b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets))
    result.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(result)


def test_unseen_invoice_with_free_line_and_unknown_product(service):
    client = TestClient(app)
    try:
        signup(client, "new-practice")
        _, scope = create_workspace(client, "Unseen client")
        uploaded = accepted(client.post(scope + "/documents", files=[
            ("files", ("hardware.pdf", fresh_invoice(), "application/pdf"))
        ]), 202)["results"][0]
        wait_job(client, scope, uploaded["id"], target="ready")
        data = export(client, scope, uploaded["id"])["structured"]
        assert data["fields"]["currency"]["value"] == "USD"
        assert data["fields"]["vendor"]["value"] == "Hilltop Hardware"
        assert data["line_items"][0]["unit_price"] == "0.00"
        assert data["line_items"][0]["amount"] == "0.00"
        assert data["reconciliation"]["difference"] == "0.00"
        answer = question(client, scope, "Who supplied the workshop clamps?")
        assert "Hilltop Hardware" in answer["answer"] and len(answer["citations"]) >= 2
    finally:
        client.close()
