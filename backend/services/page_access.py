"""Per-user access to pages and agents, granted from Admin → All Users → Access (2026-11-17).

Stored in rbac.db table user_access as one row per grant:
  sales:all            Sales Intelligence, every brand
  sales:brands         Sales Intelligence, only the user's assigned brands (sap_sales_query.resolve_access)
  page:<id>            a tool page (PAGES below)
  agent:<id>           an agent outside the user's team (services/agents.py adds it to the team rule)

Admin/developer/tester and manager/MD roles get every page and all-brand sales without a grant.
Everyone else sees only what is granted here — decided server-side, never from the browser.
"""
from __future__ import annotations

import logging
import time

import services.rbac_service as rbac

logger = logging.getLogger("apex.page_access")

# id -> label. Ids are also used by the frontend (sidebar, Universe, middleware page map).
PAGES = {
    "my-files": "My Files",
    "pdf-extractor": "PDF Extractor",
    "inventory-hub": "Inventory Hub",
}
SALES_MODES = {"all": "All brands", "brands": "Assigned brands only"}
ALL_ACCESS_ROLES = set(rbac.TEAM_ADMIN_ROLES) | {"manager", "MD"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_access (
    user_id     INTEGER NOT NULL,
    item        TEXT    NOT NULL,
    granted_by  TEXT    NOT NULL DEFAULT '',
    granted_at  REAL    NOT NULL,
    PRIMARY KEY (user_id, item),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
)"""
_ready = False


def _conn():
    global _ready
    if not _ready:
        with rbac._conn() as con:
            con.execute(_SCHEMA)
        _ready = True
    return rbac._conn()


def _valid_item(item: str) -> bool:
    kind, _, key = item.partition(":")
    if kind == "sales":
        return key in SALES_MODES
    if kind == "page":
        return key in PAGES
    if kind == "agent":
        from services import agents
        return any(a["id"] == key for a in agents.all_agents())
    return False


def granted_items(user_id: int) -> list[str]:
    with _conn() as con:
        rows = con.execute("SELECT item FROM user_access WHERE user_id=? ORDER BY item", (user_id,)).fetchall()
    return [r[0] for r in rows]


def set_items(user_id: int, items: list[str], actor: str) -> list[str]:
    """Replace a user's grants with `items` (unknown items dropped; at most one sales mode)."""
    clean = list(dict.fromkeys(i.strip() for i in items if isinstance(i, str) and _valid_item(i.strip())))
    sales = [i for i in clean if i.startswith("sales:")]
    if len(sales) > 1:                       # "all" wins over "brands"
        clean = [i for i in clean if not i.startswith("sales:")] + ["sales:all"]
    before = set(granted_items(user_id))
    with _conn() as con:
        con.execute("DELETE FROM user_access WHERE user_id=?", (user_id,))
        now = time.time()
        con.executemany("INSERT INTO user_access (user_id, item, granted_by, granted_at) VALUES (?,?,?,?)",
                        [(user_id, i, actor, now) for i in clean])
    after = set(clean)
    if before != after:
        user = rbac.get_user_by_id(user_id)
        rbac._audit("access.set", actor, user.email if user else str(user_id),
                    f"+{sorted(after - before)} -{sorted(before - after)}")
    return sorted(after)


def for_email(email: str) -> dict:
    """What this user may open: {all, sales: 'all'|'brands'|None, pages: [...], agent_grants: [...]}."""
    user = rbac.get_user(email) if email else None
    if not user or user.status != "active":
        return {"all": False, "sales": None, "pages": [], "agent_grants": []}
    if user.role in ALL_ACCESS_ROLES:
        return {"all": True, "sales": "all", "pages": list(PAGES), "agent_grants": []}
    items = granted_items(user.id)
    sales = "all" if "sales:all" in items else ("brands" if "sales:brands" in items else None)
    return {
        "all": False,
        "sales": sales,
        "pages": [i[5:] for i in items if i.startswith("page:") and i[5:] in PAGES],
        "agent_grants": [i[6:] for i in items if i.startswith("agent:")],
    }


def agent_grants(user_id: int) -> set[str]:
    return {i[6:] for i in granted_items(user_id) if i.startswith("agent:")}


def can_open_page(email: str, page: str) -> bool:
    acc = for_email(email)
    if page == "sales":
        return acc["sales"] is not None
    return page in acc["pages"]
