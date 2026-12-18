"""Line and clause retrieval with source-bound, deterministic answers."""

import json
import re
import time
from collections import OrderedDict
from threading import Lock

VERSION = "lexical-3"
CACHE_SIZE = 256
CACHE_TTL = 300
NO_ANSWER = "Not found in the indexed documents."
STOP = set("""a an and are as at about be been can could did do does for from had has have how
i in is it its list me of on or our please say see should show state tell than that the
their there these they this to us was we were what when where which who why will with
would you your different belong belongs listed document documents""".split())
ALIASES = {
    "deadline": ("deadline", "within", "days", "period", "timeframe", "due"),
    "claim": ("claim", "remedy", "request", "file", "filing"),
    "delayed": ("delay", "delayed", "late"),
    "temperature": ("temperature", "controlled", "cold", "chilled"),
    "shipment": ("shipment", "shipments", "delivery"),
    "footwear": ("footwear", "boots", "shoes", "steeltoe"),
    "timber": ("timber", "plywood", "pine", "hardwood", "lumber"),
    "supplier": ("supplier", "supplied", "seller", "vendor", "distributor"),
}
REVERSE = {word: key for key, values in ALIASES.items() for word in values}
REVERSE["controlled"] = "temperature"
TOKEN = re.compile(r"[a-z0-9]+")
HEADING = re.compile(r"^\d{1,2}(?:\.\d+)*\.?\s+[A-Za-z].{3,105}$")
CACHE = OrderedDict()
CACHE_LOCK = Lock()


def normalize(text):
    return " ".join(TOKEN.findall(text.casefold()))


def terms(text):
    return set(TOKEN.findall(text.casefold()))


def query_groups(question):
    words = list(dict.fromkeys(normalize(question).split()))
    keys = dict.fromkeys(REVERSE.get(word, word) for word in words if word not in STOP and len(word) > 1)
    return [set(ALIASES.get(key, (key,))) for key in list(keys)[:28]]


def passages(output):
    for page in output["pages"]:
        rows = page["lines"]
        section = next((row["text"].strip() for row in rows if row["text"].strip()), "")
        parents = []
        for line in rows:
            text = line["text"].strip()
            if HEADING.fullmatch(text) and not re.search(r"\s{2,}", text):
                depth = text.split()[0].strip(".").count(".")
                parents = parents[:depth]
                parents.append(text)
            parents_text = " / ".join(parents) if parents else section
            if len(text) < 4 or "[unclear]" == text or "FICTIONAL QA SAMPLE" in text:
                continue
            index = line["line"] - 1
            table = bool(re.search(r"\s{2,}", text))
            end = index
            if not table and not HEADING.fullmatch(text):
                for offset, following in enumerate(rows[index + 1:index + 4], index + 1):
                    value = following["text"].strip()
                    if not value or HEADING.fullmatch(value) or re.search(r"\s{2,}", value):
                        break
                    end = offset
                    if re.search(r"[.!?]$", value):
                        break
                if re.search(r"[.!?]$", text):
                    end = index
            exact = "\n".join(row["text"].strip() for row in rows[index:end + 1])
            context = "\n".join(row["text"].rstrip() for row in rows[max(0, index - 2):end + 4]).strip()
            yield (output["document_id"], page["page"], line["line"], end + 1,
                   parents_text, exact, context)


def lookup_cache(key):
    with CACHE_LOCK:
        entry = CACHE.get(key)
        if entry is not None and entry[0] > time.monotonic():
            CACHE.move_to_end(key)
            return entry[1]
        CACHE.pop(key, None)


def put_cache(key, result):
    with CACHE_LOCK:
        CACHE[key] = time.monotonic() + CACHE_TTL, result
        CACHE.move_to_end(key)
        while len(CACHE) > CACHE_SIZE:
            CACHE.popitem(last=False)


def citation(workspace, row):
    url = f"/?workspace={workspace}&document={row['document_id']}&page={row['page']}&line={row['start_line']}"
    return {key: row[key] for key in ("document_id", "name", "page", "start_line", "end_line",
                                      "section", "text", "context")} | {"url": url}


def structured_citation(connection, workspace, name, pointer):
    page = pointer["page"]
    line = pointer.get("line", 1)
    doc = pointer["document_id"]
    surrounding = connection.execute("""
        SELECT section,context FROM passages WHERE document_id=? AND page=? AND start_line=?
    """, (doc, page, line)).fetchone()
    anchor = pointer.get("anchor", "")
    return {"document_id": doc, "name": name, "page": page, "start_line": line, "end_line": line,
            "section": surrounding["section"] if surrounding else "Extracted source field", "text": anchor,
            "context": surrounding["context"] if surrounding else anchor, "box": pointer.get("box"),
            "url": f"/?workspace={workspace}&document={doc}&page={page}&line={line}"}


def add(citations, item):
    for index, existing in enumerate(citations, 1):
        if all(item[k] == existing[k] for k in ("document_id", "page", "start_line")):
            return f"[{index}]"
    citations.append(item)
    return f"[{len(citations)}]"


def ready_docs(connection, workspace, document_id):
    return connection.execute("""
        SELECT id,name,output FROM documents
        WHERE workspace_id=? AND status='ready' AND (? IS NULL OR id=?)
        ORDER BY created,id
    """, (workspace, document_id, document_id))


def credit_reference(connection, workspace, document_id, question):
    keywords = terms(question)
    if not {"credit", "note"} <= keywords or not keywords & {
        "reference", "references", "original", "linked", "link", "tied", "amends"
    }:
        return None
    named_id = re.findall(r"\b[A-Z][A-Z0-9]*(?:[-/][A-Z0-9]+)+\b", question, flags=re.I)
    identifiers = {normalize(item) for item in named_id}
    notes, invoices = [], {}
    for doc in ready_docs(connection, workspace, document_id):
        data = json.loads(doc["output"])["structured"]
        number = data["fields"].get("invoice_number")
        if number is None:
            continue
        if data["type"] == "invoice":
            invoices.setdefault(normalize(number["value"]), []).append((doc["name"], number))
        elif data["type"] == "credit_note":
            reference = data["fields"].get("original_invoice")
            if reference and (not identifiers or identifiers & {normalize(number["value"]), normalize(reference["value"])}):
                notes.append((doc["name"], number, reference))
    answers, citations = [], []
    for name, number, reference in notes[:4]:
        ref = add(citations, structured_citation(connection, workspace, name, reference["source"]))
        answer = f"Credit note **{number['value']}** references original invoice **{reference['value']}** {ref}."
        original = invoices.get(normalize(reference["value"]), [])
        if len(original) == 1:
            invoice_name, invoice_number = original[0]
            bill = add(citations, structured_citation(connection, workspace, invoice_name, invoice_number["source"]))
            answer += f" The original invoice separately displays the same invoice number {bill}."
        answers.append(answer)
    return {"answer": "\n\n".join(answers) if answers else NO_ANSWER, "citations": citations}


PRODUCTS = {
    "steel": r"steel|strut|galvanis",
    "timber": r"timber|plywood|pine|hardwood|lumber",
    "footwear": r"footwear|shoes?|boots?",
}


def supplier_answer(connection, workspace, document_id, question):
    words_in_query = terms(question)
    if not words_in_query & {"supplied", "supplier", "suppliers", "seller", "manufacturer", "manufactured", "gstin",
                             "vendor", "registrant", "distributor", "registration", "billed"}:
        return None
    want_gst = bool(words_in_query & {"gstin", "registration", "registrant"})
    want_maker = bool(words_in_query & {"manufacturer", "manufactured", "maker"})
    family = [name for name, pattern in PRODUCTS.items() if re.search(pattern, question, re.I)]
    if "safety" in words_in_query and "footwear" in family and "steel" not in words_in_query:
        family = [name for name in family if name != "steel"]
    subject = words_in_query - STOP - {
        "supplied", "supplier", "suppliers", "seller", "manufacturer", "manufactured", "gstin",
        "vendor", "registrant", "distributor", "registration", "billed", "number", "invoice", "stock",
    }
    invoices, registrations = [], []
    for doc in ready_docs(connection, workspace, document_id):
        extracted = json.loads(doc["output"])["structured"]
        record = (doc["name"], extracted["fields"], extracted["line_items"])
        if extracted["type"] == "invoice":
            invoices.append(record)
        elif extracted["type"] == "registration":
            registrations.append(record)
    citations, answers = [], []
    for product in family or [None]:
        active = []
        for name, fields, items in invoices:
            if "vendor" not in fields and "manufacturer" not in fields:
                continue
            if product:
                pattern = PRODUCTS[product]
                if product == "steel":
                    item = next((item for item in items if re.search(pattern, item["description"], re.I)
                                 and not re.search(r"boots?|shoes?|footwear|steel.toe", item["description"], re.I)), None)
                else:
                    item = next((item for item in items if re.search(pattern, item["description"], re.I)), None)
                if item is None:
                    continue
            else:
                item = next((item for item in items if subject & terms(item["description"])), None)
                names = set().union(*(terms(fields[k]["value"]) for k in ("vendor", "manufacturer") if k in fields))
                if item is None and not names & subject and not document_id and len(invoices) != 1 and "suppliers" not in words_in_query:
                    continue
            active.append((name, fields, item))
        seen = set()
        for name, fields, item in active[:5]:
            vendor = fields.get("vendor")
            maker = fields.get("manufacturer")
            signature = tuple(field["value"].casefold() if field else "" for field in (vendor, maker))
            if signature in seen:
                continue
            seen.add(signature)
            label = product.capitalize() + ": " if product else ""
            parts = []
            if vendor and (product or not want_maker or words_in_query & {"supplier", "supplied", "seller", "distributor"}):
                ref = add(citations, structured_citation(connection, workspace, name, vendor["source"]))
                goods_ref = add(citations, structured_citation(connection, workspace, name, item["source"])) if item else ""
                parts.append(f"{label}{vendor['value']} is the seller {ref}{goods_ref}.")
            if want_maker:
                if maker:
                    ref = add(citations, structured_citation(connection, workspace, name, maker["source"]))
                    parts.append(f"The invoice names {maker['value']} as the manufacturer {ref}.")
                else:
                    parts.append("The indexed invoice does not identify a manufacturer.")
            if want_gst and (want_maker or not family or len(family) == 1 or
                             re.search(rf"{product}.{{0,35}}(?:supplier|gstin)|gstin.{{0,45}}{product}", question, re.I)):
                if want_maker:
                    matches = []
                    if maker:
                        identity = re.sub(r"\W", "", maker["value"].casefold())
                        for reg_name, reg, _ in registrations:
                            registrant = reg.get("registrant")
                            gst = reg.get("registrant_gstin")
                            if registrant and gst and re.sub(r"\W", "", registrant["value"].casefold()) == identity:
                                matches.append((reg_name, gst))
                    if matches:
                        for reg_name, gst in matches:
                            ref = add(citations, structured_citation(connection, workspace, reg_name, gst["source"]))
                            parts.append(f"The separate registration lists {gst['value']} for {maker['value']} {ref}.")
                    else:
                        parts.append("A matching manufacturer GST registration was not found in the indexed scope.")
                elif fields.get("vendor_gstin"):
                    gst = fields["vendor_gstin"]
                    ref = add(citations, structured_citation(connection, workspace, name, gst["source"]))
                    parts.append(f"The seller GSTIN shown is {gst['value']} {ref}.")
                else:
                    parts.append("A seller GSTIN was not found in the indexed invoice.")
            if parts and citations:
                answers.append(" ".join(parts))
    if not answers and want_gst and registrations and not family:
        for name, fields, _ in registrations:
            registrant, gst = fields.get("registrant"), fields.get("registrant_gstin")
            if registrant and gst and (document_id or terms(registrant["value"]) & words_in_query):
                who = add(citations, structured_citation(connection, workspace, name, registrant["source"]))
                ref = add(citations, structured_citation(connection, workspace, name, gst["source"]))
                answers.append(f"The registration names {registrant['value']} {who} and lists GSTIN {gst['value']} {ref}.")
    if answers:
        return {"answer": "\n\n".join(answers), "citations": citations}
    # Role-specific questions require a verified role and identity, even if keyword hits exist.
    return {"answer": NO_ANSWER, "citations": []}


def rank(connection, workspace, document_id, question):
    groups = query_groups(question)
    if not groups:
        return []
    match = " OR ".join(f'"{term}"' for term in sorted(set().union(*groups)))
    rows = connection.execute("""
        SELECT p.*, d.name FROM passages p JOIN documents d ON d.id=p.document_id
        WHERE passages MATCH ? AND d.workspace_id=? AND d.status='ready' AND (? IS NULL OR d.id=?)
    """, (match, workspace, document_id, document_id))
    exact_query = terms(question) - STOP
    scored = []
    deadline = any("deadline" in group for group in groups)
    for row in rows:
        text = row["text"]
        row_words = terms(text)
        parent_words = terms(row["section"])
        covered = sum(bool(group & row_words) for group in groups)
        if not covered:
            continue
        exact = len(row_words & exact_query)
        if covered < min(2, len(groups)) or (len(groups) >= 4 and covered / len(groups) < 0.41):
            continue
        parent = sum(bool(group & parent_words) for group in groups)
        score = covered * 3 + exact * 0.85 + min(parent, 4) * 0.23
        if deadline and re.search(r"\b(?:within|no later than)\s+\d+\b|\b\d+[ -](?:calendar |business )?days?\b", text, re.I):
            score += 3
        if deadline and re.search(r"\b(example|illustrat|not deadline rules)", text, re.I):
            score -= 3
        scored.append((score, row))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["name"], pair[1]["page"], pair[1]["start_line"]))
    selected = []
    for _, row in scored:
        if any(row["document_id"] == existing["document_id"] and row["page"] == existing["page"]
               and row["start_line"] <= existing["end_line"] and row["end_line"] >= existing["start_line"]
               for existing in selected):
            continue
        selected.append(row)
        if len(selected) == 8:
            break
    return selected


DEADLINE = re.compile(r"\b(?:within|no later than)\s+(\d+[ -]+(?:(?:calendar|business)[ -]+)?(?:days?|hours?)(?:\s+(?:after|from)\s+[^.;\n]+)?)", re.I)


def deadline_answer(connection, workspace, document_id, question, ranked):
    if not (terms(question) & {"deadline", "days", "timeframe"}):
        return None
    requirements = []
    for row in ranked:
        text = " ".join(row["text"].split())
        match = DEADLINE.search(text)
        if match:
            requirements.append((row, match[1]))
    if not requirements:
        return None
    citations = []
    chosen, limit = requirements[0]
    ref = add(citations, citation(workspace, chosen))
    answer = [f"The cited requirement is **{limit}** {ref}."]
    if re.search(r"overrid|supersed|amend", chosen["text"], re.I):
        precedence = re.search(r"This (?:specific )?rule (?:overrides|supersedes|amends)[^.]+\.", " ".join(chosen["text"].split()), re.I)
        if precedence:
            answer.append(f"{precedence[0]} {ref}")
    if not document_id and terms(question) & {"notice", "agreement", "different", "conflict"}:
        notice = connection.execute("""
            SELECT p.*,d.name FROM passages p JOIN documents d ON d.id=p.document_id
            WHERE passages MATCH '"notice" AND "deadline"' AND d.workspace_id=? AND d.status='ready'
        """, (workspace,))
        for row in notice:
            text = " ".join(row["text"].split())
            if re.search(r"(?:does not|doesn't) (?:change or state|state|set|specify).{0,55}deadline", text, re.I):
                # Require the notice to share the subject or a specific reference with the top clause.
                if terms(question) & {"temperature", "cold", "delayed"} and not terms(text) & {"temperature", "delayed", "cold"}:
                    continue
                pointer = add(citations, citation(workspace, row))
                answer.append(f"The service notice says it does not state or change the filing deadline and refers to the signed agreement {pointer}.")
                break
    for other, other_limit in requirements[1:]:
        if normalize(other_limit) != normalize(limit) and other["document_id"] != chosen["document_id"]:
            pointer = add(citations, citation(workspace, other))
            answer.append(f"A separate passage states **{other_limit}** {pointer}. Compare the cited scopes and effective terms before relying on either deadline.")
            break
    return {"answer": " ".join(answer), "citations": citations}


def ask(connection, scope, question, document_id):
    workspace = scope["id"]
    key = (scope["firm_id"], workspace, scope["revision"], document_id, VERSION, normalize(question))
    cached = lookup_cache(key)
    if cached is not None:
        return cached | {"cache": "hit"}
    result = credit_reference(connection, workspace, document_id, question)
    if result is None:
        result = supplier_answer(connection, workspace, document_id, question)
    if result is None:
        ranked = rank(connection, workspace, document_id, question)
        result = deadline_answer(connection, workspace, document_id, question, ranked)
        if result is None:
            result = {"answer": NO_ANSWER, "citations": []}
            if ranked:
                top = ranked[0]
                result = {"answer": f"The closest indexed passage states: “{' '.join(top['text'].split())}” [1]",
                          "citations": [citation(workspace, top)]}
                for row in ranked[1:]:
                    if row["document_id"] != top["document_id"] and re.search(r"amend|overrid|credit note|original invoice", row["text"], re.I):
                        ref = add(result["citations"], citation(workspace, row))
                        result["answer"] += f" Review the related amendment or credit reference {ref}."
                        break
    result = result | {"index_revision": scope["revision"]}
    put_cache(key, result)
    return result | {"cache": "miss"}
