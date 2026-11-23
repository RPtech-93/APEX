"""Read-only SAP HANA access for code that must never write (n8n data APIs, /api/wh/*).

The HANA login is SAPABAP1 (schema owner), so the database itself would allow writes —
read-only is enforced HERE, three ways:
    1. only ONE statement, starting with SELECT or WITH, no ';'
    2. no write/DDL/transaction keyword anywhere outside string literals
    3. the transaction is opened READ ONLY and always rolled back
Values are passed as bound parameters (?), never pasted into the SQL.

    with hana_readonly.session() as q:
        rows = q("SELECT VBELN FROM SAPABAP1.LIKP WHERE MANDT='900' AND VBELN=?", [doc])
"""
from __future__ import annotations

import contextlib
import os
import re


class ReadOnlyViolation(Exception):
    """The SQL is not a single read-only SELECT — refused before it reaches HANA."""


_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|UPSERT|REPLACE|MERGE|DROP|ALTER|CREATE|TRUNCATE|RENAME|GRANT|REVOKE|"
    r"EXEC|EXECUTE|CALL|DO|SET|COMMIT|ROLLBACK|SAVEPOINT|LOCK|IMPORT|EXPORT|LOAD|UNLOAD|FOR\s+UPDATE)\b",
    re.IGNORECASE)
MAX_ROWS = 5000


def check_sql(sql: str) -> str:
    """Return the SQL if it is a single read-only SELECT/WITH, else raise ReadOnlyViolation."""
    s = re.sub(r"--[^\n]*", " ", sql or "")
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S).strip().rstrip(";").strip()
    bare = re.sub(r"'(?:[^']|'')*'", "''", s)          # ignore text inside string literals
    if ";" in bare:
        raise ReadOnlyViolation("only one statement is allowed")
    if not re.match(r"^(SELECT|WITH)\b", bare, re.IGNORECASE):
        raise ReadOnlyViolation("only SELECT / WITH statements are allowed")
    m = _FORBIDDEN.search(bare)
    if m:
        raise ReadOnlyViolation(f"keyword not allowed in a read-only query: {m.group(1).upper()}")
    return s


def _connect():
    from hdbcli import dbapi
    return dbapi.connect(address=os.getenv("HANA_HOST", ""), port=int(os.getenv("HANA_PORT", "30015")),
                         user=os.getenv("HANA_USER", ""), password=os.getenv("HANA_PASSWORD", ""),
                         autocommit=False, connectTimeout=10000, communicationTimeout=90000)


@contextlib.contextmanager
def session():
    """One HANA connection for several queries; every query runs READ ONLY and is rolled back."""
    conn = _connect()

    def q(sql, params=None):
        safe = check_sql(sql)
        cur = conn.cursor()
        try:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(safe, list(params or []))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchmany(MAX_ROWS)]
        finally:
            try:
                conn.rollback()
            finally:
                cur.close()
    try:
        yield q
    finally:
        conn.close()
