"""各角色的 AI 分析（前台第四輪 S4-18～20、M4-18～20、G4-18～20）。

做法一致：
1. 先用程式整理「事實」（JSON），畫面一定看得到，數字都可追溯；資料不足時直接列出缺項，不呼叫 AI。
2. 有 GEMINI_API_KEY 時才請 AI 依事實寫建議草稿；提示詞要求只能用 JSON 內的數字、不足處寫「待確認」、
   不得表示已執行任何動作。送出前遮罩信箱與電話。
3. 每按一次算一次 AI 使用額度（ai_quota），並記錄功能名稱。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Callable, Optional

from . import management as M
from .cases import LOST, field_views, get_case
from .dashboards import amount_basis, case_amount

RULES = ("請用繁體中文，{n} 字內。只能使用下方 JSON 內的數字與事實，每個數字後面用（欄位名）標出來源；"
         "資料不足的地方寫「待確認」；只提建議，不可表示已核准、已寄出、已交辦或已執行任何動作。")

FEATURES = {
    "預算分析": ("業務", "依期間、需求與報價，說明客戶預算是否合理；分【判斷】【依據】【建議追問】三段。", 250),
    "方案推薦": ("業務", "依預算提出 2～3 個報價方案（例如精簡、標準、加值），每個方案列出內容調整、"
                       "估計未稅金額、成本與毛利率的變化，並說明取捨；金額只能由 JSON 的品項金額與費率推算。", 400),
    "成交建議": ("業務", "說明影響成交的主要因素，再提出 3 個這週內可以執行的跟進動作（誰、做什麼、何時）。", 300),
    "商機策略": ("業務主管", "針對這個高價值案件，整理成交障礙、應該接觸的對象與跟進方案（分短期、中期）。", 350),
    "毛利分析": ("業務主管", "依成本、管理費、折讓與品項組合，分解影響毛利的因素，並提出改善毛利的具體做法。", 300),
    "團隊摘要": ("業務主管", "彙整團隊逾期、工作量異常與久未跟進的案件，指出最需要主管介入的 3 件事，附案號。", 350),
    "預測可靠度": ("總經理", "說明本期預測的資料缺漏與假設，評估可信程度，並列出提高可靠度要補的資料。", 300),
    "商機流失": ("總經理", "整理未成交案件的共同原因與可改善的環節，指出最值得先改的一項。", 300),
    "決策成效": ("總經理", "將已記錄的決策、交辦與後續結果對照，說明哪些有效、哪些仍需追蹤；"
                       "前後差異要提到「同期其他變動」，不可把相關直接說成因果。", 300),
    # 第七輪（S7-19、S7-20、M7-18～20、G7-18、G7-19）
    "溝通摘要": ("業務", "整理【需求變更】【客戶疑慮】【承諾事項】【下次聯絡重點】四段；每一項結論後面用［C12］或［S3］"
                     "標出依據的事件編號（只能用 JSON 裡的編號），沒有就寫「無」。", 350),
    "每日規劃": ("業務", "依 JSON 的順序寫今天的工作規劃，每項寫案號、要做什麼與排序原因；等待他人的事項另列一段。", 300),
    "分派建議": ("業務主管", "依候選人的規則分數與原因，推薦 1～2 位負責人並說明理由與風險；主管可以不採用。", 250),
    "回報檢查": ("業務主管", "對照交辦要求原文與回報原文，逐項說明哪些已回報、哪些缺漏，建議主管要求補充的內容；"
                       "不可判定是否結案。", 250),
    "團隊報告": ("業務主管", "依統計期間與資料範圍，寫成交瓶頸、跟進效率、風險變化與管理成效四段，最後列資料缺漏。", 400),
    "預測偏差": ("總經理", "分【每日快照】【回溯估算】兩段比較預測與實際結果，說明偏差方向與可能原因；"
                       "回溯估算要寫明是用現行規則回推、不是當時的預測；樣本少時明確說明不足。", 300),
    "風險預警": ("總經理", "分商機流失、毛利下降、回款延遲三段，每項寫異常來源與對照期間，最後列要人工確認的事項。", 300),
}


# ---------- 事實整理（不呼叫 AI） ----------
def _values(conn, cfg, tenant_id: int, case_id: int) -> tuple[dict, list[str]]:
    vals, missing = {}, []
    for v in field_views(conn, cfg, tenant_id, case_id):
        val = v.confirmed if v.status == "已確認" else v.suggested
        if val in (None, "", []):
            if v.field.required:
                missing.append(v.field.label)
            continue
        vals[v.field.label] = val if v.status == "已確認" else f"{val}（未確認）"
    return vals, missing


def _latest(conn, case_id: int):
    return conn.execute("SELECT * FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                        (case_id,)).fetchone()


def budget_facts(conn, cfg, tenant_id: int, case_id: int) -> dict:
    """S4-18：預算、預算期間、合約月數、需求與最新報價；預算未知或需求不齊時列出缺項。"""
    from .pricing import budget_gap
    c = get_case(conn, tenant_id, case_id)
    bx = M.budget_context(conn, cfg, tenant_id, case_id)
    vals, missing = _values(conn, cfg, tenant_id, case_id)
    q = _latest(conn, case_id)
    gaps = []
    if bx["預算"] is None:
        gaps.append(f"客戶預算（目前狀態：{c['budget_status'] or '未標記'}）")
    if bx["期間"] in ("每月", "每年") and not bx["月數"]:
        gaps.append("合約月數（預算為每月或每年金額，需要月數才能換算）")
    gaps += [f"必填需求：{m}" for m in missing]
    out = {"案號": c["case_no"], "階段": c["stage"], "預算（未稅）": bx["預算"], "預算期間": bx["期間"],
           "合約月數": bx["月數"], "需求": vals, "缺項": gaps}
    if q is not None:
        g = budget_gap(bx["預算"], int(q["price_ex_tax"]), bx["期間"], bx["月數"])
        out["最新報價"] = {"版本": f"v{q['version']}", "未稅": int(q["price_ex_tax"]), "狀態": q["status"]}
        out["預算對照"] = {k: g[k] for k in ("狀態", "預算", "報價", "差額", "倍數", "提示")}
    return out


def plan_facts(conn, cfg, tenant_id: int, case_id: int) -> dict:
    """S4-19：品項金額、管理費率、標準與最低毛利、預算；沒有報價也沒有可試算品項時列缺項。"""
    from .approval_policy import price_for_margin
    c = get_case(conn, tenant_id, case_id)
    t = conn.execute("SELECT industry FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    ind = cfg.industries[t["industry"]]
    q = _latest(conn, case_id)
    items = json.loads(q["items"] or "[]") if q is not None else []
    if not items:
        try:
            from .costing import case_items
            _, auto = case_items(conn, cfg, tenant_id, case_id)
            items = [{"code": a, "label": b, "amount": int(x)} for a, b, x in auto]
        except Exception:  # noqa: BLE001 - 需求不齊算不出來
            items = []
    cost = sum(int(i.get("amount") or 0) for i in items)
    fee = round(cost * float(ind.mgmt_fee_rate))
    bx = M.budget_context(conn, cfg, tenant_id, case_id)
    return {"案號": c["case_no"], "預算（未稅）": bx["預算"], "預算期間": bx["期間"], "合約月數": bx["月數"],
            "品項": [{"品項": i.get("label"), "成本": int(i.get("amount") or 0)} for i in items],
            "成本合計": cost, "管理費率": float(ind.mgmt_fee_rate), "管理費": fee,
            "標準毛利率": float(ind.target_margin), "最低毛利率": float(ind.min_margin),
            "達標準毛利的未稅價": price_for_margin(cost, fee, float(ind.target_margin) * 100) if cost else None,
            "達最低毛利的未稅價": price_for_margin(cost, fee, float(ind.min_margin) * 100) if cost else None,
            "缺項": [] if items else ["計價品項（請先確認需求或在報價試算填入成本）"]}


def deal_facts(conn, cfg, tenant_id: int, case_id: int, as_of: date) -> dict:
    """S4-20、M4-18：成交機率與依據、待辦、最後聯絡、報價狀態、交辦與聯絡紀錄摘要。"""
    from . import assignments as AS
    from .contacts import last_contact_info
    from .deal_score import score_case
    from .flow import flow_state
    from .report import todo_items
    c = get_case(conn, tenant_id, case_id)
    sc = score_case(conn, cfg, tenant_id, case_id, as_of)
    li = last_contact_info(conn, case_id)
    todos = [{k: t[k] for k in ("事件", "期限", "狀態", "原因")} for t in todo_items(conn, cfg, tenant_id, as_of)
             if t["case_id"] == case_id]
    logs = [{"時間": r["contacted_at"][:10], "管道": r["channel"], "結果": r["result"], "客戶意向": r["intent"] or "",
             "摘要": r["summary"][:80]} for r in conn.execute(
        "SELECT * FROM contact_logs WHERE case_id=? ORDER BY contacted_at DESC LIMIT 6", (case_id,))]
    return {"案號": c["case_no"], "階段": c["stage"], "負責": c["owner"] or "未分派", "成交機率": sc["score"],
            "機率依據": sc["factors"], "下一步": flow_state(conn, cfg, tenant_id, c)["下一步"],
            "金額": case_amount(conn, case_id), "金額依據": amount_basis(conn, case_id),
            "預算（未稅）": M._budget_value(conn, cfg, tenant_id, case_id),
            "最後聯絡": ({k: li[k] for k in ("時間", "來源")} if li else "無紀錄"), "下次跟進": c["next_followup_on"] or "未排",
            "待辦": todos, "近期聯絡": logs,
            "未結交辦": [{k: a[k] for k in ("kind", "title", "owner", "due_on", "status")}
                     for a in AS.open_for_case(conn, tenant_id, case_id)],
            "缺項": [] if (logs or li) else ["聯絡紀錄（尚無任何互動，建議先聯絡客戶再分析）"]}


def margin_facts(conn, cfg, tenant_id: int, case_id: int) -> dict:
    """M4-19：成本、管理費、建議價與實際價的折讓、各品項占成本比例；缺報價時列缺項。"""
    q = _latest(conn, case_id)
    t = conn.execute("SELECT industry FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    ind = cfg.industries[t["industry"]]
    if q is None:
        return {"缺項": ["報價版本（請先建立報價）"]}
    items = json.loads(q["items"] or "[]")
    cost, fee = int(q["cost"]), int(q["mgmt_fee"])
    price, sug = int(q["price_ex_tax"]), int(q["suggested_ex_tax"])
    return {"版本": f"v{q['version']}", "未稅報價": price, "建議價": sug, "折讓金額": sug - price,
            "折讓%": round((sug - price) / sug * 100, 1) if sug else None, "成本": cost, "管理費": fee,
            "毛利": price - cost - fee, "毛利率": round((price - cost - fee) / price * 100, 1) if price else None,
            "標準毛利率%": round(float(ind.target_margin) * 100, 1),
            "品項占比": sorted([{"品項": i.get("label"), "成本": int(i.get("amount") or 0),
                             "占成本%": round(int(i.get("amount") or 0) / cost * 100, 1) if cost else None} for i in items],
                           key=lambda r: -(r["成本"] or 0)),
            "缺項": ["成本（目前為 0，毛利無法判斷）"] if cost <= 0 else []}


def team_facts(conn, cfg, tenant_id: int, as_of: date, stale_days: int = 14) -> dict:
    """M4-20：每位業務的進行中、逾期、待辦；久未跟進的案件明細。"""
    from .contacts import last_contact
    from .team import workload
    wl = workload(conn, cfg, tenant_id, as_of)
    pts = [w["點數"] for w in wl] or [0]
    avg = sum(pts) / len(pts)
    stale = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(M.ACTIVE))
                          + M.DS.real_sql(), (tenant_id, *M.ACTIVE)):
        lc = last_contact(conn, c["id"])
        days = (as_of - date.fromisoformat(lc)).days if lc else None
        if days is None or days >= stale_days:
            stale.append({"案號": c["case_no"], "客戶": c["company_name"], "負責": c["owner"] or "未分派",
                          "最後聯絡": lc or "無紀錄", "天數": days})
    return {"基準日": as_of.isoformat(), "工作量": [{k: w[k] for k in ("業務", "進行中", "點數", "逾期", "待辦")} for w in wl],
            "工作量異常": [w["業務"] for w in wl if avg and w["點數"] >= avg * 1.5],
            "逾期合計": sum(w["逾期"] for w in wl), f"久未跟進（≥{stale_days} 天）": stale[:15],
            "缺項": [] if wl else ["在職業務（名單沒有業務）"]}


def forecast_facts(conn, cfg, tenant_id: int, as_of: date) -> dict:
    """G4-18：預測完整度、情境、假設；系統尚未保存歷史預測時明講無法對照。"""
    fc = M.forecast_completeness(conn, cfg, tenant_id, as_of)
    exp = M.expected_won(conn, cfg, tenant_id, as_of)
    start = (as_of.replace(day=1) - timedelta(days=1)).replace(day=1)
    prev_won = sum(w["含稅"] for w in M.won_cases(conn, tenant_id, start, as_of.replace(day=1) - timedelta(days=1)))
    return {"基準日": as_of.isoformat(), "預估成交": exp["合計"], "可估件數": len(exp["明細"]),
            "無法估算件數": len(exp["無法估算"]), "完整度": {k: fc[k] for k in fc if k != "缺漏案件"},
            "情境": M.scenarios(exp), "假設": [exp["規則"], "成交機率為規則估算，非統計模型"],
            "上月實際成交": prev_won, "歷史預測對照": "每日預測快照自 2026-12-15 起保存；過去的對照請用「預測偏差」的回溯估算",
            "缺項": [] if fc["進行中"] else ["進行中案件"]}


def lost_facts(conn, tenant_id: int, as_of: date, days: int = 180) -> dict:
    """G4-19：近 N 天結為未成交的案件與原因（階段異動紀錄的 reason）。"""
    since = (as_of - timedelta(days=days)).isoformat()
    rows = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage=?" + M.DS.real_sql(), (tenant_id, LOST)):
        e = conn.execute("SELECT detail, at FROM events WHERE case_id=? AND kind='階段異動' ORDER BY id DESC LIMIT 1",
                         (c["id"],)).fetchone()
        d = json.loads(e["detail"] or "{}") if e else {}
        if e and str(e["at"])[:10] < since:
            continue
        rows.append({"案號": c["case_no"], "客戶": c["company_name"], "負責": c["owner"] or "",
                     "結案日": str(e["at"])[:10] if e else "", "原因": d.get("reason") or "未填原因",
                     "金額": case_amount(conn, c["id"])})
    reasons: dict = {}
    for r in rows:
        reasons[r["原因"]] = reasons.get(r["原因"], 0) + 1
    return {"期間": f"近 {days} 天", "未成交件數": len(rows), "原因統計": reasons, "明細": rows[:20],
            "缺項": [] if rows else ["未成交案件（期間內沒有，無法歸納原因）"]}


def decision_facts(conn, tenant_id: int, as_of: date) -> dict:
    """G4-20：決策紀錄、交辦成效。"""
    log = M.decisions_log(conn, tenant_id)
    ae = M.assignment_effect(conn, tenant_id, as_of)
    return {"決策": [{k: d[k] for k in ("日期", "決策", "執行人", "預期成果", "實際成果", "狀態")} for d in log[:20]],
            "交辦成效": {k: ae[k] for k in ("期間", "交辦數", "完成率%", "逾期率%", "平均回報天數")},
            "缺項": [] if (log or ae["交辦數"]) else ["決策或交辦紀錄（尚未記錄任何決策）"]}


# ---------- AI 草稿 ----------
def run(conn, tenant_id: int, actor: str, feature: str, facts: dict, api_key: str, model: str,
        caller: Optional[Callable] = None) -> dict:
    """依事實產生建議草稿。回傳 {"事實", "缺項", "草稿", "狀態"}。
    - 缺項會影響結論（例如沒有預算、沒有報價）時不呼叫 AI，只列缺項。
    - 沒有金鑰時只回事實。"""
    from .ai_extract import call_gemini, mask
    from . import ai_quota as AQ
    if feature not in FEATURES:
        raise ValueError(feature)
    gaps = facts.get("缺項") or []
    blocking = [g for g in gaps if not g.startswith("必填需求")]
    if blocking:
        return {"事實": facts, "缺項": gaps, "草稿": "", "狀態": "資料不足：請先補齊缺項再分析"}
    if not api_key and caller is None:
        return {"事實": facts, "缺項": gaps, "草稿": "", "狀態": "未設定 GEMINI_API_KEY，只顯示整理後的事實"}
    AQ.take(conn, tenant_id, actor, f"AI {feature}")
    _, task, n = FEATURES[feature]
    prompt = task + RULES.format(n=n) + "\n\n" + mask(json.dumps(facts, ensure_ascii=False, default=str))
    call = caller or (lambda p: call_gemini(p, api_key, model, as_json=False, timeout=90))
    text = (call(prompt) or "").strip()[:3000]
    return {"事實": facts, "缺項": gaps, "草稿": text, "狀態": "AI 草稿（僅供參考，未執行任何動作）"}
