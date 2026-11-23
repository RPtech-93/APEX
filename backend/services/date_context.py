"""Today's date for APEX - so the model never thinks it is still 2024.

Two parts:
  1. date_context_line()   -> one line added to EVERY system prompt
                              ("Today is Thursday, 15 October 2026, 15:45 IST ...")
  2. resolve_period(text)  -> a TOOL: turns "today", "yesterday", "last month", "this FY",
                              "Q2", "last 7 days", "September", "MTD", "YTD" into exact dates.
                              Python does the maths, the model does not.

The clock is the server's clock in India time (Asia/Kolkata). No internet / external API needed.
Indian financial year: 1 April - 31 March (FY 2026-27 = 01.04.2026 - 31.03.2027).
"""
import calendar
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Kolkata")
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
MONTHS["sept"] = 9


def now() -> datetime:
    return datetime.now(TZ)


def _fy_start(d: date) -> date:
    return date(d.year if d.month >= 4 else d.year - 1, 4, 1)


def _fy_label(start: date) -> str:
    return f"FY {start.year}-{str(start.year + 1)[-2:]}"


def date_context_line(at: datetime = None) -> str:
    """Put this at the top of every system prompt (every request, not cached)."""
    n = at or now()
    fy = _fy_start(n.date())
    return (f"Current date and time: {n:%A, %d %B %Y, %H:%M} IST (Asia/Kolkata). "
            f"Current Indian financial year: {_fy_label(fy)} ({fy:%d.%m.%Y} to "
            f"{date(fy.year + 1, 3, 31):%d.%m.%Y}). Your training data is older than this date: "
            "never assume an earlier year. For 'today', 'yesterday', 'this month', 'last quarter', "
            "'this FY' etc. call the resolve_period tool and use the exact dates it returns.")


def _month(y: int, m: int):
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _out(start: date, end: date, label: str, today: date) -> dict:
    end = min(end, today) if start <= today else end      # never return future days for "this ..."
    return {"label": label, "from": start.isoformat(), "to": end.isoformat(),
            "from_ddmmyyyy": f"{start:%d.%m.%Y}", "to_ddmmyyyy": f"{end:%d.%m.%Y}",
            "days": (end - start).days + 1, "today": today.isoformat()}


def resolve_period(text: str, at: datetime = None) -> dict:
    """TOOL. Turn a period phrase into exact dates. Returns an error if not understood."""
    today = (at or now()).date()
    t = (text or "").lower().strip()

    m = re.search(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b", t)
    if m:
        d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        return _out(d, d, f"{d:%d %b %Y}", today)
    if re.search(r"\b(today|aaj)\b", t):
        return _out(today, today, "Today", today)
    if re.search(r"\b(yesterday|kal)\b", t):
        d = today - timedelta(days=1)
        return _out(d, d, "Yesterday", today)
    if "day before yesterday" in t or "parso" in t:
        d = today - timedelta(days=2)
        return _out(d, d, "Day before yesterday", today)
    m = re.search(r"\blast\s+(\d+)\s+days?\b", t)
    if m:
        n = int(m.group(1))
        return _out(today - timedelta(days=n - 1), today, f"Last {n} days", today)
    if "this week" in t or "wtd" in t:
        return _out(today - timedelta(days=today.weekday()), today, "This week (Mon-today)", today)
    if "last week" in t or "previous week" in t:
        s = today - timedelta(days=today.weekday() + 7)
        return _out(s, s + timedelta(days=6), "Last week (Mon-Sun)", today)
    if "this month" in t or "mtd" in t or "month to date" in t:
        s, e = _month(today.year, today.month)
        return _out(s, e, f"{s:%B %Y} (to date)", today)
    if "last month" in t or "previous month" in t or "pichle mahine" in t:
        y, mo = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        s, e = _month(y, mo)
        return _out(s, e, f"{s:%B %Y}", today)
    fy = _fy_start(today)
    if "last fy" in t or "previous fy" in t or "last financial year" in t:
        s = date(fy.year - 1, 4, 1)
        return _out(s, date(fy.year, 3, 31), _fy_label(s), today)
    if "this fy" in t or "ytd" in t or "current fy" in t or "this financial year" in t:
        return _out(fy, date(fy.year + 1, 3, 31), f"{_fy_label(fy)} (to date)", today)
    m = re.search(r"\b(this|last|previous)?\s*q([1-4])\b|\b(this|last|previous)\s+quarter\b", t)
    if m:
        cur_q = ((today.month - 4) % 12) // 3 + 1                    # FY quarters: Q1 = Apr-Jun
        if m.group(2):
            q = int(m.group(2))
            fy_s = fy if q <= cur_q or m.group(1) == "this" else date(fy.year - 1, 4, 1)
            if m.group(1) in ("last", "previous"):
                fy_s = date(fy.year - 1, 4, 1)
        else:
            q, fy_s = cur_q, fy
            if m.group(3) in ("last", "previous"):
                q, fy_s = (cur_q - 1, fy) if cur_q > 1 else (4, date(fy.year - 1, 4, 1))
        sm = fy_s.month + (q - 1) * 3
        y = fy_s.year + (sm - 1) // 12
        sm = (sm - 1) % 12 + 1
        s = date(y, sm, 1)
        e = _month(y + (sm + 1) // 12 if sm + 2 > 12 else y, (sm + 1) % 12 + 1)[1]
        return _out(s, e, f"Q{q} {_fy_label(fy_s)}", today)
    for word in re.findall(r"[a-z]+", t):
        if word in MONTHS:
            mo = MONTHS[word]
            yr = re.search(r"\b(20\d{2})\b", t)
            y = int(yr.group(1)) if yr else (today.year if mo <= today.month else today.year - 1)
            s, e = _month(y, mo)
            return _out(s, e, f"{s:%B %Y}", today)
    m = re.search(r"\b(20\d{2})\b", t)
    if m:
        y = int(m.group(1))
        return _out(date(y, 1, 1), date(y, 12, 31), str(y), today)
    return {"error": f"Could not understand the period '{text}'. Ask the user for exact dates.",
            "today": today.isoformat()}


# OpenAI-format tool definition to register in APEX's agent engine / general chat
RESOLVE_PERIOD_TOOL = {
    "type": "function",
    "function": {
        "name": "resolve_period",
        "description": "Convert a period the user mentions (today, yesterday, last 7 days, this week, "
                       "this month, last month, MTD, YTD, this FY, last FY, Q1-Q4, a month name, a date) "
                       "into exact from/to dates using the server's real current date (India time). "
                       "ALWAYS call this before fetching any date-based data.",
        "parameters": {"type": "object",
                       "properties": {"text": {"type": "string",
                                               "description": "The period words, e.g. 'yesterday'"}},
                       "required": ["text"]},
    },
}


if __name__ == "__main__":
    print(date_context_line())
    for p in ["today", "yesterday", "last 7 days", "this week", "last week", "this month", "last month",
              "MTD", "YTD", "this FY", "last FY", "Q1", "Q2", "Q3", "last quarter", "September",
              "december", "march 2026", "15.08.2026", "aaj ki sales", "kal ka data", "blah"]:
        r = resolve_period(p)
        print(f"{p:15} -> {r.get('label', r.get('error'))}: {r.get('from_ddmmyyyy')} - {r.get('to_ddmmyyyy')}")
