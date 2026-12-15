"""工作台、看板、客戶主檔、行事曆與甘特圖用的統計（純資料計算，不碰畫面）。

所有數字只讀資料庫既有紀錄與 todo_items 的規則結果，不另立新規則：
- 階段漏斗：以「曾到達的最遠階段」計算，未成交的案件以結案前所在階段計入。
- 成交：階段為「簽約」；金額取該案最新一份已核准或已寄出的系統報價含稅總價，沒有時取歷史報價含稅金額。
- 逾期與今日到期：直接沿用 report.todo_items 的狀態，與「待辦與期限」頁一致。
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from .cases import LOST, STAGES
from .config import Config
from .report import todo_items

WON = STAGES[-1]          # 簽約＝成交
ROLE_SALES = "業務"
ROLE_MANAGER = "業務主管"
ROLE_GM = "總經理"
OVERDUE = {"已逾期", "已過期"}
DUE_TODAY = {"今日到期", "今天到期"}
_FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.com.tw", "hotmail.com", "outlook.com", "live.com",
              "msn.com", "icloud.com", "me.com", "pchome.com.tw", "qq.com", "163.com"}


def _cases(conn, tenant_id: int, owner: Optional[str] = None) -> list[dict]:
    sql, args = "SELECT * FROM cases WHERE tenant_id=?", [tenant_id]
    if owner is not None:
        sql += " AND owner=?"
        args.append(owner)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id", args)]


def case_amount(conn, case_id: int) -> int:
    """成交（或預估）金額：最新已核准／已寄出的系統報價含稅；沒有則取最新歷史報價含稅；都沒有為 0。"""
    q = conn.execute("SELECT total_incl_tax FROM quotes WHERE case_id=? AND status IN ('已核准','已寄出')"
                     " ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
    if q:
        return int(q["total_incl_tax"])
    h = conn.execute("SELECT price_incl_tax FROM history_quotes WHERE case_id=? AND price_incl_tax IS NOT NULL"
                     " ORDER BY COALESCE(quote_date, sent_on) DESC, id DESC LIMIT 1", (case_id,)).fetchone()
    return int(h["price_incl_tax"]) if h else 0


def amount_basis(conn, case_id: int) -> str:
    """case_amount 取用的金額來源（M4-05、G4-06）：已寄出報價／已核准未寄出／歷史報價／無。"""
    q = conn.execute("SELECT status, version FROM quotes WHERE case_id=? AND status IN ('已核准','已寄出')"
                     " ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
    if q:
        return f"v{q['version']} " + ("已寄出報價" if q["status"] == "已寄出" else "已核准、未寄出")
    h = conn.execute("SELECT 1 FROM history_quotes WHERE case_id=? AND price_incl_tax IS NOT NULL LIMIT 1",
                     (case_id,)).fetchone()
    return "歷史報價" if h else "無報價"


def won_on(conn, case_id: int) -> Optional[str]:
    """推進到簽約的日期（異動紀錄）；查無時回傳 None。"""
    for r in conn.execute("SELECT detail, at FROM events WHERE case_id=? AND kind='階段異動' ORDER BY id DESC", (case_id,)):
        try:
            if json.loads(r["detail"] or "{}").get("to_stage") == WON:
                return str(r["at"])[:10]
        except ValueError:
            continue
    return None


def reached_stage(conn, case: dict) -> int:
    """案件曾到達的最遠階段索引（0＝可行性評估）。"""
    best = STAGES.index(case["stage"]) if case["stage"] in STAGES else 0
    for r in conn.execute("SELECT detail FROM events WHERE case_id=? AND kind='階段異動'", (case["id"],)):
        try:
            d = json.loads(r["detail"] or "{}")
        except ValueError:
            continue
        for key in ("from_stage", "to_stage"):
            if d.get(key) in STAGES:
                best = max(best, STAGES.index(d[key]))
    return best


def stage_funnel(conn, tenant_id: int, owner: Optional[str] = None) -> list[dict]:
    """各階段曾到達的件數與相對前一階段的轉換率。"""
    reached = [reached_stage(conn, c) for c in _cases(conn, tenant_id, owner)]
    out, prev = [], None
    for i, name in enumerate(STAGES):
        n = sum(r >= i for r in reached)
        out.append({"階段": name, "件數": n, "轉換率": (n / prev) if prev else None})
        prev = n
    return out


def _todos(conn, cfg: Config, tenant_id: int, as_of: date, owner: Optional[str] = None) -> list[dict]:
    from .todos import enrich
    items = todo_items(conn, cfg, tenant_id, as_of)
    names = {owner}
    if owner:
        from .team import delegated_to
        names |= set(delegated_to(conn, tenant_id, owner, as_of))    # 請假代理：代理期間一併處理
    return enrich([t for t in items if owner is None or t["責任人"] in names], as_of)


def kpis(conn, cfg: Config, tenant_id: int, as_of: date, owner: Optional[str] = None) -> dict:
    """工作台上方的數字。owner＝None 表示全公司。"""
    cases = _cases(conn, tenant_id, owner)
    active = [c for c in cases if c["stage"] not in (WON, LOST)]
    todos = _todos(conn, cfg, tenant_id, as_of, owner)
    month = as_of.strftime("%Y-%m")
    won = [c for c in cases if c["stage"] == WON and (won_on(conn, c["id"]) or "").startswith(month)]
    pending_q = conn.execute(
        "SELECT COUNT(*) FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=? AND q.status IN ('待送核','待加簽')"
        + (" AND c.owner=?" if owner is not None else ""), (tenant_id,) + ((owner,) if owner is not None else ())).fetchone()[0]
    from .todos import summary
    sm = summary(todos)
    return {
        "進行中案件": len(active),
        "今日與逾期": sm["今日與逾期"],
        "逾期": sm["逾期"],
        "分類": sm,
        "報價待核准": int(pending_q),
        "報價快到期": sum(t["事件"] == "報價效期" for t in todos),
        "本月成交件數": len(won),
        "本月成交金額": sum(case_amount(conn, c["id"]) for c in won),
    }


def owner_workload(conn, cfg: Config, tenant_id: int, as_of: date) -> list[dict]:
    """每位業務的進行中、逾期、待辦件數（含人員名單裡還沒有案件的在職業務）。"""
    names = [r["name"] for r in conn.execute(
        "SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role=? ORDER BY name", (tenant_id, ROLE_SALES))]
    todos = _todos(conn, cfg, tenant_id, as_of)
    rows = {n: {"負責人": n, "進行中": 0, "逾期": 0, "待辦": 0} for n in names}
    for c in _cases(conn, tenant_id):
        if c["stage"] in (WON, LOST):
            continue
        name = c["owner"] or "未指定"
        rows.setdefault(name, {"負責人": name, "進行中": 0, "逾期": 0, "待辦": 0})["進行中"] += 1
    for t in todos:
        if t["分類"] == "等待回覆":
            continue
        row = rows.setdefault(t["責任人"], {"負責人": t["責任人"], "進行中": 0, "逾期": 0, "待辦": 0})
        row["待辦"] += 1
        row["逾期"] += t["分類"] == "逾期"
    return sorted(rows.values(), key=lambda r: (-r["逾期"], -r["進行中"], r["負責人"]))


def pending_confirmations(conn, cfg: Config, tenant_id: int, as_of: date) -> list[dict]:
    """主管用：每位業務在進行中案件裡還沒確認的需求欄位（建議值、衝突）與必填缺漏；
    最久擱置天數＝基準日減去這些候選值所屬來源匯入系統的日期（不是客戶說話的日期）。"""
    from . import cases as C
    rows: dict[str, dict] = {}
    for c in _cases(conn, tenant_id):
        if c["stage"] in (WON, LOST):
            continue
        name = c["owner"] or "未指定"
        r = rows.setdefault(name, {"負責業務": name, "案件數": 0, "待確認欄位": 0, "必填缺漏": 0,
                                   "最久擱置（天）": 0, "_cases": []})
        n_wait = n_miss = 0
        waiting = []
        for v in C.field_views(conn, cfg, tenant_id, c["id"]):
            if v.status in ("建議值", "衝突"):
                n_wait += 1
                waiting.append(v.field.code)
            elif v.status == "缺漏" and v.field.required:
                n_miss += 1
        oldest = None
        if waiting:                         # 以候選值所屬來源「匯入系統」的時間起算
            oldest = conn.execute(
                "SELECT MIN(s.created_at) FROM candidates c JOIN sources s ON s.id=c.source_id"
                f" WHERE c.case_id=? AND c.field IN ({','.join('?' * len(waiting))})",
                (c["id"], *waiting)).fetchone()[0]
        if not (n_wait or n_miss):
            continue
        r["案件數"] += 1
        r["待確認欄位"] += n_wait
        r["必填缺漏"] += n_miss
        if oldest:
            try:
                r["最久擱置（天）"] = max(r["最久擱置（天）"], (as_of - date.fromisoformat(oldest[:10])).days, 0)
            except ValueError:
                pass
        r["_cases"].append(c["case_no"])
    out = [r for r in rows.values() if r["案件數"]]
    for r in out:
        r["案件"] = "、".join(r.pop("_cases"))
    return sorted(out, key=lambda r: (-r["最久擱置（天）"], -r["待確認欄位"], r["負責業務"]))


def monthly_won(conn, tenant_id: int, as_of: date, months: int = 6) -> list[dict]:
    """近 N 個月（含本月）成交件數與含稅金額，依推進到簽約的日期歸月。"""
    keys = []
    y, m = as_of.year, as_of.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    keys.reverse()
    agg = {k: {"月份": k, "件數": 0, "金額": 0} for k in keys}
    for c in _cases(conn, tenant_id):
        if c["stage"] != WON:
            continue
        on = won_on(conn, c["id"])
        if on and on[:7] in agg:
            agg[on[:7]]["件數"] += 1
            agg[on[:7]]["金額"] += case_amount(conn, c["id"])
    return list(agg.values())


def sales_ranking(conn, tenant_id: int) -> list[dict]:
    """業務成交排行（總經理用）：簽約案件的含稅金額加總。"""
    agg = defaultdict(lambda: {"件數": 0, "金額": 0})
    for c in _cases(conn, tenant_id):
        if c["stage"] == WON:
            row = agg[c["owner"] or "未指定"]
            row["件數"] += 1
            row["金額"] += case_amount(conn, c["id"])
    return sorted(({"負責人": k, **v} for k, v in agg.items()), key=lambda r: (-r["金額"], -r["件數"], r["負責人"]))


def board(conn, cfg: Config, tenant_id: int, as_of: date, owner: Optional[str] = None) -> dict[str, list[dict]]:
    """看板：依階段分欄，每張卡片附負責人、最近期限與是否逾期。"""
    from .todos import by_case as group
    todos = _todos(conn, cfg, tenant_id, as_of, owner)
    groups = {g["case_id"]: g for g in group(todos)}
    waiting = defaultdict(list)
    for t in todos:
        if t["分類"] == "等待回覆":
            waiting[t["case_id"]].append(t)
    cols = {s: [] for s in STAGES + [LOST]}
    for c in _cases(conn, tenant_id, owner):
        g = groups.get(c["id"])
        items = g["items"] if g else []
        dues = sorted(t["期限"] for t in items if t["期限"])
        cols.setdefault(c["stage"], []).append({
            "案號": c["case_no"], "客戶": c["company_name"], "負責人": c["owner"] or "未指定",
            "最近期限": dues[0] if dues else "", "逾期": any(t["分類"] == "逾期" for t in items),
            "待辦": len(items), "id": c["id"], "items": items, "primary": g["primary"] if g else None,
            "等待回覆": waiting.get(c["id"], []), "下次跟進": c["next_followup_on"] or ""})
    for cards in cols.values():
        cards.sort(key=lambda x: (not x["逾期"], x["最近期限"] or "9999", x["案號"]))
    return cols


def _domain(email: Optional[str]) -> str:
    if not email or "@" not in email:
        return ""
    d = email.rsplit("@", 1)[1].strip().lower()
    return "" if d in _FREE_MAIL else d


def customers(conn, tenant_id: int, owner: Optional[str] = None) -> list[dict]:
    """客戶主檔：同一正規化公司名（已套別名）或同一公司網域歸為一戶。"""
    groups: dict[str, dict] = {}
    alias = {}
    for c in _cases(conn, tenant_id, owner):
        d = _domain(c["contact_email"])
        key = alias.get(c["company_norm"]) or (f"d:{d}" if d else f"n:{c['company_norm']}")
        alias.setdefault(c["company_norm"], key)
        g = groups.setdefault(key, {"客戶": c["company_name"], "網域": d, "窗口": set(), "負責人": set(),
                                    "進行中": 0, "成交": 0, "未成交": 0, "成交金額": 0, "最近建立": "", "案號": []})
        if c["contact_email"]:
            g["窗口"].add(c["contact_email"])
        if c["owner"]:
            g["負責人"].add(c["owner"])
        if c["stage"] == WON:
            g["成交"] += 1
            g["成交金額"] += case_amount(conn, c["id"])
        elif c["stage"] == LOST:
            g["未成交"] += 1
        else:
            g["進行中"] += 1
        g["最近建立"] = max(g["最近建立"], str(c["first_contact_on"] or c["created_at"])[:10])
        g["案號"].append(c["case_no"])
    out = []
    for g in groups.values():
        g["窗口"] = "、".join(sorted(g["窗口"]))
        g["負責人"] = "、".join(sorted(g["負責人"]))
        g["案件數"] = len(g["案號"])
        g["案號"] = "、".join(g["案號"])
        out.append(g)
    return sorted(out, key=lambda g: (-g["進行中"], g["最近建立"]), reverse=False)


def calendar_events(conn, cfg: Config, tenant_id: int, as_of: date, start: date, end: date,
                    owner: Optional[str] = None) -> list[dict]:
    """行事曆：有期限的待辦落在 [start, end] 區間內者。"""
    out = []
    for t in _todos(conn, cfg, tenant_id, as_of, owner):
        if not t["期限"]:
            continue
        try:
            d = date.fromisoformat(t["期限"][:10])
        except ValueError:
            continue
        if start <= d <= end:
            out.append({**t, "日期": d})
    return sorted(out, key=lambda e: (e["日期"], e["案號"]))


def gantt_rows(conn, cfg: Config, tenant_id: int, as_of: date, owner: Optional[str] = None,
               include_closed: bool = False) -> list[dict]:
    """甘特圖：每案從首次聯繫（或建立日）到今天的區段，附目前階段與最近期限。"""
    todos = _todos(conn, cfg, tenant_id, as_of, owner)
    due = defaultdict(list)
    for t in todos:
        if t["期限"]:
            due[t["案號"]].append((t["期限"][:10], t["狀態"] in OVERDUE))
    rows = []
    for c in _cases(conn, tenant_id, owner):
        if not include_closed and c["stage"] in (WON, LOST):
            continue
        start = str(c["first_contact_on"] or c["created_at"])[:10]
        nxt = sorted(due.get(c["case_no"], []))
        rows.append({"案件": f"{c['case_no']}｜{c['company_name']}", "階段": c["stage"], "開始": start,
                     "結束": as_of.isoformat(), "負責人": c["owner"] or "未指定",
                     "最近期限": nxt[0][0] if nxt else "", "逾期": any(o for _, o in nxt)})
    return sorted(rows, key=lambda r: r["開始"])


def week_range(day: date) -> tuple[date, date]:
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=6)


def notifications(conn, cfg: Config, tenant_id: int, me: dict, as_of: date) -> list[dict]:
    """側邊欄站內通知：[{"label", "count", "page", "level"}]，只列數量大於 0 的。
    業務看自己的；業務主管、總經理看全公司（總經理不看待歸案這類例行工作）。"""
    from .digests import pending_count
    from .quotes import pending_for

    role, name = me["role"], me["name"]
    mine = role not in (ROLE_MANAGER, ROLE_GM)
    from .todos import enrich
    todos = enrich([t for t in todo_items(conn, cfg, tenant_id, as_of) if not mine or t["責任人"] == name], as_of)
    out = [
        {"label": "待我簽核的報價", "count": len(pending_for(conn, tenant_id, name)), "page": "核准與寄送", "level": "error"},
        {"label": "逾期", "count": sum(t["分類"] == "逾期" for t in todos), "page": "待辦與期限", "level": "error",
         "filter": "逾期"},
        {"label": "今天到期", "count": sum(t["分類"] == "今日" for t in todos), "page": "待辦與期限", "level": "warning",
         "filter": "今日"},
        {"label": "可疑來信待查核", "count": sum(t["事件"] == "可疑來信" for t in todos), "page": "需求確認與補件",
         "level": "warning"},
    ]
    if mine:
        from .supervision import open_reminders
        out.insert(0, {"label": "主管提醒", "count": len(open_reminders(conn, tenant_id, name)), "page": "工作台",
                       "level": "error"})
        out.append({"label": "摘要草稿待確認", "count": pending_count(conn, tenant_id, name), "page": "資料摘要",
                    "level": "info"})
    if role == ROLE_MANAGER or mine:
        sql = "SELECT COUNT(*) FROM sources WHERE tenant_id=? AND case_id IS NULL AND duplicate_of IS NULL"
        args = (tenant_id,) if role == ROLE_MANAGER else (tenant_id, name)
        n = conn.execute(sql + ("" if role == ROLE_MANAGER else " AND imported_by=?"), args).fetchone()[0]
        out.append({"label": "來源待歸案", "count": n, "page": "批次匯入與歸案", "level": "info"})
    return [n for n in out if n["count"]]
