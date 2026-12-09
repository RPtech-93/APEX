"""Personal Document Hub — per-user file storage with AI querying."""
import fcntl, io, json, logging, os, re, uuid
from contextlib import contextmanager
from datetime import datetime, timezone

_SAVE_RE = re.compile(r'\[SAVE:([^\]\r\n]{1,120})\]\s*\n(.*)', re.DOTALL | re.IGNORECASE)

import requests
from flask import Blueprint, jsonify, request, session, Response, stream_with_context
from services import llm_client
import llm_config

from services.ocr import ocr_pdf

logger = logging.getLogger("apex")
file_hub_bp = Blueprint("file_hub", __name__)

STORE_BASE = os.getenv("APEX_USER_FILES_DIR", "/home/admin/apex/apex-production/user_files")   # staging sets its own
MAX_FILE_SIZE = 200 * 1024 * 1024  # 200 MB
MAX_FILES = 50

TABULAR_EXTS = {".csv", ".tsv", ".xlsx", ".xls", ".json"}
DOCUMENT_EXTS = {".pdf", ".docx", ".doc", ".txt", ".md", ".log", ".pptx", ".ppt", ".zip"}
ALL_EXTS = TABULAR_EXTS | DOCUMENT_EXTS | {".parquet"}


def _email_safe(email: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", (email or "anon").lower())[:40]


def _user_dir(email: str) -> str:
    d = os.path.join(STORE_BASE, _email_safe(email))
    os.makedirs(d, exist_ok=True)
    return d


def _load_manifest(email: str) -> list:
    p = os.path.join(_user_dir(email), "manifest.json")
    if not os.path.exists(p):
        return []
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return []


def _save_manifest(email: str, manifest: list):
    p = os.path.join(_user_dir(email), "manifest.json")
    with open(p, "w") as f:
        json.dump(manifest, f, indent=2)


@contextmanager
def _manifest_lock(email: str):
    """Serialize read-modify-write of manifest.json across concurrent uploads
    (multiple gunicorn workers + a multi-file selection uploads in parallel)."""
    lock_path = os.path.join(_user_dir(email), ".manifest.lock")
    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _get_email() -> str:
    flask_user = session.get("user")
    if flask_user:
        return flask_user
    if request.remote_addr in ("127.0.0.1", "::1"):
        h = request.headers.get("X-User-Email", "").strip()
        if h and "@" in h:
            return h
    return "anon"


def _convert_tabular(data: bytes, filename: str):
    """Convert tabular file to parquet.

    Single-sheet files: one parquet, straightforward.

    Multi-sheet files: earlier versions of this function combined every sheet
    into ONE dataframe (via pd.concat, prefixing a '_sheet' marker column) for
    storage. That union is the actual root cause of two separate reported bugs:
    pd.concat aligns columns by NAME across sheets, so a sheet that never had
    some other sheet's column gets it silently injected back as all-blank for
    its own rows — at that point "genuinely blank column" and "column that only
    belongs to a different sheet" are the same bit pattern (all-NaN) and CANNOT
    be told apart by inspecting the combined frame, no matter what filtering or
    side-metadata is layered on top afterward (a prior fix tried exactly that —
    a sheet_columns name-list cache — and it was still fragile/incomplete).

    The only structurally sound fix is to never let sheets share a dataframe
    in the first place: each sheet here becomes its OWN independent parquet
    blob, converted straight from its own untouched dataframe. A reader who
    opens sheet A's file physically cannot see sheet B's columns — there is no
    union, no cache, nothing to keep in sync. Every "EXACT rows x cols" figure
    downstream (_read_for_ai) is computed via a fresh .shape on that exact file,
    every time, with zero risk of cross-sheet leakage.

    Returns (combined_parquet_bytes, total_rows, total_cols, sheet_files) where:
    - combined_parquet_bytes/total_rows/total_cols: a unioned convenience copy,
      used ONLY for the whole-file download and the file-list "N rows x M cols"
      summary — never for per-sheet AI-facing reporting.
    - sheet_files: None for a single-sheet file, else a list of
      {"name": str, "rows": int, "cols": int, "parquet_bytes": bytes} — one
      entry per sheet, each independently derived straight from that sheet's
      own dataframe.
    """
    import pandas as pd
    from blueprints.parquet import _read_all_sheets, _df_to_parquet_bytes

    sheets = _read_all_sheets(data, filename)

    if len(sheets) == 1:
        _, df = next(iter(sheets.items()))
        return _df_to_parquet_bytes(df), len(df), len(df.columns), None

    non_empty = {name: df for name, df in sheets.items() if len(df) > 0}
    if not non_empty:
        raise ValueError("All sheets are empty")

    sheet_files = []
    parts = []
    for sheet_name, df in non_empty.items():
        sheet_files.append({
            "name": str(sheet_name),
            "rows": len(df),
            "cols": len(df.columns),
            "parquet_bytes": _df_to_parquet_bytes(df),
        })
        tagged = df.copy()
        tagged.insert(0, "_sheet", str(sheet_name))
        parts.append(tagged)

    try:
        combined = pd.concat(parts, ignore_index=True)
    except Exception:
        # Schema mismatch — fall back to the largest sheet for the download copy;
        # sheet_files above is unaffected, it was built before this union attempt.
        _, combined = max(non_empty.items(), key=lambda x: len(x[1]))

    combined_bytes = _df_to_parquet_bytes(combined)
    return combined_bytes, len(combined), len(combined.columns), sheet_files


def _describe_column_type(series) -> str:
    """Friendly type label for the AI-facing 'Column types' line.

    Reports the column's real pandas dtype for numeric/bool/datetime columns.
    A generic object/text column (the common case — the parquet type-caster
    falls back to plain strings for anything not ≥90% numeric) gets probed
    further instead of being reported as a bare, uninformative "str": is it
    actually a date column, a genuinely mixed column (some numeric, some
    text), or plain text? The underlying values are never modified/reformatted
    here — this only changes the label, so the original date format shown to
    the model (see _PRECISION_EXTRACTION_RULES) is never touched.
    """
    import pandas as pd
    dtype = series.dtype
    if dtype.kind in "iuf":
        return str(dtype)
    if dtype.kind == "b":
        return "bool"
    if dtype.kind == "M":
        return "date"

    non_null = series[series.notna()]
    non_null = non_null[non_null.astype(str).str.strip() != ""]
    if non_null.empty:
        return "empty"

    numeric_ratio = pd.to_numeric(non_null, errors="coerce").notna().mean()
    if numeric_ratio >= 0.9:
        return "numeric (stored as text)"

    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # pandas warns when formats vary row-to-row; expected here
        date_ratio = pd.to_datetime(non_null, errors="coerce", dayfirst=True, format="mixed").notna().mean()
    if date_ratio >= 0.9:
        return "date (stored as text — keep original format)"

    if 0.1 <= numeric_ratio < 0.9:
        return "mixed (text + numbers)"

    return "text"


def _content_filled_rows(df):
    """Return a boolean mask of rows that contain actual task/content data.

    Daily-activity sheets pre-fill serial number, employee name, and sometimes
    the date for future rows, leaving the task description blank. Those template
    rows look 'substantive' to _substantive_fill_counts (1–4 non-blank non-date
    values) but carry no real work entry. This function identifies a 'primary
    content column' (task description or status) and returns True only for rows
    where it is non-empty — so the tail preview lands on the last genuine work
    entry, not the last pre-filled placeholder.

    Falls back through several tiers when no single recognisable content column
    exists: (1) status columns, (2) any non-admin/non-date column with data,
    (3) _substantive_fill_counts > 0 as a last resort.
    """
    from blueprints.assistant import _substantive_fill_counts

    # High-priority compound phrases — match "Task Description (What was worked on)"
    # but NOT "Project Name". Checked BEFORE the general keyword list so that a
    # pre-filled "Project Name = C4C" column (which also matches "project" in the
    # general list and often appears EARLIER in column order) is never picked over
    # the actual task-description column.
    high_priority_phrases = [
        "task description", "what was worked on", "work description",
        "activity description", "task detail", "work detail",
    ]
    content_keywords = [
        # Task/work — most common in daily productivity trackers
        "task", "tasks", "today", "daily", "work", "what was",
        # Activity/output descriptions
        "description", "detail", "activity", "activities", "output", "outcome",
        # Other content indicators
        "deliverable", "notes", "remarks", "learning", "module", "topic",
        "project", "assigned", "hours", "hrs", "time", "comment",
    ]
    status_keywords = ["status", "progress", "done", "complete", "pending"]

    def _first_filled_col(keywords):
        for col in df.columns:
            col_lower = str(col).lower()
            if any(kw in col_lower for kw in keywords):
                non_empty = df[col].notna() & (df[col].astype(str).str.strip().ne(""))
                if non_empty.sum() >= 3:
                    return non_empty
        return None

    mask = _first_filled_col(high_priority_phrases)
    if mask is not None:
        return mask
    mask = _first_filled_col(content_keywords)
    if mask is not None:
        return mask
    mask = _first_filled_col(status_keywords)
    if mask is not None:
        return mask

    # Smarter fallback: rows where any NON-admin, NON-date column is filled.
    # A plain _substantive_fill_counts > 0 counts pre-filled employee name and
    # serial-number columns, so template rows (name filled, task blank) pass
    # the filter and "last real entry" incorrectly lands on a blank row.
    admin_keywords = ["name", "employee", "emp", "sr.", "s.no", "sno", "serial", "sl.", "sl no"]
    data_cols = [
        c for c in df.columns
        if not any(kw in str(c).lower() for kw in admin_keywords)
        and "date" not in str(c).lower()
    ]
    if data_cols:
        import pandas as pd
        any_data_filled = df[data_cols].apply(
            lambda col: col.notna() & (col.astype(str).str.strip().ne("")), axis=0
        ).any(axis=1)
        if any_data_filled.sum() >= 3:
            return any_data_filled

    return _substantive_fill_counts(df) > 0


def _render_table_preview(df, room: int) -> str:
    """Render a row preview for ONE dataframe within a character budget.

    <=100 rows: the COMPLETE data, as a ready-made markdown table the model is
    instructed to copy verbatim, not the primary means for it to READ the
    data — asking an LLM to freehand-regenerate a wide table (many columns)
    across many rows in its own answer is exactly where it silently drops
    rows under generation-length pressure. Confirmed directly: a 27-column x
    6-row sheet, with fully correct context handed to the model, still came
    back with only 2 of 6 rows in the model's own answer, followed by the
    model confidently claiming the table was complete. The context was never
    the problem in that case — the model's own hand-typed regeneration was.
    Handing over a pre-built table to copy removes that failure mode. The
    column=value preview is kept alongside (room permitting) since it's still
    useful for the model to reason about individual values.

    >100 rows: head(50) + tail(50) picked from substantively-filled rows, with
    an explicit "N middle rows omitted" note. A footer/grand-total row is
    almost always the very last row, so guaranteeing the tail a share (instead
    of a plain head-only cutoff) is what keeps it from silently disappearing —
    _substantive_fill_counts (not raw fill count) is what keeps that same
    footer row from being misclassified as a blank template row and excluded
    from the tail (see its docstring in assistant.py)."""
    from blueprints.assistant import _df_to_labeled_rows
    n = len(df)
    if n <= 100:
        from blueprints.assistant import _markdown_table_header, _markdown_table_rows
        intro = "Data — ready-made markdown table:\n"
        header = _markdown_table_header(df) + "\n"
        row_lines = _markdown_table_rows(df)
        fixed_overhead = len(intro) + len(header) + 400  # headroom for the outro note below
        rows_budget = max(0, room - fixed_overhead)
        included = []
        used = 0
        for line in row_lines:
            if used + len(line) + 1 > rows_budget:
                break
            included.append(line)
            used += len(line) + 1
        if len(included) == n:
            outro = ("\n\nIf the user asks for a table/summary table, reproduce the table above "
                      "VERBATIM in your answer. Do NOT hand-retype it row by row, do NOT drop, "
                      "shorten, or summarize any row — no matter how many columns it has. Every "
                      f"row in the table above ({n:,} total) must appear in your answer if a table is requested.")
        else:
            # Budget couldn't fit every row as a table — stop at a clean row boundary
            # (never mid-row) and say so explicitly, rather than silently truncating.
            outro = (f"\n\n[Only {len(included):,} of {n:,} rows fit in this table due to space — "
                      f"{n - len(included):,} row(s) omitted here. State this limitation if the user "
                      "asks for the full table; ask them to query this sheet/file specifically for more room.]")
        combined = intro + header + "\n".join(included) + outro
        if len(included) == n and len(combined) <= room:
            labeled = _df_to_labeled_rows(df)
            extra = "\n\nSame data as column=value pairs (for reasoning about individual values):\n" + labeled
            if len(combined) + len(extra) <= room:
                combined += extra
        return combined[:room]
    from blueprints.assistant import _trailing_blank_note
    content_mask = _content_filled_rows(df)
    filled = df[content_mask]
    if filled.empty:
        filled = df
    # Reserve chars for the fixed labels so they don't overflow the per-sheet budget.
    # Without this, each big-row sheet overflows by ~250 chars; accumulated across
    # many sheets this cuts the last 2-3 sheets off entirely.
    _LABEL_OVERHEAD = 250  # "First 50 rows:\n", omitted-count line, "Last 50 ...:\n"
    effective_room = max(100, room - _LABEL_OVERHEAD)
    head_budget = effective_room // 2
    tail_budget = effective_room - head_budget
    head_txt = _df_to_labeled_rows(df.head(50))[:head_budget]
    # Build tail by taking the LAST complete rows that fit in budget — iterating from
    # the most-recent row backward so the newest entries always survive truncation.
    # Do NOT use _tail_budget_slice here: that function is CSV-header-aware (keeps
    # first line as a column-name header). _df_to_labeled_rows emits data rows only
    # (no separate header line), so _tail_budget_slice misidentifies the oldest tail
    # row as the "header" and keeps it, dropping the actual newest rows in the middle.
    tail_rows = _df_to_labeled_rows(filled.tail(50)).split("\n")
    tail_kept, chars_used = [], 0
    for row in reversed(tail_rows):
        cost = len(row) + 1  # +1 for the "\n"
        if chars_used + cost > tail_budget:
            break
        tail_kept.insert(0, row)
        chars_used += cost
    tail_txt = "\n".join(tail_kept)
    result = (f"First 50 rows:\n{head_txt}\n"
              f"... ({n - 100:,} middle rows omitted) ...\n"
              f"Last 50 substantively-filled rows (most recent real entries, trailing blank/template rows skipped):\n{tail_txt}"
              f"{_trailing_blank_note(df, filled)}")
    return result[:room]  # hard cap — prevents any overflow from reaching the sheet budget


def _read_for_ai(file_path: str, original_name: str, max_chars: int = 40000, sheets: list = None) -> str:
    """Extract text content from a stored file for AI context.

    sheets (optional): for multi-sheet files, a list of
    {"name": str, "path": absolute_path_to_that_sheets_own_parquet} — see
    _convert_tabular for why each sheet MUST be stored as its own independent
    parquet file rather than combined into one unioned dataframe. When given,
    every sheet here is read fresh from its own file and its EXACT row/column
    count comes straight off a plain .shape on that exact dataframe — there is
    no shared frame anywhere in this path, so one sheet's columns/rows showing
    up under another sheet's heading is structurally impossible, not just
    filtered out after the fact.

    None for single-sheet files, or for legacy multi-sheet files stored before
    this existed (old combined '_sheet'-marker-column format) — those fall
    back to a best-effort reconstruction that can still misreport column
    counts for sheets with mismatched schemas; re-uploading the file fixes it
    permanently by switching it to the new independent-per-sheet storage."""
    ext = os.path.splitext(file_path)[1].lower()

    if ext == ".parquet":
        try:
            import pandas as pd

            if sheets:
                from blueprints.assistant import _last_filled_row_summary

                # ── First pass: read all sheets & compute latest-row summaries ──
                sheet_data = []
                for sheet_info in sheets:
                    sname = sheet_info["name"]
                    try:
                        sub = pd.read_parquet(sheet_info["path"])
                        # Excel column headers often wrap onto multiple lines
                        # ("For Business\nDepartment") — normalise to single space.
                        sub = sub.rename(columns=lambda c: " ".join(str(c).split()))
                        n_rows, n_cols = sub.shape
                        c_mask = _content_filled_rows(sub)
                        filled_sub = sub[c_mask] if c_mask.any() else sub
                        last_note = _last_filled_row_summary(sub, filled_sub)
                        sheet_data.append({
                            "name": sname, "df": sub,
                            "n_rows": n_rows, "n_cols": n_cols,
                            "last_note": last_note, "error": None,
                        })
                    except Exception as e:
                        sheet_data.append({
                            "name": sname, "df": None,
                            "n_rows": 0, "n_cols": 0,
                            "last_note": "", "error": str(e),
                        })

                # ── Header block ──
                lines = [
                    f"File: {original_name}",
                    f"This workbook has {len(sheets)} sheet(s), listed separately below with their EXACT row/column counts "
                    "computed by the system — always quote these exact numbers when asked; do not recount from the "
                    "(possibly truncated) preview text. Every sheet is listed here even if its data preview below "
                    "had to be shortened to fit — if the user asks about a specific sheet by name, that count is still accurate.",
                    "",
                ]

                # ── Quick-reference summary (all sheets, one line each) ────────
                # Placed at the TOP so the model sees every sheet's latest entry
                # in a single compact block — prevents "lost in the middle" misses
                # when the full per-sheet detail section is long.
                _PREFIX = ("► LATEST FILLED ROW (copy these values exactly when "
                           "answering 'latest entry' questions): ")
                lines.append("QUICK REFERENCE — latest filled row for every sheet:")
                for sd in sheet_data:
                    if sd["error"]:
                        lines.append(f"  [{sd['name']}]: (could not read sheet)")
                    elif sd["last_note"]:
                        data = sd["last_note"].replace(_PREFIX, "").strip()
                        lines.append(f"  [{sd['name']}]: {data}")
                    else:
                        lines.append(f"  [{sd['name']}]: (no data found)")
                lines.append("")

                # ── Full per-sheet details ────────────────────────────────────
                budget_left = max_chars - sum(len(l) + 1 for l in lines)
                per_sheet_budget = max(500, budget_left // max(len(sheets), 1))

                for sd in sheet_data:
                    sname = sd["name"]
                    if sd["error"]:
                        lines.append(f"--- SHEET: {sname} — could not read: {sd['error']} ---")
                        lines.append("")
                        continue
                    sub = sd["df"]
                    header = (f"--- SHEET: {sname} — EXACT: {sd['n_rows']:,} rows x {sd['n_cols']} columns ---\n"
                              f"Columns: {', '.join(str(c) for c in sub.columns)}\n"
                              f"{sd['last_note']}")
                    room = max(0, per_sheet_budget - len(header))
                    preview = _render_table_preview(sub, room)
                    lines.append(header + preview)
                    lines.append("")

                return "\n".join(lines)[:max_chars]

            df, total_rows = _read_parquet_capped(file_path)

            if "_sheet" in df.columns:
                # Legacy multi-sheet file (uploaded before independent per-sheet
                # storage existed) — best effort only, see docstring above.
                sheet_names = df["_sheet"].unique().tolist()
                lines = [
                    f"File: {original_name}",
                    f"This file has {len(sheet_names)} sheets, listed separately below.",
                    "EXACT row/column counts are computed by the system for each sheet — "
                    "always quote these exact numbers when asked; do not recount from the preview text.",
                    "",
                ]
                budget_left = max_chars - sum(len(l) for l in lines)
                # Reserve 1 char per sheet for the "\n" separator in "\n".join(lines)
                per_sheet_budget = max(500, (budget_left - len(sheet_names)) // max(len(sheet_names), 1))
                for sname in sheet_names:
                    sub = df[df["_sheet"] == sname].drop(columns=["_sheet"])
                    sub = sub.rename(columns=lambda c: " ".join(str(c).split()))
                    # Drop phantom columns — columns that belong to OTHER sheets in the
                    # combined parquet appear here as all-NaN/all-empty, creating spurious
                    # "scrambled" columns. Keep only columns with at least one non-blank value.
                    real_cols = [
                        c for c in sub.columns
                        if sub[c].notna().any() and (sub[c].astype(str).str.strip() != "").any()
                    ]
                    sub = sub[real_cols] if real_cols else sub
                    n_rows, n_cols = sub.shape
                    from blueprints.assistant import _last_filled_row_summary
                    c_mask = _content_filled_rows(sub)
                    filled_sub = sub[c_mask] if c_mask.any() else sub
                    last_note = _last_filled_row_summary(sub, filled_sub)
                    header = (f"--- SHEET: {sname} — EXACT: {n_rows:,} rows x {n_cols} columns ---\n"
                              f"Columns: {', '.join(str(c) for c in sub.columns)}\n"
                              f"{last_note}")
                    room = max(0, per_sheet_budget - len(header))
                    preview = _render_table_preview(sub, room)
                    lines.append(header + preview)
                    lines.append("")
                return "\n".join(lines)[:max_chars]

            from blueprints.assistant import _df_to_labeled_rows
            header_lines = [
                f"File: {original_name}",
                f"EXACT: {total_rows:,} rows x {len(df.columns)} columns — computed by the system; "
                "quote this exact number when asked, do not recount from the preview text below.",
                *([f"NOTE: this file is very large — only the first {len(df):,} of {total_rows:,} rows were "
                   "loaded for this answer. Say so clearly if the question needs totals or rows beyond them."]
                  if len(df) < total_rows else []),
                f"Columns: {', '.join(str(c) for c in df.columns)}",
                f"Column types: {', '.join(f'{c}({_describe_column_type(df.iloc[:, i])})' for i, c in enumerate(df.columns))}",
                "",
            ]
            header_text = "\n".join(header_lines)
            room = max(0, max_chars - len(header_text) - 50)
            preview = _render_table_preview(df, room)
            return (header_text + preview)[:max_chars]
        except Exception as e:
            return f"Could not read parquet: {e}"

    if ext == ".pdf":
        try:
            import fitz
            doc = fitz.open(file_path)
            pages_text = [page.get_text() for page in doc]
            text = "\n".join(pages_text).strip()
            # If text is empty or too sparse → scanned PDF, run OCR
            if len(text) < 100:
                text = ocr_pdf(file_path, max_chars)["text"]
            return text[:max_chars]
        except Exception:
            try:
                import pdfplumber
                with pdfplumber.open(file_path) as pdf:
                    text = "\n".join(p.extract_text() or "" for p in pdf.pages).strip()
                if len(text) < 100:
                    text = ocr_pdf(file_path, max_chars)["text"]
                return text[:max_chars]
            except Exception as e:
                return f"Could not read PDF: {e}"

    if ext in (".docx", ".doc"):
        try:
            from docx import Document
            from blueprints.assistant import _docx_full_text
            doc = Document(file_path)
            return _docx_full_text(doc)[:max_chars]
        except Exception:
            try:
                import fitz
                doc = fitz.open(file_path)
                return "\n".join(page.get_text() for page in doc).strip()[:max_chars]
            except Exception as e:
                return f"Could not read DOCX: {e}"

    if ext in (".pptx", ".ppt"):
        try:
            from blueprints.assistant import _extract_bytes
            with open(file_path, "rb") as f:
                raw = f.read()
            text = _extract_bytes(raw, original_name)
            return text[:max_chars] if text else "Could not extract any text from this PowerPoint file."
        except Exception as e:
            return f"Could not read PPTX: {e}"

    if ext == ".zip":
        try:
            from blueprints.assistant import _extract_bytes
            with open(file_path, "rb") as f:
                raw = f.read()
            return _extract_bytes(raw, original_name)[:max_chars]
        except Exception as e:
            return f"Could not read zip: {e}"

    if ext in (".xlsx", ".xls"):
        # A tabular file lands here only when parquet conversion failed at
        # upload time (e.g. a parsing error) and the raw original bytes got
        # stored instead — this MUST still be parsed as a real spreadsheet,
        # not fall through to the generic text-decode fallback below. An
        # xlsx is a binary zip archive; decoding it as UTF-8 produces
        # garbled noise, which then gets reported back as "corrupted binary
        # data" even though the file is perfectly valid.
        try:
            from blueprints.assistant import _extract_bytes
            with open(file_path, "rb") as f:
                raw = f.read()
            text = _extract_bytes(raw, original_name)
            return text[:max_chars] if text else "Could not extract any data from this Excel file."
        except Exception as e:
            return f"Could not read Excel file: {e}"

    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(max_chars)
    except Exception as e:
        return f"Could not read file: {e}"


# ── Routes ────────────────────────────────────────────────────────────────────

def register_parquet(email: str, src_path: str, name: str, rows=None, cols=None, converted_from=None) -> dict:
    """Add an already-converted Parquet (Parquet Converter) to the user's My Files. Raises ValueError."""
    import shutil
    d = _user_dir(email)
    file_id = uuid.uuid4().hex[:16]
    stored_file = f"{file_id}.parquet"
    dst = os.path.join(d, stored_file)
    with _manifest_lock(email):
        manifest = _load_manifest(email)
        if len(manifest) >= MAX_FILES:
            raise ValueError(f"My Files is full ({MAX_FILES} files). Delete some first.")
        try:
            os.link(src_path, dst)            # same disk → instant, no extra space
        except OSError:
            shutil.copyfile(src_path, dst)
        size = os.path.getsize(dst)
        entry = {"id": file_id, "original_name": name, "original_size": size, "ext": ".parquet",
                 "created": datetime.now(timezone.utc).isoformat(), "stored_as": "parquet",
                 "stored_file": stored_file, "stored_size": size, "type": "tabular",
                 "rows": rows, "cols": cols, "source": "parquet-converter"}
        if converted_from:
            entry["converted_from"] = converted_from
        manifest.insert(0, entry)
        _save_manifest(email, manifest)
    logger.info("[FileHub] %s saved converted %s → %s (%d bytes)", email, name, stored_file, size)
    return entry


# Chat reads of very big Parquet files load only this many rows (a 16-lakh-row file would need
# several GB of RAM in pandas). The row total in the AI context still comes from the file metadata.
AI_MAX_ROWS = int(os.environ.get("FILEHUB_AI_MAX_ROWS", "100000") or 100000)


def _read_parquet_capped(path: str):
    """(DataFrame, total_rows). Reads at most AI_MAX_ROWS rows of a big single-table Parquet."""
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(path)
    total = pf.metadata.num_rows
    if total <= AI_MAX_ROWS or "_sheet" in pf.schema_arrow.names:
        return pd.read_parquet(path), total
    batches, n = [], 0
    for b in pf.iter_batches(batch_size=20000):
        batches.append(b)
        n += b.num_rows
        if n >= AI_MAX_ROWS:
            break
    return pa.Table.from_batches(batches).slice(0, AI_MAX_ROWS).to_pandas(), total


@file_hub_bp.route("/filehub/list", methods=["GET"])
def list_files():
    email = _get_email()
    return jsonify({"files": _load_manifest(email)})


@file_hub_bp.route("/filehub/upload", methods=["POST"])
def upload_file():
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401

    if len(_load_manifest(email)) >= MAX_FILES:
        return jsonify({"error": f"Limit reached ({MAX_FILES} files). Delete some first."}), 400

    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Empty filename"}), 400

    original_name = f.filename
    ext = os.path.splitext(original_name)[1].lower()
    data = f.read()

    if len(data) > MAX_FILE_SIZE:
        return jsonify({"error": "File too large (max 200 MB)"}), 413

    file_id = uuid.uuid4().hex[:16]
    d = _user_dir(email)
    now = datetime.now(timezone.utc).isoformat()

    entry = {
        "id": file_id,
        "original_name": original_name,
        "original_size": len(data),
        "ext": ext,
        "created": now,
    }

    if ext in TABULAR_EXTS:
        try:
            parquet_bytes, rows, cols, sheet_files = _convert_tabular(data, original_name)
            stored_file = f"{file_id}.parquet"
            with open(os.path.join(d, stored_file), "wb") as out:
                out.write(parquet_bytes)
            entry.update({
                "stored_as": "parquet",
                "stored_file": stored_file,
                "stored_size": len(parquet_bytes),
                "type": "tabular",
                "rows": rows,
                "cols": cols,
            })
            if sheet_files:
                # Each sheet also gets its OWN independent parquet file — see
                # _convert_tabular's docstring for why this is required for
                # accurate per-sheet AI reporting, not just an optimization.
                sheets_meta = []
                for i, sf in enumerate(sheet_files):
                    sheet_stored = f"{file_id}.sheet{i}.parquet"
                    with open(os.path.join(d, sheet_stored), "wb") as out:
                        out.write(sf["parquet_bytes"])
                    sheets_meta.append({
                        "name": sf["name"],
                        "stored_file": sheet_stored,
                        "rows": sf["rows"],
                        "cols": sf["cols"],
                    })
                entry["sheets"] = sheets_meta
        except Exception as e:
            logger.warning("Tabular→parquet failed for %s: %s — storing original", original_name, e)
            stored_file = f"{file_id}{ext}"
            with open(os.path.join(d, stored_file), "wb") as out:
                out.write(data)
            entry.update({
                "stored_as": "original",
                "stored_file": stored_file,
                "stored_size": len(data),
                "type": "tabular",
            })
    else:
        stored_file = f"{file_id}{ext}"
        with open(os.path.join(d, stored_file), "wb") as out:
            out.write(data)
        entry.update({
            "stored_as": "original",
            "stored_file": stored_file,
            "stored_size": len(data),
            "type": "document",
        })
        if ext == ".parquet":
            # An uploaded Parquet is a table, not a document — record its size so questions about it
            # go to the computed-answer engine (services/file_sql.py) instead of a text preview.
            try:
                import pyarrow.parquet as pq
                md = pq.ParquetFile(os.path.join(d, stored_file)).metadata
                entry.update({"stored_as": "parquet", "type": "tabular",
                              "rows": md.num_rows, "cols": md.num_columns})
            except Exception as e:
                os.remove(os.path.join(d, stored_file))
                return jsonify({"error": f"This is not a readable Parquet file ({str(e)[:120]})"}), 400

    with _manifest_lock(email):
        manifest = _load_manifest(email)
        if len(manifest) >= MAX_FILES:
            os.remove(os.path.join(d, stored_file))
            return jsonify({"error": f"Limit reached ({MAX_FILES} files). Delete some first."}), 400
        manifest.insert(0, entry)
        _save_manifest(email, manifest)
    logger.info("[FileHub] %s uploaded %s → %s (%d bytes)", email, original_name, stored_file, entry["stored_size"])
    return jsonify({"ok": True, "file": entry})


@file_hub_bp.route("/filehub/<file_id>/download", methods=["GET"])
def download_file(file_id: str):
    from flask import send_file
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    manifest = _load_manifest(email)
    entry = next((e for e in manifest if e["id"] == file_id), None)
    if not entry:
        return jsonify({"error": "File not found"}), 404
    stored = os.path.join(_user_dir(email), entry["stored_file"])
    if not os.path.exists(stored):
        return jsonify({"error": "File missing"}), 404
    return send_file(stored, as_attachment=True, download_name=entry["original_name"])


@file_hub_bp.route("/filehub/<file_id>", methods=["DELETE"])
def delete_file(file_id: str):
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401

    with _manifest_lock(email):
        manifest = _load_manifest(email)
        entry = next((e for e in manifest if e["id"] == file_id), None)
        if not entry:
            return jsonify({"error": "File not found"}), 404

        stored = os.path.join(_user_dir(email), entry["stored_file"])
        try:
            if os.path.exists(stored):
                os.remove(stored)
        except Exception as e:
            logger.warning("Could not delete %s: %s", stored, e)
        for extra in (stored + ".profile.json", stored + ".facts.json", _last_q_path(email, file_id)):   # file_sql caches
            try:
                if os.path.exists(extra):
                    os.remove(extra)
            except OSError:
                pass

        for sheet in entry.get("sheets", []):
            sheet_path = os.path.join(_user_dir(email), sheet["stored_file"])
            try:
                if os.path.exists(sheet_path):
                    os.remove(sheet_path)
            except Exception as e:
                logger.warning("Could not delete sheet file %s: %s", sheet_path, e)

        _save_manifest(email, [e for e in manifest if e["id"] != file_id])
    return jsonify({"ok": True})


def _find_hub_file(email: str, file_id: str):
    """Look up a hub file entry + its on-disk path. Returns (entry, file_path,
    error_response) — error_response is a (payload, status) tuple to return
    as-is when the file couldn't be found."""
    manifest = _load_manifest(email)
    entry = next((e for e in manifest if e["id"] == file_id), None)
    if not entry:
        return None, None, ({"error": "File not found"}, 404)
    file_path = os.path.join(_user_dir(email), entry["stored_file"])
    if not os.path.exists(file_path):
        return None, None, ({"error": "File missing from storage"}, 404)
    return entry, file_path, None


def _sheet_paths(email: str, entry: dict):
    """Build the {"name", "path"} list _read_for_ai needs for independent
    per-sheet reporting, from this entry's "sheets" manifest metadata (see
    _convert_tabular). None if this entry has no per-sheet files (single-sheet
    or a legacy multi-sheet upload predating this storage format)."""
    sheets = entry.get("sheets")
    if not sheets:
        return None
    d = _user_dir(email)
    return [{"name": s["name"], "path": os.path.join(d, s["stored_file"])} for s in sheets]


def _query_context_budget(file_path: str, sheet_list) -> tuple:
    """Return (sheet_list, n_sheets, max_chars) for a file hub query.

    New per-sheet files: sheet_list is a list of {name, path} dicts.
    Legacy combined-parquet multi-sheet files: sheet_list is None but the
    parquet has a '_sheet' column. Without this detection those files are
    treated as 1-sheet → 40000 char budget; a 24-sheet file should get
    24×5000=120000 chars just like a newly uploaded one would.
    """
    if sheet_list:
        n_sheets = len(sheet_list)
    elif file_path.endswith(".parquet"):
        try:
            import pandas as pd
            _meta = pd.read_parquet(file_path, columns=["_sheet"])
            n_sheets = int(_meta["_sheet"].nunique()) if "_sheet" in _meta.columns else 1
        except Exception:
            n_sheets = 1
    else:
        n_sheets = 1
    max_chars = min(120000, max(40000, n_sheets * 5000))
    return n_sheets, max_chars


def _build_file_query_system_prompt(entry: dict, context: str) -> str:
    tabular_info = ""
    # Skip this for multi-sheet files — entry["rows"]/["cols"] are the combined
    # total across every sheet, which contradicts (and can confuse the model
    # away from) the correct per-sheet EXACT counts already in `context`.
    if entry.get("type") == "tabular" and entry.get("rows") and "sheets, listed separately below" not in context:
        tabular_info = f"\nRows: {entry['rows']:,}  Columns: {entry.get('cols', '?')}"

    from blueprints.assistant import _FORMATTING_RULES, _MULTI_FILE_INTEGRITY_RULES, _PRECISION_EXTRACTION_RULES, _FINANCIAL_REPORTING_RULES
    # A .zip stores several inner files as separate "--- FILE: ... ---" blocks —
    # more than one such marker means multiple documents are actually in play here,
    # even though this is nominally "one file" from the hub's point of view.
    integrity_note = _MULTI_FILE_INTEGRITY_RULES if context.count("--- FILE:") > 1 else ""
    return f"""You are Apex, an intelligent AI assistant for RPTech India.
The user is querying a file from their personal document hub.

File: {entry['original_name']}{tabular_info}
Stored as: {entry['stored_as']} ({entry.get('stored_size', 0) // 1024} KB on disk)

ABSOLUTE RULE — NO HALLUCINATION: Answer ONLY from the FILE CONTENT section below. If the requested data is not present in the file, say "Not found in the document." — NEVER invent, guess, estimate, or make up any value. Wrong invented data is catastrophically worse than honestly saying "not found."

FOR "LATEST ENTRY" / "LAST FILLED ROW" QUESTIONS: The FILE CONTENT section starts with a "QUICK REFERENCE" block listing every sheet's latest filled row. Use THAT block to answer — it is the authoritative source. Also, each full sheet section repeats the same data in a "► LATEST FILLED ROW:" line. Copy those exact values. Do NOT guess or infer a different row.

FOR MULTI-SHEET "LIST ALL" QUESTIONS: When asked about all sheets (e.g. "list every employee's latest entry"), you MUST include EVERY sheet listed in the QUICK REFERENCE block — do not skip any. There are {context.count("  [") } sheets total; your answer must have exactly that many entries.

FOR EXACT VALUES: Copy every cell value CHARACTER-FOR-CHARACTER as it appears. Never paraphrase a name, date, task description, or number. If a task says "API integration testing", report exactly "API integration testing" — do not summarize it as "testing work" or similar.
{_FORMATTING_RULES}
{_PRECISION_EXTRACTION_RULES}
{_FINANCIAL_REPORTING_RULES}
{integrity_note}

SAVE FILE INSTRUCTIONS:
If the user asks you to create, write, draft, generate, edit, or save a document
(e.g. "make a summary", "write a report", "save this as a new file"), produce the
full document content and END your response with exactly:

[SAVE:descriptive_filename.txt]
<complete content of the new file>

Rules:
- Only add the [SAVE:...] block when the user explicitly wants to save or create a file.
- Use .txt for plain text, .md for markdown.
- The filename must be short and descriptive (no spaces — use underscores).
- Everything after the [SAVE:filename] line is the file content — write it completely.
- Do NOT use [SAVE:...] for regular Q&A answers.

FILE CONTENT:
{context}"""


@file_hub_bp.route("/filehub/query", methods=["POST"])
def query_file():
    """AI query against a stored file."""
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401

    body = request.get_json(silent=True) or {}
    file_id   = body.get("file_id", "").strip()
    user_input = body.get("input", "").strip()
    model     = body.get("model") or llm_config.DEFAULT_MODEL
    # only models in the active list — a stale/unknown name from the browser must not
    # make Ollama load an extra model into shared memory
    if model not in llm_config.ALLOWED_MODELS:
        model = llm_config.DEFAULT_MODEL
    model = llm_client.route_model(model)   # vLLM: "Apex Flash" -> qwen3-coder

    if not file_id or not user_input:
        return jsonify({"error": "file_id and input required"}), 400

    entry, file_path, err = _find_hub_file(email, file_id)
    if err:
        payload, status = err
        return jsonify(payload), status

    sheet_list = _sheet_paths(email, entry)
    _, max_chars = _query_context_budget(file_path, sheet_list)
    context = _read_for_ai(file_path, entry["original_name"], max_chars=max_chars, sheets=sheet_list)
    system_prompt = _build_file_query_system_prompt(entry, context)

    try:
        answer = llm_client.chat_text(
            model,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_input},
            ],
            keep_alive="0m" if model and "72b" in model else -1,
            options={"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 4096},
            precise=True,
            timeout=1200,
        ).strip()
    except Exception as e:
        logger.error("[FileHub] Ollama error: %s", e)
        return jsonify({"error": "AI service unavailable"}), 500

    answer = answer.split("\nFOLLOWUP:")[0].strip()

    # Detect save intent from AI response
    saved_file_entry = None
    save_match = _SAVE_RE.search(answer)
    if save_match:
        raw_filename = save_match.group(1).strip()
        file_content  = save_match.group(2).strip()
        answer        = answer[:save_match.start()].strip()

        # Sanitise filename
        safe_name = re.sub(r"[^\w.\-]", "_", raw_filename)[:80]
        if not safe_name:
            safe_name = "generated_document.txt"
        ext = os.path.splitext(safe_name)[1].lower() or ".txt"

        try:
            content_bytes = file_content.encode("utf-8")
            file_id   = uuid.uuid4().hex[:16]
            d         = _user_dir(email)
            stored_file = f"{file_id}{ext}"
            with open(os.path.join(d, stored_file), "wb") as out:
                out.write(content_bytes)

            saved_file_entry = {
                "id":            file_id,
                "original_name": safe_name,
                "original_size": len(content_bytes),
                "ext":           ext,
                "created":       datetime.now(timezone.utc).isoformat(),
                "stored_as":     "original",
                "stored_file":   stored_file,
                "stored_size":   len(content_bytes),
                "type":          "document",
            }

            with _manifest_lock(email):
                manifest_now = _load_manifest(email)
                manifest_now.insert(0, saved_file_entry)
                _save_manifest(email, manifest_now)
            logger.info("[FileHub] AI auto-saved %s for %s (%d bytes)", safe_name, email, len(content_bytes))
        except Exception as exc:
            logger.error("[FileHub] Auto-save failed: %s", exc)
            saved_file_entry = None

    return jsonify({"answer": answer, "saved_file": saved_file_entry})


# ── Big table files: computed answers (services/file_sql.py) ─────────────────
def _use_sql_engine(entry: dict, file_path: str) -> bool:
    """Single-table Parquet big enough that a text preview can't hold it → compute the answer instead."""
    if os.environ.get("FILE_SQL_ENABLED", "1") == "0":
        return False
    if entry.get("type") != "tabular" or entry.get("sheets") or not file_path.endswith(".parquet"):
        return False
    try:
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(file_path)
        if "_sheet" in pf.schema_arrow.names:
            return False
        from services import file_sql
        return pf.metadata.num_rows >= file_sql.MIN_ROWS
    except Exception:
        return False


def _last_q_path(email: str, file_id: str) -> str:
    return os.path.join(_user_dir(email), f".{file_id}.lastq.json")


def _sql_answer_stream(email: str, entry: dict, file_path: str, user_input: str, model: str = ""):
    """SSE events for a computed answer. Returns True when it answered, False for NOSQL (caller falls back)."""
    import queue
    import threading
    from blueprints.assistant import _sse_step
    from services import file_sql
    from services import sap_sales_query as ssq

    name = entry["original_name"]
    ui = ssq.english_periods(user_input)
    previous = None
    try:
        with open(_last_q_path(email, entry["id"])) as f:
            prev = json.load(f)
        if file_sql.is_follow_up(user_input):
            previous = prev
    except Exception:
        pass

    if not os.path.exists(file_path + ".profile.json"):
        yield _sse_step(f"Learning the columns of {name} (first question only)...")
    else:
        yield _sse_step(f"Reading the columns of {name}...")

    events: queue.Queue = queue.Queue()
    box = {}

    def work():
        try:
            box["res"] = file_sql.run_question(file_path, name, ui, previous, step=lambda l: events.put(l))
        except Exception as exc:
            logger.exception("[FileSQL] crashed on %s", name)
            box["res"] = {"ok": False, "error": f"Something went wrong while computing the answer ({str(exc)[:200]})."}
        finally:
            events.put(None)

    threading.Thread(target=work, daemon=True).start()
    while True:
        try:
            label = events.get(timeout=10)
        except queue.Empty:
            yield ": hb\n\n"
            continue
        if label is None:
            break
        yield _sse_step(label)

    res = box["res"]
    if res.get("nosql"):
        return False

    saved_file = None
    if res.get("ok"):
        try:
            with open(_last_q_path(email, entry["id"]), "w") as f:
                json.dump({"q": user_input, "sql": res.get("base_sql") or res["sql"], "report": res.get("report")}, f)
        except OSError:
            pass
        text = file_sql.to_markdown(res, name)
        if (file_sql.wants_export(user_input) or res.get("report")) and res["rows"]:
            yield _sse_step("Writing the Excel file...")
            try:
                saved_file = _save_result_excel(email, res, name, user_input)
                text += file_sql.export_note(res, saved_file.get("rows", 0), "My Files", saved_file["original_name"])
            except Exception as exc:
                logger.warning("[FileSQL] Excel export failed: %s", exc)
                text += f"\n\n_Could not save the Excel file: {str(exc)[:150]}_"
    else:
        text = "⚠️ " + res.get("error", "Could not answer this question.")
        if res.get("sql"):
            text += f"\n\n**Last query tried:**\n\n```sql\n{res['sql']}\n```"
    yield f"data: {json.dumps({'t': text})}\n\n"
    # "which brand is best and WHY", "insights", "recommendations" → exact table above + short explanation
    if res.get("ok") and res.get("rows") and not res.get("report") and file_sql.wants_explanation(user_input):
        yield _sse_step("Writing the explanation (figures checked against the data)...")
        box2 = {}

        def explain():
            try:
                box2["t"] = file_sql.checked_explanation(file_path, name, user_input, text,
                                                         model or llm_config.DEFAULT_MODEL, res=res)
            except Exception as exc:
                logger.warning("[FileSQL] explanation failed: %s", exc)
            finally:
                box2["done"] = True

        th = threading.Thread(target=explain, daemon=True)
        th.start()
        while not box2.get("done"):
            th.join(timeout=10)
            if not box2.get("done"):
                yield ": hb\n\n"
        expl = (box2.get("t") or "").strip()
        if expl:
            add = "\n\n### What this means\n\n" + expl
            text += add
            yield f"data: {json.dumps({'t': add})}\n\n"
    yield f"data: {json.dumps({'done': True, 'clean': text, 'next_actions': [], 'saved_file': saved_file})}\n\n"
    return True


def _save_result_excel(email: str, res: dict, source_name: str, question: str) -> dict:
    from services import file_sql
    base = re.sub(r"[^\w\-]+", "_", os.path.splitext(source_name)[0])[:30].strip("_") or "file"
    words = re.sub(r"[^\w]+", "_", question.lower())[:40].strip("_")
    nice = f"{base}_{words}.xlsx"
    if res.get("report"):
        nice = re.sub(r"\W+", "_", res["report"]) + f"_{words}.xlsx"
    file_id = uuid.uuid4().hex[:16]
    d = _user_dir(email)
    stored_file = f"{file_id}.xlsx"
    path = os.path.join(d, stored_file)
    written = file_sql.write_excel(res, path)
    size = os.path.getsize(path)
    entry = {"id": file_id, "original_name": nice, "original_size": size, "ext": ".xlsx",
             "created": datetime.now(timezone.utc).isoformat(), "stored_as": "original",
             "stored_file": stored_file, "stored_size": size, "type": "document",
             "rows": written, "cols": len(res["columns"]), "source": "file-question-export"}
    with _manifest_lock(email):
        manifest = _load_manifest(email)
        if len(manifest) >= MAX_FILES:
            os.remove(path)
            raise ValueError(f"My Files is full ({MAX_FILES} files) — delete some first")
        manifest.insert(0, entry)
        _save_manifest(email, manifest)
    logger.info("[FileSQL] %s exported %d rows → %s", email, len(res["rows"]), nice)
    return entry


@file_hub_bp.route("/filehub/query-stream", methods=["POST"])
def query_file_stream():
    """SSE version of /filehub/query — emits 'Reading <file>...' / 'Analyzing
    document...' step events, then streams the answer token-by-token."""
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401

    body       = request.get_json(silent=True) or {}
    file_id    = body.get("file_id", "").strip()
    user_input = body.get("input", "").strip()
    from blueprints.assistant import _resolve_model
    model      = _resolve_model(body.get("model", ""), user_input, "myfiles")

    if not file_id or not user_input:
        return jsonify({"error": "file_id and input required"}), 400

    entry, file_path, err = _find_hub_file(email, file_id)
    if err:
        payload, status = err
        return jsonify(payload), status

    ollama_url = llm_config.OLLAMA_API_URL  # legacy arg, unused — llm_client picks the server

    def _generate():
        from blueprints.assistant import _sse_step, _stream_tokens_and_finalize

        if _use_sql_engine(entry, file_path):
            done = yield from _sql_answer_stream(email, entry, file_path, user_input, model)
            if done:
                return
            # Not a data question ("what is this file about") → answer from the exact column profile
            from services import file_sql
            yield _sse_step("Analyzing the file...")
            messages = [
                {"role": "system", "content": file_sql.OVERVIEW_PROMPT
                 + file_sql.overview_context(file_path, entry["original_name"])},
                {"role": "user", "content": user_input},
            ]
            yield from _stream_tokens_and_finalize(messages, model, ollama_url, email, "myfiles", None, user_input)
            return
        yield _sse_step(f"Reading {entry['original_name']}...")
        sheet_list = _sheet_paths(email, entry)
        _, max_chars = _query_context_budget(file_path, sheet_list)
        context = _read_for_ai(file_path, entry["original_name"], max_chars=max_chars, sheets=sheet_list)
        system_prompt = _build_file_query_system_prompt(entry, context)

        yield _sse_step("Analyzing document...")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_input},
        ]
        # No conv_store here — filehub queries are per-file Q&A, same as the
        # existing non-streaming /filehub/query route (no cross-turn history).
        yield from _stream_tokens_and_finalize(messages, model, ollama_url, email, "myfiles", None, user_input)

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
