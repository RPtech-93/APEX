"""Parquet converter — server-side processing for large files (pandas + pyarrow)."""
import io
import json
import logging
import os
import re
import shutil

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from flask import Blueprint, jsonify, request, send_file

logger = logging.getLogger("apex")
parquet_bp = Blueprint("parquet", __name__)

MAX_SIZE = 500 * 1024 * 1024   # 500 MB — Excel/JSON and small CSV, parsed in memory with pandas
MAX_CSV_SIZE = 2 * 1024 * 1024 * 1024   # 2 GB — big CSV/TSV, streamed (services/parquet_stream.py)
BIG_CSV = 100 * 1024 * 1024    # chunked CSV/TSV above this goes the streaming way
MAX_CHUNK = 10 * 1024 * 1024   # 10 MB per chunk (frontend sends 8 MB)
TMP_BASE = "/tmp/apex_parquet"


def _tmp_dir(upload_id: str) -> str:
    return os.path.join(TMP_BASE, upload_id)


# ── Header row detection ──────────────────────────────────────────────────────

def _find_header_row(raw_df: pd.DataFrame) -> int:
    """Scan first 20 rows to find the one most likely to be a header.

    Headers tend to be rows where most cells are non-null strings.
    Title rows are usually 1-2 cells wide; data rows mix types.
    """
    best_idx, best_score = 0, -1
    ncols = len(raw_df.columns)
    for i in range(min(20, len(raw_df))):
        row = raw_df.iloc[i]
        non_null = int(row.notna().sum())
        # Strongly favour rows where most cells are non-empty strings (header-like)
        str_vals = sum(1 for v in row if isinstance(v, str) and v.strip())
        # Coverage: prefer rows that fill most of the columns
        coverage = non_null / max(ncols, 1)
        score = str_vals * 2 + coverage * ncols
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx


def _read_sheet(buf: io.BytesIO, sheet_name, engine: str = "openpyxl") -> pd.DataFrame:
    """Read one Excel sheet with automatic header-row detection.
    For .xlsx, streams rows via openpyxl's read_only mode instead of
    pandas.read_excel: some real-world sheets report Excel dimensions far
    beyond their actual content (e.g. a stray table pasted a million rows
    down), and pandas' non-read_only engine parses full cell/style objects
    for every one of those rows up front -- enough to exhaust memory before
    any data reaches this function. Streaming and skipping fully-blank rows
    as we go avoids that entirely, at equivalent speed for normal sheets."""
    if engine == "xlrd":
        buf.seek(0)
        raw = pd.read_excel(buf, sheet_name=sheet_name, header=None, engine=engine)
        if raw.empty:
            return pd.DataFrame()
    else:
        import openpyxl as _openpyxl
        buf.seek(0)
        wb = _openpyxl.load_workbook(buf, read_only=True, data_only=True)
        ws = wb[sheet_name]
        rows = [row for row in ws.iter_rows(values_only=True) if any(v is not None for v in row)]
        wb.close()
        if not rows:
            return pd.DataFrame()
        raw = pd.DataFrame(rows)
    header_row = _find_header_row(raw)
    header = raw.iloc[header_row]
    df = raw.iloc[header_row + 1:].reset_index(drop=True)
    df.columns = [f"col_{j}" if pd.isna(c) or not str(c).strip() else str(c) for j, c in enumerate(header)]
    # Drop fully-empty rows only. A column that's blank across every row is
    # still a real column in the source sheet -- dropping it here would make
    # every downstream row/column count and preview silently disagree with
    # the actual Excel file's shape.
    df = df.dropna(how="all").reset_index(drop=True)
    return df


def _read_all_sheets(data: bytes, filename: str) -> dict:
    """Read every sheet from an Excel/CSV/JSON file.

    Returns {sheet_name: DataFrame}. Empty sheets are skipped.
    """
    name = filename.lower()
    buf = io.BytesIO(data)

    if name.endswith(".csv") or name.endswith(".tsv"):
        sep = "\t" if name.endswith(".tsv") else ","
        return {"data": pd.read_csv(buf, sep=sep, low_memory=False)}

    if name.endswith(".json"):
        return {"data": pd.read_json(buf)}

    # .xls (old binary format) needs xlrd; .xlsx uses openpyxl
    engine = "xlrd" if name.endswith(".xls") else "openpyxl"

    # Excel — read all sheets
    buf.seek(0)
    xl = pd.ExcelFile(buf, engine=engine)
    sheets = {}
    for sname in xl.sheet_names:
        try:
            df = _read_sheet(buf, sname, engine=engine)
            if len(df) > 0:
                sheets[sname] = df
        except Exception as e:
            logger.warning("Could not read sheet %r: %s", sname, e)

    return sheets if sheets else {"Sheet1": pd.DataFrame()}


# ── Type inference ────────────────────────────────────────────────────────────

def _smart_cast(series: pd.Series) -> pd.Series:
    """Upgrade object columns to int64/float64 where ≥90 % of values parse as numbers.

    - All values integer → int64 (no NaN) or float64 (with NaN)
    - Mostly float → float64
    - Otherwise → str (empty string for nulls, not the literal "nan")
    """
    if series.dtype != object:
        return series

    non_null_mask = series.notna()
    non_null_count = int(non_null_mask.sum())
    if non_null_count == 0:
        return series.fillna("").astype(str)

    numeric = pd.to_numeric(series, errors="coerce")
    parseable = int(numeric[non_null_mask].notna().sum())
    ratio = parseable / non_null_count

    if ratio >= 0.9:
        has_nan = numeric.isna().any()
        if has_nan:
            return numeric          # float64 — the only type that holds NaN
        valid = numeric.dropna()
        if len(valid) and (valid % 1 == 0).all():
            return numeric.astype("int64")  # pure integers, no nulls
        return numeric              # float64

    return series.fillna("").astype(str)


def _dedupe_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Suffix repeated column names so every name is unique.

    Parquet's schema requires unique column names — pyarrow raises
    ValueError("Duplicate column names found") and refuses to write the
    file at all otherwise. Seen directly on a real file: a sheet with
    "User Name" repeated 4 times. Renaming (not dropping) preserves every
    column's data; only the label changes, and only for the duplicates."""
    counts = {}
    new_cols = []
    for c in df.columns:
        key = str(c)
        if key not in counts:
            counts[key] = 1
            new_cols.append(c)
        else:
            counts[key] += 1
            new_cols.append(f"{c} ({counts[key]})")
    df = df.copy()
    df.columns = new_cols
    return df

def _df_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    """Cast every column to its best-fit type before writing to parquet.

    Iterates and assigns by POSITION (iloc/isetitem), not by column name.
    Real-world spreadsheets sometimes have duplicate header names (seen
    directly: a sheet with four columns literally named "User Name") —
    df[col] / df[col]=... on a duplicate name returns/expects a DataFrame
    instead of a Series and crashes with "'DataFrame' object has no
    attribute 'dtype'", which silently aborted conversion for the whole
    file. Positional access is unambiguous regardless of name collisions."""
    df = _dedupe_columns(df)
    for i in range(len(df.columns)):
        df.isetitem(i, _smart_cast(df.iloc[:, i]))
    buf = io.BytesIO()
    table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, buf, compression="snappy")
    return buf.getvalue()


# ── Chunk assembly ────────────────────────────────────────────────────────────

def _assemble(upload_id: str):
    """Assemble chunks into a single bytes object; returns (data_bytes, filename)."""
    d = _tmp_dir(upload_id)
    meta_path = os.path.join(d, "meta.json")
    if not os.path.exists(meta_path):
        raise ValueError("Upload session not found or expired")
    with open(meta_path) as f:
        meta = json.load(f)
    filename = meta["filename"]
    total = int(meta["total_chunks"])
    buf = io.BytesIO()
    for i in range(total):
        p = os.path.join(d, f"chunk_{i:06d}")
        if not os.path.exists(p):
            raise ValueError(f"Missing chunk {i} of {total}")
        with open(p, "rb") as fh:
            buf.write(fh.read())
    buf.seek(0)
    return buf.read(), filename


def _cleanup(upload_id: str):
    try:
        shutil.rmtree(_tmp_dir(upload_id), ignore_errors=True)
    except Exception:
        pass


# ── Schema helpers ────────────────────────────────────────────────────────────

def _df_to_schema(df: pd.DataFrame):
    type_map = {"int64": "int", "float64": "float", "bool": "bool", "datetime64": "date"}
    cols = []
    for col in df.columns:
        dtype = str(df[col].dtype)
        mapped = next((v for k, v in type_map.items() if dtype.startswith(k)), "string")
        cols.append({"name": str(col), "orig": str(col), "type": mapped})
    return cols


def _apply_schema(df: pd.DataFrame, schema_override: dict) -> pd.DataFrame:
    for col, typ in schema_override.items():
        if col not in df.columns:
            continue
        try:
            if typ == "int":
                df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
            elif typ == "float":
                df[col] = pd.to_numeric(df[col], errors="coerce")
            elif typ == "bool":
                df[col] = df[col].astype(bool)
            elif typ == "date":
                df[col] = pd.to_datetime(df[col], errors="coerce")
        except Exception:
            pass
    return df


# ── Routes ────────────────────────────────────────────────────────────────────

@parquet_bp.route("/parquet/chunk", methods=["POST"])
def upload_chunk():
    """Receive one chunk and save it to a temp directory."""
    upload_id = request.form.get("upload_id", "").strip()
    chunk_index = int(request.form.get("chunk_index", 0))
    total_chunks = int(request.form.get("total_chunks", 1))
    filename = request.form.get("filename", "upload.xlsx")

    if not upload_id or len(upload_id) > 64:
        return jsonify({"error": "Invalid upload_id"}), 400
    if "chunk" not in request.files:
        return jsonify({"error": "No chunk in request"}), 400

    if not re.fullmatch(r"[A-Za-z0-9_-]+", upload_id):
        return jsonify({"error": "Invalid upload_id"}), 400
    try:
        file_size = int(request.form.get("file_size") or 0)
    except ValueError:
        file_size = 0
    limit = MAX_CSV_SIZE if _is_csv(filename) else MAX_SIZE
    if file_size > limit:
        return jsonify({"error": f"File too large (max {limit // (1024 * 1024)} MB for this file type)"}), 413

    chunk_data = request.files["chunk"].read()
    if len(chunk_data) > MAX_CHUNK:
        return jsonify({"error": "Chunk too large"}), 413

    d = _tmp_dir(upload_id)
    os.makedirs(d, exist_ok=True)

    meta_path = os.path.join(d, "meta.json")
    if not os.path.exists(meta_path):
        from services import parquet_stream
        parquet_stream.sweep_stale(TMP_BASE)
        with open(meta_path, "w") as f:
            json.dump({"filename": filename, "total_chunks": total_chunks, "email": _email()}, f)

    with open(os.path.join(d, f"chunk_{chunk_index:06d}"), "wb") as f:
        f.write(chunk_data)

    return jsonify({"ok": True, "chunk_index": chunk_index, "total_chunks": total_chunks})


def _is_csv(filename: str) -> bool:
    return (filename or "").lower().endswith((".csv", ".tsv"))


def _email() -> str:
    from services.rbac_decorators import current_identity
    return (current_identity()[0] or "").strip().lower()


def _job_dir(upload_id: str):
    """(dir, meta) for the caller's own upload, or (None, error response)."""
    if not upload_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", upload_id):
        return None, (jsonify({"error": "Invalid upload_id"}), 400)
    d = _tmp_dir(upload_id)
    try:
        with open(os.path.join(d, "meta.json")) as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None, (jsonify({"error": "Upload not found or expired"}), 404)
    if meta.get("email") and meta["email"] != _email():
        return None, (jsonify({"error": "Upload not found or expired"}), 404)
    return d, meta


def _start_big_csv(upload_id: str):
    """Chunked CSV/TSV over BIG_CSV → background streaming job. None = not that case (use pandas)."""
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    if not _is_csv(meta.get("filename", "")):
        return None
    total = int(meta["total_chunks"])
    size = sum(os.path.getsize(os.path.join(d, f"chunk_{i:06d}"))
               for i in range(total) if os.path.exists(os.path.join(d, f"chunk_{i:06d}")))
    if size <= BIG_CSV:
        return None
    if size > MAX_CSV_SIZE:
        _cleanup(upload_id)
        return jsonify({"error": "File too large (max 2048 MB for CSV)"}), 413
    from services import parquet_stream
    if (parquet_stream.read_status(d) or {}).get("state") in ("running", "done"):
        return jsonify({"job": upload_id}), 202
    parquet_stream.start_job(d, total, meta["filename"])
    return jsonify({"job": upload_id}), 202


@parquet_bp.route("/parquet/status/<upload_id>", methods=["GET"])
def big_status(upload_id):
    from services import parquet_stream
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    st = parquet_stream.read_status(d)
    if not st:
        return jsonify({"error": "Job not found"}), 404
    st.pop("pid", None)
    return jsonify(st)


@parquet_bp.route("/parquet/result/<upload_id>", methods=["GET"])
def big_result(upload_id):
    """Download the finished Parquet; the upload folder is removed after it is sent."""
    from services import parquet_stream
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    st = parquet_stream.read_status(d) or {}
    path = os.path.join(d, "result.parquet")
    if st.get("state") != "done" or not os.path.exists(path):
        return jsonify({"error": "Result not ready"}), 409
    from urllib.parse import quote
    from flask import Response
    name = meta["filename"].rsplit(".", 1)[0] + ".parquet"
    size = os.path.getsize(path)

    def stream():
        try:
            with open(path, "rb") as fh:
                while True:
                    buf = fh.read(4 * 1024 * 1024)
                    if not buf:
                        break
                    yield buf
        finally:
            _cleanup(upload_id)         # sent (or browser gave up) → free the disk

    return Response(stream(), mimetype="application/octet-stream", headers={
        "Content-Length": str(size),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@parquet_bp.route("/parquet/preview", methods=["POST"])
def preview():
    """Return column schema + first 100 rows for schema editing (first sheet only)."""
    try:
        if request.files.get("file"):
            f = request.files["file"]
            data = f.read()
            filename = f.filename
        else:
            upload_id = request.form.get("upload_id", "")
            data, filename = _assemble(upload_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if len(data) > MAX_SIZE:
        return jsonify({"error": "File too large (max 500 MB)"}), 413

    try:
        sheets = _read_all_sheets(data, filename)
    except Exception as e:
        return jsonify({"error": f"Could not parse file: {e}"}), 422

    sheet_name, df = next(iter(sheets.items()))
    cols = _df_to_schema(df)
    preview_df = df.head(100).where(pd.notnull(df.head(100)), None)
    rows = preview_df.astype(str).replace("None", "").to_dict(orient="records")

    return jsonify({
        "columns": cols,
        "rows": rows,
        "total_rows": int(len(df)),
        "file_size": len(data),
        "sheet_count": len(sheets),
        "sheet_names": list(sheets.keys()),
    })


@parquet_bp.route("/parquet/convert", methods=["POST"])
def convert():
    """Convert file to Parquet. Multi-sheet Excel returns a ZIP with one file per sheet."""
    upload_id = None
    try:
        if request.files.get("file"):
            f = request.files["file"]
            data = f.read()
            filename = f.filename
        else:
            upload_id = request.form.get("upload_id", "").strip()
            if not upload_id:
                return jsonify({"error": "No file or upload_id provided"}), 400
            big = _start_big_csv(upload_id)
            if big is not None:
                return big
            data, filename = _assemble(upload_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if len(data) > MAX_SIZE:
        return jsonify({"error": "File too large (max 500 MB)"}), 413

    schema_override = {}
    schema_raw = request.form.get("schema")
    if schema_raw:
        try:
            for col in json.loads(schema_raw):
                schema_override[col["orig"]] = col["type"]
        except Exception:
            pass

    try:
        sheets = _read_all_sheets(data, filename)
    except Exception as e:
        return jsonify({"error": f"Could not parse file: {e}"}), 422

    if upload_id:
        _cleanup(upload_id)

    base_name = filename.rsplit(".", 1)[0]

    if len(sheets) == 1:
        # Single sheet — return one .parquet file (backward compatible)
        sheet_name, df = list(sheets.items())[0]
        if schema_override:
            df = _apply_schema(df, schema_override)
        try:
            parquet_bytes = _df_to_parquet_bytes(df)
        except Exception as e:
            return jsonify({"error": f"Parquet write failed: {e}"}), 500
        return send_file(
            io.BytesIO(parquet_bytes),
            mimetype="application/octet-stream",
            as_attachment=True,
            download_name=base_name + ".parquet",
        )
    else:
        # Multiple sheets — return JSON with one base64-encoded parquet per sheet
        import base64
        result_sheets = []
        for sheet_name, df in sheets.items():
            if schema_override:
                df = _apply_schema(df, schema_override)
            try:
                parquet_bytes = _df_to_parquet_bytes(df)
            except Exception as e:
                logger.warning("Sheet %r skipped: %s", sheet_name, e)
                continue
            safe = re.sub(r"[^\w\-]", "_", str(sheet_name))
            result_sheets.append({
                "name": str(sheet_name),
                "filename": f"{base_name}_{safe}.parquet",
                "data_b64": base64.b64encode(parquet_bytes).decode(),
                "rows": len(df),
                "cols": len(df.columns),
                "size": len(parquet_bytes),
            })

        if not result_sheets:
            return jsonify({"error": "All sheets failed to convert"}), 500

        return jsonify({"multi_sheet": True, "sheets": result_sheets})
