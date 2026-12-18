"""Conservative field and table parsing from spatially reconstructed page lines."""

import re
from decimal import Decimal, InvalidOperation

SPACE = re.compile(r"\s{2,}")
NUMBER = r"-?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?"
MONEY = re.compile(rf"(?<![\w./])\(?{NUMBER}\)?(?![\w./%])")
CURRENCY = re.compile(r"\b(INR|USD|GBP|EUR|CAD|AUD|JPY|AED|SGD)\b|₹|€|£|\$", re.I)
DATE = re.compile(r"\b(?:\d{1,2}\s*[A-Za-z]{3,9}\s*20\d{2}|20\d{2}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b")


def compact(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def words(text):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).strip()


def decimal(text, quantity=False):
    value = text.strip().replace("−", "-")
    pattern = rf"({NUMBER})\s*[A-Za-z/]*" if quantity else rf"\(?({NUMBER})\)?"
    value = re.sub(r"^(?:INR|USD|EUR|GBP|[₹$€£])\s*", "", value, flags=re.I)
    match = re.fullmatch(pattern, value)
    if not match:
        return None
    try:
        parsed = Decimal(match[1].replace(",", ""))
        return str(-parsed if value.startswith("(") else parsed)
    except InvalidOperation:
        return None


def table_header(parts):
    roles = {}
    for index, part in enumerate(parts):
        name = compact(part)
        if name.startswith(("description", "itemname", "particular", "product")):
            roles["description"] = index
        elif name.startswith(("qty", "quantity")):
            roles["quantity"] = index
        elif name.startswith(("rate", "price", "unitprice", "unitcost")):
            roles["unit_price"] = index
        elif name.startswith(("amount", "taxable", "linetotal", "extended", "total")):
            roles["amount"] = index
    return roles if "description" in roles and "amount" in roles and len(roles) >= 3 else None


def structure(output, source):
    first = " ".join(line["text"] for line in output["pages"][0]["lines"][:12])
    marker = compact(first)
    kind = ("tax_register" if "invoiceregister" in marker else
            "registration" if "gstregistration" in marker or "registrationcertificate" in marker else
            "credit_note" if "creditnote" in marker else
            "invoice" if "invoice" in marker else "document")
    data = {"type": kind, "fields": {}, "line_items": [], "tax_lines": [], "annotations": [],
            "reconciliation": None}
    fields = data["fields"]
    is_invoice = kind in {"invoice", "credit_note"}
    doc_id = output["document_id"]
    for page in output["pages"]:
        table = None
        register = None
        party = None
        for position, line in enumerate(page["lines"]):
            text = line["text"].strip()
            if not text:
                continue
            parts = SPACE.split(text)
            pointer = source(doc_id, page["page"], line)

            def field(name, value, replace=False):
                if value and "[unclear]" not in value and (replace or name not in fields):
                    fields[name] = {"value": value.strip(), "source": pointer}

            label = compact(parts[0])
            if re.match(r"(supplier|seller|vendor|billedfrom|from)(?:/|:|$)", parts[0], re.I):
                party = "vendor"
                if ":" in parts[0]:
                    field("vendor", words(parts[0].split(":", 1)[1]))
                elif len(parts) > 1 and compact(parts[1]).startswith(("billto", "buyer", "customer")):
                    party = "vendor_unlabelled"
            elif label.startswith(("buyer", "billto", "customer", "consignee")):
                party = "buyer"
                if ":" in parts[0]:
                    field("buyer", words(parts[0].split(":", 1)[1]))
            elif label.startswith("registrantprofile"):
                party = "registrant"
            elif party == "vendor_unlabelled" and not label.startswith(("legalname", "name")):
                field("vendor", words(parts[0]))
                if len(parts) > 1:
                    field("buyer", words(parts[1]))
                party = "vendor"
            for column, part in enumerate(parts):
                name, separator, value = part.partition(":")
                key = compact(name)
                value = value.strip()
                if not separator:
                    continue
                if key in {"legalname", "name", "suppliername", "sellername", "vendorname"} and column == 0:
                    if kind == "registration":
                        field("registrant", words(value))
                    elif is_invoice and party != "buyer":
                        field("vendor", words(value))
                    elif party == "buyer":
                        field("buyer", words(value))
                elif key in {"manufacturer", "manufacturedby", "manufacturername"}:
                    field("manufacturer", words(value))
                elif key in {"gstin", "gstinsample", "gstnumber", "gstinno", "gstregistrationnumber"} and column == 0:
                    gst = re.match(r"[A-Z0-9-]{8,25}\b", value, re.I)
                    if gst:
                        if kind == "registration":
                            field("registrant_gstin", gst[0])
                        elif is_invoice and party != "buyer":
                            field("vendor_gstin", gst[0])
                        elif party == "buyer":
                            field("buyer_gstin", gst[0])
                elif is_invoice and key in {"invoiceno", "invoicenumber", "documentno", "creditnoteno", "creditnotenumber", "invoice", "docno"}:
                    if re.match(r"^[\w/-]+$", value):
                        field("invoice_number", value, replace=True)
                elif is_invoice and key in {"originalinvoice", "pooriginalinvoice", "originalinvoiceno", "referenceinvoice"}:
                    if kind == "credit_note":
                        field("original_invoice", value)

            if is_invoice and position < 12:
                invoice = re.match(r"(?:tax\s*)?invoice\s*#?\s*([\w/-]*\d[\w/-]*)\b", text, re.I)
                if invoice:
                    field("invoice_number", invoice[1])
                date = DATE.search(text)
                if date:
                    field("date", date[0])
                    if "|" in text and not re.match(r"(?:Date|Invoice)\b", text, re.I):
                        preamble = parts[0].split("|")[0].strip()
                        if not re.search(r"\d", preamble) and len(preamble) > 2:
                            field("vendor", words(preamble))
                currency = CURRENCY.search(text) or re.search(r"\|(INR|USD|EUR|GBP)\|", text, re.I)
                if currency:
                    field("currency", {"₹": "INR", "€": "EUR", "£": "GBP"}.get(currency[0], currency[0].strip("|").upper()))

            if page["method"] == "ocr":
                for cell in line["cells"]:
                    if cell["confidence"] >= 0.76 and re.search(
                        r"recheck\s*freight|hold\s*\d+\s*for\s*check|do\s*not\s*invoice\s*yet|"
                        r"count\s*again|no\s*damage|seal\s*good", cell["text"], re.I
                    ):
                        data["annotations"].append({
                            "text": cell["text"], "source": pointer | {"box": cell["box"]}, "review": True
                        })
            if "illegible" in compact(text) or "notlegible" in compact(text):
                output["warnings"].append({"code": "annotation_review",
                                           "message": "The page identifies an illegible region. Verify the original.",
                                           "source": pointer})

            if kind == "tax_register":
                if len(parts) >= 8 and compact(parts[1]) == "section" and "counterparty" in compact(text):
                    register = parts
                elif register and len(parts) == len(register) and parts[0].isdigit():
                    data["tax_lines"].append({"cells": dict(zip(register, parts)), "source": pointer})
                continue
            if not is_invoice:
                continue
            columns = table_header(parts)
            if columns:
                table = (parts, columns, cells_at(line))
                continue
            if re.match(r"^(grandtotal|amountdue|totaldue|printedtotal|invoicetotal|totalpayable|totalamount|netpayable|total$)", label):
                values = MONEY.findall(text)
                if values:
                    field("total", decimal(values[-1]), replace=True)
                table = None
            elif label.startswith(("pagetotal", "pagesubtotal", "subtotal", "nettaxable", "taxandsettlement")):
                if label.startswith(("subtotal", "nettaxable")):
                    values = MONEY.findall(text)
                    if values:
                        field("subtotal", decimal(values[-1]), replace=True)
                table = None
            elif re.match(r"^(igst|cgst|sgst|vat|tax\b|handling|freight|shipping|discount|rounding)", text.replace(" ", "", 1), re.I) or label.startswith("tax"):
                values = MONEY.findall(text)
                if values and (not table or len(parts) < 4):
                    value = decimal(values[-1])
                    if value is not None and label.startswith("discount") and not value.startswith("-"):
                        value = "-" + value
                    field("adjustment_" + re.sub(r"[^a-z]", "", label)[:28], value)
            elif table:
                headers, roles, positions = table
                row = align_row(line, parts, headers, positions)
                item = {name: row[index] if index < len(row) else "" for name, index in roles.items()}
                description = item.get("description", "")
                amount = decimal(item.get("amount", ""))
                quantity = decimal(item.get("quantity", ""), quantity=True)
                price = decimal(item.get("unit_price", ""))
                if description and description != "[unclear]" and (amount is not None or quantity is not None or price is not None):
                    data["line_items"].append({"description": description, "quantity": quantity,
                                               "unit_price": price, "amount": amount,
                                               "source": pointer, "columns": dict(zip(headers, row))})
                    if amount is None:
                        output["warnings"].append({
                            "code": "unverified_row_amount",
                            "message": "This row has no verified printed amount. Check the source.",
                            "source": pointer,
                        })
    if is_invoice:
        reconcile(output, data)
    return data


def cells_at(line):
    if "cells" in line:
        return [cell["box"][0] for cell in line["cells"]]
    return [match.start() for match in re.finditer(r"\S.*?(?=\s{2,}|$)", line["text"])]


def align_row(line, parts, headers, positions):
    if len(parts) == len(headers):
        return parts
    actual = cells_at(line)
    if len(actual) != len(parts) or len(positions) != len(headers):
        return []
    result = [""] * len(headers)
    for part, x in zip(parts, actual):
        column = min(range(len(positions)), key=lambda index: abs(positions[index] - x))
        result[column] = (result[column] + " " + part).strip()
    return result


def reconcile(output, data):
    fields = data["fields"]
    for name in ("vendor", "invoice_number", "date", "currency", "total"):
        if name not in fields:
            output["warnings"].append({
                "code": "missing_invoice_field", "message": f"Could not verify {name.replace('_', ' ')}.",
                "source": {"document_id": output["document_id"], "page": 1},
            })
    rows = data["line_items"]
    if not rows or "total" not in fields:
        return
    complete = all(row["amount"] is not None for row in rows)
    if not complete and "subtotal" not in fields:
        return
    row_sum = sum(Decimal(row["amount"]) for row in rows) if complete else None
    subtotal = row_sum if complete else Decimal(fields["subtotal"]["value"])
    adjustments = sum(Decimal(value["value"]) for key, value in fields.items() if key.startswith("adjustment_"))
    expected = subtotal + adjustments
    difference = Decimal(fields["total"]["value"]) - expected
    basis = "extracted rows" if complete else "printed subtotal (incomplete row extraction)"
    data["reconciliation"] = {"rows": str(row_sum) if complete else None, "basis": basis,
                              "subtotal_used": str(subtotal), "adjustments": str(adjustments), "expected": str(expected),
                              "displayed": fields["total"]["value"], "difference": str(difference),
                              "source": fields["total"]["source"]}
    if abs(difference) > Decimal("0.01"):
        output["warnings"].append({
            "code": "total_mismatch",
            "message": f"Printed total differs from {basis} plus identified adjustments by {difference}.",
            "source": fields["total"]["source"],
        })
