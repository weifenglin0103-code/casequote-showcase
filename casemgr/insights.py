"""延伸功能：最近瀏覽與收藏、每日摘要、多因素分派比較、團隊建議、經營健康度、7／30／90 天預測、客戶流失與獲利。

全部以規則計算並附依據；AI 只把規則結果寫成文字，不新增數字、不執行任何動作。資料不足時直接說明限制。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Callable, Optional

from . import management as M


# ---------- 最近瀏覽與收藏 ----------
def mark_viewed(conn, tenant_id: int, staff: str, case_id: int) -> None:
    conn.execute("INSERT INTO case_marks (staff, tenant_id, case_id, viewed_at) VALUES (?,?,?,datetime('now'))"
                 " ON CONFLICT(tenant_id, staff, case_id) DO UPDATE SET viewed_at=excluded.viewed_at",
                 (staff, tenant_id, case_id))


def toggle_star(conn, tenant_id: int, staff: str, case_id: int) -> bool:
    r = conn.execute("SELECT starred FROM case_marks WHERE tenant_id=? AND staff=? AND case_id=?",
                     (tenant_id, staff, case_id)).fetchone()
    new = 0 if r and r["starred"] else 1
    conn.execute("INSERT INTO case_marks (staff, tenant_id, case_id, starred) VALUES (?,?,?,?)"
                 " ON CONFLICT(tenant_id, staff, case_id) DO UPDATE SET starred=excluded.starred",
                 (staff, tenant_id, case_id, new))
    conn.commit()
    return bool(new)


def marks(conn, tenant_id: int, staff: str, owner_only: Optional[str] = None) -> dict:
    sql = ("SELECT m.*, c.case_no, c.company_name, c.owner FROM case_marks m JOIN cases c ON c.id=m.case_id"
           " WHERE m.tenant_id=? AND m.staff=?")
    rows = [dict(r) for r in conn.execute(sql, (tenant_id, staff))]
    if owner_only:
        rows = [r for r in rows if r["owner"] == owner_only]
    return {"收藏": [r for r in rows if r["starred"]],
            "最近": sorted([r for r in rows if r["viewed_at"]], key=lambda r: r["viewed_at"], reverse=True)[:5]}


# ---------- 每日摘要 ----------
def daily_items(todos: list[dict], limit: int = 8) -> list[dict]:
    """今天該做的事：逾期、今日、未來 3 天，各附案號與期限，可回查。"""
    keep = [t for t in todos if t["分類"] in ("逾期", "今日", "未來3天")]
    return [{"案號": t["案號"], "客戶": t["客戶"], "事件": t["事件"], "期限": t["期限"], "分類": t["分類"],
             "建議": t["下一步"], "case_id": t["case_id"]} for t in keep[:limit]]


DAILY_PROMPT = ("以下是業務今天的待辦 JSON（每筆有案號、事件、期限、建議）。請用繁體中文寫 120 字內的晨間摘要，"
                "依先後順序說明今天要做什麼；每件事都要寫出案號與期限，只能使用 JSON 內的資料，不可新增事實，"
                "也不可表示已完成任何動作。")


def daily_summary(items: list[dict], api_key: str = "", model: str = "", caller: Optional[Callable] = None) -> str:
    if not items:
        return "今天沒有到期或即將到期的待辦。"
    if not (api_key or caller):
        return "\n".join(f"{i + 1}. {x['案號']} {x['客戶']}：{x['事件']}（{x['分類']}，期限 {x['期限'] or '未設'}）→ {x['建議']}"
                         for i, x in enumerate(items))
    from .ai_extract import call_gemini, mask
    payload = mask(json.dumps([{k: v for k, v in x.items() if k != "case_id"} for x in items], ensure_ascii=False))
    call = caller or (lambda p: call_gemini(p, api_key, model, as_json=False, timeout=60))
    return (call(DAILY_PROMPT + "\n\n" + payload) or "").strip()[:1200]


# ---------- 多因素分派比較 ----------
def candidates(conn, cfg, tenant_id: int, case_id: int, as_of: date) -> list[dict]:
    """比較候選業務：工作量點數、逾期、同客戶經驗、成交經驗、近期是否請假。由主管決定，不自動分派。"""
    from .team import workload
    case = conn.execute("SELECT * FROM cases WHERE id=? AND tenant_id=?", (case_id, tenant_id)).fetchone()
    away = {r["name"] for r in conn.execute("SELECT name FROM staff_away WHERE tenant_id=? AND from_on<=? AND to_on>=?",
                                            (tenant_id, (as_of + timedelta(days=7)).isoformat(), as_of.isoformat()))}
    out = []
    for w in workload(conn, cfg, tenant_id, as_of):
        n = w["業務"]
        same = conn.execute("SELECT COUNT(*) FROM cases WHERE tenant_id=? AND owner=? AND company_norm=? AND id!=?",
                            (tenant_id, n, case["company_norm"], case_id)).fetchone()[0]
        won = conn.execute("SELECT COUNT(*) FROM cases WHERE tenant_id=? AND owner=? AND stage='簽約'",
                           (tenant_id, n)).fetchone()[0]
        out.append({"業務": n, "工作量點數": w["點數"], "逾期": w["逾期"], "待辦": w["待辦"], "同客戶經驗": same,
                    "成交經驗": won, "近 7 天可用": "請假中" if n in away else "可", "目前負責": "是" if n == case["owner"] else ""})
    return sorted(out, key=lambda r: (r["近 7 天可用"] != "可", -r["同客戶經驗"], r["工作量點數"], r["逾期"]))


def team_suggestions(conn, cfg, tenant_id: int, as_of: date) -> list[dict]:
    """團隊建議（規則）：每項附異常原因、責任人與資料依據。"""
    stats = M.team_stats(conn, cfg, tenant_id, as_of)
    if not stats:
        return []
    avg = sum(s["點數"] for s in stats) / len(stats)
    out = []
    for s in stats:
        if s["點數"] > avg * 1.5 and s["點數"] >= 4:
            out.append({"建議": f"分攤 {s['業務']} 的案件", "原因": f"工作量點數 {s['點數']}，高於平均 {avg:.1f} 的 1.5 倍",
                        "責任人": "業務主管", "依據": "團隊比較：點數"})
        if s["逾期"] >= 2:
            out.append({"建議": f"與 {s['業務']} 檢視逾期待辦", "原因": f"逾期 {s['逾期']} 筆", "責任人": "業務主管",
                        "依據": "待辦分類：逾期"})
        if s["退件"] >= 2:
            out.append({"建議": f"輔導 {s['業務']} 的報價", "原因": f"近期退件 {s['退件']} 次", "責任人": "業務主管",
                        "依據": "核准紀錄：退回"})
    return out


# ---------- 經營健康度 ----------
def health(conn, cfg, tenant_id: int, as_of: date) -> dict:
    """各構面分別判斷並附依據；任何構面資料不足時不給綜合分數。"""
    ov = M.overview(conn, cfg, tenant_id, as_of)
    fin = M.finance(conn, tenant_id, as_of)
    from .dashboards import _todos
    todos = _todos(conn, cfg, tenant_id, as_of)
    dims = []
    if ov["達成率"] is None:
        dims.append({"構面": "業績進度", "狀態": "資料不足", "依據": "尚未設定本月目標"})
    else:
        prog = ov["工作日進度"]["比例"] or 0
        dims.append({"構面": "業績進度", "狀態": "正常" if ov["達成率"] >= prog - 10 else "落後",
                     "依據": f"達成 {ov['達成率']}%，工作日已過 {prog}%"})
    if ov["毛利率"] is None:
        dims.append({"構面": "毛利", "狀態": "資料不足", "依據": ov["毛利狀態"] or "無可計算案件"})
    else:
        std = float(cfg.industries[conn.execute("SELECT industry FROM tenants WHERE id=?", (tenant_id,)).fetchone()[0]]
                    .target_margin) * 100
        dims.append({"構面": "毛利", "狀態": "正常" if ov["毛利率"] >= std else "偏低", "依據": f"{ov['毛利率']}%，標準 {std:.0f}%"})
    if not fin["明細"]:
        dims.append({"構面": "回款", "狀態": "資料不足", "依據": "尚無收款排程"})
    else:
        dims.append({"構面": "回款", "狀態": "正常" if not fin["逾期應收"] else "有逾期",
                     "依據": f"逾期應收 {len(fin['逾期應收'])} 筆"})
    od = sum(t["分類"] == "逾期" for t in todos)
    dims.append({"構面": "執行", "狀態": "正常" if od <= 2 else "需關注", "依據": f"逾期待辦 {od} 筆"})
    cov = ov["預估涵蓋"]
    dims.append({"構面": "預測可靠度", "狀態": "資料不足" if not cov["可估"] else "可參考",
                 "依據": f"可估 {cov['可估']}／{cov['總件數']} 件"})
    insufficient = [d["構面"] for d in dims if d["狀態"] == "資料不足"]
    return {"構面": dims, "綜合": None if insufficient else sum(d["狀態"] == "正常" for d in dims) * 20,
            "說明": f"{'、'.join(insufficient)}資料不足，不給綜合分數" if insufficient else "每個正常構面 20 分"}


# ---------- 7／30／90 天預測 ----------
def forecast(conn, cfg, tenant_id: int, as_of: date) -> list[dict]:
    """成交預測：有預計成交日且有報價的案件 × 成交機率；收款預測：到期未收的款項。

    不輸出程式原始值（None、NaN、0／0），無法估算時寫明缺什麼（G7-01）；分母拆成總案量、已填／未填成交日與
    本期可估件數（G7-02）。"""
    exp = {r["case_id"]: r for r in M.expected_won(conn, cfg, tenant_id, as_of)["明細"]}
    from . import datascope as DS
    active = conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage NOT IN ('簽約','未成交')" + DS.real_sql(),
                          (tenant_id,)).fetchall()
    n_dated_all = sum(1 for c in active if c["expected_close_on"])
    out = []
    for days in (7, 30, 90):
        end = as_of + timedelta(days=days)
        dated = [c for c in active if c["expected_close_on"] and as_of.isoformat() <= c["expected_close_on"] <= end.isoformat()]
        est = [exp[c["id"]] for c in dated if c["id"] in exp]
        due = conn.execute("SELECT COALESCE(SUM(amount - COALESCE(received_amount,0)),0) FROM billing WHERE tenant_id=?"
                           " AND due_on BETWEEN ? AND ?", (tenant_id, as_of.isoformat(), end.isoformat())).fetchone()[0]
        if est:
            shown = f"NT$ {sum(e['預估'] for e in est):,}"
        elif not active:
            shown = "沒有進行中案件"
        elif not n_dated_all:
            shown = f"無法估算：{len(active)} 件皆未填預計成交日"
        elif not dated:
            shown = "無法估算：本期沒有預計成交的案件"
        else:
            shown = f"無法估算：本期 {len(dated)} 件尚無核准報價"
        out.append({"期間": f"未來 {days} 天", "預估成交": shown,
                    "總案量": len(active), "已填成交日": n_dated_all, "未填成交日": len(active) - n_dated_all,
                    "本期可估件數": f"{len(est)}／{len(dated)} 件" if dated else "本期無案件",
                    "預計收款": f"NT$ {int(due or 0):,}"})
    return out


# ---------- 客戶流失與獲利 ----------
def customers(conn, cfg, tenant_id: int, as_of: date) -> list[dict]:
    from .deal_score import score_case
    from .report import todo_items
    from .todos import enrich
    todos = enrich(todo_items(conn, cfg, tenant_id, as_of), as_of)
    by: dict[str, dict] = {}
    from . import datascope as DS
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=?" + DS.real_sql(), (tenant_id,)):
        d = by.setdefault(c["company_name"], {"客戶": c["company_name"], "案件": 0, "成交": 0, "毛利": 0, "毛利資料": 0,
                                              "風險": [], "最低機率": None})
        d["案件"] += 1
        if c["stage"] == "簽約":
            d["成交"] += 1
            p = M.profit_of(conn, c["id"])
            if p["毛利"] is not None:
                d["毛利"] += p["毛利"]
                d["毛利資料"] += 1
        elif c["stage"] != "未成交":
            sc = score_case(conn, cfg, tenant_id, c["id"], as_of, todos)["score"]
            d["最低機率"] = sc if d["最低機率"] is None else min(d["最低機率"], sc)
            if sc < 30:
                d["風險"].append(f"{c['case_no']} 成交機率 {sc}%")
            od = [t for t in todos if t["case_id"] == c["id"] and t["分類"] == "逾期"]
            if od:
                d["風險"].append(f"{c['case_no']} 逾期 {len(od)} 筆")
    out = []
    for d in by.values():
        out.append({"客戶": d["客戶"], "案件": d["案件"], "成交": d["成交"],
                    "毛利（未稅）": d["毛利"] if d["毛利資料"] else None,
                    "流失風險": "；".join(d["風險"]) or "—",
                    "限制": "沒有成交，獲利無法計算" if not d["成交"] else ("部分成交缺成本" if d["毛利資料"] < d["成交"] else "")})
    return sorted(out, key=lambda r: (r["流失風險"] == "—", -(r["毛利（未稅）"] or 0)))


BIZ_PROMPT = ("以下是經營總覽的 JSON。請用繁體中文寫 200 字內的經營建議，分【事實】【推估】【建議】三段；"
              "每個數字後面用（欄位名）標出來源，只能使用 JSON 內的數字；資料不足的地方寫「待確認」；"
              "只提建議，不可表示已核准、已寄出或已執行任何動作。")


def ai_business(conn, cfg, tenant_id: int, as_of: date, api_key: str, model: str, caller: Optional[Callable] = None) -> str:
    from .ai_extract import call_gemini, mask
    ov = M.overview(conn, cfg, tenant_id, as_of)
    data = {k: ov[k] for k in ("期間", "成交件數", "成交金額", "目標", "達成率", "毛利率", "毛利狀態", "預估狀態",
                               "預估涵蓋", "工作日進度", "上月同期")}
    data["風險訊號"] = [{k: s[k] for k in ("訊號", "案號", "原因")} for s in M.risk_signals(conn, cfg, tenant_id, as_of)]
    data["健康度"] = health(conn, cfg, tenant_id, as_of)["構面"]
    call = caller or (lambda p: call_gemini(p, api_key, model, as_json=False, timeout=90))
    return (call(BIZ_PROMPT + "\n\n" + mask(json.dumps(data, ensure_ascii=False, default=str))) or "").strip()[:2500]
