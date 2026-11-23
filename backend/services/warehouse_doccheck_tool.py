"""Warehouse Agent tool: document_check — an uploaded supplier invoice / challan vs SAP (read-only).

The upload is stored by blueprints/assistant.py (Warehouse branch); its ids reach this tool by CODE
(ctx["uploaded_docs"], set by agent_engine.run(context=...)) - the model never sees or types an id
(it once dropped a character of one). No upload in the message -> the user's latest upload.
Reading: services/warehouse_doccheck.py; SAP + matching: services/warehouse_doccheck_sap.py.
The whole answer (table + summary + needs-review list) is written here by code; the model
only passes it on. Nothing is written to SAP and nothing is sent.
"""
from __future__ import annotations

import logging

from services import warehouse_doccheck as wd
from services import warehouse_doccheck_sap as ws
from services.agent_tools import ToolError, tool

logger = logging.getLogger("apex.warehouse_doccheck")

STATUSES = ["match", "short", "excess", "not on PO"]


def _cell(v):
    return str(v if v not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def _q(v):
    return "-" if v is None else f"{v:g}"


def _src(*fields):
    out = []
    for f in fields:
        s = ((f or {}).get("source") or "").replace("page ", "p").replace(", line ", " L")
        if s and s not in out:
            out.append(s)
    return ", ".join(out) or "-"


def reply_text(doc, sap) -> str:
    h = doc["header"]
    L = [f"Document check: {doc['file']} - {(doc.get('doc_type') or 'document').replace('_', ' ')}, "
         f"digital PDF, {doc['n_pages']} page(s)"]
    if doc["copies"]:
        by = {}
        for c, orig in doc["copies"].items():
            by.setdefault(orig, []).append(str(c))
        L.append("; ".join(f"Page(s) {', '.join(v)} are copies of page {k} and were not counted again"
                           for k, v in by.items()) + ".")
    if doc["masked_lines"]:
        L.append("Bank details on the document were hidden and not read.")
    L.append("")

    def hl(label, f, extra=""):
        val = f.get("value")
        mark = "  [needs review]" if f.get("needs_review") else ""
        return f"{label}: {val if val else 'not printed'}{extra}" + (f" ({f['source']})" if f.get("source") else "") + mark
    L.append(hl("Invoice no", h["invoice_no"]))
    d = h["invoice_date"]
    L.append(hl("Invoice date", {**d, "value": d.get("iso") or d.get("value")},
                f" (printed {d['value']})" if d.get("iso") and d.get("value") != d.get("iso") else ""))
    L.append(hl("Supplier GSTIN", h["supplier_gstin"]))
    L.append(hl("Buyer GSTIN", h["buyer_gstin"]))
    po = h["po_no"]
    L.append(hl("PO on document", po, f" -> {po['clean']}" if po.get("clean") and po["clean"] != po.get("value") else ""))
    if doc["qr"]:
        L.append(f"E-invoice QR: read (page {doc['qr']['page']}) - " +
                 ("invoice no, date, GSTINs and number of lines agree with the document."
                  if not doc["qr"]["mismatches"] else "DIFFERS: " + "; ".join(doc["qr"]["mismatches"])))
    else:
        L.append("E-invoice QR: not found on the document.")
    L.append("")

    if sap["pos"]:
        pos = "; ".join(f"PO {p['po']} (found by {p['how']})" for p in sap["pos"])
        plants = sorted({r["plant"] for r in sap["lines"] if r.get("plant")})
        L.append(f"SAP (read-only): {pos}" + (f", plant {', '.join(plants)}" if plants else "") + ".")
    else:
        L.append("SAP (read-only): no PO found for this document (searched the GRN reference, inbound delivery, "
                 "PO reference and the printed PO number).")
    if sap["grn_posted"]:
        L.append(f"GRN posted: {', '.join(sap['grn'])} - invoice quantities compared with the GRN.")
    else:
        L.append("GRN not posted yet - compared with the PO and the inbound delivery.")
    L.append("")
    L.append("| # | Part no | Description | Invoice qty | Source (page/line) | SAP material | PO item | PO qty "
             "| Inbound qty | GRN qty | Result |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for ln, r in zip(doc["lines"], sap["lines"]):
        grn = _q(r.get("grn_qty")) if r.get("grn_posted") else "not posted"
        L.append("| " + " | ".join(_cell(x) for x in (
            r["item"], r["part"], r["description"], _q(r["qty"]) + (f" {r['uom']}" if r.get("uom") else ""),
            _src(ln["part_no"], ln["qty"]), r.get("sap_material"), r.get("po_item"), _q(r.get("po_qty")),
            _q(r.get("inbound_qty")), grn if r.get("po") else "-", r["status"])) + " |")
    L.append("")
    counts = {s: sum(1 for r in sap["lines"] if r["status"] == s) for s in STATUSES}
    L.append(f"Summary: {len(sap['lines'])} line(s) - " + ", ".join(f"{n} {s}" for s, n in counts.items()) + ".")
    for r in sap["lines"]:
        if r["status"] != "match":
            L.append(f"- Line {r['item']} ({r['part']}): {r['status']} - {r['detail']}")
    if sap["po_items_not_invoiced"]:
        L.append("PO items on the inbound delivery / GRN but not on the document: " +
                 ", ".join(f"PO {i['po']} item {i['item']} ({i['material']})" for i in sap["po_items_not_invoiced"]))
    s = sap.get("serials")
    if s:
        if "note" in s:
            total = sum(r["qty"] for r in sap["lines"])
            L.append(f"Serials: {s['printed']} printed on the document"
                     + (f" (= total quantity {total:g})" if abs(s["printed"] - total) < 1e-9 else "")
                     + f"; {s['note']}.")
        else:
            L.append(f"Serials: {s['printed']} printed, {s['in_grn']} in the GRN; "
                     f"{len(s['missing_in_grn'])} printed but not in the GRN (serial missing), "
                     f"{len(s['extra_in_grn'])} in the GRN but not printed (extra serial).")
            for label, key in (("serial missing", "missing_in_grn"), ("extra serial", "extra_in_grn")):
                if s[key]:
                    L.append(f"- {label}: " + ", ".join(s[key][:30]) + (" ..." if len(s[key]) > 30 else ""))
    review = list(doc["review"]) + list(sap["review"])
    for ln, r in zip(doc["lines"], sap["lines"]):
        review += [f"line {r['item']}: {x}" for x in r["review"]]
    L.append("")
    if review:
        L.append("Needs review:")
        L += [f"- {x}" for x in dict.fromkeys(review)]
    else:
        L.append("Needs review: nothing - every value was found on the cited page/line.")
    L.append("")
    L.append("Nothing was written to SAP and nothing was sent.")
    return "\n".join(L)


def _check_one(doc_id, email):
    try:
        meta, raw = wd.load(doc_id, email)
        doc = wd.analyse(raw, meta["file"])
    except wd.DocError as exc:
        raise ToolError(f"{exc}. Tell the user exactly this.")
    try:
        sap = ws.check(doc)
    except Exception:
        logger.exception("[DocCheck] SAP lookup failed for %s", meta["doc_id"])
        raise ToolError("SAP could not be queried right now. Tell the user to try again later.")
    counts = {s: sum(1 for r in sap["lines"] if r["status"] == s) for s in STATUSES}
    logger.info("[DocCheck] %s by %s: lines=%d %s pos=%s grn=%s review=%d", meta["doc_id"], email,
                len(sap["lines"]), counts, [p["po"] for p in sap["pos"]], sap["grn_posted"],
                len(doc["review"]) + len(sap["review"]))
    return meta["file"], reply_text(doc, sap), counts


@tool("document_check",
      "Check the supplier invoice(s) / delivery challan(s) the user uploaded in this chat against SAP (read-only): "
      "header, lines, PO, inbound delivery, GRN, serials. No arguments: the system knows which files were uploaded "
      "(all files of this message, else the user's latest upload). Call it once.",
      {"type": "object", "properties": {}})
def document_check(args, ctx):
    ids = list(ctx.get("uploaded_docs") or [])         # set by code, never by the model
    if not ids:
        last = wd.latest_upload(ctx["email"])
        if not last:
            raise ToolError("no uploaded document found - attach the PDF with the paperclip and ask again. "
                            "Tell the user exactly this.")
        ids = [last]
    done = [_check_one(i, ctx["email"]) for i in ids]
    return {"files": [f for f, _, _ in done], "reply": "\n\n---\n\n".join(r for _, r, _ in done),
            "verbatim_reply": True, "counts": [c for _, _, c in done],
            "how_to_answer": "Send \"reply\" exactly as written (it is the full answer, made by code). "
                             "Add nothing: no extra figures, dates, sources or advice."}
