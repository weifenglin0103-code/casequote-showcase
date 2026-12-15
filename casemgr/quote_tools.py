"""報價流程輔助：草稿自動保存、退回定位、複製舊版、版本比較、寄送前預覽、客戶回應、範本與規則檢查。

- 草稿每人每案一份，輸入就存；中斷（重新整理、斷線、換頁）後回到報價頁會自動帶回。
- 退回時可勾選要修改的品項，業務在報價頁會看到原因並標出那幾項。
- 新版報價可從任一舊版複製起頭；任兩版可比較品項、數量（說明）與金額，舊版永遠可查看。
- 客戶要求改價或報價過期 → 以舊版為基礎建立新版；客戶確認 → 依序推進到簽約（需填原因）。
- 規則檢查只提示、不擋：缺資料的地方標「待確認」，絕不自動寄出。
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

from .cases import CaseError, get_case, get_tenant, log_event
from .quotes import get_quote

DECISIONS = ("客戶確認", "客戶要求改價", "客戶婉拒")


# ---------- 草稿 ----------
def save_draft(conn, case_id: int, actor: str, data: dict) -> None:
    conn.execute("INSERT INTO quote_drafts (case_id, actor, data, saved_at) VALUES (?,?,?,datetime('now'))"
                 " ON CONFLICT(case_id, actor) DO UPDATE SET data=excluded.data, saved_at=excluded.saved_at",
                 (case_id, actor, json.dumps(data, ensure_ascii=False, default=str)))
    conn.commit()


def load_draft(conn, case_id: int, actor: str) -> Optional[dict]:
    r = conn.execute("SELECT data, saved_at FROM quote_drafts WHERE case_id=? AND actor=?", (case_id, actor)).fetchone()
    if not r:
        return None
    try:
        return {**json.loads(r["data"]), "_saved_at": r["saved_at"]}
    except ValueError:
        return None


def clear_draft(conn, case_id: int, actor: str) -> None:
    conn.execute("DELETE FROM quote_drafts WHERE case_id=? AND actor=?", (case_id, actor))
    conn.commit()


# ---------- 版本 ----------
def versions(conn, tenant_id: int, case_id: int) -> list[dict]:
    get_case(conn, tenant_id, case_id)
    return [dict(r) for r in conn.execute("SELECT * FROM quotes WHERE case_id=? ORDER BY version DESC", (case_id,))]


def items_of(q) -> list[dict]:
    try:
        return json.loads(q["items"] or "[]")
    except ValueError:
        return []


def copy_base(conn, tenant_id: int, quote_id: int) -> dict:
    """把舊版轉成新版的起始值（品項代碼、說明、報價金額、納入／不納入）。"""
    q = get_quote(conn, tenant_id, quote_id)
    its = items_of(q)
    return {"from_version": q["version"], "codes": [i["code"] for i in its],
            "notes": {i["code"]: i.get("desc", "") for i in its}, "price_ex_tax": int(q["price_ex_tax"]),
            "included": json.loads(q["included"] or "[]"), "excluded": json.loads(q["excluded"] or "[]")}


def diff(conn, tenant_id: int, old_id: int, new_id: int) -> dict:
    """兩版差異：品項新增／移除／金額或說明變動，以及總額變化。"""
    a, b = get_quote(conn, tenant_id, old_id), get_quote(conn, tenant_id, new_id)
    if a["case_id"] != b["case_id"]:
        raise CaseError("只能比較同一個案件的報價")
    ia = {i["code"]: i for i in items_of(a)}
    ib = {i["code"]: i for i in items_of(b)}
    rows = []
    for code in list(ia) + [c for c in ib if c not in ia]:
        x, y = ia.get(code), ib.get(code)
        if x and not y:
            change = "移除"
        elif y and not x:
            change = "新增"
        elif x["amount"] != y["amount"] or (x.get("desc") or "") != (y.get("desc") or ""):
            change = "變動"
        else:
            change = "相同"
        rows.append({"品項": (y or x)["label"], "變化": change,
                     f"v{a['version']} 說明": (x or {}).get("desc", "") if x else "—",
                     f"v{b['version']} 說明": (y or {}).get("desc", "") if y else "—",
                     f"v{a['version']} 金額": x["amount"] if x else 0, f"v{b['version']} 金額": y["amount"] if y else 0,
                     "差額": (y["amount"] if y else 0) - (x["amount"] if x else 0)})
    tot = [("報價（未稅）", "price_ex_tax"), ("含稅總額", "total_incl_tax"), ("成本", "cost")]
    totals = [{"項目": n, f"v{a['version']}": int(a[k]), f"v{b['version']}": int(b[k]), "差額": int(b[k]) - int(a[k])}
              for n, k in tot]
    disc = lambda q: (int(q["suggested_ex_tax"]) - int(q["price_ex_tax"])) / int(q["suggested_ex_tax"]) * 100 \
        if int(q["suggested_ex_tax"]) else 0.0  # noqa: E731
    parts = []
    for kind in ("新增", "移除", "變動"):
        names = [r["品項"] for r in rows if r["變化"] == kind]
        if names:
            parts.append(f"{kind} {len(names)} 項（{'、'.join(names[:4])}{'…' if len(names) > 4 else ''}）")
    da, db_ = disc(a), disc(b)
    if round(da, 1) != round(db_, 1):
        parts.append(f"折讓 {da:.1f}% → {db_:.1f}%")
    dt = int(b["total_incl_tax"]) - int(a["total_incl_tax"])
    parts.append(f"含稅總額 {int(a['total_incl_tax']):,} → {int(b['total_incl_tax']):,}（{'+' if dt >= 0 else ''}{dt:,}）")
    if a["quote_date"] != b["quote_date"]:
        parts.append(f"報價日 {a['quote_date']} → {b['quote_date']}（效期隨報價日重算）")
    summary = f"v{a['version']} → v{b['version']}：" + "；".join(parts)    # 版本差異摘要（S4-17）
    return {"items": rows, "totals": totals, "old": a["version"], "new": b["version"], "摘要": summary}


# ---------- 退回 ----------
def rejection(conn, quote_id: int) -> Optional[dict]:
    r = conn.execute("SELECT * FROM approvals WHERE quote_id=? AND decision='退回' ORDER BY id DESC LIMIT 1",
                     (quote_id,)).fetchone()
    if not r:
        return None
    try:
        codes = json.loads(r["items"] or "[]")
    except ValueError:
        codes = []
    return {"role": r["role"], "approver": r["approver"], "note": r["note"] or "", "items": codes, "at": r["at"]}


def latest_rejection(conn, tenant_id: int, case_id: int) -> Optional[dict]:
    q = conn.execute("SELECT * FROM quotes WHERE case_id=? ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
    if not q or q["status"] not in ("退回", "作廢"):
        return None
    rej = rejection(conn, q["id"])
    if not rej:
        return None
    labels = {i["code"]: i["label"] for i in items_of(q)}
    return {**rej, "version": q["version"], "quote_id": q["id"], "labels": [labels.get(c, c) for c in rej["items"]]}


# ---------- 寄送前預覽 ----------
def send_preview(conn, cfg, tenant_id: int, quote_id: int) -> dict:
    from .quotes import quote_valid_until, sendable_problems
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    owner = conn.execute("SELECT email FROM staff WHERE tenant_id=? AND name=? AND active=1",
                         (tenant_id, case["owner"] or "")).fetchone()
    disc = int(q["suggested_ex_tax"]) - int(q["price_ex_tax"])
    pct = round(disc / int(q["suggested_ex_tax"]) * 100, 1) if int(q["suggested_ex_tax"]) else 0
    return {"收件人": case["contact_email"] or "（未登記，無法寄送）",
            "副本": owner["email"] if owner and owner["email"] else "（負責業務未登記信箱）",
            "主旨": f"[{q['quote_no']}] 報價單", "附件": f"{q['quote_no']}.pdf",
            "建議價（未稅）": int(q["suggested_ex_tax"]), "報價（未稅）": int(q["price_ex_tax"]),
            "折讓": f"NT$ {disc:,}（{pct}%）" if disc > 0 else "無",
            "含稅總額": int(q["total_incl_tax"]),
            "有效至": quote_valid_until(cfg, get_tenant(conn, tenant_id)["industry"], q).isoformat(),
            "問題": sendable_problems(conn, tenant_id, quote_id)}


def sent_record(conn, case_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT doc_version AS 版本, to_addr AS 收件人, cc_addr AS 副本, status AS 狀態, at AS 寄出時間"
        " FROM outbox WHERE case_id=? AND send_type='報價' ORDER BY id DESC", (case_id,))]


# ---------- 客戶回應 ----------
def customer_decision(conn, cfg, tenant_id: int, quote_id: int, decision: str, actor: str, note: str = "",
                      on: Optional[date] = None) -> str:
    """記錄客戶對已寄出報價的回應。客戶確認 → 依序推進到簽約；要求改價 → 停止報價追蹤，請建立新版。"""
    from .cases import advance_stage
    if decision not in DECISIONS:
        raise CaseError("客戶回應不合法")
    q = get_quote(conn, tenant_id, quote_id)
    if q["status"] != "已寄出":
        raise CaseError("只有已寄出的報價可以記錄客戶回應")
    if decision != "客戶確認" and not note.strip():
        raise CaseError("請簡述客戶的回應")
    day = (on or date.today()).isoformat()
    conn.execute("UPDATE quotes SET customer_decision=?, replied_on=COALESCE(replied_on, ?) WHERE id=?",
                 (decision, day, quote_id))
    log_event(conn, tenant_id, q["case_id"], "客戶回應報價", actor, version=q["version"], decision=decision, note=note)
    conn.commit()
    case = get_case(conn, tenant_id, q["case_id"])
    if decision == "客戶確認":
        order = ["提案", "範圍確認", "議價", "簽約"]
        reason = note.strip() or f"客戶確認報價 v{q['version']}"
        while case["stage"] in order[:-1]:
            nxt = order[order.index(case["stage"]) + 1]
            advance_stage(conn, cfg, tenant_id, q["case_id"], nxt, actor, reason=reason)
            case = get_case(conn, tenant_id, q["case_id"])
        return case["stage"]
    return case["stage"]


# ---------- 範本 ----------
def save_template(conn, tenant_id: int, name: str, base: dict, actor: str) -> None:
    name = (name or "").strip()
    if not name:
        raise CaseError("請替範本取名")
    conn.execute("INSERT INTO quote_templates (tenant_id, name, items, included, excluded, created_by)"
                 " VALUES (?,?,?,?,?,?) ON CONFLICT(tenant_id, name) DO UPDATE SET items=excluded.items,"
                 " included=excluded.included, excluded=excluded.excluded",
                 (tenant_id, name[:40], json.dumps({"codes": base["codes"], "notes": base.get("notes", {}),
                                                     "rows": base.get("rows", [])}, ensure_ascii=False),
                  json.dumps(base.get("included", []), ensure_ascii=False),
                  json.dumps(base.get("excluded", []), ensure_ascii=False), actor))
    conn.commit()


def templates(conn, tenant_id: int) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM quote_templates WHERE tenant_id=? ORDER BY name", (tenant_id,)):
        it = json.loads(r["items"])
        out.append({"id": r["id"], "name": r["name"], "codes": it.get("codes", []), "notes": it.get("notes", {}), "rows": it.get("rows", []),
                    "included": json.loads(r["included"] or "[]"), "excluded": json.loads(r["excluded"] or "[]")})
    return out


# ---------- 規則檢查 ----------
def check(conn, cfg, tenant_id: int, case_id: int, price_ex_tax: int, floor_ex_tax: int, codes: list[str],
          notes: dict) -> list[dict]:
    """送核前的規則檢查：只提示，每一項附上依據；缺資料的標「待確認」。"""
    from .cases import field_views
    out = []
    for v in field_views(conn, cfg, tenant_id, case_id):
        if v.field.required and v.status in ("缺漏", "建議值", "衝突"):
            out.append({"等級": "待確認", "項目": v.field.label, "說明": f"需求欄位狀態為「{v.status}」",
                        "依據": "需求確認單"})
    if price_ex_tax < floor_ex_tax:
        out.append({"等級": "注意", "項目": "報價低於底價", "說明": f"報價 {price_ex_tax:,} < 底價 {floor_ex_tax:,}",
                    "依據": "報價規則（底價）"})
    for c in codes:
        if not (notes.get(c) or "").strip():
            out.append({"等級": "建議", "項目": f"品項 {c}", "說明": "沒有填寫品項說明，客戶較難比較版本",
                        "依據": "報價單範本"})
    if not codes:
        out.append({"等級": "注意", "項目": "品項", "說明": "沒有任何報價品項", "依據": "報價單範本"})
    return out
