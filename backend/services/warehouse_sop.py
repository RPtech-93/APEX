"""Warehouse SOP / WMS workflow lookup — read-only. Registered into agent_tools on import.

Knowledge = knowledge/warehouse/passages_*.md, made 2026-10-14 from the three files the
warehouse team sent (originals in knowledge/warehouse/source/, raw extraction in raw/):
    SOP_Warehouse.docx                  Central warehouse SOP (text copied verbatim)
    RPTech-WMS-Workflow-Inbound1.pdf    flowchart, written out as ordered steps
    RPTech-WMS-Workflow-Outbound1.pdf   flowchart, written out as ordered steps
Each "## " heading in a passages file is one passage; its source = file + heading.

Search is plain keyword scoring (BM25) — no model involved, so what comes back is
always the documents' own words. When nothing matches well enough the tool says
so and the agent must answer "Not covered in the SOP/workflow documents".

Known errors in the SOP are flagged in code (CAUTIONS) so a passage that carries
one always comes back with the correction attached.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter

from services.agent_tools import ToolError, tool

KNOWLEDGE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "knowledge", "warehouse")
NOT_COVERED = "Not covered in the SOP/workflow documents"
CENTRAL_NOTE = "The SOP (SOP_Warehouse.docx) covers the Central warehouse only."
SOP_SCOPE = ("SOP_Warehouse.docx covers the Central warehouse only; other warehouses may work differently. "
             "The two WMS flowcharts describe the process at warehouses that run WMS.")
TOP_K = 5
MIN_SCORE = 4.0          # below this the best passage is treated as "no match"
REL_CUTOFF = 0.45        # also return passages scoring >= 45% of the best one

# Passage heading (prefix) -> correction that must travel with it.
CAUTIONS = {
    "6.1. Inventory Management KPIs":
        "The SOP's Inventory Accuracy formula is wrong: [(System - Physical) / System] x 100 gives the "
        "ERROR % (how far system and physical stock differ), not the accuracy. Correct formula: "
        "Inventory Accuracy (%) = 100 - (|System Inventory - Physical Inventory| / System Inventory) x 100. "
        "Example: system 1,000, physical 990 -> error 1%, accuracy 99%. Always give the correct formula "
        "and say that it differs from the SOP.",
    "6.2. Order Processing & Fulfillment KPIs":
        "The SOP writes Order Cycle Time as (Time Order Received - Time Order Dispatched), which is "
        "negative; the intended measure is Time Order Dispatched - Time Order Received.",
}

_STOP = set("""a an the and or of to in on at for from by with is are was were be been do does did done
what when where which who whom why how this that these those it its as if then than there here
i we you they he she our your their my me us them can could should would will shall may might must
about into over under after before during per any all each every some no not yes only also just
happen happens happening get gets got tell explain please process procedure step steps warehouse""".split())

# Words people use -> words the documents use (added to the query, never to passages).
_SYNONYMS = {
    "short": ["shortage"], "shortfall": ["shortage"], "missing": ["shortage", "found"],
    "damaged": ["damage"], "broken": ["damage", "defective"],
    "return": ["returns", "rma", "reverse", "migo-return"], "returned": ["returns", "rma", "reverse"],
    "packer": ["packing", "carton"], "pack": ["packing"], "packed": ["packing"],
    "picker": ["picking", "pickers"], "pick": ["picking"],
    "monthend": ["month-end"], "month": ["month-end"],
    "dock-to-stock": ["dock-to-stock", "put-away"], "dock": ["dock-to-stock"],
    "receipt": ["grn", "receiving"], "receive": ["receiving", "received"], "received": ["receiving"],
    "inbound": ["inbound", "receiving"], "outbound": ["outbound", "dispatch"],
    "dispatch": ["dispatched", "dispatch"], "shipped": ["dispatch"],
    "accuracy": ["accuracy"], "stock-take": ["cycle", "audits"], "count": ["counting", "cycle"],
    "target": ["target"], "kpi": ["kpis", "target"],
    "do": [], "delivery": ["do", "delivery"],
    "putaway": ["putaway", "put-away", "putway"], "put-away": ["putaway", "putway"],
    "insurance": ["m2m", "insurance"], "qr": ["qr"], "barcode": ["barcode", "qr"],
    "eway": ["ewaybill"], "e-way": ["ewaybill"], "einvoice": ["einvoice"], "e-invoice": ["einvoice"],
    "awb": ["docket"], "lr": ["docket"], "tracking": ["docket", "tracking", "pod"],
    "international": ["international"], "import": ["international"], "domestic": ["domestic"],
}


def _stem(w):
    for suf in ("ing", "ies", "es", "ed", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def _tokens(text):
    words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text.lower())
    out = []
    for w in words:
        parts = [w] + (w.split("-") if "-" in w else [])
        for p in parts:
            if p and p not in _STOP:
                out.append(_stem(p))
    return out


def _load():
    passages = []
    for fname in sorted(os.listdir(KNOWLEDGE_DIR)):
        if not (fname.startswith("passages_") and fname.endswith(".md")):
            continue
        with open(os.path.join(KNOWLEDGE_DIR, fname), encoding="utf-8") as f:
            text = re.sub(r"<!--.*?-->", "", f.read(), flags=re.DOTALL)
        source = re.search(r"^# (.+)$", text, re.MULTILINE).group(1).strip()
        for block in re.split(r"^## ", text, flags=re.MULTILINE)[1:]:
            heading, _, body = block.partition("\n")
            heading, body = heading.strip(), body.strip()
            passages.append({"source": source, "section": heading, "text": body,
                             "tokens": _tokens(heading + " " + heading + " " + body)})
    if not passages:
        raise RuntimeError(f"no SOP passages found in {KNOWLEDGE_DIR}")
    return passages


_PASSAGES = None
_IDF = None
_AVG_LEN = 1.0


def passages():
    global _PASSAGES, _IDF, _AVG_LEN
    if _PASSAGES is None:
        ps = _load()
        n = len(ps)
        df = Counter(t for p in ps for t in set(p["tokens"]))
        _IDF = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        _AVG_LEN = sum(len(p["tokens"]) for p in ps) / n
        _PASSAGES = ps
    return _PASSAGES


def search(question, k=TOP_K):
    """[(score, passage)] best first; empty when nothing passes MIN_SCORE."""
    ps = passages()
    q = _tokens(question)
    extra = []
    for w in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", question.lower()):
        extra += [_stem(s) for s in _SYNONYMS.get(w, []) + _SYNONYMS.get(_stem(w), [])]
    terms = list(dict.fromkeys(q + extra))
    if not terms:
        return []
    k1, b = 1.5, 0.75
    scored = []
    for p in ps:
        tf = Counter(p["tokens"])
        s = 0.0
        for t in terms:
            if tf[t]:
                s += _IDF.get(t, 0) * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(p["tokens"]) / _AVG_LEN))
        if s > 0:
            scored.append((round(s, 2), p))
    scored.sort(key=lambda x: -x[0])
    if not scored or scored[0][0] < MIN_SCORE:
        return []
    top = scored[0][0]
    return [x for x in scored if x[0] >= top * REL_CUTOFF][:k]


def _caution(section):
    return next((c for h, c in CAUTIONS.items() if section.startswith(h)), None)


@tool("warehouse_sop_lookup",
      "Search the warehouse SOP (Central warehouse) and the WMS inbound/outbound workflow flowcharts. "
      "Returns the matching passages word for word, each with its source (file + section/step). "
      "Use it for EVERY question about warehouse process, steps, rules, timings or KPI targets. "
      "Ask one focused question per call; call again with other words if the first result does not answer it.",
      {"type": "object", "properties": {
          "question": {"type": "string", "description": "The process question, e.g. 'what happens if goods are short on a domestic inbound'"}},
       "required": ["question"]},
      refusal_phrase=NOT_COVERED)
def warehouse_sop_lookup(args, ctx):
    question = str(args.get("question") or "").strip()
    if not question:
        raise ToolError("give the question to look up")
    hits = search(question[:500])
    if not hits:
        return {"found": False, "scope": SOP_SCOPE,
                "instruction": f"Nothing in the documents matches. Answer exactly: \"{NOT_COVERED}.\" "
                               "Do not guess or use general knowledge. You may try ONE more lookup with "
                               "different words first."}
    out = []
    for score, p in hits:
        item = {"source": f"{p['source']} — {p['section']}", "text": p["text"], "match_score": score}
        c = _caution(p["section"])
        if c:
            item["caution"] = c
        out.append(item)
    return {"found": True, "scope": SOP_SCOPE, "passages": out,
            "sources": [i["source"] for i in out],
            "source_notes": {"SOP_Warehouse.docx": CENTRAL_NOTE},
            "strict_terms": True,
            "instruction": "Answer ONLY from these passages and cite each source you use. If they do not "
                           f"actually answer the question, say \"{NOT_COVERED}.\" Pass on any caution."}
