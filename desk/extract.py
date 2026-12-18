"""Page transcription entry point. The worker runs this module in a time-boxed process."""

import io
import json
import re
import sys
from pathlib import Path
from statistics import median
from threading import Lock

import pypdfium2 as pdfium
from PIL import Image, ImageOps
from pypdf import PdfReader

from .structure import structure

PDFIUM_LOCK = Lock()
MIN_CONFIDENCE = 0.76
Image.MAX_IMAGE_PIXELS = 24_000_000
OCR = None


class ExtractionError(Exception):
    pass


def jpeg(image):
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=86)
    return buffer.getvalue()


def pdf_image(pdf, index, maximum=1800):
    page = pdf[index]
    try:
        width, height = page.get_size()
        bitmap = page.render(scale=maximum / max(width, height))
        try:
            return bitmap.to_pil().copy()
        finally:
            bitmap.close()
    finally:
        page.close()


def render(content, index):
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(content)
        try:
            return jpeg(pdf_image(pdf, index))
        finally:
            pdf.close()


def recognise(image):
    import cv2
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR

    global OCR
    if OCR is None:
        cv2.setNumThreads(1)
        OCR = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1,
                       text_score=0.40, max_side_len=1600)
    image = image.convert("RGB")
    image.thumbnail((1800, 1800))
    candidates = []
    for angle in (0, 90, 270, 180):
        oriented = image.rotate(angle, expand=True)
        raw, _ = OCR(np.asarray(oriented)[:, :, ::-1], use_cls=False)
        raw = raw or []
        score = sum(len(text) * float(conf) ** 4 for _, text, conf in raw)
        candidates.append((score, oriented, raw))
        # Normal upright pages contain many well-recognized lines.
        if angle == 0 and image.height >= image.width and sum(len(t) for _, t, c in raw if c >= 0.87) >= 140:
            vertical = sum(abs(p[1][1] - p[0][1]) > abs(p[1][0] - p[0][0]) for p, _, _ in raw)
            if vertical <= len(raw) / 5:
                break
    _, oriented, data = max(candidates, key=lambda item: item[0])
    width, height = oriented.size
    slopes = [(poly[1][1] - poly[0][1]) / (poly[1][0] - poly[0][0])
              for poly, _, _ in data if poly[1][0] - poly[0][0] > width * 0.09]
    slope = median(slopes) * width / height if slopes else 0
    cells = []
    for poly, text, conf in data:
        x, y = zip(*poly)
        left, top, right, bottom = min(x), min(y), max(x), max(y)
        bounds = [round(max(0, min(1, coordinate / dim)), 4)
                  for coordinate, dim in zip((left, top, right, bottom), (width, height, width, height))]
        cells.append({"text": text.strip(), "confidence": round(float(conf), 3), "box": bounds})
    return oriented, layout_ocr(cells, slope)


def layout_ocr(cells, slope=0):
    if not cells:
        return []
    tolerance = min(0.025, median(c["box"][3] - c["box"][1] for c in cells) * 0.72)

    def center(cell):
        left, top, right, bottom = cell["box"]
        return (top + bottom - slope * (left + right)) / 2
    groups = []
    for cell in sorted(cells, key=center):
        if not groups or center(cell) - center(groups[-1][0]) > tolerance:
            groups.append([])
        groups[-1].append(cell)
    lines = []
    for group in groups:
        group.sort(key=lambda item: item["box"][0])
        text = "  ".join(item["text"] if item["confidence"] >= MIN_CONFIDENCE else "[unclear]"
                         for item in group)
        box = [min(c["box"][0] for c in group), min(c["box"][1] for c in group),
               max(c["box"][2] for c in group), max(c["box"][3] for c in group)]
        lines.append({"text": text, "box": box, "cells": group})
    return lines


def source(doc_id, page, line=None):
    pointer = {"document_id": doc_id, "page": page}
    if line:
        pointer.update(line=line["line"], anchor=line["text"].strip())
        if "box" in line:
            pointer["box"] = line["box"]
    return pointer


def read_document(doc_id, content, media, max_pages):
    output = {"schema_version": 1, "document_id": doc_id, "pages": [], "warnings": []}
    previews = {}
    pdf = None
    try:
        if media == "application/pdf":
            try:
                reader = PdfReader(io.BytesIO(content))
                if reader.is_encrypted:
                    raise ExtractionError("Password-protected PDFs cannot be processed.")
                count = len(reader.pages)
                if not 1 <= count <= max_pages:
                    raise ExtractionError(f"PDFs must contain between 1 and {max_pages} pages.")
            except ExtractionError:
                raise
            except Exception as exc:
                raise ExtractionError("The PDF is damaged or unreadable. Upload a readable copy.") from exc
        else:
            count = 1
        ocr_pages = 0
        for index in range(count):
            number = index + 1
            text = ""
            if media == "application/pdf":
                try:
                    text = reader.pages[index].extract_text(extraction_mode="layout",
                                                            layout_mode_space_vertically=True)
                except Exception:
                    pass
            # PDF writing systems sometimes provide no useful text layer.
            if len(re.findall(r"[\w]", text)) >= 20:
                lines = [{"text": s.rstrip()} for s in text.splitlines()]
                method = "text"
            else:
                ocr_pages += 1
                if ocr_pages > 16:
                    raise ExtractionError("At most 16 scanned pages are supported per PDF. Split the scan into parts.")
                try:
                    if media == "application/pdf":
                        if pdf is None:
                            pdf = pdfium.PdfDocument(content)
                        image = pdf_image(pdf, index)
                    else:
                        with Image.open(io.BytesIO(content)) as original:
                            if original.width * original.height > Image.MAX_IMAGE_PIXELS:
                                raise ExtractionError("Images must be 24 megapixels or smaller.")
                            image = ImageOps.exif_transpose(original).convert("RGB")
                except ExtractionError:
                    raise
                except Exception as exc:
                    raise ExtractionError("The page image is damaged, oversized, or unreadable.") from exc
                oriented, lines = recognise(image)
                previews[number] = jpeg(oriented)
                method = "ocr"
                output["warnings"].append({
                    "code": "scan_review", "message": "Review this scan against the page. Handwriting and missed regions may require manual verification.",
                    "source": source(doc_id, number),
                })
            for ordinal, line in enumerate(lines, 1):
                line["line"] = ordinal
                for cell in line.get("cells", []):
                    if cell["confidence"] < MIN_CONFIDENCE:
                        output["warnings"].append({
                            "code": "unclear_region", "message": "Low-confidence text region. Check the original.",
                            "source": source(doc_id, number, line) | {"box": cell["box"]},
                        })
                if "[unclear]" in line["text"] and line["text"].lstrip().lower().startswith(("note", "hand")):
                    output["warnings"].append({
                        "code": "annotation_review", "message": "Part of the annotation requires review.",
                        "source": source(doc_id, number, line),
                    })
            output["pages"].append({
                "page": number, "method": method, "lines": lines,
                "transcription": "\n".join(line["text"] for line in lines),
            })
        if not any(re.search(r"[A-Za-z0-9]{2}", line["text"].replace("[unclear]", ""))
                   for page in output["pages"] for line in page["lines"]):
            raise ExtractionError("No readable text was found. Try a sharper, upright scan.")
        output["structured"] = structure(output, source)
        return output, previews
    finally:
        if pdf is not None:
            pdf.close()


def main():
    content_path, media, doc_id, max_pages, destination = sys.argv[1:]
    directory = Path(destination)
    try:
        output, previews = read_document(doc_id, Path(content_path).read_bytes(), media, int(max_pages))
    except ExtractionError as exc:
        (directory / "error.txt").write_text(str(exc), encoding="utf-8")
        return 2
    (directory / "output.json").write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    for page, image in previews.items():
        (directory / f"{page}.jpg").write_bytes(image)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
