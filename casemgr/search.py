"""全站搜尋：依案件編號、客戶名稱（含別名）、登記信箱、窗口與負責業務找案件。只搜尋登入者所屬公司。"""
from __future__ import annotations

import json

from .cases import normalize_company

FIELDS = ("案件編號", "客戶", "別名", "信箱", "窗口", "負責業務")


def search_cases(conn, tenant_id: int, query: str, limit: int = 8, owner: str | None = None) -> list[dict]:
    """owner 有值時只找該業務負責的案件（業務登入時）。"""
    q = (query or "").strip().lower()
    if len(q) < 2 and not q.isdigit():
        return []
    qn = normalize_company(query) or q
    contacts = {}
    for r in conn.execute("SELECT r.case_id, r.value FROM requirements r JOIN cases c ON c.id=r.case_id"
                          " WHERE c.tenant_id=? AND r.field='contact' ORDER BY r.version", (tenant_id,)):
        try:
            contacts[r["case_id"]] = str(json.loads(r["value"]))
        except (ValueError, TypeError):
            contacts[r["case_id"]] = str(r["value"])
    aliases = {}
    for r in conn.execute("SELECT alias_norm, company_norm FROM company_aliases WHERE tenant_id=?", (tenant_id,)):
        aliases.setdefault(r["company_norm"], []).append(r["alias_norm"])
    out = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? ORDER BY id DESC", (tenant_id,)):
        if owner is not None and c["owner"] != owner:
            continue
        hay = {"案件編號": c["case_no"] or "", "客戶": c["company_name"] or "",
               "別名": " ".join(aliases.get(c["company_norm"], [])), "信箱": c["contact_email"] or "",
               "窗口": contacts.get(c["id"], ""), "負責業務": c["owner"] or ""}
        hits = [k for k, v in hay.items() if q in v.lower() or (k in ("客戶", "別名") and qn and qn in
                                                                  (normalize_company(v) if k == "客戶" else v))]
        if hits:
            exact = q in (hay["案件編號"].lower(), hay["客戶"].lower())
            out.append({"id": c["id"], "case_no": c["case_no"], "company_name": c["company_name"],
                        "stage": c["stage"], "owner": c["owner"], "matched": hits, "_rank": (not exact, len(out))})
    out.sort(key=lambda r: r.pop("_rank"))
    return out[:limit]
