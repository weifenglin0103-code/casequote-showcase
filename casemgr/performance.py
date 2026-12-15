"""個人業績：每個數字都附上期間、定義與案件明細。

- 期間：本月、本季、今年（以工作基準日計）。
- 本月成交：期間內推進到「簽約」的案件數與含稅金額。
- 預估成交金額：進行中案件「最新報價含稅 × 成交機率」加總（沒有報價的不計）。
- 成交率：期間內結案（簽約或未成交）的案件中，簽約所占比例。
- 平均成交天數：期間內簽約案件，從首次聯繫到簽約的平均天數。
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

from .cases import LOST, STAGES

WON = STAGES[-1]
PERIODS = ("本月", "本季", "今年")
DEFINITIONS = {
    "成交": "期間內推進到「簽約」的案件數；金額為最新已核准／已寄出報價的含稅總額",
    "預估成交金額": "進行中案件的最新報價含稅 × 成交機率，加總（沒有報價的案件不計）",
    "成交率": "期間內結案（簽約＋未成交）案件中，簽約所占的比例",
    "平均成交天數": "期間內簽約案件，首次聯繫日到簽約日的平均天數",
}


def period_range(name: str, as_of: date) -> tuple[date, date]:
    if name == "本季":
        m = (as_of.month - 1) // 3 * 3 + 1
        return date(as_of.year, m, 1), as_of
    if name == "今年":
        return date(as_of.year, 1, 1), as_of
    return date(as_of.year, as_of.month, 1), as_of


def _closed_on(conn, case_id: int, stage: str) -> Optional[str]:
    for r in conn.execute("SELECT detail, at FROM events WHERE case_id=? AND kind='階段異動' ORDER BY id DESC",
                          (case_id,)):
        try:
            if json.loads(r["detail"] or "{}").get("to_stage") == stage:
                return str(r["at"])[:10]
        except ValueError:
            continue
    return None


def personal(conn, cfg, tenant_id: int, owner: Optional[str], as_of: date, period: str = "本月") -> dict:
    from .dashboards import case_amount
    from .deal_score import score_case
    from .report import todo_items
    start, end = period_range(period, as_of)
    from . import datascope as DS
    sql = "SELECT * FROM cases WHERE tenant_id=?" + DS.real_sql() + (" AND owner=?" if owner else "")
    cases = conn.execute(sql, (tenant_id, owner) if owner else (tenant_id,)).fetchall()
    todos = None
    won, lost, pipeline = [], [], []
    for c in cases:
        if c["stage"] in (WON, LOST):
            on = _closed_on(conn, c["id"], c["stage"])
            if not on or not (start.isoformat() <= on <= end.isoformat()):
                continue
            if c["stage"] == WON:
                first = c["first_contact_on"]
                days = (date.fromisoformat(on) - date.fromisoformat(first[:10])).days if first else None
                won.append({"案號": c["case_no"], "客戶": c["company_name"], "簽約日": on, "金額": case_amount(conn, c["id"]),
                            "成交天數": days})
            else:
                lost.append({"案號": c["case_no"], "客戶": c["company_name"], "結案日": on})
        else:
            amt = case_amount(conn, c["id"])
            if not amt:
                continue
            if todos is None:
                todos = todo_items(conn, cfg, tenant_id, as_of)
            sc = score_case(conn, cfg, tenant_id, c["id"], as_of, todos)["score"]
            pipeline.append({"案號": c["case_no"], "客戶": c["company_name"], "階段": c["stage"], "報價含稅": amt,
                             "成交機率": sc, "預估金額": round(amt * sc / 100)})
    closed = len(won) + len(lost)
    days = [w["成交天數"] for w in won if w["成交天數"] is not None]
    return {
        "期間": f"{period}（{start} ～ {end}）",
        "成交件數": len(won), "成交金額": sum(w["金額"] for w in won),
        "預估成交金額": sum(p["預估金額"] for p in pipeline),
        "成交率": round(len(won) / closed * 100, 1) if closed else None, "結案件數": closed,
        "平均成交天數": round(sum(days) / len(days), 1) if days else None,
        "明細": {"成交": won, "未成交": lost, "進行中": sorted(pipeline, key=lambda p: -p["預估金額"])},
    }


def churn_risk(conn, cfg, tenant_id: int, owner: Optional[str], as_of: date, limit: int = 8) -> list[dict]:
    """流失預警：成交機率偏低且有逾期跟進或停滯的進行中案件，附依據。"""
    from .deal_score import low_list
    out = []
    for r in low_list(conn, cfg, tenant_id, as_of, owner, limit=50):
        if r["成交機率"] >= 30 and not r["主要原因"]:
            continue
        out.append({**r, "依據": r["主要原因"] or f"成交機率 {r['成交機率']}%"})
    return out[:limit]
