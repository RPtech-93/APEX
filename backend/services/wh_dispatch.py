"""Dispatch timeline and daily warehouse briefing from SAP HANA — read-only, no AI.

Used by the n8n data APIs (blueprints/wh_api.py). All numbers are computed here.
No customer fields are selected (no KUNNR / names / GSTIN / addresses).

Where each step lives (checked on HANA 2026-10-14/15, client 900):
    DO created     LIKP.ERDAT/ERZET (VBTYP 'J' = outbound delivery), plant = LIPS.WERKS
    PGI            LIKP.WADAT_IST (WBSTK 'C')
    Invoice        VBRP.VGBEL = delivery -> VBRK (VBTYP 'M', FKSTO '' = not cancelled); XBLNR = ODN
    E-invoice IRN  EDOCUMENT.SOURCE_KEY = invoice -> EDOINEINV by EDOC_GUID (INV_REG_NUM, ACK_DATE)
    E-way bill     /INCASP/EWB_HDR.VBELN = invoice (STATUS 'G'), valid-until from /INCASP/EWB.EVDATE/EVTIME
                   (filled only once Part B is done). EDOINEINV.EWBNO is '000000000000' when empty and has
                   had no new e-way bills since 2026-04, so it is only a fallback.
    Transporter    EWB_HDR.TRANSPORTER_NAME | VTTP/VTTK.TDLNR -> LFA1.NAME1 | EDOINEINV.EWB_TRANS_NAME |
                   ZSD_ESHIP.VENDOR (eShip courier id, no name in SAP)
    Docket / AWB   ZSD_ESHIP.DOCKET (VBELN_VL holds the INVOICE, not the delivery) | VTTK.SIGNI |
                   EWB_HDR.TRANS_DOC_NO | EDOINEINV.TRANS_DOC_NO | LIKP.BOLNR
    Dispatched     not in SAP (WMS)
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from services import hana_readonly

IST = ZoneInfo("Asia/Kolkata")
S = "SAPABAP1"
EWB_HDR = f'{S}."/INCASP/EWB_HDR"'
EWB = f'{S}."/INCASP/EWB"'
DISPATCH_NOTE = "not available in SAP (WMS)"
STEP_ORDER = ["do_created", "pgi", "invoice", "e_invoice_irn", "e_way_bill", "transporter", "docket"]

# Briefing windows (open for the warehouse team to change)
STUCK_DO_HOURS = 24          # DO without PGI older than this
STUCK_DO_LOOKBACK_DAYS = 30  # older open DOs are counted separately (there are DOs from 2022 never PGI'd)
NO_EWB_LOOKBACK_DAYS = 7     # invoices billed in the last N days ...
NO_EWB_MIN_AGE_HOURS = 2     # ... and at least this old, without a generated e-way bill
NO_EWB_MIN_VALUE = 50000     # ... and gross value (NETWR + MWSBK) above this — UNCONFIRMED (legal e-way threshold)
# The "invoice without e-way bill" list is OFF by default (decision 2026-10-15): most e-way bills are made
# outside SAP, so the list would be mostly false alarms. Turn on with WH_BRIEFING_EWB_CHECK=on in backend/.env.
NO_EWB_OFF_NOTE = ("E-way bill check off: only ~31% of e-way bills are recorded in SAP (rest likely made on the "
                   "portal/eShipz). Waiting for warehouse team confirmation.")


def no_ewb_check_on() -> bool:
    return os.getenv("WH_BRIEFING_EWB_CHECK", "off").strip().lower() in ("on", "1", "true", "yes")
EWB_EXPIRY_HOURS = 24
TOP = 20

_DOC_RE = re.compile(r"^[A-Z0-9]{1,16}$")
_ZERO = {"", "00000000", "000000", "000000000000", "0"}


class NotFound(Exception):
    pass


class BadInput(ValueError):
    pass


def now_ist():
    return datetime.now(IST)


def _blank(v):
    return v is None or str(v).strip() in _ZERO or set(str(v).strip()) == {"0"}


def _s(v):
    return None if _blank(v) else str(v).strip()


def _d(v):
    """'YYYYMMDD' -> 'YYYY-MM-DD' (None when empty)."""
    v = _s(v)
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if v and len(v) == 8 and v.isdigit() else None


def _t(v):
    v = _s(v)
    return f"{v[:2]}:{v[2:4]}:{v[4:6]}" if v and len(v) == 6 and v.isdigit() else None


def _valid_until(evdate, evtime):
    """/INCASP/EWB.EVDATE 'YYYYMMDD' + EVTIME '11:59 PM' -> aware datetime (IST) or None."""
    d = _s(evdate)
    if not d or len(d) != 8 or not d.isdigit():
        return None
    t = (evtime or "").strip().upper()
    for fmt in ("%Y%m%d %I:%M %p", "%Y%m%d %H:%M:%S", "%Y%m%d %H:%M"):
        try:
            return datetime.strptime(f"{d} {t}", fmt).replace(tzinfo=IST)
        except ValueError:
            pass
    return datetime.strptime(d, "%Y%m%d").replace(hour=23, minute=59, tzinfo=IST)


def normalize_doc(doc) -> str:
    s = str(doc or "").strip().upper()
    if not _DOC_RE.match(s):
        raise BadInput("doc must be a delivery or invoice number (letters/digits, max 16)")
    return s.zfill(10) if s.isdigit() and len(s) <= 10 else s


def normalize_plant(plant) -> str:
    s = str(plant or "").strip().upper()
    if not re.match(r"^[A-Z0-9]{4}$", s):
        raise BadInput("plant must be a 4-character plant code, e.g. 2000")
    return s


def _in(n):
    return ",".join("?" * n)


# ── order status ─────────────────────────────────────────────────────────────
def _deliveries(q, dels):
    if not dels:
        return []
    return q(f"SELECT k.VBELN, k.ERDAT, k.ERZET, k.WADAT_IST, k.WBSTK, k.VSTEL, k.LFART, k.BOLNR, "
             f"(SELECT STRING_AGG(WERKS, ',') FROM (SELECT DISTINCT p.WERKS FROM {S}.LIPS p "
             f"  WHERE p.MANDT=k.MANDT AND p.VBELN=k.VBELN)) AS PLANTS "
             f"FROM {S}.LIKP k WHERE k.MANDT='900' AND k.VBTYP='J' AND k.VBELN IN ({_in(len(dels))})", dels)


def _invoices_for_delivery(q, dlv):
    return q(f"SELECT DISTINCT h.VBELN, h.FKDAT, h.ERDAT, h.ERZET, h.XBLNR, h.FKSTO FROM {S}.VBRP r "
             f"JOIN {S}.VBRK h ON h.MANDT=r.MANDT AND h.VBELN=r.VBELN "
             f"WHERE r.MANDT='900' AND r.VGBEL=? AND h.VBTYP='M' ORDER BY h.ERDAT DESC, h.ERZET DESC", [dlv])


def _find(q, doc):
    """-> ('delivery', delivery_row, invoices) or ('invoice', delivery_row|None, invoices)."""
    d = _deliveries(q, [doc])
    if d:
        return "delivery", d[0], _invoices_for_delivery(q, doc)
    inv = q(f"SELECT VBELN, FKDAT, ERDAT, ERZET, XBLNR, FKSTO, VBTYP FROM {S}.VBRK WHERE MANDT='900' AND VBELN=?", [doc])
    if not inv and not doc.isdigit():      # official document number (ODN), e.g. S2701725921
        inv = q(f"SELECT VBELN, FKDAT, ERDAT, ERZET, XBLNR, FKSTO, VBTYP FROM {S}.VBRK "
                f"WHERE MANDT='900' AND XBLNR=? AND VBTYP='M'", [doc])
    if not inv:
        raise NotFound("no outbound delivery or invoice with this number")
    inv = inv[0]
    if inv["VBTYP"] != "M":
        raise NotFound("this billing document is not an outbound invoice (e.g. a credit note or cancellation)")
    refs = [r["VGBEL"] for r in q(f"SELECT DISTINCT VGBEL FROM {S}.VBRP WHERE MANDT='900' AND VBELN=? AND VGBEL<>''",
                                    [inv["VBELN"]])]
    dels = _deliveries(q, refs)
    return "invoice", (dels[0] if dels else None), [inv]


def _einvoice(q, inv):
    rows = q(f"SELECT d.PROC_STATUS, d.CREATE_DATE, e.INV_REG_NUM, e.ACK_DATE, e.ACK_TIME, e.CANCEL_EDOC_FLAG, "
             f"e.CANC_DATE, e.EWBNO, e.EWB_CREATE_DATE, e.EWB_VALID_END_DATE, e.EWB_VALID_ENDAT, e.EWB_STATUS, "
             f"e.EWB_TRANS_NAME, e.TRANS_DOC_NO "
             f"FROM {S}.EDOCUMENT d LEFT JOIN {S}.EDOINEINV e ON e.MANDT=d.MANDT AND e.EDOC_GUID=d.EDOC_GUID "
             f"WHERE d.MANDT='900' AND d.SOURCE_TYPE='SD_INVOICE' AND d.SOURCE_KEY=?", [inv])
    live = [r for r in rows if _s(r["INV_REG_NUM"]) and not _s(r["CANCEL_EDOC_FLAG"]) and _blank(r["CANC_DATE"])]
    return (live or rows or [None])[0], bool(rows)


def _eway(q, inv):
    rows = q(f"SELECT h.EWB_NO, h.STATUS, h.MARK_AS_DELETE, h.CREATED_TS, h.TRANSPORTER_NAME, h.TRANS_DOC_NO, "
             f"e.EDATE, e.ETIME, e.EVDATE, e.EVTIME, e.EWB_STATUS "
             f"FROM {EWB_HDR} h LEFT JOIN {EWB} e ON e.MANDT=h.MANDT AND e.EWB_NO=h.EWB_NO "
             f"WHERE h.MANDT='900' AND h.VBELN=? ORDER BY h.CREATED_TS DESC, e.EVDATE DESC", [inv])
    good = [r for r in rows if not _blank(r["EWB_NO"]) and r["STATUS"] == "G" and not _s(r["MARK_AS_DELETE"])
            and (r["EWB_STATUS"] or "").upper() != "CANCELLED"]
    return good[0] if good else None, rows


def _eship(q, inv):
    return q(f"SELECT DISTINCT DOCKET, VENDOR FROM {S}.ZSD_ESHIP WHERE MANDT='900' AND VBELN_VL=?", [inv])


def _shipments(q, dlv):
    return q(f"SELECT DISTINCT k.TKNUM, k.SIGNI, k.TDLNR, l.NAME1 AS TRANSPORTER FROM {S}.VTTP p "
             f"JOIN {S}.VTTK k ON k.MANDT=p.MANDT AND k.TKNUM=p.TKNUM "
             f"LEFT JOIN {S}.LFA1 l ON l.MANDT=k.MANDT AND l.LIFNR=k.TDLNR "
             f"WHERE p.MANDT='900' AND p.VBELN=?", [dlv])


def _first(cands):
    for value, source in cands:
        if _s(value):
            return {"value": str(value).strip(), "source": source}
    return None


def order_status(doc, q=None):
    doc = normalize_doc(doc)
    if q is None:
        with hana_readonly.session() as q2:
            return order_status(doc, q2)
    kind, dlv, invoices = _find(q, doc)
    notes = []
    active = [i for i in invoices if not _s(i["FKSTO"])]
    if invoices and not active:
        notes.append("the invoice for this delivery was cancelled and no new invoice exists")
    if len(active) > 1:
        notes.append(f"{len(active)} active invoices reference this delivery; showing the latest")
    inv = active[0] if active else None
    inv_no = inv["VBELN"] if inv else None

    einv, edoc_exists = _einvoice(q, inv_no) if inv_no else (None, False)
    ewb, _ = _eway(q, inv_no) if inv_no else (None, [])
    eship = _eship(q, inv_no) if inv_no else []
    ships = _shipments(q, dlv["VBELN"]) if dlv else []

    steps = {}
    steps["do_created"] = {"done": bool(dlv), "doc": dlv and dlv["VBELN"], "date": dlv and _d(dlv["ERDAT"]),
                           "time": dlv and _t(dlv["ERZET"])}
    if not dlv:
        notes.append("no outbound delivery found for this invoice")
    pgi = bool(dlv and _s(dlv["WADAT_IST"]))
    steps["pgi"] = {"done": pgi, "date": _d(dlv["WADAT_IST"]) if pgi else None}
    if pgi and dlv["WADAT_IST"] < dlv["ERDAT"]:
        notes.append("PGI posting date is earlier than the DO creation date (back-dated posting in SAP)")
    steps["invoice"] = {"done": bool(inv), "doc": inv_no, "odn": inv and _s(inv["XBLNR"]),
                        "date": inv and _d(inv["FKDAT"]), "cancelled_invoices": len(invoices) - len(active)}
    irn = bool(einv and _s(einv["INV_REG_NUM"]) and not _s(einv["CANCEL_EDOC_FLAG"]) and _blank(einv["CANC_DATE"]))
    steps["e_invoice_irn"] = {"done": irn, "date": _d(einv["ACK_DATE"]) if irn else None,
                              "edocument_status": einv and einv["PROC_STATUS"],
                              **({} if edoc_exists or not inv else {"note": "no e-document created for this invoice"})}
    ewb_step = {"done": False, "doc": None, "date": None, "valid_until": None}
    if ewb:
        vu = _valid_until(ewb["EVDATE"], ewb["EVTIME"])
        created = _d(ewb["EDATE"]) or (_d(str(ewb["CREATED_TS"])[:8]) if _s(ewb["CREATED_TS"]) else None)
        ewb_step = {"done": True, "doc": ewb["EWB_NO"].strip(), "date": created, "source": "/INCASP/EWB_HDR",
                    "valid_until": vu.isoformat(timespec="minutes") if vu else None}
        if not vu:
            ewb_step["valid_until_note"] = "not filled in SAP (Part B / vehicle not updated)"
    elif einv and _s(einv["EWBNO"]):
        vu = _valid_until(einv["EWB_VALID_END_DATE"], _t(einv["EWB_VALID_ENDAT"]))
        ewb_step = {"done": True, "doc": einv["EWBNO"].strip(), "date": _d(einv["EWB_CREATE_DATE"]),
                    "source": "EDOINEINV", "valid_until": vu.isoformat(timespec="minutes") if vu else None}
    steps["e_way_bill"] = ewb_step

    eship_vendor = next((r["VENDOR"] for r in eship if _s(r["VENDOR"])), None)
    t = _first([(ewb and ewb["TRANSPORTER_NAME"], "/INCASP/EWB_HDR"),
                (next((s["TRANSPORTER"] for s in ships if _s(s["TRANSPORTER"])), None), "VTTK.TDLNR -> LFA1"),
                (einv and einv["EWB_TRANS_NAME"], "EDOINEINV"),
                (eship_vendor and f"eShip courier id {eship_vendor} (name not in SAP)", "ZSD_ESHIP.VENDOR")])
    steps["transporter"] = {"done": bool(t), "name": t and t["value"], "source": t and t["source"]}
    k = _first([(next((r["DOCKET"] for r in eship if _s(r["DOCKET"])), None), "ZSD_ESHIP"),
                (next((s["SIGNI"] for s in ships if _s(s["SIGNI"])), None), "VTTK.SIGNI"),
                (ewb and ewb["TRANS_DOC_NO"], "/INCASP/EWB_HDR"),
                (einv and einv["TRANS_DOC_NO"], "EDOINEINV"),
                (dlv and dlv["BOLNR"], "LIKP.BOLNR")])
    steps["docket"] = {"done": bool(k), "doc": k and k["value"], "source": k and k["source"]}
    stuck = next((s for s in STEP_ORDER if not steps[s]["done"]), None)
    return {
        "doc": doc, "doc_type": kind, "as_of": now_ist().isoformat(timespec="seconds"),
        "plant": (dlv and dlv["PLANTS"]) or None, "shipping_point": dlv and dlv["VSTEL"],
        "timeline": [{"step": s, **steps[s]} for s in STEP_ORDER]
                    + [{"step": "dispatched", "done": None, "note": DISPATCH_NOTE}],
        "stuck_at": stuck,
        "dispatched": DISPATCH_NOTE,
        "notes": notes + ["stuck_at = first missing step; some invoices legitimately need no e-way bill "
                          "(e.g. low value) — check before chasing"],
    }


# ── briefing ─────────────────────────────────────────────────────────────────
def _ymd(d):
    return d.strftime("%Y%m%d")


def _counts(q, plant, day):
    pgi = q(f"SELECT COUNT(DISTINCT k.VBELN) N FROM {S}.LIKP k WHERE k.MANDT='900' AND k.VBTYP='J' AND k.WADAT_IST=? "
            f"AND EXISTS (SELECT 1 FROM {S}.LIPS p WHERE p.MANDT=k.MANDT AND p.VBELN=k.VBELN AND p.WERKS=?)",
            [_ymd(day), plant])[0]["N"]
    inv = q(f"SELECT COUNT(DISTINCT h.VBELN) N FROM {S}.VBRK h WHERE h.MANDT='900' AND h.FKDAT=? AND h.VBTYP='M' "
            f"AND h.FKSTO='' AND EXISTS (SELECT 1 FROM {S}.VBRP r WHERE r.MANDT=h.MANDT AND r.VBELN=h.VBELN AND r.WERKS=?)",
            [_ymd(day), plant])[0]["N"]
    ewb = q(f"SELECT COUNT(DISTINCT h.EWB_NO) N FROM {EWB_HDR} h JOIN {EWB} e ON e.MANDT=h.MANDT AND e.EWB_NO=h.EWB_NO "
            f"WHERE h.MANDT='900' AND h.WERKS=? AND h.STATUS='G' AND h.MARK_AS_DELETE='' "
            f"AND h.EWB_NO NOT IN ('','000000000000') AND h.FKDAT BETWEEN ? AND ? AND e.EDATE=? "
            f"AND e.EWB_STATUS<>'CANCELLED'",
            [plant, _ymd(day - timedelta(days=15)), _ymd(day), _ymd(day)])[0]["N"]
    return {"deliveries_pgi": int(pgi), "invoices": int(inv), "e_way_bills": int(ewb)}


def _stuck_do(q, plant, now):
    cutoff = (now - timedelta(hours=STUCK_DO_HOURS)).strftime("%Y%m%d%H%M%S")
    since = _ymd(now - timedelta(days=STUCK_DO_LOOKBACK_DAYS))
    base = (f"FROM {S}.LIKP k WHERE k.MANDT='900' AND k.VBTYP='J' AND k.WADAT_IST='00000000' "
            f"AND CONCAT(k.ERDAT, k.ERZET) < ? "
            f"AND EXISTS (SELECT 1 FROM {S}.LIPS p WHERE p.MANDT=k.MANDT AND p.VBELN=k.VBELN AND p.WERKS=?)")
    rows = q(f"SELECT TOP {TOP} k.VBELN, k.ERDAT, k.ERZET, k.VSTEL, k.LFART, k.WBSTK {base} AND k.ERDAT>=? "
             f"ORDER BY k.ERDAT, k.ERZET, k.VBELN", [cutoff, plant, since])     # oldest first, stable
    cnt = q(f"SELECT SUM(CASE WHEN k.ERDAT>=? THEN 1 ELSE 0 END) RECENT, SUM(CASE WHEN k.ERDAT<? THEN 1 ELSE 0 END) OLDER "
            f"{base}", [since, since, cutoff, plant])[0]
    items = []
    for r in rows:
        created = datetime.strptime(r["ERDAT"] + r["ERZET"], "%Y%m%d%H%M%S").replace(tzinfo=IST)
        items.append({"delivery": r["VBELN"], "created": created.isoformat(timespec="minutes"),
                      "age_hours": int((now - created).total_seconds() // 3600),
                      "age_days": int((now - created).total_seconds() // 86400), "shipping_point": r["VSTEL"],
                      "delivery_type": r["LFART"], "goods_movement_status": r["WBSTK"]})
    return {"rule": f"delivery created more than {STUCK_DO_HOURS}h ago, no PGI, created in the last "
                    f"{STUCK_DO_LOOKBACK_DAYS} days (oldest first)",
            "total": int(cnt["RECENT"] or 0), "older_than_lookback": int(cnt["OLDER"] or 0), "showing": len(items),
            "items": items}


def _stuck_no_ewb(q, plant, now):
    since = _ymd(now - timedelta(days=NO_EWB_LOOKBACK_DAYS))
    cutoff = (now - timedelta(hours=NO_EWB_MIN_AGE_HOURS)).strftime("%Y%m%d%H%M%S")
    base = (f"FROM {S}.VBRK h WHERE h.MANDT='900' AND h.VBTYP='M' AND h.FKSTO='' AND h.FKDAT>=? "
            f"AND CONCAT(h.ERDAT, h.ERZET) < ? AND (h.NETWR + h.MWSBK) > ? "
            f"AND EXISTS (SELECT 1 FROM {S}.VBRP r WHERE r.MANDT=h.MANDT AND r.VBELN=h.VBELN AND r.WERKS=?) "
            f"AND NOT EXISTS (SELECT 1 FROM {EWB_HDR} w LEFT JOIN {EWB} e ON e.MANDT=w.MANDT AND e.EWB_NO=w.EWB_NO "
            f"  WHERE w.MANDT=h.MANDT AND w.VBELN=h.VBELN AND w.STATUS='G' AND w.MARK_AS_DELETE='' "
            f"  AND w.EWB_NO NOT IN ('','000000000000') AND COALESCE(e.EWB_STATUS,'')<>'CANCELLED') "
            f"AND NOT EXISTS (SELECT 1 FROM {S}.EDOCUMENT d JOIN {S}.EDOINEINV x ON x.MANDT=d.MANDT AND x.EDOC_GUID=d.EDOC_GUID "
            f"  WHERE d.MANDT=h.MANDT AND d.SOURCE_TYPE='SD_INVOICE' AND d.SOURCE_KEY=h.VBELN "
            f"  AND x.EWBNO NOT IN ('','000000000000'))")
    args = [since, cutoff, NO_EWB_MIN_VALUE, plant]
    rows = q(f"SELECT TOP {TOP} h.VBELN, h.FKDAT, h.ERDAT, h.ERZET, h.XBLNR, "
             f"(SELECT MAX(r.VGBEL) FROM {S}.VBRP r WHERE r.MANDT=h.MANDT AND r.VBELN=h.VBELN) AS DLV "
             f"{base} ORDER BY h.ERDAT, h.ERZET", args)
    total = q(f"SELECT COUNT(*) N {base}", args)[0]["N"]
    items = []
    for r in rows:
        created = datetime.strptime(r["ERDAT"] + r["ERZET"], "%Y%m%d%H%M%S").replace(tzinfo=IST)
        items.append({"invoice": r["VBELN"], "odn": _s(r["XBLNR"]), "invoice_date": _d(r["FKDAT"]),
                      "delivery": _s(r["DLV"]), "age_hours": int((now - created).total_seconds() // 3600)})
    return {"rule": f"invoice billed in the last {NO_EWB_LOOKBACK_DAYS} days, older than {NO_EWB_MIN_AGE_HOURS}h, "
                    f"gross value over {NO_EWB_MIN_VALUE} (unconfirmed threshold), not cancelled, no generated "
                    "e-way bill in SAP (oldest first). E-way bills made outside SAP (courier/eShip portal) are not visible.",
            "total": int(total), "showing": len(items), "items": items}


def _expiring_ewb(q, plant, now):
    until = now + timedelta(hours=EWB_EXPIRY_HOURS)
    rows = q(f"SELECT DISTINCT h.VBELN, h.EWB_NO, h.TRANS_DOC_NO, e.EVDATE, e.EVTIME, "
             f"(SELECT MAX(r.VGBEL) FROM {S}.VBRP r WHERE r.MANDT=h.MANDT AND r.VBELN=h.VBELN) AS DLV "
             f"FROM {EWB_HDR} h JOIN {EWB} e ON e.MANDT=h.MANDT AND e.EWB_NO=h.EWB_NO "
             f"WHERE h.MANDT='900' AND h.WERKS=? AND h.STATUS='G' AND h.MARK_AS_DELETE='' "
             f"AND e.EWB_STATUS<>'CANCELLED' AND h.FKDAT>=? AND e.EVDATE BETWEEN ? AND ?",
             [plant, _ymd(now - timedelta(days=30)), _ymd(now), _ymd(until)])
    found = []
    for r in rows:
        vu = _valid_until(r["EVDATE"], r["EVTIME"])
        if vu and now <= vu <= until:
            found.append((vu, r))
    invs = sorted({r["VBELN"] for _, r in found})
    dlvs = sorted({r["DLV"] for _, r in found if _s(r["DLV"])})
    docket_inv = {r["VBELN_VL"] for r in q(f"SELECT DISTINCT VBELN_VL FROM {S}.ZSD_ESHIP WHERE MANDT='900' "
                                             f"AND DOCKET<>'' AND VBELN_VL IN ({_in(len(invs))})", invs)} if invs else set()
    docket_dlv = set()
    if dlvs:
        docket_dlv |= {r["VBELN"] for r in q(f"SELECT DISTINCT p.VBELN FROM {S}.VTTP p JOIN {S}.VTTK k ON k.MANDT=p.MANDT "
                                               f"AND k.TKNUM=p.TKNUM WHERE p.MANDT='900' AND k.SIGNI<>'' "
                                               f"AND p.VBELN IN ({_in(len(dlvs))})", dlvs)}
        docket_dlv |= {r["VBELN"] for r in q(f"SELECT VBELN FROM {S}.LIKP WHERE MANDT='900' AND BOLNR<>'' "
                                               f"AND VBELN IN ({_in(len(dlvs))})", dlvs)}
    items, expiring_total = [], len({r["EWB_NO"] for _, r in found})
    seen = set()
    for vu, r in sorted(found, key=lambda x: (x[0], x[1]["EWB_NO"])):
        if r["EWB_NO"] in seen:
            continue
        seen.add(r["EWB_NO"])
        if r["VBELN"] in docket_inv or (r["DLV"] in docket_dlv) or _s(r["TRANS_DOC_NO"]):
            continue                                   # a docket exists: goods probably handed over
        items.append({"e_way_bill": r["EWB_NO"].strip(), "invoice": r["VBELN"], "delivery": _s(r["DLV"]),
                      "valid_until": vu.isoformat(timespec="minutes"),
                      "hours_left": round((vu - now).total_seconds() / 3600, 1)})
    coverage = q(f"SELECT COUNT(DISTINCT h.EWB_NO) N, COUNT(DISTINCT CASE WHEN e.EVDATE<>'00000000' THEN h.EWB_NO END) V "
                 f"FROM {EWB_HDR} h JOIN {EWB} e ON e.MANDT=h.MANDT AND e.EWB_NO=h.EWB_NO WHERE h.MANDT='900' "
                 f"AND h.WERKS=? AND h.STATUS='G' AND h.FKDAT>=?", [plant, _ymd(now - timedelta(days=7))])[0]
    n, v = int(coverage["N"] or 0), int(coverage["V"] or 0)
    pct = f"{round(100 * v / n)}%" if n else "n/a"
    return {"rule": f"e-way bill valid-until within the next {EWB_EXPIRY_HOURS}h and no docket/AWB in any SAP source "
                    f"(dispatch itself is {DISPATCH_NOTE})",
            "note": f"Only e-way bills with a valid-until date in SAP are checked: {v} of {n} ({pct}) in the last "
                    "7 days (valid-until is filled only after Part B). The rest cannot be checked.",
            "valid_until_coverage_last_7d": {"with_valid_until": v, "e_way_bills": n, "percent": pct},
            "expiring_total": expiring_total, "without_docket": len(items), "showing": min(TOP, len(items)),
            "items": items[:TOP]}


def _low_stock(plant):
    from services import warehouse_data as wd, warehouse_tools as wt
    out = {"source": wd.source()}
    if wd.source() == "fixture":
        out["warning"] = "TEST DATA — made-up rows, not real stock. The stock source is not decided yet."
    try:
        from data.master_data import PURCHASING_GROUPS
        rows, _, failed, _ = wt.low_stock_rows(sorted(PURCHASING_GROUPS), limit=100000)
    except Exception as exc:            # ToolError / DataUnavailable: say it plainly
        return {**out, "error": str(exc), "items": []}
    if wd.source() == "fixture":
        out["note"] = "the test rows use made-up plants, so they are NOT filtered by plant"
    else:
        rows = [r for r in rows if r.get("plant") == plant]
    out.update({"rule": f"stock below {wt.MIN_DAYS} days of average daily sales (last {wd.SALES_DAYS} days)",
                "total": len(rows), "showing": min(TOP, len(rows)), "items": rows[:TOP],
                "brands_failed": len(failed)})
    return out


def briefing(plant, day=None, q=None):
    plant = normalize_plant(plant)
    now = now_ist()
    if day is None:
        day = (now - timedelta(days=1)).date()
    elif isinstance(day, str):
        try:
            day = datetime.strptime(day.strip(), "%Y-%m-%d").date()
        except ValueError:
            raise BadInput("date must be YYYY-MM-DD")
    if day > now.date() or day < now.date() - timedelta(days=400):
        raise BadInput("date must be today or within the last 400 days")
    if q is None:
        with hana_readonly.session() as q2:
            return briefing(plant, day, q2)
    stuck = {"do_without_pgi": _stuck_do(q, plant, now)}
    if no_ewb_check_on():
        stuck["invoice_without_eway"] = _stuck_no_ewb(q, plant, now)
    stuck["eway_expiring_no_docket"] = _expiring_ewb(q, plant, now)
    out = {
        "plant": plant, "date": day.isoformat(), "as_of": now.isoformat(timespec="seconds"),
        "counts": _counts(q, plant, day),
        "stuck_note": "stuck lists are the CURRENT state (as_of), not the state on 'date'",
        "stuck": stuck,
        "low_stock": _low_stock(plant),
        "computed_by": "code (no AI)",
    }
    if not no_ewb_check_on():
        out["eway_check"] = NO_EWB_OFF_NOTE
    out["email_text"] = email_text(out)
    return out


EMAIL_TOP = 5


def _days(n):
    return f"{n} day" if n == 1 else f"{n} days"


def email_text(b) -> str:
    """The Morning Briefing email body, plain text, built only from the briefing JSON (no AI)."""
    c, do = b["counts"], b["stuck"]["do_without_pgi"]
    ex, ls = b["stuck"]["eway_expiring_no_docket"], b["low_stock"]
    lines = ["Good morning,", "",
             f"YESTERDAY ({b['date']}, plant {b['plant']})",
             f"- Deliveries posted (PGI): {c['deliveries_pgi']}",
             f"- Invoices: {c['invoices']}",
             f"- E-way bills in SAP: {c['e_way_bills']}", "",
             f"NEEDS ACTION TODAY - DOs waiting for PGI (top {EMAIL_TOP} oldest of last "
             f"{STUCK_DO_LOOKBACK_DAYS} days, total {do['total']})"]
    lines += [f"- DO {i['delivery']} - waiting {_days(i['age_days'])}" for i in do["items"][:EMAIL_TOP]] or ["- none"]
    lines += ["", f"PLEASE CHECK - e-way bills expiring in 24 hours, no docket in SAP (top {EMAIL_TOP}, "
                  f"total {ex['without_docket']})"]
    lines += [f"- {'DO ' + i['delivery'] if i['delivery'] else 'invoice ' + i['invoice']} - e-way bill expires "
              f"{i['valid_until'][:10]} {i['valid_until'][11:16]}" for i in ex["items"][:EMAIL_TOP]] or ["- none"]
    lines += ["", "LOW STOCK (TEST DATA - not real stock)" if ls.get("warning") else "LOW STOCK"]
    if ls.get("error"):
        lines.append(f"- not available: {ls['error']}")
    else:
        lines += [f"- {i['description']} ({i['material']}): stock {i['stock']}, short by {i['shortfall_units']}"
                  for i in ls.get("items", [])[:EMAIL_TOP]] or ["- none"]
    cov = ex["valid_until_coverage_last_7d"]
    lines += ["", "NOTES"]
    if b.get("eway_check"):
        lines.append(f"- {b['eway_check']}")
    lines.append(f"- Expiring list checks only e-way bills with a valid-until date in SAP "
                 f"({cov['with_valid_until']} of {cov['e_way_bills']}).")
    return "\n".join(lines) + "\n"
