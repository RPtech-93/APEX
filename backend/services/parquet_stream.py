"""Big files → Parquet without loading the file into RAM (Parquet Converter, up to PARQUET_MAX_BYTES).

Handles CSV/TSV, .xlsx (openpyxl read-only streaming) and .zip (every CSV/TSV/.xlsx inside).
The old path (blueprints/parquet.py) joins every chunk into one bytes object and parses it with
pandas — a 1.5 GB CSV would need several GB of RAM on a box with ~3 GB free. Here:

  1. chunks are joined into one file on disk (streamed copy),
  2. pass 1 reads the data block by block as text and works out each column's type
     (int → float → timestamp → text; a column only gets a number/date type when EVERY
     non-empty value fits — nothing is turned into a blank),
  3. pass 2 reads it again with those types and writes Parquet block by block.

Excel and broken CSV rows are first rewritten as text to a staging Parquet (STAGE_ROWS rows at a
time), then go through the same two passes. Memory stays at a few blocks whatever the file size.

The work runs in a background thread; progress is kept in status.json next to the upload so any
gunicorn worker can answer the status poll. A "cancel" file in the folder stops the job at its next
progress report.
"""
from __future__ import annotations

import csv
import datetime as _dt
import errno
import io
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import zipfile

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

logger = logging.getLogger("apex")

BLOCK = 16 * 1024 * 1024
STAGE_ROWS = 20000            # rows held as Python strings before they go to the staging Parquet
STALE_SECONDS = 6 * 3600
CSV_EXTS = (".csv", ".tsv")
XLSX_EXTS = (".xlsx", ".xlsm")
ZIP_BOMB_RATIO = 1000         # uncompressed / compressed per ZIP member


class Cancelled(Exception):
    pass


# ── status / progress ─────────────────────────────────────────────────────────

def _write_status(d: str, **st) -> None:
    st["updated"] = time.time()
    tmp = os.path.join(d, "status.json.tmp")
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, os.path.join(d, "status.json"))


def read_status(d: str) -> dict | None:
    try:
        with open(os.path.join(d, "status.json")) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    # the worker that ran the job died (restart / crash) → don't leave the browser polling forever
    if st.get("state") == "running" and st.get("pid") and not os.path.exists(f"/proc/{st['pid']}"):
        st = {**st, "state": "error", "error": "Conversion was interrupted (server restarted). Please try again."}
    return st


def request_cancel(d: str) -> None:
    try:
        open(os.path.join(d, "cancel"), "w").close()
    except OSError:
        pass


class Progress:
    """report(step, pct) for one part of the job; pct 0–100 is mapped into [lo, hi] of the bar."""

    def __init__(self, d: str, lo: float = 0, hi: float = 100, label: str = "", _shared=None):
        self.d, self.lo, self.hi, self.label = d, lo, hi, label
        self._shared = _shared if _shared is not None else {"last": 0.0}

    def __call__(self, step: str, pct: float = 0) -> None:
        if os.path.exists(os.path.join(self.d, "cancel")):
            raise Cancelled()
        now = time.time()
        if now - self._shared["last"] < 0.5 and pct < 100:
            return
        self._shared["last"] = now
        overall = self.lo + (self.hi - self.lo) * max(0.0, min(100.0, pct)) / 100
        _write_status(self.d, state="running", pid=os.getpid(), step=f"{self.label}{step}",
                      progress=int(overall))

    def part(self, lo_pct: float, hi_pct: float, label: str | None = None) -> "Progress":
        span = self.hi - self.lo
        return Progress(self.d, self.lo + span * lo_pct / 100, self.lo + span * hi_pct / 100,
                        self.label if label is None else label, self._shared)


def _check_disk(d: str, need: int) -> None:
    free = shutil.disk_usage(d).free
    if free < need + 512 * 1024 * 1024:
        raise ValueError(f"Not enough free disk space on the server ({free / 1e9:.1f} GB free, "
                         f"about {need / 1e9:.1f} GB needed). Please tell IT.")


# ── chunks ────────────────────────────────────────────────────────────────────

_CHUNK_RE = re.compile(r"^chunk_(\d{6})$")


def received_chunks(d: str) -> dict[int, int]:
    """{chunk_index: size} of chunks fully written (a chunk is renamed into place when complete)."""
    out = {}
    try:
        for name in os.listdir(d):
            m = _CHUNK_RE.match(name)
            if m:
                out[int(m.group(1))] = os.path.getsize(os.path.join(d, name))
    except OSError:
        pass
    return out


def assemble_to_file(d: str, total: int, out_path: str, expected_size: int | None = None,
                     report: Progress | None = None) -> int:
    """Join chunk_000000.. into out_path (streamed), deleting chunks as they go. Returns size."""
    missing = [i for i in range(total) if not os.path.exists(os.path.join(d, f"chunk_{i:06d}"))]
    if missing:
        raise ValueError(f"Upload incomplete: {len(missing)} of {total} parts missing. "
                         "Select the same file again to finish the upload.")
    with open(out_path, "wb") as out:
        for i in range(total):
            p = os.path.join(d, f"chunk_{i:06d}")
            with open(p, "rb") as fh:
                shutil.copyfileobj(fh, out, 8 * 1024 * 1024)
            os.remove(p)
            if report:
                report("Joining upload", 100 * (i + 1) / total)
    size = os.path.getsize(out_path)
    if expected_size and size != expected_size:
        raise ValueError(f"Upload is damaged: got {size:,} bytes, expected {expected_size:,}. Please upload again.")
    return size


# ── CSV ───────────────────────────────────────────────────────────────────────

def sniff_sep(path: str, default: str) -> str:
    """Separator of the header line: the most frequent of , ; | tab outside quotes (SAP exports use |)."""
    with open(path, "rb") as f:
        line = f.readline(1024 * 1024).decode("utf-8", "replace")
    counts, quoted = {",": 0, ";": 0, "|": 0, "\t": 0}, False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in counts:
            counts[ch] += 1
    best = max(counts, key=counts.get)
    return best if counts[best] > 0 else default


def _unique_names(row) -> list[str]:
    """Header cells → unique, non-empty column names (Parquet refuses duplicates)."""
    names, seen = [], {}
    for j, c in enumerate(row):
        c = ("" if c is None else str(c)).strip().lstrip("﻿") or f"col_{j}"
        c = " ".join(c.split())
        if c in seen:
            seen[c] += 1
            c = f"{c} ({seen[c]})"
        else:
            seen[c] = 1
        names.append(c)
    return names


def _header(path: str, sep: str, encoding: str) -> list[str]:
    with open(path, newline="", encoding=encoding, errors="replace") as f:
        row = next(csv.reader(f, delimiter=sep), [])
    return _unique_names(row)


def _reader(path, sep, encoding, names, types):
    return pacsv.open_csv(
        path,
        # use_threads=False: one block in flight at a time — keeps the worker's RAM low (~0.5 GB)
        read_options=pacsv.ReadOptions(block_size=BLOCK, column_names=names, skip_rows=1, use_threads=False,
                                       encoding="utf8" if encoding == "utf-8" else encoding),
        parse_options=pacsv.ParseOptions(delimiter=sep, newlines_in_values=True),
        convert_options=pacsv.ConvertOptions(column_types=types, null_values=[""],
                                             strings_can_be_null=True, quoted_strings_can_be_null=True),
    )


_NUM = re.compile(r"^\s*[-+]?(\d+\.?\d*|\.\d+)\s*$")


def _cls(v: str) -> str:
    return "e" if not v.strip() else ("n" if _NUM.match(v) else "t")


def _records(src: str, sep: str, encoding: str, ncols: int, quoted: bool, pos: list | None = None):
    """Data rows as lists of strings (header skipped). quoted=False is for exports that don't use CSV
    quoting (SAP | files): a '"' is just an inch mark there, and a value with a raw line break splits
    the row over several lines — lines are joined back until the row has all its separators.
    pos[0] is kept at the number of bytes read so far (for the progress bar)."""
    raw = open(src, "rb")
    f = io.TextIOWrapper(raw, encoding=encoding, errors="replace", newline="")
    try:
        if quoted:
            csv.field_size_limit(1 << 30)
            r = csv.reader(f, delimiter=sep)
            next(r, None)
            for row in r:
                if pos is not None:
                    pos[0] = raw.tell()
                if row:
                    yield row
            return
        f.readline()
        need, buf = ncols - 1, None
        starts = _row_start_rule(src, sep, encoding, need) if need > 0 else None
        lines, peek = iter(f), None
        while True:
            if peek is not None:
                line, peek = peek, None
            else:
                line = next(lines, None)
                if line is None:
                    break
            line = line.rstrip("\r\n")
            if buf is None:
                if line == "":
                    continue
                buf = line
            else:
                buf += "\n" + line
            if buf.count(sep) < need:
                continue
            # The row has all its separators — but when one value holds the separator AND another
            # holds a line break, the rest of the row is still on the next line(s). Glue on following
            # lines that can't be a row by themselves and don't start like a row (first column).
            while starts is not None:
                nxt = next(lines, None)
                if nxt is None:
                    break
                s2 = nxt.rstrip("\r\n")
                if s2 and s2.count(sep) < need and not starts(s2.split(sep, 1)[0]):
                    buf += "\n" + s2
                    continue
                peek = nxt
                break
            if pos is not None:
                pos[0] = raw.tell()
            yield buf.split(sep)
            buf = None
        if buf is not None:
            yield buf.split(sep)
    finally:
        f.close()


def _row_start_rule(src: str, sep: str, encoding: str, need: int):
    """What the first column of a normal row looks like (from clean lines at the top of the file):
    all digits (row id / client 900) or one of a few codes. None = can't tell → no extra gluing."""
    vals = []
    with open(src, newline="", encoding=encoding, errors="replace") as f:
        f.readline()
        for i, line in enumerate(f):
            if i >= 50000 or len(vals) >= 20000:
                break
            line = line.rstrip("\r\n")
            if line.count(sep) == need:
                vals.append(line.split(sep, 1)[0].strip())
    if len(vals) < 50:
        return None
    if sum(v.isdigit() for v in vals) >= 0.99 * len(vals):
        return lambda v: v.strip().isdigit()
    distinct = set(vals)
    if len(distinct) <= 20:
        return lambda v: v.strip() in distinct
    return None


def _looks_quoted(src: str, sep: str) -> bool:
    with open(src, "rb") as f:
        head = f.read(4 * 1024 * 1024).decode("utf-8", "replace")
    return ('\n"' in head) or (sep + '"') in head


class _StageWriter:
    """Rows of strings → staging Parquet (all text), STAGE_ROWS at a time."""

    def __init__(self, path: str, names: list[str]):
        self.schema = pa.schema([(n, pa.string()) for n in names])
        self.writer = pq.ParquetWriter(path, self.schema, compression="snappy")
        self.cols = [[] for _ in names]
        self.rows = 0

    def add(self, row) -> None:
        for j, v in enumerate(row):
            self.cols[j].append(v)
        self.rows += 1
        if len(self.cols[0]) >= STAGE_ROWS:
            self.flush()

    def flush(self) -> None:
        if self.cols and self.cols[0]:
            self.writer.write_table(pa.Table.from_arrays(
                [pa.array(c, type=pa.string()) for c in self.cols], schema=self.schema))
            for c in self.cols:
                c.clear()

    def close(self) -> None:
        try:
            self.flush()
        finally:
            self.writer.close()


def normalize_to_stage(src: str, stage: str, sep: str, encoding: str, names: list[str],
                       report: Progress) -> dict:
    """Slow path for files the fast reader rejects: rebuild every row to exactly len(names) values and
    write them (as text) to a staging Parquet. Short rows are padded with blanks; a row with extra
    separators (a value that itself contains the separator) is joined back at the column where the
    row then looks most like the normal rows — no value is dropped. Returns counts for the user."""
    ncols, quoted = len(names), _looks_quoted(src, sep)
    size = max(os.path.getsize(src), 1)

    # what each column normally holds (blank / number / text), from the first 200k good rows
    prof = [[1, 1, 1] for _ in range(ncols)]
    seen = 0
    for row in _records(src, sep, encoding, ncols, quoted):
        if len(row) == ncols:
            for j, v in enumerate(row):
                prof[j]["ent".index(_cls(v))] += 1
            seen += 1
            if seen >= 200000:
                break
    lp = [[math.log(c / sum(p)) for c in p] for p in prof]

    stats = {"padded": 0, "joined": 0, "joined_cols": {}}
    out = _StageWriter(stage, names)
    pos = [0]
    try:
        for row in _records(src, sep, encoding, ncols, quoted, pos):
            k = len(row) - ncols
            if k < 0:
                row = row + [""] * -k
                stats["padded"] += 1
            elif k > 0:
                best, bj = None, 0
                for j in range(ncols):
                    m = row[:j] + [sep.join(row[j:j + k + 1])] + row[j + k + 1:]
                    sc = sum(lp[i]["ent".index(_cls(v))] for i, v in enumerate(m))
                    if best is None or sc > best:
                        best, bj = sc, j
                row = row[:bj] + [sep.join(row[bj:bj + k + 1])] + row[bj + k + 1:]
                stats["joined"] += 1
                stats["joined_cols"][names[bj]] = stats["joined_cols"].get(names[bj], 0) + 1
            out.add([v if v != "" else None for v in row])
            if out.rows % 5000 == 0:
                report("Fixing broken rows", 100 * pos[0] / size)
    finally:
        out.close()
    stats["joined_cols"] = dict(sorted(stats["joined_cols"].items(), key=lambda kv: -kv[1])[:5])
    stats["staged_rows"] = out.rows
    return stats


_CANDIDATES = (("int", pa.int64()), ("float", pa.float64()), ("date", pa.timestamp("us")),
               ("dmy", pa.timestamp("us")))

# Indian day-first dates: 01/04/2025, 1.4.2025, 01-04-2025 13:05[:59]  (SAP / Excel exports)
_DMY_RE = r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$"


def _dmy_cast(arr: pa.Array) -> pa.Array:
    """Day-first text → timestamp. Strict: 31/02/2025 or 13/13/2025 raise ArrowInvalid (pc.strptime
    would silently roll 31/02 over to 3 March)."""
    txt = pc.utf8_trim_whitespace(arr)
    if not pc.all(pc.match_substring_regex(txt, _DMY_RE)).as_py():
        raise pa.ArrowInvalid("not a day-first date")
    pat = r"^(?P<d>\d{1,2})[./-](?P<m>\d{1,2})[./-](?P<y>\d{4})(?:[ T](?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?$"
    parts = pc.extract_regex(txt, pat)
    f = lambda k, w=2: pc.utf8_lpad(pc.if_else(pc.equal(pc.struct_field(parts, k), ""), "0",
                                               pc.struct_field(parts, k)), width=w, padding="0")
    iso = pc.binary_join_element_wise(f("y", 4), "-", f("m"), "-", f("d"), " ",
                                      f("H"), ":", f("M"), ":", f("S"), "")
    return pc.cast(iso, pa.timestamp("us"), safe=True)


def _cast(arr: pa.Array, kind: str) -> pa.Array:
    if kind == "dmy":
        return _dmy_cast(arr)
    return pc.cast(pc.utf8_trim_whitespace(arr), dict(_CANDIDATES)[kind], safe=True)


def _fits(arr: pa.Array, kind: str) -> bool:
    try:
        _cast(arr, kind)
        return True
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return False


def _detect_encoding(src: str) -> str:
    try:
        with open(src, "rb") as f:
            f.read(4 * 1024 * 1024).decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < 4 * 1024 * 1024 - 4:       # not just a char cut at the 4 MB edge
            return "latin1"
    return "utf-8"


def _stage_batches(stage: str):
    def gen():
        pf = pq.ParquetFile(stage)
        for i in range(pf.num_row_groups):
            yield from pf.read_row_group(i).to_batches()
    return gen


def convert_csv(src: str, dst: str, sep: str, report: Progress) -> dict:
    """Two-pass streaming CSV → Parquet. Returns {rows, cols, padded?, joined?}."""
    encoding = _detect_encoding(src)
    names = _header(src, sep, encoding)
    if not names:
        raise ValueError("The file has no header row")
    as_text = {n: pa.string() for n in names}
    size = os.path.getsize(src)
    try:
        return _convert(lambda: _reader(src, sep, encoding, names, as_text), dst, names, report, size=size)
    except pa.ArrowInvalid as e:                # rows with fewer/more values than the header, broken lines
        logger.info("[Parquet] fast CSV reader refused (%s) — rebuilding rows", str(e)[:200])
    stage = dst + ".stage"
    try:
        stats = normalize_to_stage(src, stage, sep, encoding, names, report.part(0, 40))
        info = _convert(_stage_batches(stage), dst, names, report.part(40, 100), total_rows=stats["staged_rows"])
    finally:
        _rm(stage)
    stats.pop("staged_rows", None)
    return {**info, **stats}


def _convert(batches, dst, names, report: Progress, size: int | None = None,
             total_rows: int | None = None) -> dict:
    """batches() yields RecordBatches of text columns named `names`; written to dst with the
    narrowest type every value fits. Progress: pass 1 = 0–45 %, pass 2 = 45–100 %."""
    alive = {n: [k for k, _ in _CANDIDATES] for n in names}
    seen_value = {n: False for n in names}
    done_bytes = 0
    rows = 0
    for batch in batches():
        rows += batch.num_rows
        for n, col in zip(names, batch.columns):
            if not alive[n]:
                continue
            vals = col.drop_null()
            if len(vals) == 0:
                continue
            seen_value[n] = True
            # codes with a leading zero (pincode, SKU "007", phone) stay text — a number would drop the 0
            if pc.any(pc.match_substring_regex(pc.utf8_trim_whitespace(vals), r"^[+-]?0\d")).as_py():
                alive[n] = [k for k in alive[n] if k in ("date", "dmy")]
            alive[n] = [k for k in alive[n] if _fits(vals, k)]
        done_bytes += BLOCK
        frac = rows / total_rows if total_rows else done_bytes / max(size or 1, 1)
        report("Checking column types", 45 * min(1.0, frac))

    final, kinds = {}, {}
    for n in names:
        k = alive[n][0] if (seen_value[n] and alive[n]) else None
        kinds[n] = k
        final[n] = dict(_CANDIDATES)[k] if k else pa.string()

    # a column with no header name and no value anywhere (e.g. the trailing "|" of SAP exports) is dropped
    keep = [i for i, n in enumerate(names) if seen_value[n] or n != f"col_{i}"]

    schema = pa.schema([(names[i], final[names[i]]) for i in keep])
    writer = pq.ParquetWriter(dst, schema, compression="snappy")
    written = 0
    try:
        for batch in batches():
            arrays = []
            for i in keep:
                n, col = names[i], batch.column(i)
                t = final[n]
                arrays.append(col if t == pa.string() else _cast(col, kinds[n]))
            writer.write_table(pa.Table.from_arrays(arrays, schema=schema))
            written += batch.num_rows
            report("Writing Parquet", 45 + 55 * written / max(rows, 1))
    finally:
        writer.close()
    return {"rows": written, "cols": len(keep)}


# ── Excel (.xlsx) ─────────────────────────────────────────────────────────────

def _cell_str(v):
    if v is None:
        return None
    if isinstance(v, str):
        return v if v.strip() else None
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, _dt.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dt.timedelta):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return repr(v)
    return str(v)


def _header_index(rows: list) -> int:
    """Same rule as blueprints/parquet._find_header_row: the row with most text cells and coverage."""
    best_idx, best_score = 0, -1.0
    ncols = max((len(r) for r in rows), default=1)
    for i, row in enumerate(rows[:20]):
        non_null = sum(1 for v in row if v is not None and v != "")
        str_vals = sum(1 for v in row if isinstance(v, str) and v.strip())
        score = str_vals * 2 + (non_null / max(ncols, 1)) * ncols
        if score > best_score:
            best_score, best_idx = score, i
    return best_idx


def _safe_name(s: str) -> str:
    return re.sub(r"[^\w\-]+", "_", str(s)).strip("_")[:80] or "sheet"


def convert_xlsx(src: str, out_dir: str, base: str, report: Progress, start_index: int = 0) -> list[dict]:
    """Every non-empty sheet → its own Parquet, streamed with openpyxl read-only mode."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
    except Exception as e:                                      # noqa: BLE001
        raise ValueError(f"This is not a readable .xlsx file ({e.__class__.__name__}). "
                         "Open it in Excel and save it again as .xlsx or CSV.") from e
    outputs = []
    try:
        sheets = wb.sheetnames
        for si, sname in enumerate(sheets):
            part = report.part(100 * si / len(sheets), 100 * (si + 1) / len(sheets),
                               label=f"Sheet {sname} ({si + 1}/{len(sheets)}): " if len(sheets) > 1 else report.label)
            ws = wb[sname]
            max_row = ws.max_row or 0
            ncols = ws.max_column
            if not ncols:                                       # no <dimension> tag → measure once
                ncols = 0
                for r in ws.iter_rows(values_only=True):
                    last = max((j + 1 for j, v in enumerate(r) if v is not None), default=0)
                    ncols = max(ncols, last)
                    part("Measuring sheet", 0)
            if not ncols:
                continue
            stage = os.path.join(out_dir, f"stage_{start_index + len(outputs)}.parquet")
            head, names, out, n_read, extra = [], None, None, 0, 0
            try:
                for r in ws.iter_rows(values_only=True):
                    n_read += 1
                    if n_read % 5000 == 0:
                        part("Reading rows", 40 * n_read / max(max_row, 1))
                    if all(v is None or (isinstance(v, str) and not v.strip()) for v in r):
                        continue
                    if names is None:
                        head.append(list(r))
                        if len(head) < 20:
                            continue
                        names, out, extra = _start_sheet(head, ncols, stage, extra)
                        head = []
                        continue
                    extra += _add_row(out, r, ncols)
                if names is None and head:
                    names, out, extra = _start_sheet(head, ncols, stage, extra)
            finally:
                if out:
                    out.close()
            if names is None or out.rows == 0:
                _rm(stage)
                continue
            n = out.rows
            dst_file = f"out_{start_index + len(outputs)}.parquet"
            try:
                info = _convert(_stage_batches(stage), os.path.join(out_dir, dst_file), names,
                                part.part(40, 100), total_rows=n)
            finally:
                _rm(stage)
            name = f"{base}_{_safe_name(sname)}.parquet" if len(sheets) > 1 else f"{base}.parquet"
            outputs.append({"file": dst_file, "name": name, "sheet": sname, **info,
                            **({"extra_cells_joined": extra} if extra else {})})
    finally:
        wb.close()
    return outputs


def _start_sheet(head: list, ncols: int, stage: str, extra: int):
    hi = _header_index(head)
    hdr = list(head[hi]) + [None] * (ncols - len(head[hi]))
    names = _unique_names(hdr[:ncols])
    out = _StageWriter(stage, names)
    for r in head[hi + 1:]:
        extra += _add_row(out, r, ncols)
    return names, out, extra


def _add_row(out: _StageWriter, r, ncols: int) -> int:
    vals = [_cell_str(v) for v in r]
    extra = 0
    if len(vals) > ncols:                   # cells beyond the sheet's stated width: keep them, joined
        tail = [v for v in vals[ncols - 1:] if v is not None]
        vals = vals[:ncols - 1] + [" | ".join(tail) if tail else None]
        extra = 1 if len(tail) > 1 else 0
    elif len(vals) < ncols:
        vals += [None] * (ncols - len(vals))
    out.add(vals)
    return extra


# ── ZIP ───────────────────────────────────────────────────────────────────────

def convert_zip(src: str, out_dir: str, report: Progress, max_uncompressed: int) -> tuple[list, list]:
    """Each CSV/TSV/.xlsx inside the ZIP → Parquet. Member names are never used as paths (no
    zip-slip); sizes are checked before and while extracting (no zip bomb)."""
    try:
        z = zipfile.ZipFile(src)
    except zipfile.BadZipFile as e:
        raise ValueError("The ZIP file is damaged or is not a real ZIP.") from e
    with z:
        members, skipped = [], []
        for info in z.infolist():
            base = os.path.basename(info.filename.replace("\\", "/"))
            if info.is_dir() or not base or info.filename.startswith("__MACOSX/") or base.startswith("._"):
                continue
            ext = os.path.splitext(base)[1].lower()
            if ext not in CSV_EXTS + XLSX_EXTS:
                skipped.append(base)
                continue
            if info.flag_bits & 0x1:
                raise ValueError(f"{base} inside the ZIP is password-protected. Please zip it without a password.")
            if info.compress_size and info.file_size / info.compress_size > ZIP_BOMB_RATIO:
                raise ValueError(f"{base} inside the ZIP expands too much to be a normal data file.")
            members.append((info, base, ext))
        if not members:
            found = ", ".join(skipped[:5]) or "nothing"
            raise ValueError(f"The ZIP has no CSV, TSV or Excel (.xlsx) file inside (found: {found}).")
        total = sum(i.file_size for i, _, _ in members)
        if total > max_uncompressed:
            raise ValueError(f"The files inside the ZIP add up to {total / 1e9:.1f} GB; "
                             f"the limit is {max_uncompressed / 1e9:.1f} GB.")
        _check_disk(out_dir, max(i.file_size for i, _, _ in members) * 2)

        outputs, used = [], set()
        for k, (info, base, ext) in enumerate(members):
            label = f"{base} ({k + 1}/{len(members)}): " if len(members) > 1 else ""
            part = report.part(100 * k / len(members), 100 * (k + 1) / len(members), label=label)
            tmp = os.path.join(out_dir, f"member_{k}{ext}")
            try:
                written = 0
                with z.open(info) as zs, open(tmp, "wb") as out:
                    while True:
                        buf = zs.read(8 * 1024 * 1024)
                        if not buf:
                            break
                        written += len(buf)
                        if written > info.file_size:           # header lied about the size
                            raise ValueError(f"{base} inside the ZIP is bigger than the ZIP says.")
                        out.write(buf)
                        part("Extracting", 10 * written / max(info.file_size, 1))
                stem = os.path.splitext(base)[0]
                if ext in CSV_EXTS:
                    dst_file = f"out_{len(outputs)}.parquet"
                    sep = sniff_sep(tmp, "\t" if ext == ".tsv" else ",")
                    info_c = convert_csv(tmp, os.path.join(out_dir, dst_file), sep, part.part(10, 100))
                    new = [{"file": dst_file, "name": f"{stem}.parquet", **info_c}]
                else:
                    new = convert_xlsx(tmp, out_dir, stem, part.part(10, 100), start_index=len(outputs))
                for o in new:                                  # same name from two folders → suffix
                    n, c = o["name"], 2
                    while o["name"] in used:
                        o["name"] = n[:-8] + f" ({c}).parquet"
                        c += 1
                    used.add(o["name"])
                    o["source"] = base
                outputs.extend(new)
            except Cancelled:
                raise
            except ValueError as e:
                raise ValueError(f"{base}: {e}") from e
            finally:
                _rm(tmp)
        return outputs, skipped


# ── job ───────────────────────────────────────────────────────────────────────

def _rm(p: str) -> None:
    try:
        os.remove(p)
    except OSError:
        pass


def _friendly(e: Exception) -> str:
    if isinstance(e, Cancelled):
        return "Cancelled."
    if isinstance(e, MemoryError):
        return "The server ran out of memory on this file. Please try again later or split the file."
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return "The server disk is full. Please tell IT."
    if isinstance(e, pa.ArrowInvalid):                 # (a ValueError subclass — check first)
        return f"The data could not be read: {str(e)[:300]}"
    if isinstance(e, ValueError):
        return str(e)
    return f"Could not convert: {str(e)[:300]}"


def kind_of(filename: str) -> str | None:
    ext = os.path.splitext((filename or "").lower())[1]
    if ext in CSV_EXTS:
        return "csv"
    if ext in XLSX_EXTS:
        return "xlsx"
    if ext == ".zip":
        return "zip"
    return None


def start_job(d: str, total_chunks: int, filename: str, expected_size: int | None = None,
              max_uncompressed: int = 20 * 1024 ** 3) -> None:
    """Background: assemble chunks, convert, leave out_N.parquet + status.json in d."""
    _write_status(d, state="running", pid=os.getpid(), step="Joining upload", progress=0)
    kind = kind_of(filename)
    base = _safe_name(os.path.splitext(os.path.basename(filename))[0]) or "data"

    def run():
        t0 = time.time()
        ext = os.path.splitext(filename.lower())[1]
        src = os.path.join(d, "source" + ext)
        report = Progress(d)
        outputs, skipped = [], []
        try:
            size = assemble_to_file(d, total_chunks, src, expected_size, report.part(0, 3))
            work = report.part(3, 100)
            if kind == "csv":
                _check_disk(d, size)
                sep = sniff_sep(src, "\t" if ext == ".tsv" else ",")
                info = convert_csv(src, os.path.join(d, "out_0.parquet"), sep, work)
                outputs = [{"file": "out_0.parquet", "name": f"{base}.parquet", **info}]
            elif kind == "xlsx":
                _check_disk(d, size * 3)
                outputs = convert_xlsx(src, d, base, work)
                if not outputs:
                    raise ValueError("Every sheet in this Excel file is empty.")
            elif kind == "zip":
                outputs, skipped = convert_zip(src, d, work, max_uncompressed)
            else:
                raise ValueError(f"{ext or 'This'} files cannot be converted on the server.")
            _rm(src)
            for o in outputs:
                o["size"] = os.path.getsize(os.path.join(d, o["file"]))
            first = outputs[0]
            _write_status(d, state="done", progress=100, step="Done", outputs=outputs, skipped=skipped,
                          rows=sum(o["rows"] for o in outputs), cols=first["cols"],
                          padded=sum(o.get("padded", 0) for o in outputs),
                          joined=sum(o.get("joined", 0) for o in outputs),
                          joined_cols=first.get("joined_cols", {}),
                          size=sum(o["size"] for o in outputs), source_size=size,
                          seconds=round(time.time() - t0, 1))
            logger.info("[Parquet] %s: %d file(s), %d rows, %.0f MB → %.0f MB in %.0fs", filename, len(outputs),
                        sum(o["rows"] for o in outputs), size / 1e6,
                        sum(o["size"] for o in outputs) / 1e6, time.time() - t0)
        except BaseException as e:                                     # noqa: BLE001 — reported to the user
            if isinstance(e, Cancelled):
                logger.info("[Parquet] %s cancelled", filename)
            else:
                logger.exception("[Parquet] %s failed", filename)
            for name in os.listdir(d):
                if name.startswith(("source", "out_", "stage_", "member_")):
                    _rm(os.path.join(d, name))
            _write_status(d, state="cancelled" if isinstance(e, Cancelled) else "error", error=_friendly(e))

    threading.Thread(target=run, name="parquet-job", daemon=True).start()


def sweep_stale(base: str) -> None:
    """Delete upload folders nobody touched for 6 h (abandoned uploads / never-downloaded results)."""
    try:
        now = time.time()
        for name in os.listdir(base):
            p = os.path.join(base, name)
            try:
                if os.path.isdir(p) and now - os.path.getmtime(p) > STALE_SECONDS:
                    st = read_status(p)
                    if not st or st.get("state") != "running" or now - st.get("updated", 0) > STALE_SECONDS:
                        shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
    except OSError:
        pass
