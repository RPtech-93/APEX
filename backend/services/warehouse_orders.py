"""Warehouse Agent tool: order_status — where is a DO / invoice in SAP? Read-only.

Uses exactly the same code as GET /api/wh/order-status (services/wh_dispatch.order_status);
no SAP query of its own. The timeline lines and the meaning of the stuck step are written
here, by code, so the model only has to copy them (dates exactly as SAP has them).
"""
from __future__ import annotations

import logging
import re

from services import wh_dispatch
from services.agent_tools import ToolError, tool

logger = logging.getLogger("apex.warehouse_orders")

NOT_FOUND = "I could not find this document in SAP"
NOT_IN_SAP = "not in SAP"

LABELS = {
    "do_created": "DO created", "pgi": "PGI", "invoice": "Invoice", "e_invoice_irn": "E-invoice (IRN)",
    "e_way_bill": "E-way bill", "transporter": "Transporter", "docket": "Docket / AWB", "dispatched": "Dispatched",
}

# What it means when a step is the first one missing (simple words, no guessing beyond SAP).
MEANING = {
    "do_created": "No DO exists in SAP for this document yet.",
    "pgi": "The DO is created, but PGI is not posted in SAP yet, so the goods have not been issued from stock "
           "in SAP and no invoice can be made.",
    "invoice": "PGI is posted, but there is no (active) invoice for this DO in SAP yet.",
    "e_invoice_irn": "The invoice exists, but SAP has no e-invoice IRN for it yet (not generated, or not saved "
                     "back to SAP).",
    "e_way_bill": "The invoice has its IRN, but no e-way bill is recorded in SAP. Many e-way bills are made on "
                  "the portal / eShipz and are not in SAP, so check there before chasing.",
    "transporter": "No transporter is recorded in SAP for this shipment.",
    "docket": "No docket / AWB number is recorded in SAP for this shipment.",
    None: "Every step that SAP records is done. Whether the goods have physically left is not available in "
          "SAP (WMS).",
}


# Hinglish / Hindi question -> the Hinglish line is added (by code). Decided from the user's own words:
# Devanagari script, one clearly Hinglish word, or two weaker ones (a name like "Kab Logistics" alone is not enough).
# English questions never get it.
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_STRONG = re.compile(r"\b(kahan|kahaan|kidhar|atka|atki|atak|attka|kyun|batao|bataiye|aayega|ayega|pahuncha|"
                     r"pahunchi|nahi|nahin|hai|hain|gaya|gayi|hua|hui)\b", re.IGNORECASE)
_WEAK = re.compile(r"\b(kab|kya|kyu|kaha|kaisa|kaise|gya|nai|bata|kitna|kitne|abhi|aaya|bheja|bhej|raha|rahi|wala|"
                   r"wali|mein|mera|meri|hamara|bhai|ji|kar|karo|dekho|ka|ki|ke)\b", re.IGNORECASE)


def is_hinglish(text: str) -> bool:
    text = text or ""
    return bool(_DEVANAGARI.search(text) or _STRONG.search(text) or len(_WEAK.findall(text)) >= 2)


def _line(step):
    s, name = step["step"], LABELS[step["step"]]
    if s == "dispatched":
        return f"{name}: {wh_dispatch.DISPATCH_NOTE}"
    if not step["done"]:
        return f"{name}: {NOT_IN_SAP}"
    if s == "do_created":
        return f"{name}: {step['date']}" + (f" {step['time'][:5]}" if step.get("time") else "") + f" (DO {step['doc']})"
    if s == "pgi":
        return f"{name}: {step['date']}"
    if s == "invoice":
        odn = f", ODN {step['odn']}" if step.get("odn") and step["odn"] != step["doc"] else ""
        return f"{name}: {step['doc']}{odn}, dated {step['date']}"
    if s == "e_invoice_irn":
        return f"{name}: yes, {step['date'] or 'date ' + NOT_IN_SAP}"
    if s == "e_way_bill":
        vu = step.get("valid_until")
        valid = f"valid until {vu[:10]} {vu[11:16]}" if vu else f"valid-until {NOT_IN_SAP}"
        return f"{name}: {step['doc']}, dated {step['date'] or NOT_IN_SAP}, {valid}"
    if s == "transporter":
        return f"{name}: {step['name']}"
    if s == "docket":
        return f"{name}: {step['doc']}"
    return f"{name}: {NOT_IN_SAP}"


def present(res: dict, hinglish: bool = False) -> dict:
    """API JSON -> what the model sees: ordered timeline lines + stuck step in simple words.
    hinglish: the user asked in Hinglish/Hindi -> the reply starts with one Hinglish line (made here, by code)."""
    stuck = res["stuck_at"]
    out = {
        "found": True, "doc": res["doc"], "doc_type": res["doc_type"], "plant": res.get("plant"),
        "timeline": [_line(s) for s in res["timeline"]],
        "stuck_at": LABELS[stuck] if stuck else "nothing missing in SAP",
        "stuck_meaning": MEANING[stuck],
        "dispatched": wh_dispatch.DISPATCH_NOTE,
        "notes": res.get("notes", []),
    }
    pgi = next(s for s in res["timeline"] if s["step"] == "pgi")
    do = next(s for s in res["timeline"] if s["step"] == "do_created")
    if pgi["done"] and do["done"] and pgi["date"] < do["date"]:
        out["back_dated"] = (f"PGI date {pgi['date']} is earlier than the DO date {do['date']}: "
                             "the PGI was back-dated in SAP.")
    out["reply"] = reply_text(out)
    if hinglish:
        line = (f"Yeh {out['stuck_at']} step par atka hai." if stuck
                else "SAP mein koi step missing nahi hai; dispatch ki jaankari SAP mein nahi hai (WMS).")
        out["reply"] = line + "\n\n" + out["reply"]
    out["verbatim_reply"] = True
    out["how_to_answer"] = ("Send \"reply\" exactly as written (the whole answer, made by code). Add nothing: "
                            "no sources, no extra lines in any language, no guesses about dispatch, no extra "
                            "dates or numbers.")
    return out


def reply_text(p: dict) -> str:
    """The whole answer, built by code from the tool result (the model copies it)."""
    kind = "DO" if p["doc_type"] == "delivery" else ("ODN" if not p["doc"].isdigit() else "Invoice")
    stuck = (f"Stuck at: {p['stuck_at']}" if p["stuck_at"] != "nothing missing in SAP"
             else "Stuck at: nothing missing in SAP")
    lines = [f"{kind} {p['doc']} - status in SAP:", ""] + [f"- {t}" for t in p["timeline"]]
    lines += ["", stuck, p["stuck_meaning"]]
    if p.get("back_dated"):
        lines += ["", p["back_dated"]]
    notes = [n for n in p.get("notes", []) if "back-dated" not in n]
    if notes:
        lines += ["", "Notes:"] + [f"- {n}" for n in notes]
    return "\n".join(lines)


@tool("order_status",
      "Where a delivery (DO), invoice or ODN is in SAP: timeline (DO created, PGI, invoice, e-invoice IRN, "
      "e-way bill, transporter, docket, dispatched) and the first missing step. Read-only. Pass the number "
      "exactly as the user wrote it.",
      {"type": "object", "properties": {
          "doc": {"type": "string", "description": "DO number, invoice number or ODN, e.g. 8003916978 or S2701728404"}},
       "required": ["doc"]},
      refusal_phrase=NOT_FOUND)
def order_status(args, ctx):
    raw = str(args.get("doc") or "")
    try:
        doc = wh_dispatch.normalize_doc(raw)
    except wh_dispatch.BadInput:
        logger.warning("[Orders] refused input from %s: %r", ctx.get("email"), raw[:40])
        raise ToolError("refused: this is not a valid DO, invoice or ODN number (letters and digits only, "
                        "max 16). Tell the user it was refused and do not look anything up.")
    try:
        res = wh_dispatch.order_status(doc)
    except wh_dispatch.NotFound:
        return {"found": False, "doc": doc, "answer": f"{NOT_FOUND} ({doc}).",
                "how_to_answer": f"Say exactly: \"{NOT_FOUND} ({doc}).\" Nothing else about this number."}
    return present(res, hinglish=is_hinglish(ctx.get("prompt")))
