"""Big CSV/TSV → Parquet without loading the file into RAM (Parquet Converter, files up to 2 GB).

The old path (blueprints/parquet.py) joins every chunk into one bytes object and parses it with
pandas — a 1.5 GB CSV would need several GB of RAM on a box with ~3 GB free. Here:

  1. chunks are joined into one file on disk (streamed copy),
  2. pass 1 reads the CSV in 32 MB blocks as text and works out each column's type
     (int → float → timestamp → text; a column only gets a number/date type when EVERY
     non-empty value fits — nothing is turned into a blank),
  3. pass 2 reads it again with those types and writes Parquet block by block.

Memory stays at a few blocks (~a few hundred MB) whatever the file size. The work runs in a
background thread; progress is kept in status.json next to the upload so any gunicorn worker
can answer the status poll.
"""
from __future__ import annotations

import csv
import json
import logging
import math
import re
import os
import shutil
import threading
import time

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

logger = logging.getLogger("apex")

BLOCK = 16 * 1024 * 1024
STALE_SECONDS = 6 * 3600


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


def assemble_to_file(d: str, total: int, out_path: str) -> int:
    """Join chunk_000000.. into out_path (streamed), deleting chunks as they go. Returns size."""
    for i in range(total):
        if not os.path.exists(os.path.join(d, f"chunk_{i:06d}")):
            raise ValueError(f"Missing chunk {i} of {total}")
    with open(out_path, "wb") as out:
        for i in range(total):
            p = os.path.join(d, f"chunk_{i:06d}")
            with open(p, "rb") as fh:
                shutil.copyfileobj(fh, out, 8 * 1024 * 1024)
            os.remove(p)
    return os.path.getsize(out_path)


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


def _header(path: str, sep: str, encoding: str) -> list[str]:
    """First row → unique, non-empty column names (Parquet refuses duplicates)."""
    with open(path, newline="", encoding=encoding, errors="replace") as f:
        row = next(csv.reader(f, delimiter=sep), [])
    names, seen = [], {}
    for j, c in enumerate(row):
        c = (c or "").strip().lstrip("﻿") or f"col_{j}"
        if c in seen:
            seen[c] += 1
            c = f"{c} ({seen[c]})"
        else:
            seen[c] = 1
        names.append(c)
    return names


def _reader(path, sep, encoding, names, types):
    return pacsv.open_csv(
        path,
        # use_threads=False: one block in flight at a time — keeps the worker's RAM low (~0.5 GB)
        read_options=pacsv.ReadOptions(block_size=BLOCK, column_names=names, skip_rows=1, use_threads=False,
                                       encoding="utf8" if encoding == "utf-8" else encoding),
        parse_options=pacsv.ParseOptions(delimiter=sep, newlines_in_values=True,
                                         ),
        convert_options=pacsv.ConvertOptions(column_types=types, null_values=[""],
                                             strings_can_be_null=True, quoted_strings_can_be_null=True),
    )


_NUM = re.compile(r"^\s*[-+]?(\d+\.?\d*|\.\d+)\s*$")


def _cls(v: str) -> str:
    return "e" if not v.strip() else ("n" if _NUM.match(v) else "t")


def _records(src: str, sep: str, encoding: str, ncols: int, quoted: bool):
    """Data rows as lists of strings (header skipped). quoted=False is for exports that don't use CSV
    quoting (SAP | files): a '"' is just an inch mark there, and a value with a raw line break splits
    the row over several lines — lines are joined back until the row has all its separators."""
    with open(src, newline="", encoding=encoding, errors="replace") as f:
        if quoted:
            csv.field_size_limit(1 << 30)
            r = csv.reader(f, delimiter=sep)
            next(r, None)
            for row in r:
                if row:
                    yield row
            return
        f.readline()
        need, buf = ncols - 1, None
        for line in f:
            line = line.rstrip("\r\n")
            if buf is None:
                if line == "":
                    continue
                buf = line
            else:
                buf += "\n" + line
            if buf.count(sep) < need:
                continue
            yield buf.split(sep)
            buf = None
        if buf is not None:
            yield buf.split(sep)


def _looks_quoted(src: str, sep: str) -> bool:
    with open(src, "rb") as f:
        head = f.read(4 * 1024 * 1024).decode("utf-8", "replace")
    return ('\n"' in head) or (sep + '"') in head


def normalize_to_stage(src: str, stage: str, sep: str, encoding: str, names: list[str], d: str, size: int) -> dict:
    """Slow path for files the fast reader rejects: rebuild every row to exactly len(names) values and
    write them (as text) to a staging Parquet. Short rows are padded with blanks; a row with extra
    separators (a value that itself contains the separator) is joined back at the column where the
    row then looks most like the normal rows — no value is dropped. Returns counts for the user."""
    ncols, quoted = len(names), _looks_quoted(src, sep)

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
    schema = pa.schema([(n, pa.string()) for n in names])
    writer = pq.ParquetWriter(stage, schema, compression="snappy")
    cols = [[] for _ in range(ncols)]
    n_rows = 0

    def flush():
        writer.write_table(pa.Table.from_arrays([pa.array(c, type=pa.string()) for c in cols], schema=schema))
        for c in cols:
            c.clear()

    try:
        if True:
            for row in _records(src, sep, encoding, ncols, quoted):
                k = len(row) - ncols
                if k < 0:
                    row = row + [""] * -k
                    stats["padded"] += 1
                elif k > 0:
                    if True:
                        best, bj = None, 0
                        for j in range(ncols):
                            m = row[:j] + [sep.join(row[j:j + k + 1])] + row[j + k + 1:]
                            sc = sum(lp[i]["ent".index(_cls(v))] for i, v in enumerate(m))
                            if best is None or sc > best:
                                best, bj = sc, j
                        row = row[:bj] + [sep.join(row[bj:bj + k + 1])] + row[bj + k + 1:]
                        stats["joined"] += 1
                        stats["joined_cols"][names[bj]] = stats["joined_cols"].get(names[bj], 0) + 1
                for j, v in enumerate(row):
                    cols[j].append(v if v != "" else None)
                n_rows += 1
                if n_rows % 100000 == 0:
                    flush()
                    _write_status(d, state="running", pid=os.getpid(), step="Fixing broken rows",
                                  progress=min(40, 2 + n_rows // 100000))
            if cols[0]:
                flush()
    finally:
        writer.close()
    stats["joined_cols"] = dict(sorted(stats["joined_cols"].items(), key=lambda kv: -kv[1])[:5])
    return stats


_CANDIDATES = (("int", pa.int64()), ("float", pa.float64()), ("date", pa.timestamp("us")))


def _fits(arr: pa.Array, typ: pa.DataType) -> bool:
    try:
        pc.cast(pc.utf8_trim_whitespace(arr), typ, safe=True)
        return True
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return False


def convert_csv(src: str, dst: str, sep: str, d: str, size: int) -> dict:
    """Two-pass streaming CSV → Parquet. Returns {rows, cols}."""
    encoding = "utf-8"
    try:
        with open(src, "rb") as f:
            f.read(4 * 1024 * 1024).decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < 4 * 1024 * 1024 - 4:       # not just a char cut at the 4 MB edge
            encoding = "latin1"
    names = _header(src, sep, encoding)
    if not names:
        raise ValueError("The file has no header row")
    as_text = {n: pa.string() for n in names}
    try:
        return _convert(lambda: _reader(src, sep, encoding, names, as_text), dst, d, size, names)
    except pa.ArrowInvalid as e:                # rows with fewer/more values than the header, broken lines
        logger.info("[Parquet] fast CSV reader refused (%s) — rebuilding rows", str(e)[:200])
    stage = dst + ".stage"
    try:
        stats = normalize_to_stage(src, stage, sep, encoding, names, d, size)
        stage_size = os.path.getsize(stage)

        def stage_batches():
            pf = pq.ParquetFile(stage)
            for i in range(pf.num_row_groups):
                yield from pf.read_row_group(i).to_batches()

        info = _convert(stage_batches, dst, d, stage_size, names, start=40)
    finally:
        try:
            os.remove(stage)
        except OSError:
            pass
    return {**info, **stats}


def _convert(batches, dst, d, size, names, start=0) -> dict:

    # pass 1 — which type fits every value of each column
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
                alive[n] = [k for k in alive[n] if k == "date"]
            alive[n] = [k for k in alive[n] if _fits(vals, dict(_CANDIDATES)[k])]
        done_bytes = min(size, done_bytes + BLOCK)
        _write_status(d, state="running", pid=os.getpid(), step="Checking column types",
                      progress=start + min(45 - start // 2, int((45 - start // 2) * done_bytes / max(size, 1))))

    final = {}
    for n in names:
        k = alive[n][0] if (seen_value[n] and alive[n]) else None
        final[n] = dict(_CANDIDATES)[k] if k else pa.string()

    # a column with no header name and no value anywhere (e.g. the trailing "|" of SAP exports) is dropped
    keep = [i for i, n in enumerate(names) if seen_value[n] or n != f"col_{i}"]

    # pass 2 — read with those types and write Parquet block by block
    schema = pa.schema([(names[i], final[names[i]]) for i in keep])
    writer = pq.ParquetWriter(dst, schema, compression="snappy")
    written = 0
    try:
        for batch in batches():
            arrays = []
            for i in keep:
                n, col = names[i], batch.column(i)
                t = final[n]
                arrays.append(col if t == pa.string() else pc.cast(pc.utf8_trim_whitespace(col), t, safe=True))
            writer.write_table(pa.Table.from_arrays(arrays, schema=schema))
            written += batch.num_rows
            _write_status(d, state="running", pid=os.getpid(), step="Writing Parquet",
                          progress=45 + min(54, int(54 * written / max(rows, 1))))
    finally:
        writer.close()
    return {"rows": written, "cols": len(keep)}


def start_job(d: str, total_chunks: int, filename: str) -> None:
    """Background: assemble chunks, convert, leave result.parquet + status.json in d."""
    _write_status(d, state="running", pid=os.getpid(), step="Joining upload", progress=1)

    def run():
        t0 = time.time()
        src = os.path.join(d, "source.csv")
        dst = os.path.join(d, "result.parquet")
        try:
            size = assemble_to_file(d, total_chunks, src)
            sep = sniff_sep(src, "\t" if filename.lower().endswith(".tsv") else ",")
            info = convert_csv(src, dst, sep, d, size)
            os.remove(src)
            _write_status(d, state="done", progress=100, step="Done", **info,
                          size=os.path.getsize(dst), source_size=size, seconds=round(time.time() - t0, 1))
            logger.info("[Parquet] big CSV %s: %d rows x %d cols, %.0f MB → %.0f MB in %.0fs", filename,
                        info["rows"], info["cols"], size / 1e6, os.path.getsize(dst) / 1e6, time.time() - t0)
        except Exception as e:                                         # noqa: BLE001 — reported to the user
            logger.exception("[Parquet] big CSV %s failed", filename)
            for p in (src, dst):
                try:
                    os.remove(p)
                except OSError:
                    pass
            _write_status(d, state="error", error=f"Could not convert: {e}")

    threading.Thread(target=run, name="parquet-big-csv", daemon=True).start()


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
