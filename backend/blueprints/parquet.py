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

_MB, _GB = 1024 * 1024, 1024 * 1024 * 1024


def _env_bytes(name: str, default: int) -> int:
    try:
        v = int(os.environ.get(name, "") or 0)
        return v if v > 0 else default
    except ValueError:
        return default


# Limits come from env (backend/.env) so they can change without a code edit.
MAX_STREAM_SIZE = _env_bytes("PARQUET_MAX_BYTES", 5 * _GB)        # CSV/TSV/.xlsx/.zip, streamed (parquet_stream)
MAX_SIZE = _env_bytes("PARQUET_INMEM_MAX_BYTES", 500 * _MB)       # .xls/.json, parsed in memory with pandas
MAX_ZIP_UNCOMPRESSED = _env_bytes("PARQUET_ZIP_MAX_UNCOMPRESSED", 4 * MAX_STREAM_SIZE)
CHUNK_SIZE = 8 * _MB           # what the browser sends (told via /parquet/limits)
MAX_CHUNK = 10 * _MB
BROWSER_MAX = 10 * _MB         # smaller files are converted in the browser
TMP_BASE = os.environ.get("PARQUET_TMP_DIR") or "/tmp/apex_parquet"
STREAM_EXTS = (".csv", ".tsv", ".xlsx", ".xlsm", ".zip")


def _ext(filename: str) -> str:
    return os.path.splitext((filename or "").lower())[1]


def _limit_for(filename: str) -> int:
    return MAX_STREAM_SIZE if _ext(filename) in STREAM_EXTS else MAX_SIZE


def _fmt(n: int) -> str:
    return f"{n / _GB:.1f} GB" if n >= _GB else f"{n / _MB:.0f} MB"


def _too_large(filename: str, size: int):
    limit = _limit_for(filename)
    msg = f"File too large: {_fmt(size)}. The limit for {_ext(filename) or 'this'} files is {_fmt(limit)}."
    if limit == MAX_SIZE:
        msg += f" Save it as .xlsx or CSV (or zip it) to convert files up to {_fmt(MAX_STREAM_SIZE)}."
    return jsonify({"error": msg}), 413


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

@parquet_bp.route("/parquet/limits", methods=["GET"])
def limits():
    """Size limits the page shows/enforces before uploading (same numbers the server checks)."""
    from services import parquet_stream
    if os.path.isdir(TMP_BASE):
        parquet_stream.sweep_stale(TMP_BASE)
    return jsonify({"max_bytes": MAX_STREAM_SIZE, "inmem_max_bytes": MAX_SIZE, "chunk_bytes": CHUNK_SIZE,
                    "browser_max_bytes": BROWSER_MAX, "stream_exts": list(STREAM_EXTS)})


@parquet_bp.route("/parquet/chunk", methods=["POST"])
def upload_chunk():
    """Receive one chunk and save it to a temp directory (resumable: see /parquet/chunks)."""
    upload_id = request.form.get("upload_id", "").strip()
    filename = os.path.basename(request.form.get("filename", "upload.xlsx").replace("\\", "/")) or "upload"
    try:
        chunk_index = int(request.form.get("chunk_index", 0))
        total_chunks = int(request.form.get("total_chunks", 1))
        file_size = int(request.form.get("file_size") or 0)
    except ValueError:
        return jsonify({"error": "Invalid chunk numbers"}), 400

    if not upload_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", upload_id):
        return jsonify({"error": "Invalid upload_id"}), 400
    if "chunk" not in request.files:
        return jsonify({"error": "No chunk in request"}), 400
    if total_chunks < 1 or not 0 <= chunk_index < total_chunks:
        return jsonify({"error": "Invalid chunk index"}), 400
    if file_size > _limit_for(filename):
        return _too_large(filename, file_size)

    chunk_data = request.files["chunk"].read()
    if len(chunk_data) > MAX_CHUNK:
        return jsonify({"error": "Chunk too large"}), 413

    d = _tmp_dir(upload_id)
    os.makedirs(d, exist_ok=True)

    meta_path = os.path.join(d, "meta.json")
    if not os.path.exists(meta_path):
        from services import parquet_stream
        parquet_stream.sweep_stale(TMP_BASE)
        tmp = meta_path + f".{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump({"filename": filename, "total_chunks": total_chunks, "email": _email(),
                       "file_size": file_size}, f)
        os.replace(tmp, meta_path)
    else:
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            meta = {}
        if meta.get("email") and meta["email"] != _email():
            return jsonify({"error": "Upload not found or expired"}), 404
        if meta.get("total_chunks") != total_chunks or meta.get("filename") != filename:
            return jsonify({"error": "This upload belongs to a different file. Please start again."}), 409
        if os.path.exists(os.path.join(d, "status.json")):
            return jsonify({"error": "This upload is already being converted."}), 409

    # written under a temp name and renamed, so a half-received chunk never counts as received
    final = os.path.join(d, f"chunk_{chunk_index:06d}")
    tmp = final + f".{os.getpid()}.part"
    with open(tmp, "wb") as f:
        f.write(chunk_data)
    os.replace(tmp, final)

    return jsonify({"ok": True, "chunk_index": chunk_index, "total_chunks": total_chunks})


@parquet_bp.route("/parquet/chunks/<upload_id>", methods=["GET"])
def upload_chunks(upload_id):
    """Which chunks the server already has — the page skips them when the same file is picked again."""
    from services import parquet_stream
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    got = parquet_stream.received_chunks(d)
    return jsonify({"received": sorted(got), "sizes": {str(k): v for k, v in got.items()},
                    "total_chunks": meta.get("total_chunks"), "filename": meta.get("filename"),
                    "file_size": meta.get("file_size"),
                    "started": os.path.exists(os.path.join(d, "status.json"))})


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


def _start_job(upload_id: str):
    """Chunked CSV/TSV/.xlsx/.zip → background streaming job (separator sniffing, broken-row repair,
    low RAM). None = not that case (.xls/.json use the in-memory pandas path)."""
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    filename = meta.get("filename", "")
    if _ext(filename) not in STREAM_EXTS:
        return None
    from services import parquet_stream
    st = parquet_stream.read_status(d) or {}
    if st.get("state") in ("running", "done"):
        return jsonify({"job": upload_id}), 202
    total = int(meta["total_chunks"])
    got = parquet_stream.received_chunks(d)
    size = sum(got.values())
    if size > _limit_for(filename):
        _cleanup(upload_id)
        return _too_large(filename, size)
    missing = total - len([i for i in got if i < total])
    if missing:
        return jsonify({"error": f"Upload incomplete: {missing} of {total} parts missing. "
                                 "Select the same file again to finish the upload."}), 400
    for name in os.listdir(d):                       # a retried job starts clean
        if name in ("status.json", "cancel"):
            os.remove(os.path.join(d, name))
    parquet_stream.start_job(d, total, filename, meta.get("file_size") or None, MAX_ZIP_UNCOMPRESSED)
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


def _outputs(d: str):
    from services import parquet_stream
    st = parquet_stream.read_status(d) or {}
    if st.get("state") != "done":
        return None
    outs = st.get("outputs") or ([{"file": "result.parquet", "name": "result.parquet",
                                   "rows": st.get("rows"), "cols": st.get("cols")}] if st.get("rows") is not None else [])
    return [o for o in outs if os.path.exists(os.path.join(d, o["file"]))]


@parquet_bp.route("/parquet/result/<upload_id>", methods=["GET"])
def big_result(upload_id):
    """Download one finished Parquet (?file=N, default 0). Files stay until /parquet/cleanup or 6 h."""
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    outs = _outputs(d)
    try:
        idx = int(request.args.get("file", 0))
    except ValueError:
        idx = -1
    if not outs or not 0 <= idx < len(outs):
        return jsonify({"error": "Result not ready or already removed. Please convert the file again."}), 409
    o = outs[idx]
    path = os.path.join(d, o["file"])
    from urllib.parse import quote
    from flask import Response
    size = os.path.getsize(path)
    os.utime(d)                                       # keep it away from the stale sweep a bit longer

    def stream():
        with open(path, "rb") as fh:
            while True:
                buf = fh.read(4 * 1024 * 1024)
                if not buf:
                    break
                yield buf

    return Response(stream(), mimetype="application/octet-stream", headers={
        "Content-Length": str(size),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(o['name'])}"})


@parquet_bp.route("/parquet/save/<upload_id>", methods=["POST"])
def save_to_my_files(upload_id):
    """Copy the finished Parquet file(s) into the user's My Files."""
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    outs = _outputs(d)
    if not outs:
        return jsonify({"error": "Result not ready or already removed. Please convert the file again."}), 409
    which = (request.get_json(silent=True) or {}).get("file", "all")
    if which != "all":
        try:
            outs = [outs[int(which)]]
        except (ValueError, IndexError, TypeError):
            return jsonify({"error": "Unknown file"}), 400
    email = _email()
    if not email or email == "anon":
        return jsonify({"error": "Not signed in"}), 401
    from blueprints.file_hub import register_parquet
    saved = []
    try:
        for o in outs:
            saved.append(register_parquet(email, os.path.join(d, o["file"]), o["name"], o.get("rows"),
                                          o.get("cols"), converted_from=meta.get("filename")))
    except ValueError as e:
        return jsonify({"error": str(e), "saved": saved}), 400
    logger.info("[Parquet] %s saved %d file(s) from %s to My Files", email, len(saved), meta.get("filename"))
    return jsonify({"ok": True, "saved": saved})


@parquet_bp.route("/parquet/cleanup/<upload_id>", methods=["POST"])
def cleanup_job(upload_id):
    """Cancel a running job / delete an upload and its results (page: Cancel, Convert another)."""
    from services import parquet_stream
    d, meta = _job_dir(upload_id)
    if d is None:
        return meta
    if (parquet_stream.read_status(d) or {}).get("state") == "running":
        parquet_stream.request_cancel(d)              # the job stops at its next progress step
        return jsonify({"ok": True, "cancelling": True})
    _cleanup(upload_id)
    return jsonify({"ok": True})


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
        return _too_large(filename, len(data))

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
            big = _start_job(upload_id)
            if big is not None:
                return big
            data, filename = _assemble(upload_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if len(data) > MAX_SIZE:
        return _too_large(filename, len(data))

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
