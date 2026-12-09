"""Project Folders — per-user named workspaces with files + AI chat."""
import fcntl, json, logging, os, re, shutil, time, uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import requests
from flask import Blueprint, jsonify, request, session
from services import llm_client
import llm_config

logger = logging.getLogger("apex")
projects_bp = Blueprint("projects", __name__)

STORE_BASE           = os.getenv("APEX_USER_FILES_DIR", "/home/admin/apex/apex-production/user_files")   # staging sets its own
MAX_PROJECTS         = 20
MAX_FILES_PER_PROJECT = 30
MAX_FILE_SIZE        = 200 * 1024 * 1024

TABULAR_EXTS = {".csv", ".tsv", ".xlsx", ".xls", ".json"}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _email_safe(email: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", (email or "anon").lower())[:40]

def _user_dir(email: str) -> str:
    d = os.path.join(STORE_BASE, _email_safe(email))
    os.makedirs(d, exist_ok=True)
    return d

def _projects_base(email: str) -> str:
    d = os.path.join(_user_dir(email), "projects")
    os.makedirs(d, exist_ok=True)
    return d

def _project_dir(email: str, pid: str) -> str:
    d = os.path.join(_projects_base(email), pid)
    os.makedirs(d, exist_ok=True)
    return d

def _get_email() -> str:
    flask_user = session.get("user")
    if flask_user:
        return flask_user
    if request.remote_addr in ("127.0.0.1", "::1"):
        h = request.headers.get("X-User-Email", "").strip()
        if h and "@" in h:
            return h
    return "anon"


# ── Manifest helpers ───────────────────────────────────────────────────────────

def _load_projects(email: str) -> list:
    p = os.path.join(_user_dir(email), "projects_manifest.json")
    if not os.path.exists(p):
        return []
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return []

def _save_projects(email: str, projects: list):
    p = os.path.join(_user_dir(email), "projects_manifest.json")
    with open(p, "w") as f:
        json.dump(projects, f, indent=2)

def _load_files(email: str, pid: str) -> list:
    p = os.path.join(_project_dir(email, pid), "files.json")
    if not os.path.exists(p):
        return []
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return []

def _save_files(email: str, pid: str, files: list):
    p = os.path.join(_project_dir(email, pid), "files.json")
    with open(p, "w") as f:
        json.dump(files, f, indent=2)

@contextmanager
def _files_lock(email: str, pid: str):
    """Serialize read-modify-write of files.json across concurrent uploads (multiple
    gunicorn workers + parallel requests from multi-file upload)."""
    lock_path = os.path.join(_project_dir(email, pid), ".files.lock")
    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)

def _load_history(email: str, pid: str) -> list:
    p = os.path.join(_project_dir(email, pid), "history.json")
    if not os.path.exists(p):
        return []
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return []

def _save_history(email: str, pid: str, history: list):
    p = os.path.join(_project_dir(email, pid), "history.json")
    with open(p, "w") as f:
        json.dump(history[-300:], f, indent=2)  # keep last 300 messages


# ── File conversion (delegates to file_hub — single source of truth) ────────

def _convert_tabular(data: bytes, filename: str):
    from blueprints.file_hub import _convert_tabular as _hub_convert
    return _hub_convert(data, filename)

def _read_for_ai(file_path: str, original_name: str, max_chars: int = 25000, sheets: list = None) -> str:
    from blueprints.file_hub import _read_for_ai as _hub_read
    return _hub_read(file_path, original_name, max_chars=max_chars, sheets=sheets)

def _sheet_paths(project_dir: str, entry: dict):
    """Build the {"name", "path"} list _read_for_ai needs for independent
    per-sheet reporting (see file_hub._convert_tabular / file_hub._sheet_paths
    for why each sheet must be read from its own file, never a combined one)."""
    sheets = entry.get("sheets")
    if not sheets:
        return None
    return [{"name": s["name"], "path": os.path.join(project_dir, s["stored_file"])} for s in sheets]

def _num_ctx_for(messages: list) -> int:
    return llm_config.LLM_CONTEXT_TOKENS  # fixed size everywhere so models never reload
    """Fixed context size for every Ollama call this blueprint makes (map, reduce, and
    quick-mode calls alike). This used to vary per call based on prompt size, bucketed to
    reduce reload churn — but Ollama reuses whatever's already loaded when a request omits
    'options', and only reloads when a request EXPLICITLY asks for a different num_ctx than
    what's resident. So varying num_ctx between our own map/reduce calls was forcing a full
    72b reload on every single call, which is what was actually causing multi-minute stalls
    and (under memory pressure) the worker crashes this was meant to prevent. All batches
    and budgets above (PASS_BUDGET, QUICK_BUDGET) are already sized to fit this value."""
    return 24576


def _ollama_complete(messages: list, num_ctx: int, ollama_url: str, model: str, timeout: int = 400) -> str:
    """Blocking, non-streaming Ollama call — used for intermediate map-pass batches.
    A strict timeout (well under gunicorn's 1800s worker timeout) makes a stuck/slow
    batch fail as a normal, catchable exception instead of the whole worker getting
    killed by gunicorn or the OS OOM-killer with the request just hanging forever."""
    from blueprints.assistant import _track_ollama_usage, _keep_alive_for
    with _track_ollama_usage(model):
        text = llm_client.chat_text(model, messages, keep_alive=_keep_alive_for(model), precise=True,
                                    options={"num_ctx": num_ctx}, timeout=timeout)
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def _auto_save(answer: str, email: str, pid: str, fallback_content: str = "", user_text: str = ""):
    """Detect [SAVE:name] marker in AI answer, persist file, return (clean_answer, entry|None).

    user_text: the original user request — lets parse_save_marker detect an
    explicit row/record count (e.g. "3000+ rows") and expand a generated
    xlsx/csv deterministically instead of trusting the model to type that
    many rows itself (it reliably won't — confirmed directly)."""
    from services.doc_builder import parse_save_marker
    clean, safe_name, ext, content_bytes = parse_save_marker(answer, fallback_content, user_text)
    if safe_name is None:
        return clean, None
    try:
        fid           = uuid.uuid4().hex[:16]
        d             = _project_dir(email, pid)
        stored_file   = f"{fid}{ext}"
        with open(os.path.join(d, stored_file), "wb") as out:
            out.write(content_bytes)
        entry = {
            "id": fid, "original_name": safe_name,
            "original_size": len(content_bytes), "ext": ext,
            "created": datetime.now(timezone.utc).isoformat(),
            "stored_as": "original", "stored_file": stored_file,
            "stored_size": len(content_bytes), "type": "document",
        }
        with _files_lock(email, pid):
            files = _load_files(email, pid)
            files.insert(0, entry)
            _save_files(email, pid, files)
        logger.info("[Projects] AI auto-saved %s (%s bytes) to project %s for %s", safe_name, len(content_bytes), pid, email)
        return clean, entry
    except Exception as exc:
        logger.error("[Projects] Auto-save failed: %s", exc)
        return clean, None


# ── Routes ────────────────────────────────────────────────────────────────────

@projects_bp.route("/projects", methods=["GET"])
def list_projects():
    email    = _get_email()
    projects = _load_projects(email)
    for p in projects:
        files = _load_files(email, p["id"])
        p["file_count"] = len(files)
    return jsonify({"projects": projects})


@projects_bp.route("/projects", methods=["POST"])
def create_project():
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    projects = _load_projects(email)
    if len(projects) >= MAX_PROJECTS:
        return jsonify({"error": f"Limit reached ({MAX_PROJECTS} projects)"}), 400
    body  = request.get_json(silent=True) or {}
    name  = (body.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Project name required"}), 400
    pid = uuid.uuid4().hex[:16]
    _project_dir(email, pid)
    entry = {
        "id":          pid,
        "name":        name,
        "description": (body.get("description") or "").strip(),
        "color":       body.get("color") or "#8b5cf6",
        "created":     datetime.now(timezone.utc).isoformat(),
    }
    projects.insert(0, entry)
    _save_projects(email, projects)
    logger.info("[Projects] %s created project %s (%s)", email, pid, name)
    return jsonify({"ok": True, "project": entry})


@projects_bp.route("/projects/<pid>", methods=["GET"])
def get_project(pid: str):
    email    = _get_email()
    projects = _load_projects(email)
    project  = next((p for p in projects if p["id"] == pid), None)
    if not project:
        return jsonify({"error": "Project not found"}), 404
    files   = _load_files(email, pid)
    history = _load_history(email, pid)
    return jsonify({"project": project, "files": files, "history": history})


@projects_bp.route("/projects/<pid>", methods=["DELETE"])
def delete_project(pid: str):
    email    = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    projects = _load_projects(email)
    if not any(p["id"] == pid for p in projects):
        return jsonify({"error": "Project not found"}), 404
    try:
        shutil.rmtree(os.path.join(_projects_base(email), pid), ignore_errors=True)
    except Exception as e:
        logger.warning("[Projects] Could not remove dir for %s: %s", pid, e)
    _save_projects(email, [p for p in projects if p["id"] != pid])
    return jsonify({"ok": True})


@projects_bp.route("/projects/<pid>/upload", methods=["POST"])
def upload_to_project(pid: str):
    email    = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    projects = _load_projects(email)
    if not any(p["id"] == pid for p in projects):
        return jsonify({"error": "Project not found"}), 404
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f             = request.files["file"]
    original_name = f.filename
    ext           = os.path.splitext(original_name)[1].lower()
    data          = f.read()
    if len(data) > MAX_FILE_SIZE:
        return jsonify({"error": "File too large (max 200 MB)"}), 413
    file_id = uuid.uuid4().hex[:16]
    d       = _project_dir(email, pid)
    now     = datetime.now(timezone.utc).isoformat()
    entry   = {"id": file_id, "original_name": original_name, "original_size": len(data), "ext": ext, "created": now}
    if ext in TABULAR_EXTS:
        try:
            pq, rows, cols, sheet_files = _convert_tabular(data, original_name)
            sf = f"{file_id}.parquet"
            with open(os.path.join(d, sf), "wb") as out: out.write(pq)
            entry.update({"stored_as": "parquet", "stored_file": sf, "stored_size": len(pq), "type": "tabular", "rows": rows, "cols": cols})
            if sheet_files:
                sheets_meta = []
                for i, sheet in enumerate(sheet_files):
                    sheet_stored = f"{file_id}.sheet{i}.parquet"
                    with open(os.path.join(d, sheet_stored), "wb") as out:
                        out.write(sheet["parquet_bytes"])
                    sheets_meta.append({"name": sheet["name"], "stored_file": sheet_stored, "rows": sheet["rows"], "cols": sheet["cols"]})
                entry["sheets"] = sheets_meta
        except Exception:
            sf = f"{file_id}{ext}"
            with open(os.path.join(d, sf), "wb") as out: out.write(data)
            entry.update({"stored_as": "original", "stored_file": sf, "stored_size": len(data), "type": "tabular"})
    else:
        sf = f"{file_id}{ext}"
        with open(os.path.join(d, sf), "wb") as out: out.write(data)
        entry.update({"stored_as": "original", "stored_file": sf, "stored_size": len(data), "type": "document"})
        if ext == ".parquet":    # a table, so data questions get computed answers (services/file_sql.py)
            try:
                import pyarrow.parquet as _pq
                md = _pq.ParquetFile(os.path.join(d, sf)).metadata
                entry.update({"stored_as": "parquet", "type": "tabular", "rows": md.num_rows, "cols": md.num_columns})
            except Exception as e:
                os.remove(os.path.join(d, sf))
                return jsonify({"error": f"This is not a readable Parquet file ({str(e)[:120]})"}), 400

    with _files_lock(email, pid):
        files = _load_files(email, pid)
        if len(files) >= MAX_FILES_PER_PROJECT:
            os.remove(os.path.join(d, entry["stored_file"]))
            return jsonify({"error": f"Limit reached ({MAX_FILES_PER_PROJECT} files per project)"}), 400
        files.insert(0, entry)
        _save_files(email, pid, files)
    logger.info("[Projects] %s uploaded %s to project %s", email, original_name, pid)
    return jsonify({"ok": True, "file": entry})


@projects_bp.route("/projects/<pid>/files/<fid>", methods=["DELETE"])
def delete_project_file(pid: str, fid: str):
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    with _files_lock(email, pid):
        files = _load_files(email, pid)
        entry = next((f for f in files if f["id"] == fid), None)
        if not entry:
            return jsonify({"error": "File not found"}), 404
        stored = os.path.join(_project_dir(email, pid), entry["stored_file"])
        try:
            if os.path.exists(stored):
                os.remove(stored)
        except Exception as e:
            logger.warning("[Projects] Could not delete %s: %s", stored, e)
        try:
            for extra in (stored + ".profile.json", stored + ".facts.json"):   # file_sql caches
                if os.path.exists(extra):
                    os.remove(extra)
        except OSError:
            pass
        for sheet in entry.get("sheets", []):
            sheet_path = os.path.join(_project_dir(email, pid), sheet["stored_file"])
            try:
                if os.path.exists(sheet_path):
                    os.remove(sheet_path)
            except Exception as e:
                logger.warning("[Projects] Could not delete sheet file %s: %s", sheet_path, e)
        _save_files(email, pid, [f for f in files if f["id"] != fid])
    return jsonify({"ok": True})


@projects_bp.route("/projects/<pid>/files/<fid>/download", methods=["GET"])
def download_project_file(pid: str, fid: str):
    from flask import send_file
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    files = _load_files(email, pid)
    entry = next((f for f in files if f["id"] == fid), None)
    if not entry:
        return jsonify({"error": "File not found"}), 404
    stored = os.path.join(_project_dir(email, pid), entry["stored_file"])
    if not os.path.exists(stored):
        return jsonify({"error": "File missing"}), 404
    return send_file(stored, as_attachment=True, download_name=entry["original_name"])


# ── Big table files in a project: computed answers (services/file_sql.py) ───────
def _big_table(d: str, files: list, user_input: str):
    """The project's big single-table Parquet this question is about, or None (→ normal document chat)."""
    if os.environ.get("FILE_SQL_ENABLED", "1") == "0":
        return None
    try:
        import pyarrow.parquet as _pq
        from services import file_sql
    except Exception:
        return None
    cands = []
    for e in files:
        fp = os.path.join(d, e.get("stored_file", ""))
        if e.get("sheets") or not fp.endswith(".parquet") or not os.path.exists(fp):
            continue
        try:
            pf = _pq.ParquetFile(fp)
            if "_sheet" in pf.schema_arrow.names or pf.metadata.num_rows < file_sql.MIN_ROWS:
                continue
            cands.append((pf.metadata.num_rows, e, fp))
        except Exception:
            continue
    if not cands:
        return None
    low = user_input.lower()
    named = [c for c in cands if os.path.splitext(c[1]["original_name"])[0].lower() in low]
    rows, entry, fp = max(named or cands, key=lambda c: c[0])
    return entry, fp


def _project_glossary(d: str, files: list, skip_fp: str) -> dict:
    """Column meanings from any 'technical name → display name' sheet in the project (e.g. technicalNames.xlsx)."""
    from services import file_sql
    out = {}
    for e in files:
        fp = os.path.join(d, e.get("stored_file", ""))
        if fp != skip_fp and fp.endswith(".parquet") and e.get("type") == "tabular" and (e.get("rows") or 0) <= 5000:
            out.update(file_sql.mapping_from_table(fp))
    return out


def _table_answer_stream(email: str, pid: str, d: str, files: list, big, user_input: str):
    import queue, threading
    from services import file_sql
    from services import sap_sales_query as ssq
    entry, fp = big
    name = entry["original_name"]
    status = lambda m: f"data: {json.dumps({'status': m})}\n\n"
    history = _load_history(email, pid)
    previous = None
    if file_sql.is_follow_up(user_input):
        last = next((h for h in reversed(history) if h.get("role") == "ai" and h.get("sql")), None)
        if last:
            prev_q = next((h.get("text") for h in reversed(history[:history.index(last)]) if h.get("role") == "user"), "")
            previous = {"q": prev_q, "sql": last["sql"], "report": last.get("report")}
    glossary = _project_glossary(d, files, fp)
    yield status(f"Reading the columns of {name}..." if os.path.exists(fp + ".profile.json")
                 else f"Learning the columns of {name} (first question only)...")

    events, box = queue.Queue(), {}

    def work():
        try:
            box["res"] = file_sql.run_question(fp, name, ssq.english_periods(user_input), previous,
                                               step=lambda l: events.put(l), glossary=glossary)
        except Exception as exc:
            logger.exception("[FileSQL] project %s crashed on %s", pid, name)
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
        yield status(label)
    res = box["res"]

    saved_file, sql, report_name = None, None, None
    if res.get("nosql"):
        # about the file itself → answer from the exact column profile (no file saving offered)
        yield status("Analyzing the file...")
        try:
            ctx = file_sql.overview_context(fp, name, glossary=glossary)
            other = [e["original_name"] for e in files if os.path.join(d, e.get("stored_file", "")) != fp]
            if other:
                ctx += "\n\nOther files in this project: " + ", ".join(other)
            text = llm_client.chat_text(
                llm_config.DEFAULT_MODEL,
                [{"role": "system", "content": file_sql.OVERVIEW_PROMPT + ctx},
                 {"role": "user", "content": user_input}],
                precise=True, options={"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 1500},
                timeout=300).strip()
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).split("\nFOLLOWUP:")[0].strip()
            text = re.sub(r"\[SAVE:[^\]]*\][\s\S]*$", "", text).strip()
        except Exception as exc:
            logger.error("[FileSQL] overview failed: %s", exc)
            text = "⚠️ AI service unavailable — please try again."
    elif res.get("ok"):
        sql = res.get("base_sql") or res["sql"]
        report_name = res.get("report")
        text = file_sql.to_markdown(res, name)
        if (file_sql.wants_export(user_input) or res.get("report")) and res["rows"]:
            yield status("Writing the Excel file...")
            try:
                saved_file = _save_table_excel(email, pid, res, name, user_input)
                text += file_sql.export_note(res, saved_file.get("rows", 0), "this project", saved_file["original_name"])
            except Exception as exc:
                logger.warning("[FileSQL] project Excel export failed: %s", exc)
                text += f"\n\n_Could not save the Excel file: {str(exc)[:150]}_"
        # "why / insights / recommendations" → exact table + short explanation (same as My Files)
        if res["rows"] and not res.get("report") and file_sql.wants_explanation(user_input):
            yield status("Writing the explanation (figures checked against the data)...")
            try:
                expl = file_sql.checked_explanation(fp, name, user_input, text, llm_config.DEFAULT_MODEL,
                                                    glossary=glossary, res=res)
                if expl:
                    text += "\n\n### What this means\n\n" + expl
            except Exception as exc:
                logger.warning("[FileSQL] project explanation failed: %s", exc)
    else:
        text = "⚠️ " + res.get("error", "Could not answer this question.")
        if res.get("sql"):
            text += f"\n\n**Last query tried:**\n\n```sql\n{res['sql']}\n```"

    ts = datetime.now(timezone.utc).isoformat()
    history.append({"role": "user", "text": user_input, "time": ts})
    history.append({"role": "ai", "text": text, "time": ts, "saved_file": saved_file, "sql": sql,
                    "report": report_name})
    _save_history(email, pid, history)
    yield f"data: {json.dumps({'t': text})}\n\n"
    yield f"data: {json.dumps({'done': True, 'clean': text, 'saved_file': saved_file})}\n\n"


def _save_table_excel(email: str, pid: str, res: dict, source_name: str, question: str) -> dict:
    from services import file_sql
    base = re.sub(r"[^\w\-]+", "_", os.path.splitext(source_name)[0])[:30].strip("_") or "file"
    words = re.sub(r"[^\w]+", "_", question.lower())[:40].strip("_")
    file_id = uuid.uuid4().hex[:16]
    d = _project_dir(email, pid)
    stored = f"{file_id}.xlsx"
    written = file_sql.write_excel(res, os.path.join(d, stored))
    size = os.path.getsize(os.path.join(d, stored))
    nice = (re.sub(r"\W+", "_", res["report"]) if res.get("report") else base) + f"_{words}.xlsx"
    entry = {"id": file_id, "original_name": nice, "original_size": size, "ext": ".xlsx",
             "created": datetime.now(timezone.utc).isoformat(), "stored_as": "original", "stored_file": stored,
             "stored_size": size, "type": "document", "source": "file-question-export", "rows": written}
    with _files_lock(email, pid):
        files = _load_files(email, pid)
        if len(files) >= MAX_FILES_PER_PROJECT:
            os.remove(os.path.join(d, stored))
            raise ValueError(f"this project is full ({MAX_FILES_PER_PROJECT} files)")
        files.insert(0, entry)
        _save_files(email, pid, files)
    return entry


@projects_bp.route("/projects/<pid>/chat", methods=["POST"])
def chat_with_project(pid: str):
    from flask import Response, stream_with_context
    from services import gen_queue
    email    = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    projects = _load_projects(email)
    project  = next((p for p in projects if p["id"] == pid), None)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    body       = request.get_json(silent=True) or {}
    user_input = body.get("input", "").strip()
    model      = body.get("model") or llm_config.DEFAULT_MODEL
    # only models in the active list — a stale/unknown name from the browser must not
    # make Ollama load an extra model into shared memory
    if model not in llm_config.ALLOWED_MODELS:
        model = llm_config.DEFAULT_MODEL
    model = llm_client.route_model(model)   # vLLM: "Apex Flash" -> qwen3-coder
    if not user_input:
        return jsonify({"error": "input required"}), 400

    files = _load_files(email, pid)
    d     = _project_dir(email, pid)

    big = _big_table(d, files, user_input)
    if big:
        return Response(stream_with_context(_table_answer_stream(email, pid, d, files, big, user_input)),
                        mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # Two speed/depth modes. Most questions ("summarize this", "what's in here") want a
    # fast, high-level answer — a small excerpt of every file, one quick pass, is enough
    # for that. Only when the user explicitly asks for real depth do we pay for the slower
    # thorough read of full file content (map-reduce across batches, can take minutes).
    DETAIL_RE = re.compile(
        r"\b(detail(ed|s)?|thorough(ly)?|in[\s-]?depth|comprehensive(ly)?|complete(ly)?|"
        r"exhaustive(ly)?|elaborate|deep[\s-]?dive|don.?t skip|do\s+not\s+skip|"
        r"without\s+skipping|skip\s+(?:no|none|nothing|zero)|everything|every file|"
        r"every row|all rows|every column|all columns|full table|entire table|whole table|"
        r"full analysis|extensive(ly)?)\b", re.IGNORECASE)
    wants_detail = bool(DETAIL_RE.search(user_input))

    CHUNK_SIZE  = 20000
    PASS_BUDGET = 65000  # fits the 24576-token num_ctx cap (see _num_ctx_for) without truncation
    MAX_BATCHES = 8       # outer bound on total AI calls (map + reduce) for one message

    def _files_section(pairs):
        if not pairs:
            return "(No files in this project yet.)"
        # Models asked to summarize many files tend to silently skip 1-2 of them,
        # especially when two filenames look near-identical (e.g. a duplicate
        # upload like "report.pdf" / "report-1.pdf") — the exact count plus an
        # explicit per-file checklist below makes that omission much harder to
        # do by accident.
        names = sorted({label.split(" (part ")[0] for label, _ in pairs})
        coverage_note = (
            f"There are exactly {len(names)} files below — you must address EVERY one of them "
            "by its exact filename, even if two files have very similar names or near-identical "
            "content. Never silently skip or merge a file; if two are duplicates, say so explicitly "
            "and still list both filenames.\nFiles: " + ", ".join(names) + "\n"
        )
        from blueprints.assistant import _MULTI_FILE_INTEGRITY_RULES, _PRECISION_EXTRACTION_RULES
        integrity_note = _MULTI_FILE_INTEGRITY_RULES if len(names) > 1 else ""
        return coverage_note + _PRECISION_EXTRACTION_RULES + integrity_note + "\n\n" + "\n\n".join(f"--- FILE: {label} ---\n{t}" for label, t in pairs)

    dropped_batches = 0
    if wants_detail:
        # Read every file's FULL text (bounded only by a generous per-file sanity ceiling)
        # and split it into fixed-size parts. Splitting per-file means a single very large
        # document — not just many separate files — also gets binned into context-sized
        # batches and fully covered by the map-reduce pass below, instead of always
        # truncating at one flat per-file cap.
        PER_FILE_CEILING = 500000  # ~ enough for a ~200-page document; a hard sanity bound
        parts = []  # (label, text)
        for entry in files:
            fp = os.path.join(d, entry["stored_file"])
            if not os.path.exists(fp):
                continue
            full_text = _read_for_ai(fp, entry["original_name"], max_chars=PER_FILE_CEILING, sheets=_sheet_paths(d, entry))
            chunks    = [full_text[i:i + CHUNK_SIZE] for i in range(0, len(full_text), CHUNK_SIZE)] or [""]
            n = len(chunks)
            for idx, chunk in enumerate(chunks, 1):
                label = entry["original_name"] if n == 1 else f"{entry['original_name']} (part {idx}/{n})"
                parts.append((label, chunk))

        batches, current, current_len = [], [], 0
        for pair in parts:
            plen = len(pair[1])
            if current and current_len + plen > PASS_BUDGET:
                batches.append(current)
                current, current_len = [], 0
            current.append(pair)
            current_len += plen
        batches.append(current)  # always at least one (possibly empty) batch

        if len(batches) > MAX_BATCHES:
            dropped_batches = len(batches) - MAX_BATCHES
            batches = batches[:MAX_BATCHES]
            logger.warning("[Projects] chat for %s in project %s dropped %s batch(es) — too much content for one message",
                            email, pid, dropped_batches)
    else:
        # Quick mode: a small excerpt of every file, always a single fast pass — no
        # map-reduce, no multi-minute wait. Good enough for "summarize"/"what's in here"
        # on a narrative document (PDF/Word) — a short excerpt there is a fine trade-off.
        #
        # Tabular files (Excel/CSV) get a much bigger per-file allowance instead of the
        # narrative-document cap: a wide-but-small sheet (e.g. 27 columns x 6 rows) can
        # need 10k+ characters just to list every row once, even though it's a genuinely
        # tiny amount of DATA. Row/column completeness for tabular data must not depend
        # on whether the user's phrasing happened to trigger "detailed" mode — capping it
        # to a narrative-document-sized excerpt caused rows to be silently dropped for a
        # file that was never actually large.
        QUICK_PER_FILE_TABULAR = 30000
        QUICK_PER_FILE_DOC     = 4000
        QUICK_BUDGET           = 150000
        quick_parts, total = [], 0
        for entry in files:
            if total >= QUICK_BUDGET:
                break
            fp = os.path.join(d, entry["stored_file"])
            if not os.path.exists(fp):
                continue
            per_file_cap = QUICK_PER_FILE_TABULAR if entry.get("type") == "tabular" else QUICK_PER_FILE_DOC
            text = _read_for_ai(fp, entry["original_name"], max_chars=min(per_file_cap, QUICK_BUDGET - total), sheets=_sheet_paths(d, entry))
            quick_parts.append((entry["original_name"], text))
            total += len(text)
        batches = [quick_parts]

    desc_line = f"\nProject description: {project['description']}" if project.get("description") else ""
    from services.doc_builder import SAVE_INSTRUCTIONS

    # Build conversation from persisted history (last 12 turns for AI context)
    stored_history   = _load_history(email, pid)
    history_messages = []
    for h in stored_history[-24:]:
        role    = "user" if h.get("role") == "user" else "assistant"
        content = h.get("text", "")
        if content:
            history_messages.append({"role": role, "content": content})

    ollama_url = llm_config.OLLAMA_API_URL  # legacy arg, unused — llm_client picks the server

    def generate():
        nonlocal dropped_batches
        answer_cut_off = False
        # Hard wall-clock budget for the WHOLE request (map calls + reduce), safely under
        # gunicorn's 1800s worker timeout. Per-call timeouts alone aren't enough — under
        # real load Ollama can keep trickling data slowly without ever going fully silent,
        # so a per-read timeout never fires even though the request is taking far too long
        # and would otherwise hang until gunicorn SIGKILLs the whole worker.
        deadline = time.monotonic() + 1500

        # --- Map pass: only runs when the files don't fit in a single context window ---
        batch_answers = []
        if len(batches) > 1:
            from blueprints.assistant import _ollama_busy_others as _map_busy_others
            if _map_busy_others(model) > 0:
                yield f"data: {json.dumps({'status': f'⏳ {model} is busy with another request right now — this may take longer than usual...'})}\n\n"
            eta = "5-7 minutes" if len(batches) <= 2 else ("about 10 minutes" if len(batches) <= 4 else "10+ minutes — this is a large project")
            yield f"data: {json.dumps({'status': f'This project has a lot of content — reading it in {len(batches)} parts, this may take {eta}. Feel free to check back.'})}\n\n"
            for i, batch in enumerate(batches, 1):
                if time.monotonic() > deadline:
                    dropped_batches += len(batches) - i + 1
                    logger.warning("[Projects] chat for %s in project %s hit time budget — skipping remaining batches", email, pid)
                    break
                batch_file_names = sorted({label.split(" (part ")[0] for label, _ in batch})
                names_preview    = ", ".join(batch_file_names[:3]) + ("…" if len(batch_file_names) > 3 else "")
                yield f"data: {json.dumps({'status': f'Reading {names_preview} (part {i}/{len(batches)})...'})}\n\n"
                map_prompt = f"""You are Apex, an intelligent AI assistant for RPTech India.
The user is working inside their project: "{project['name']}".{desc_line}
This is a PARTIAL view of the project — batch {i} of {len(batches)}. Other files are covered in other batches.
Answer the user's request as completely and concretely as possible using ONLY the files below — extract concrete facts, numbers, and names rather than just describing what the files are about. If nothing here is relevant, say so briefly.

FILES IN THIS BATCH:
{_files_section(batch)}"""
                map_messages = [{"role": "system", "content": map_prompt}, {"role": "user", "content": user_input}]
                try:
                    answer = _ollama_complete(map_messages, _num_ctx_for(map_messages), ollama_url, model)
                except Exception as exc:
                    logger.error("[Projects] Map pass batch %s/%s failed: %s", i, len(batches), exc)
                    answer = "(Could not process this batch of files — AI service error.)"
                batch_answers.append(answer)
            yield f"data: {json.dumps({'status': 'Combining findings...'})}\n\n"

        if batch_answers:
            findings = "\n\n".join(f"--- BATCH {i} FINDINGS ---\n{a}" for i, a in enumerate(batch_answers, 1))
            system_prompt = f"""You are Apex, an intelligent AI assistant for RPTech India.
The user is working inside their project: "{project['name']}".{desc_line}
This project's files were larger than one context window, so they were read in {len(batches)} batches first.
Combine the per-batch findings below into ONE complete, well-organized, non-redundant final answer. Answer as if you had read everything at once — don't mention batches to the user.
{SAVE_INSTRUCTIONS}
PER-BATCH FINDINGS:
{findings}"""
        else:
            depth_instruction = (
                "Answer thoroughly and in detail, using concrete facts, numbers, and names from the files."
                if wants_detail else
                "Keep it concise — cover the main points only, in a short and simple way. "
                "Don't go into exhaustive detail unless the user explicitly asks for it."
            )
            system_prompt = f"""You are Apex, an intelligent AI assistant for RPTech India.
The user is working inside their project: "{project['name']}".{desc_line}

Answer based on the project files. {depth_instruction} Use markdown when helpful.
{SAVE_INSTRUCTIONS}
PROJECT FILES:
{_files_section(batches[0])}"""

        messages = [{"role": "system", "content": system_prompt}] + history_messages + [{"role": "user", "content": user_input}]

        # The Modelfile bakes in a small num_ctx (8192 tokens), which is well under what a
        # multi-file project context needs — Ollama silently truncates whatever doesn't fit,
        # so only the first file(s) actually reach the model. Size the window to the prompt.
        # Snapped to fixed buckets (not a continuous value) because Ollama reloads the model
        # whenever num_ctx changes between requests — bucketing avoids reload churn on a 72b model.
        num_ctx = _num_ctx_for(messages)
        full_answer = ""
        pending    = ""
        in_think   = False
        stopped    = False  # True once a [SAVE:...] marker starts — stop live-streaming
        repeat_cut = False
        ollama_res = None
        last_sent  = time.monotonic()
        n_tokens   = 0

        from blueprints.assistant import (_OLLAMA_BUSY_TTL, _repetition_cut,
                                          _NUM_PREDICT_FILE, _HEARTBEAT_EVERY)
        _busy_key = f"ollama_busy:{model}"
        try:
            from extensions import redis_client
            redis_client.incr(_busy_key)
            redis_client.expire(_busy_key, _OLLAMA_BUSY_TTL)
        except Exception:
            pass
        try:
            ollama_res = llm_client.stream_chat(
                model, messages, precise=True, keep_alive=__import__("blueprints.assistant", fromlist=["_keep_alive_for"])._keep_alive_for(model),
                options={"num_ctx": num_ctx, "num_predict": _NUM_PREDICT_FILE},
                timeout=600,
            )
            for chunk in ollama_res:
                if time.monotonic() > deadline:
                    logger.warning("[Projects] chat generation for %s in project %s hit time budget — cutting off", email, pid)
                    answer_cut_off = True
                    break
                token = chunk.get("message", {}).get("content", "")
                if token:
                    full_answer += token
                    n_tokens += 1
                    if n_tokens % 40 == 0:
                        cut = _repetition_cut(full_answer)
                        if cut is not None:
                            logger.warning("[Projects] %s started repeating itself in project %s — cutting off", model, pid)
                            full_answer = full_answer[:cut]
                            repeat_cut = True
                            break
                    if not stopped:
                        pending += token
                        # Stream tokens, holding back <think>…</think> blocks and the
                        # [SAVE:...] file directive — neither should reach the UI live.
                        # The file gets built and saved silently; the chat only ever
                        # shows the clean answer text, like Claude/ChatGPT artifacts.
                        while True:
                            if not in_think:
                                s_idx = pending.find("[SAVE:")
                                if s_idx != -1:
                                    if s_idx > 0:
                                        yield f"data: {json.dumps({'t': pending[:s_idx]})}\n\n"
                                    pending = ""
                                    stopped = True
                                    yield f"data: {json.dumps({'status': 'Creating your file…'})}\n\n"
                                    break
                                idx = pending.find("<think>")
                                if idx == -1:
                                    safe = pending[:-7] if len(pending) > 7 else ""
                                    if safe:
                                        yield f"data: {json.dumps({'t': safe})}\n\n"
                                        pending = pending[-7:]
                                    break
                                else:
                                    if idx > 0:
                                        yield f"data: {json.dumps({'t': pending[:idx]})}\n\n"
                                    pending  = pending[idx + 7:]
                                    in_think = True
                            else:
                                idx = pending.find("</think>")
                                if idx == -1:
                                    pending = pending[-9:]
                                    break
                                else:
                                    pending  = pending[idx + 8:]
                                    in_think = False
                if chunk.get("done"):
                    break
                # SSE keepalive — lets a Stop/closed tab be noticed even while nothing
                # visible streams, so the finally below can cancel the Ollama generation.
                now_t = time.monotonic()
                if now_t - last_sent >= _HEARTBEAT_EVERY:
                    yield ": hb\n\n"
                    last_sent = now_t
        except Exception as exc:
            logger.error("[Projects] Ollama stream error: %s", exc)
            yield f"data: {json.dumps({'error': 'AI service unavailable'})}\n\n"
            return
        finally:
            if ollama_res is not None:
                ollama_res.close()
            try:
                from extensions import redis_client
                redis_client.decr(_busy_key)
            except Exception:
                pass

        if pending and not in_think and not stopped:
            yield f"data: {json.dumps({'t': pending})}\n\n"

        # Strip think tags then post-process
        full_answer = re.sub(r"<think>.*?</think>", "", full_answer, flags=re.DOTALL).strip()
        full_answer = full_answer.split("\nFOLLOWUP:")[0].strip()
        prev_ai_text = next((h.get("text", "") for h in reversed(stored_history) if h.get("role") == "ai"), "")
        clean_answer, saved_file = _auto_save(full_answer, email, pid, fallback_content=prev_ai_text, user_text=user_input)
        if dropped_batches:
            clean_answer += (f"\n\n*(Note: this project's files were too large to fully process in one message — "
                              f"{dropped_batches} additional batch(es) of content were left out of this answer.)*")
        if repeat_cut:
            clean_answer += ("\n\n*(Note: the response was stopped because the model started repeating itself — "
                              "try rephrasing or asking a narrower question.)*")
        if answer_cut_off:
            clean_answer += ("\n\n*(Note: this response was cut short because it was taking too long to generate — "
                              "try asking a more specific question, or ask again to continue.)*")

        # Persist history
        ts = datetime.now(timezone.utc).isoformat()
        stored_history.append({"role": "user", "text": user_input,   "time": ts})
        stored_history.append({"role": "ai",   "text": clean_answer, "time": ts, "saved_file": saved_file})
        _save_history(email, pid, stored_history)

        yield f"data: {json.dumps({'done': True, 'clean': clean_answer, 'saved_file': saved_file})}\n\n"

    return Response(
        stream_with_context(gen_queue.queued(
            generate(), email, lambda msg: f"data: {json.dumps({'status': msg})}\n\n")),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@projects_bp.route("/projects/<pid>/history", methods=["DELETE"])
def clear_history(pid: str):
    """Wipe the conversation history for a project."""
    email = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    _save_history(email, pid, [])
    return jsonify({"ok": True})


@projects_bp.route("/projects/<pid>/save-chat", methods=["POST"])
def save_chat(pid: str):
    """Save the full chat transcript as a .md file in the project."""
    email    = _get_email()
    if email == "anon":
        return jsonify({"error": "Not authenticated"}), 401
    projects = _load_projects(email)
    project  = next((p for p in projects if p["id"] == pid), None)
    if not project:
        return jsonify({"error": "Project not found"}), 404

    body      = request.get_json(silent=True) or {}
    messages  = body.get("messages", [])
    filename  = (body.get("filename") or "").strip()
    if not messages:
        return jsonify({"error": "No messages to save"}), 400

    ts       = datetime.now(timezone.utc)
    if not filename:
        filename = f"chat_{ts.strftime('%Y%m%d_%H%M')}.md"
    safe_name = re.sub(r"[^\w.\-]", "_", filename)[:80]
    if not safe_name.endswith(".md"):
        safe_name += ".md"

    lines = [
        f"# Chat Transcript — {project['name']}",
        f"\n**Saved:** {ts.strftime('%Y-%m-%d %H:%M UTC')}\n",
        "---\n",
    ]
    for m in messages:
        role = m.get("role", "user")
        text = (m.get("text") or m.get("content") or "").strip()
        if not text:
            continue
        if role == "user":
            lines.append(f"**You:** {text}\n")
        else:
            lines.append(f"**Apex:**\n\n{text}\n")
        lines.append("\n---\n")
    content       = "\n".join(lines)
    content_bytes = content.encode("utf-8")

    d           = _project_dir(email, pid)
    fid         = uuid.uuid4().hex[:16]
    stored_file = f"{fid}.md"
    with open(os.path.join(d, stored_file), "wb") as out:
        out.write(content_bytes)

    entry = {
        "id": fid, "original_name": safe_name,
        "original_size": len(content_bytes), "ext": ".md",
        "created": ts.isoformat(),
        "stored_as": "original", "stored_file": stored_file,
        "stored_size": len(content_bytes), "type": "document",
        "is_transcript": True,
    }
    with _files_lock(email, pid):
        files = _load_files(email, pid)
        files.insert(0, entry)
        _save_files(email, pid, files)
    logger.info("[Projects] %s saved chat transcript %s to project %s", email, safe_name, pid)
    return jsonify({"ok": True, "file": entry})
