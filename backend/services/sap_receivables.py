"""Customer outstanding / overdue answers for SAP Chat.

Source: SAPABAP1.ZOVERDUE_PBI, SAP's open-customer-items table that the company's overdue
Power BI report reads. It is refreshed by SAP, one row per open item: customer (KUNNR/NAME1),
plant (WERKS), brand (SEGMENT), due date and OWED_AMT, where credit notes and advances
are negative. The customer total matches live BSID open items. Checked for Bluecom
on 2026-12-08: 99,42,19,525.54 in both.

The numbers are computed here in code, never typed by the model. The reply goes to the
user exactly as built, flagged `explain` so assistant._sap_direct_reply sends it without
the model. Brand-restricted users only see rows whose SEGMENT is one of their brands.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime

from services import hana_readonly
from services import sap_sales_query as ssq
from services.date_context import now as _now

logger = logging.getLogger("apex")

TABLE = "SAPABAP1.ZOVERDUE_PBI"

_RCV_RE = re.compile(
    r"\b(outstanding|outstandings|o/s|overdue|over\s*due|overdues|receivables?|dues|due\s+amount|amount\s+due|"
    r"payment\s+(?:due|pending)|pending\s+payment|collection|collections|bakaya|baki\s+payment|udhar|udhaar|"
    r"credit\s+outstanding|ar\s+ageing|ar\s+aging|debtors?)\b", re.I)
_STOCK_AGE_RE = re.compile(r"\b(stock|inventory|material)\s+(ageing|aging)\b", re.I)


def is_receivables_query(text: str) -> bool:
    t = text or ""
    return bool(_RCV_RE.search(t)) and not _STOCK_AGE_RE.search(t)


# words that are never part of a customer name in these questions
_STOP = set("""
outstanding outstandings overdue overdues over due dues receivable receivables amount amounts total totals today todays
today's date dated as on of for the a an what whats what's is are was show me give tell customer customers partner
partners party parties dealer dealers plant plants branch branches pvt pvt. ltd ltd. private limited llp and with in at
wise how much kya hai ka ki ke ko batao bata do details detail payment payments pending ageing aging current status
please pls plz all my top list bucket buckets days day brand brands o/s collection collections bakaya baki udhar udhaar
sap data report summary position balance balances till now upto up to from by per this that which who whose get find
check need want can you u also only overall net gross value rs inr rupees lakh lakhs crore crores cr code no number
company debtor debtors credit ar not yet due
""".split())


def _plants(q) -> dict[str, str]:
    rows = q("SELECT WERKS, NAME1 FROM SAPABAP1.T001W WHERE MANDT='900'")
    return {r["WERKS"]: (r["NAME1"] or "").strip() for r in rows}


def _plant_filter(ui: str, plants: dict[str, str]) -> list[str]:
    """Plant codes named in the question: 4-digit codes, or a city ('mumbai' -> every Mumbai plant)."""
    codes = [c for c in re.findall(r"\b(\d{4})\b", ui) if c in plants]
    if codes:
        return sorted(set(codes))
    lo = ui.lower()
    hit = []
    for code, name in plants.items():
        city = re.sub(r"^(RPPL|STPL|RSPL|PVPL|PVLL|CPPL|UPPL|REPL|ELES)\s+", "", name, flags=re.I).strip().lower()
        if len(city) >= 4 and re.search(rf"\b{re.escape(city)}\b", lo):
            hit.append(code)
    return sorted(set(hit))


def _city_words(plants: dict[str, str]) -> set:
    out = set()
    for name in plants.values():
        for w in re.findall(r"[a-z]+", name.lower()):
            out.add(w)
    return out


def _name_tokens(ui: str, plants: dict[str, str], brands: list[str]) -> list[str]:
    text = re.sub(r"\b\d{2}[A-Za-z]{3}\d{5}\b", " ", ui)
    words = re.findall(r"[A-Za-z][A-Za-z&.\-]*", text)
    brand_words = set()
    for b in brands:
        brand_words.add(b.lower())
        brand_words.update(re.findall(r"[a-z]+", (ssq.brand_label(b) or "").lower()))
    cities = _city_words(plants)
    out = []
    for w in words:
        lw = w.lower().strip(".-")
        if len(lw) < 3 or lw in _STOP or lw in cities or lw in brand_words:
            continue
        out.append(lw.upper())
    return out


def _find_customers(q, ui: str, tokens: list[str]) -> list[dict]:
    codes = sorted(set(c.upper() for c in re.findall(r"\b(\d{2}[A-Za-z]{3}\d{5})\b", ui)))
    if codes:
        marks = ",".join("?" * len(codes))
        return q(f"SELECT KUNNR, MAX(NAME1) AS NAME1 FROM {TABLE} WHERE MANDT='900' AND KUNNR IN ({marks}) "
                 "GROUP BY KUNNR", codes)
    if not tokens:
        return []

    def match(toks):
        where = " AND ".join("UPPER(NAME1) LIKE ?" for _ in toks)
        return q(f"SELECT KUNNR, MAX(NAME1) AS NAME1 FROM {TABLE} WHERE MANDT='900' AND {where} "
                 "GROUP BY KUNNR ORDER BY KUNNR", [f"%{t}%" for t in toks])

    useful = [t for t in tokens if match([t])]          # drop words found in no customer name
    if not useful:
        return []
    rows = match(useful)
    if not rows:
        rows = match([max(useful, key=len)])
    if len(useful) < len(tokens) and len(rows) > 5:
        return []          # the distinctive word matched nothing; 'traders' alone is not a customer
    return rows


def _ymd(s: str) -> date | None:
    try:
        return datetime.strptime(str(s), "%Y%m%d").date()
    except (TypeError, ValueError):
        return None


def _inr(v: float) -> str:
    """Indian grouping: 78,66,04,251.64"""
    neg = v < 0
    s = f"{abs(v):.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
        whole = head + "," + tail
    return ("-" if neg else "") + whole + "." + frac


def _lakh(v: float) -> str:
    return f"{v / 100000:,.2f}"


_BUCKETS = [("1–30 days", 1, 30), ("31–60 days", 31, 60), ("61–90 days", 61, 90),
            ("91–180 days", 91, 180), ("181–365 days", 181, 365), ("Over 365 days", 366, 10 ** 6)]


def _split(rows: list[dict], today: date) -> dict:
    tot = od = 0.0
    b = {name: 0.0 for name, _, _ in _BUCKETS}
    for r in rows:
        amt = float(r["AMT"] or 0)
        tot += amt
        d = _ymd(r["DUE_DATE"])
        if d and d < today:
            od += amt
            late = (today - d).days
            for name, lo, hi in _BUCKETS:
                if lo <= late <= hi:
                    b[name] += amt
                    break
    return {"total": tot, "overdue": od, "not_due": tot - od, "buckets": b}


def _group(rows, key):
    out: dict = {}
    for r in rows:
        out.setdefault(key(r), []).append(r)
    return out


def _segment_label(seg: str) -> str:
    if not seg or seg.isdigit():
        return "Unassigned (no brand)"
    lab = ssq.brand_label(seg)
    return lab if lab and lab != seg else seg


def answer(ui: str, access: dict) -> dict:
    """Payload for sap.execute_hana_query_flow: {'answer', 'result', 'explain': True}."""
    today = _now().date()
    try:
        with hana_readonly.session() as q:
            plants = _plants(q)
            named_brands = ssq.mentioned_brands(ui)
            plant_codes = _plant_filter(ui, plants)
            tokens = _name_tokens(ui, plants, named_brands)
            customers = _find_customers(q, ui, tokens)

            conds, params = ["MANDT='900'"], []
            if customers:
                conds.append("KUNNR IN (" + ",".join("?" * len(customers)) + ")")
                params += [c["KUNNR"] for c in customers]
            if plant_codes:
                conds.append("WERKS IN (" + ",".join("?" * len(plant_codes)) + ")")
                params += plant_codes
            seg = named_brands or ([] if access.get("full") else list(access.get("brands") or []))
            if not access.get("full") and not seg:
                return _direct(access.get("denied") or "No brand is assigned to you, so outstanding data can't be shown.")
            if seg:
                conds.append("SEGMENT IN (" + ",".join("?" * len(seg)) + ")")
                params += seg
            where = " AND ".join(conds)

            if tokens and not customers and not re.search(r"\b\d{2}[A-Za-z]{3}\d{5}\b", ui):
                return _direct(f"I couldn't find a customer matching \"{' '.join(tokens).title()}\" in SAP open items. "
                               "Please check the name or give the customer code (e.g. 30BLU12200).")

            if customers:
                rows = q(f"SELECT KUNNR, MAX(NAME1) AS NAME1, WERKS, SEGMENT, DUE_DATE, SUM(OWED_AMT) AS AMT "
                         f"FROM {TABLE} WHERE {where} GROUP BY KUNNR, WERKS, SEGMENT, DUE_DATE", params)
            else:
                rows = q(f"SELECT KUNNR, MAX(NAME1) AS NAME1, DUE_DATE, SUM(OWED_AMT) AS AMT "
                         f"FROM {TABLE} WHERE {where} GROUP BY KUNNR, DUE_DATE", params)
    except Exception as exc:
        msg = str(exc)
        logger.error("[SAP-AR] receivables lookup failed: %s", msg)
        if re.search(r"connect|socket|timeout|route to host|-10709|-10807", msg, re.I):
            return _direct("SAP HANA server is not reachable right now. Please try again in a few minutes.")
        return _direct("Could not fetch outstanding data from SAP right now. Please try again shortly.")

    # ── header lines ──
    scope = []
    if plant_codes:
        scope.append("Plant " + ", ".join(f"{c} ({plants.get(c, '')})" for c in plant_codes))
    if named_brands:
        scope.append("Brand " + ", ".join(ssq.brand_label(b) for b in named_brands))
    elif not access.get("full"):
        scope.append("your assigned brands only")
    asked_period = ssq.question_period(ui)
    note_period = ""
    if not asked_period[3] and asked_period[1] != today.strftime("%Y%m%d"):
        note_period = (f"\n\n_Note: SAP keeps only the current open-item position, so this is as on today "
                       f"({today:%d-%b-%Y}), not as on {asked_period[2]}._")
    as_on = f"as on {today:%d-%b-%Y}"
    lines: list[str] = []

    if not rows:
        who = ", ".join(f"{c['NAME1']} ({c['KUNNR']})" for c in customers) if customers else "this filter"
        txt = f"No open (outstanding) items in SAP for {who}" + (f" — {'; '.join(scope)}" if scope else "") + f", {as_on}."
        return _direct(txt + note_period)

    by_cust = _group(rows, lambda r: r["KUNNR"])
    names = {k: (v[0]["NAME1"] or "").strip() for k, v in by_cust.items()}

    if customers and len(by_cust) == 1:
        k = next(iter(by_cust))
        crow = by_cust[k]
        s = _split(crow, today)
        lines.append(f"**{names[k]} ({k})**" + (f" — {'; '.join(scope)}" if scope else "") + f" · {as_on}")
        lines.append("")
        lines.append("| | Amount (₹) | ₹ Lakh |")
        lines.append("|---|---:|---:|")
        lines.append(f"| **Total outstanding** | {_inr(s['total'])} | {_lakh(s['total'])} |")
        lines.append(f"| **Overdue** (due date passed) | {_inr(s['overdue'])} | {_lakh(s['overdue'])} |")
        lines.append(f"| Not yet due | {_inr(s['not_due'])} | {_lakh(s['not_due'])} |")
        lines += ["", "**Overdue ageing** (days past due date)", "", "| Days overdue | Amount (₹) | ₹ Lakh |", "|---|---:|---:|"]
        for name, _, _ in _BUCKETS:
            v = s["buckets"][name]
            if abs(v) >= 0.005:
                lines.append(f"| {name} | {_inr(v)} | {_lakh(v)} |")
        by_plant = _group(crow, lambda r: r["WERKS"])
        if len(by_plant) > 1:
            lines += ["", "**By plant**", "", "| Plant | Outstanding (₹) | Overdue (₹) |", "|---|---:|---:|"]
            for p, pr in sorted(by_plant.items(), key=lambda kv: -_split(kv[1], today)["total"]):
                ps = _split(pr, today)
                lines.append(f"| {p} {plants.get(p, '')} | {_inr(ps['total'])} | {_inr(ps['overdue'])} |")
        by_seg = _group(crow, lambda r: _segment_label(r["SEGMENT"] or ""))
        if len(by_seg) > 1:
            lines += ["", "**By brand**", "", "| Brand | Outstanding (₹) | Overdue (₹) |", "|---|---:|---:|"]
            for sg, sr in sorted(by_seg.items(), key=lambda kv: -_split(kv[1], today)["total"]):
                ss = _split(sr, today)
                lines.append(f"| {sg} | {_inr(ss['total'])} | {_inr(ss['overdue'])} |")
        result = [{"CUSTOMER": k, "NAME": names[k], "OUTSTANDING_INR": round(s["total"], 2),
                   "OVERDUE_INR": round(s["overdue"], 2), "NOT_DUE_INR": round(s["not_due"], 2)}]
    else:
        allr = [(k, _split(v, today)) for k, v in by_cust.items()]
        credit = [(k, s) for k, s in allr if s["total"] < 0]     # credit balances / clearing accounts
        ranked = sorted([(k, s) for k, s in allr if s["total"] >= 0], key=lambda kv: -kv[1]["overdue"])
        if customers:
            ranked = sorted(allr, key=lambda kv: -kv[1]["overdue"])
            credit = []
        many = len(ranked) > 20
        shown = ranked[:20]
        title = ("Customers matching your search" if customers else
                 ("Top 20 customers by overdue" if many else "Customers by overdue"))
        lines.append(f"**{title}**" + (f" — {'; '.join(scope)}" if scope else "") + f" · {as_on}")
        lines += ["", "| Customer | Code | Outstanding (₹) | Overdue (₹) | Not yet due (₹) |", "|---|---|---:|---:|---:|"]
        for k, s in shown:
            lines.append(f"| {names[k]} | {k} | {_inr(s['total'])} | {_inr(s['overdue'])} | {_inr(s['not_due'])} |")
        tt = {f: sum(s[f] for _, s in ranked) for f in ("total", "overdue", "not_due")}
        lines.append(f"| **Total ({len(ranked)} customers)** | | **{_inr(tt['total'])}** | **{_inr(tt['overdue'])}** | **{_inr(tt['not_due'])}** |")
        if credit:
            ct = sum(s["total"] for _, s in credit)
            big = sorted(credit, key=lambda kv: kv[1]["total"])[:3]
            lines += ["", f"Not included above: {len(credit)} account(s) with a credit balance, net ₹{_inr(ct)} "
                          "(largest: " + "; ".join(f"{names[k]} {k} ₹{_inr(s['total'])}" for k, s in big) + ")."]
        if customers and len(ranked) > 1:
            lines += ["", "More than one customer matched — ask again with the customer code for the full ageing."]
        result = [{"CUSTOMER": k, "NAME": names[k], "OUTSTANDING_INR": round(s["total"], 2),
                   "OVERDUE_INR": round(s["overdue"], 2), "NOT_DUE_INR": round(s["not_due"], 2)} for k, s in shown]

    lines += ["", "_Source: SAP open customer items (overdue report table). Outstanding is net of unadjusted "
                  "credit notes / advances. Overdue = items whose due date is before today._"]
    return {"answer": "\n".join(lines) + note_period, "result": result, "explain": True,
            "data_source": "sap_hana_receivables", "title": "Customer outstanding"}


def _direct(text: str) -> dict:
    return {"answer": text, "result": [], "explain": True, "data_source": "sap_hana_receivables"}
