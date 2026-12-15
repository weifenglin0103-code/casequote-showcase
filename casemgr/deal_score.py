"""成交機率（規則估算，不是預測）：與 Apps Script 版相同的規則。

以階段基準分（可行性評估 20、提案 35、範圍確認 50、議價 65）乘上各項係數：
跟進逾期（>30 天 ×0.7、>7 天 ×0.8、其餘 ×0.9）、停留本階段（>60 天 ×0.8、>30 天 ×0.9）、
缺必填資料（每項 −3%，最低 ×0.75）、報價已核准或寄出 ×1.2、報價被退回 ×0.9、
7 天內有聯繫 ×1.1、超過 30 天未聯繫 ×0.85、有待查核的可疑來信 ×0.9。結果限制在 1～99%。
已簽約＝100、未成交＝0。只用於排序與警示。
"""
from __future__ import annotations

from datetime import date

from .cases import LOST, STAGES, get_case

BASE = {"可行性評估": 20, "提案": 35, "範圍確認": 50, "議價": 65}
WON = STAGES[-1]


def level(score: int) -> str:
    return "高" if score >= 60 else "中" if score >= 35 else "低"


def _d(s) -> date | None:
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def score_case(conn, cfg, tenant_id: int, case_id: int, today: date, todos=None) -> dict:
    """回傳 {"score", "level", "factors": [...], "missing", "stay_days"}。todos 可傳入已算好的待辦清單省時間。"""
    case = get_case(conn, tenant_id, case_id)
    stage = case["stage"]
    if stage == WON:
        return {"score": 100, "level": "高", "factors": ["已簽約"], "missing": 0, "stay_days": None}
    if stage == LOST:
        return {"score": 0, "level": "低", "factors": ["已結案（未成交）"], "missing": 0, "stay_days": None}
    base = BASE.get(stage, 20)
    factors = [f"階段「{stage}」基準 {base}%"]
    score = float(base)

    def apply(ratio, text):
        nonlocal score
        score *= ratio
        factors.append(f"{text}（×{ratio}）")

    if todos is None:
        from .report import todo_items
        todos = todo_items(conn, cfg, tenant_id, today)
    dues = [_d(t["期限"]) for t in todos if t["案號"] == case["case_no"]]
    late_due = min((d for d in dues if d and d < today), default=None)
    if late_due:
        late = (today - late_due).days
        apply(0.7 if late > 30 else 0.8 if late > 7 else 0.9, f"跟進逾期 {late} 天")

    moved = conn.execute("SELECT MAX(at) FROM events WHERE case_id=? AND kind='階段異動'", (case_id,)).fetchone()[0]
    moved_on = _d(moved) or _d(case["first_contact_on"]) or _d(case["created_at"])
    stay = (today - moved_on).days if moved_on else None
    if stay is not None and stay > 60:
        apply(0.8, f"停留本階段 {stay} 天")
    elif stay is not None and stay > 30:
        apply(0.9, f"停留本階段 {stay} 天")

    from .cases import needs_breakdown
    nb = needs_breakdown(conn, cfg, tenant_id, case_id)
    missing = len(nb["缺漏"])
    if missing:
        extra = "、".join(f"{k} {len(nb[k])} 項" for k in ("待確認", "衝突") if nb[k])
        apply(max(0.75, round(1 - missing * 0.03, 2)), f"必填缺漏 {missing} 項（{'、'.join(nb['缺漏'])}）"
              + (f"；另有{extra}，不扣分" if extra else ""))

    q = conn.execute("SELECT status FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                     (case_id,)).fetchone()
    if q and q["status"] in ("已核准", "已寄出"):
        apply(1.2, "報價已核准或寄出")
    elif q and q["status"] == "退回":
        apply(0.9, "報價被退回")

    last = conn.execute("SELECT MAX(d) FROM (SELECT received_on AS d FROM sources WHERE case_id=? AND duplicate_of IS NULL"
                        " UNION ALL SELECT substr(at,1,10) FROM outbox WHERE case_id=? AND status='已寄出')",
                        (case_id, case_id)).fetchone()[0]
    last_on = _d(last)
    if last_on and last_on <= today:
        gap = (today - last_on).days
        if gap <= 7:
            apply(1.1, "7 天內有聯繫")
        elif gap > 30:
            apply(0.85, f"{gap} 天未聯繫")

    if conn.execute("SELECT 1 FROM sources WHERE case_id=? AND COALESCE(suspicious,0)=1", (case_id,)).fetchone():
        apply(0.9, "有待查核的可疑來信")
    s = max(1, min(99, round(score)))
    return {"score": s, "level": level(s), "factors": factors, "missing": missing, "stay_days": stay}


def low_list(conn, cfg, tenant_id: int, today: date, owner: str | None = None, limit: int = 8) -> list[dict]:
    """進行中案件裡分數最低的幾件（主管工作台「成交機率偏低」）。"""
    from .report import todo_items
    todos = todo_items(conn, cfg, tenant_id, today)
    sql = "SELECT id, case_no, company_name, owner, stage FROM cases WHERE tenant_id=? AND stage NOT IN (?,?)"
    args = [tenant_id, WON, LOST]
    if owner:
        sql += " AND owner=?"
        args.append(owner)
    out = []
    for c in conn.execute(sql, args).fetchall():
        r = score_case(conn, cfg, tenant_id, c["id"], today, todos)
        out.append({"案號": c["case_no"], "客戶": c["company_name"], "負責業務": c["owner"] or "", "階段": c["stage"],
                    "成交機率": r["score"], "缺件": r["missing"], "本階段天數": r["stay_days"],
                    "主要原因": "；".join(f for f in r["factors"][1:] if "×0" in f)[:80], "_id": c["id"]})
    out.sort(key=lambda x: (x["成交機率"], x["案號"]))
    return out[:limit]
