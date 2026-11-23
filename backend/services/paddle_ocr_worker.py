"""Standalone PaddleOCR worker — runs under the isolated `ocr-venv`
(paddlepaddle/paddleocr are kept out of the main backend venv to avoid
dependency conflicts). Invoked via subprocess from services/ocr.py.

Usage: ocr-venv/bin/python paddle_ocr_worker.py <image1.png> [image2.png ...]
Prints ONLY a single JSON object to stdout: {"text": str, "confidence": float}
"""
import json
import sys


def _reconstruct_layout(texts, boxes):
    """Rebuild reading order from each snippet's bounding box instead of
    trusting PaddleOCR's raw detection order.
    Two-column forms (label left, value right -- e.g. ITR acknowledgements,
    balance sheets) are the failure case: when a row is short or its box
    detection is slightly off, plain top-to-bottom detection order can
    interleave a label with the WRONG row's value, silently shifting every
    label/value pairing below it by one row. Grouping by vertical position
    (row) and then sorting left-to-right within each row keeps every label
    paired with its own same-row value regardless of detection order."""
    if not texts:
        return ""
    items = []
    for text, box in zip(texts, boxes):
        x0, y0, x1, y1 = box
        items.append([(float(y0) + float(y1)) / 2, float(x0), str(text), float(y1) - float(y0)])
    items.sort(key=lambda r: r[0])
    rows = [[items[0]]]
    row_y = items[0][0]
    for it in items[1:]:
        threshold = max(it[3], rows[-1][0][3]) * 0.6
        if abs(it[0] - row_y) <= threshold:
            rows[-1].append(it)
        else:
            rows.append([it])
            row_y = it[0]
    lines_out = []
    for row in rows:
        row_sorted = sorted(row, key=lambda r: r[1])
        lines_out.append("  |  ".join(r[2] for r in row_sorted))
    return "\n".join(lines_out)


def main():
    image_paths = sys.argv[1:]
    if not image_paths:
        print(json.dumps({"text": "", "confidence": 0.0}))
        return

    from paddleocr import PaddleOCR
    ocr = PaddleOCR(use_angle_cls=True, lang="en")

    page_texts = []
    confidences = []
    per_image = []      # one text per input image, in order ("" when nothing was read)
    for path in image_paths:
        result = ocr.predict(path)
        _n_before = len(page_texts)
        for page in (result or []):
            # PaddleOCR ≥3.x returns dicts with rec_texts/rec_scores/rec_boxes
            if isinstance(page, dict):
                texts = page.get("rec_texts") or []
                scores = page.get("rec_scores") or []
                boxes = page.get("rec_boxes")
                confidences.extend(float(s) for s in scores)
                if boxes is not None and len(boxes) == len(texts) and len(texts) > 0:
                    page_texts.append(_reconstruct_layout(texts, boxes))
                else:
                    page_texts.extend(str(t) for t in texts if t)
            else:
                # Legacy ≤2.x format: list of [bbox, (text, conf)]
                legacy_texts, legacy_boxes = [], []
                for entry in (page or []):
                    bbox, (text, conf) = entry
                    legacy_texts.append(text)
                    xs = [p[0] for p in bbox]
                    ys = [p[1] for p in bbox]
                    legacy_boxes.append((min(xs), min(ys), max(xs), max(ys)))
                    confidences.append(conf)
                if legacy_texts:
                    page_texts.append(_reconstruct_layout(legacy_texts, legacy_boxes))
        _added = page_texts[_n_before:]
        per_image.append("\n".join(_added))
        print(f"[worker-debug] path={path} num_result_entries={len(result or [])} chars_added={sum(len(a) for a in _added)}", file=sys.stderr)

    text = "\n".join(page_texts).strip()
    confidence = (sum(confidences) / len(confidences)) if confidences else 0.0
    print(json.dumps({"text": text, "confidence": confidence, "pages": per_image}))


if __name__ == "__main__":
    main()
