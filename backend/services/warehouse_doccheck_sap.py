"""Document check — SAP side (read-only via services/hana_readonly.py) and the per-line result.

How the document is tied to SAP, strongest first (checked on HANA 2026-10-15):
    1. GRN        MATDOC.XBLNR = supplier invoice no (BWART 101/102, RECORD_TYPE 'MDOC')
    2. inbound    LIKP.LIFEX = supplier invoice no (VBTYP '7') -> LIPS.VGBEL/VGPOS = PO item
    3. PO ref     EKKO.IHREZ = invoice no cut to 12 characters
    4. printed PO the PO number on the document (cleaned to 10 digits)
A PO is only trusted when its supplier's GSTIN (LFA1.STCD3) equals the document's seller GSTIN.
Plant = the PO item's plant (any plant). Serials: SER03 (GRN line) -> OBJK.SERNR; inbound
deliveries carry no serials in SAP, so serials are compared only after the GRN is posted.
All quantities / differences are computed here.
"""
from __future__ import annotations

import re

from services import hana_readonly

S = "SAPABAP1"


def _in(n):
    return ",".join("?" * n)


def _norm(s):
    return re.sub(r"[\s\-_/.]", "", str(s or "")).upper()


def _num(v):
    return float(v or 0)


def find_pos(q, inv_no, printed_po):
    """-> ([{"po", "how"}], inbound rows, grn rows)."""
    found, inbound, grn = [], [], []
    if inv_no:
        grn = q(f"SELECT MBLNR, MJAHR, ZEILE, BWART, EBELN, EBELP, MATNR, WERKS, MENGE, MEINS, BUDAT, XBLNR "
                f"FROM {S}.MATDOC WHERE MANDT='900' AND RECORD_TYPE='MDOC' AND CANCELLED<>'X' "
                f"AND BWART IN ('101','102') AND XBLNR=? AND EBELN<>''", [inv_no[:16]])
        found += [{"po": po, "how": "GRN reference (MATDOC.XBLNR) = invoice no"}
                  for po in sorted({r["EBELN"] for r in grn})]
        inbound = q(f"SELECT k.VBELN, k.ERDAT, p.POSNR, p.VGBEL, p.VGPOS, p.MATNR, p.LFIMG, p.VRKME, p.WERKS "
                    f"FROM {S}.LIKP k JOIN {S}.LIPS p ON p.MANDT=k.MANDT AND p.VBELN=k.VBELN "
                    f"WHERE k.MANDT='900' AND k.VBTYP='7' AND k.LIFEX=?", [inv_no[:35]])
        found += [{"po": po, "how": f"inbound delivery {', '.join(sorted({r['VBELN'] for r in inbound if r['VGBEL'] == po}))} "
                                    "(LIKP.LIFEX = invoice no)"}
                  for po in sorted({r["VGBEL"] for r in inbound if r["VGBEL"]}) if po not in {f["po"] for f in found}]
        if not found and len(inv_no) >= 8:
            for r in q(f"SELECT EBELN FROM {S}.EKKO WHERE MANDT='900' AND IHREZ=?", [inv_no[:12]]):
                found.append({"po": r["EBELN"], "how": "PO 'your reference' (EKKO.IHREZ) = invoice no"})
    if printed_po and printed_po not in {f["po"] for f in found}:
        found.append({"po": printed_po, "how": "PO number printed on the document"})
    return found, inbound, grn


def po_data(q, pos):
    if not pos:
        return {}, {}
    head = {r["EBELN"]: r for r in q(
        f"SELECT k.EBELN, k.BSART, k.BEDAT, k.LIFNR, l.STCD3 FROM {S}.EKKO k "
        f"LEFT JOIN {S}.LFA1 l ON l.MANDT=k.MANDT AND l.LIFNR=k.LIFNR WHERE k.MANDT='900' AND k.EBELN IN ({_in(len(pos))})",
        pos)}
    items = q(f"SELECT p.EBELN, p.EBELP, p.MATNR, m.MFRPN, p.TXZ01, p.WERKS, p.LGORT, p.MENGE, p.MEINS, p.LOEKZ, p.ELIKZ "
              f"FROM {S}.EKPO p LEFT JOIN {S}.MARA m ON m.MANDT=p.MANDT AND m.MATNR=p.MATNR "
              f"WHERE p.MANDT='900' AND p.EBELN IN ({_in(len(pos))}) ORDER BY p.EBELN, p.EBELP", pos)
    return head, items


def received_on_items(q, keys):
    """Net GRN qty (101 - 102) per PO item, all references. keys = [(ebeln, ebelp)]."""
    if not keys:
        return {}
    pos = sorted({k[0] for k in keys})
    rows = q(f"SELECT EBELN, EBELP, SUM(CASE WHEN BWART='101' THEN MENGE ELSE -MENGE END) QTY FROM {S}.MATDOC "
             f"WHERE MANDT='900' AND RECORD_TYPE='MDOC' AND CANCELLED<>'X' AND BWART IN ('101','102') "
             f"AND EBELN IN ({_in(len(pos))}) GROUP BY EBELN, EBELP", pos)
    return {(r["EBELN"], r["EBELP"]): _num(r["QTY"]) for r in rows}


def grn_serials(q, grn_rows):
    """{(ebeln, ebelp): set(serials)} for the 101 lines of this invoice's GRN."""
    out = {}
    for r in grn_rows:
        if r["BWART"] != "101":
            continue
        sers = q(f"SELECT o.SERNR FROM {S}.SER03 s JOIN {S}.OBJK o ON o.MANDT=s.MANDT AND o.OBKNR=s.OBKNR "
                 f"WHERE s.MANDT='900' AND s.MBLNR=? AND s.MJAHR=? AND s.ZEILE=?", [r["MBLNR"], r["MJAHR"], r["ZEILE"]])
        out.setdefault((r["EBELN"], r["EBELP"]), set()).update(_norm(s["SERNR"]) for s in sers)
    return out


def part_matches(part, item):
    """Printed part no vs PO item: SAP material, manufacturer part no, or material with a prefix ('R-13DN...')."""
    p = _norm(part)
    if not p:
        return False
    matnr, mfr = _norm(item["MATNR"]), _norm(item.get("MFRPN"))
    raw = str(item["MATNR"] or "").upper()
    return p in (matnr, mfr) or bool(re.fullmatch(r"[A-Z]{1,3}-" + re.escape(p), raw.replace(" ", "")))


def check(doc, q=None):
    """doc = warehouse_doccheck.analyse() output -> SAP result with one entry per document line."""
    if q is None:
        with hana_readonly.session() as q2:
            return check(doc, q2)
    h = doc["header"]
    inv_no, seller = h["invoice_no"]["value"], _norm(h["supplier_gstin"]["value"])
    cands, inbound, grn = find_pos(q, inv_no, h["po_no"].get("clean"))
    head, items = po_data(q, [c["po"] for c in cands])
    review, pos_used, rejected = [], [], []
    for c in cands:
        hd = head.get(c["po"])
        if not hd:
            rejected.append({**c, "why": "PO does not exist in SAP"})
            continue
        if seller and _norm(hd["STCD3"]) != seller:
            rejected.append({**c, "why": f"PO supplier GSTIN is {hd['STCD3'] or 'empty'}, not the document's {h['supplier_gstin']['value']}"})
            continue
        pos_used.append({**c, "date": hd["BEDAT"], "type": hd["BSART"]})
    printed = h["po_no"].get("clean")
    linked = [p["po"] for p in pos_used if p["how"] != "PO number printed on the document"]
    if printed and linked and printed not in linked:
        why = next((r["why"] for r in rejected if r["po"] == printed), None)
        review.append(f"PO on the document ({printed}) is not the PO SAP links to this invoice "
                      f"({', '.join(linked)})" + (f": {why}" if why else ""))
        pos_used = [p for p in pos_used if p["po"] != printed]
    elif printed and not linked and any(r["po"] == printed for r in rejected):
        review.append(f"PO on the document ({printed}): " + next(r["why"] for r in rejected if r["po"] == printed))

    use = {p["po"] for p in pos_used}
    po_items = [i for i in items if i["EBELN"] in use and not i["LOEKZ"]]
    got_all = received_on_items(q, [(i["EBELN"], i["EBELP"]) for i in po_items])
    grn_inv = {}
    for r in grn:
        k = (r["EBELN"], r["EBELP"])
        grn_inv[k] = grn_inv.get(k, 0) + (_num(r["MENGE"]) if r["BWART"] == "101" else -_num(r["MENGE"]))
    inb = {}
    for r in inbound:
        k = (r["VGBEL"], r["VGPOS"][-5:])
        inb[k] = inb.get(k, 0) + _num(r["LFIMG"])
    sers = grn_serials(q, grn) if (grn and doc.get("serials")) else {}
    doc_serials = {_norm(s) for s in doc.get("serials") or []}

    results, used_items = [], set()
    for ln in doc["lines"]:
        part, qty = ln["part_no"]["value"], ln["qty"]["number"] or 0
        cand = [i for i in po_items if part_matches(part, i) and (i["EBELN"], i["EBELP"]) not in used_items]
        row = {"item": ln["item_no"]["value"], "part": part, "description": ln["description"]["value"], "qty": qty,
               "uom": ln["uom"]["value"], "source": ln["qty"]["source"], "review": list(ln.get("review") or [])}
        if not cand:
            row.update(status="not on PO", detail="no item of the SAP PO has this part number")
            results.append(row)
            continue
        it = sorted(cand, key=lambda i: abs(_num(i["MENGE"]) - qty))[0]
        k = (it["EBELN"], it["EBELP"])
        used_items.add(k)
        ordered, got = _num(it["MENGE"]), got_all.get(k, 0.0)
        row.update(po=it["EBELN"], po_item=it["EBELP"].lstrip("0"), sap_material=it["MATNR"], plant=it["WERKS"],
                   sloc=it["LGORT"], po_qty=ordered, po_uom=it["MEINS"], inbound_qty=inb.get(k), grn_qty=grn_inv.get(k))
        if ln["uom"]["value"] and it["MEINS"] and _norm(ln["uom"]["value"]) not in (_norm(it["MEINS"]), "PCS", "NOS", "PC") \
                and _norm(it["MEINS"]) != _norm(ln["uom"]["value"]):
            row["review"].append(f"unit on document '{ln['uom']['value']}' vs PO unit '{it['MEINS']}' - not converted")
        if k in grn_inv:                                       # GRN posted for this invoice
            rec = grn_inv[k]
            diff = rec - qty
            row["status"] = "match" if abs(diff) < 1e-9 else ("short" if diff < 0 else "excess")
            row["detail"] = (f"GRN qty {rec:g} = invoice qty" if row["status"] == "match" else
                             f"GRN qty {rec:g} vs invoice qty {qty:g} ({'short' if diff < 0 else 'excess'} by {abs(diff):g})")
            row["grn_posted"] = True
        else:                                                  # compare with PO + inbound delivery
            row["grn_posted"] = False
            open_before = ordered - got
            if qty > open_before + 1e-9:
                row["status"], row["detail"] = "excess", (f"invoice qty {qty:g} is more than the open PO qty "
                                                          f"{open_before:g} (ordered {ordered:g}, already received {got:g})")
            else:
                row["status"] = "match"
                row["detail"] = f"invoice qty {qty:g} within open PO qty {open_before:g} (ordered {ordered:g})"
                if open_before - qty > 1e-9:
                    row["detail"] += f"; {open_before - qty:g} still open on the PO after this"
            if k in inb and abs(inb[k] - qty) > 1e-9:
                if row["status"] == "match":           # "more than the PO" stays the stronger result
                    row["status"] = "short" if inb[k] < qty else "excess"
                row["detail"] += f"; inbound delivery qty {inb[k]:g} differs from invoice qty {qty:g}"
        results.append(row)

    unmatched_items = [i for i in po_items if (i["EBELN"], i["EBELP"]) not in used_items
                       and ((i["EBELN"], i["EBELP"]) in inb or (i["EBELN"], i["EBELP"]) in grn_inv)]
    serial_result = None
    if doc_serials:
        if grn:
            in_sap = set().union(*sers.values()) if sers else set()
            serial_result = {"printed": len(doc_serials), "in_grn": len(in_sap),
                             "missing_in_grn": sorted(doc_serials - in_sap), "extra_in_grn": sorted(in_sap - doc_serials)}
            for r in results:
                k = (r.get("po"), (r.get("po_item") or "").zfill(5))
                if k in sers:
                    r["serials_in_grn"] = len(sers[k])
        else:
            serial_result = {"printed": len(doc_serials), "note": "serials can be compared once the GRN is posted "
                                                                  "(inbound deliveries carry no serials in SAP)"}
    return {"pos": pos_used, "rejected": rejected, "inbound": sorted({r["VBELN"] for r in inbound}),
            "grn": sorted({f"{r['MBLNR']}/{r['MJAHR']}" for r in grn}), "grn_posted": bool(grn),
            "lines": results, "po_items_not_invoiced": [{"po": i["EBELN"], "item": i["EBELP"].lstrip("0"),
                                                         "material": i["MATNR"]} for i in unmatched_items],
            "serials": serial_result, "review": review}
