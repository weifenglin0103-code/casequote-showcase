"""示範成交資料：讓工作台、成交排行、成交趨勢與漏斗在展示時有數字。

- 客戶名稱一律以「示範｜」開頭、操作者記為「示範資料」，跟真實資料分得開，可一鍵移除。
- 依基準日往回 6 個月分散成交日期；金額依產業給合理範圍；負責人輪流分給在職業務。
- 每家公司 14 件：8 件簽約、2 件未成交、4 件進行中（可行性評估、提案、範圍確認、議價各 1）。
- 數字用固定亂數種子產生，同一家公司每次載入結果相同；已載入過會先移除再重建，不會重複。
- 需求欄位依產業設定填入合理示範值（記為「示範資料」確認）：提案以後的案件填齊必填，
  可行性評估留幾個缺漏，看起來像真實進度。
- 只寫入案件、需求、報價（已寄出）與階段異動紀錄，不寄任何信。
"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, time, timedelta

from .cases import STAGES, LOST, get_tenant, log_event, normalize_company

PREFIX = "示範｜"
ACTOR = "示範資料"
WON = STAGES[-1]
AMOUNT = {"客服委外": (360_000, 1_500_000), "活動製作": (80_000, 650_000), "裝潢": (220_000, 1_800_000)}
COMPANIES = ["晴川科技", "北辰物流", "青嵐生技", "鼎豐建設", "禾豐食品", "曜石資訊", "知行教育", "安和醫美",
             "藍灣旅行社", "立群電商", "合康診所", "森野家居", "誠遠保經", "翔宇航運"]
CASE_TABLES = ("case_digests", "candidates", "requirements", "followups", "outbox", "history_quotes", "sources")


def _ts(d: date, hour: int = 10) -> str:
    return datetime.combine(d, time(hour)).strftime("%Y-%m-%d %H:%M:%S")


def demo_case_ids(conn, tenant_id: int) -> list[int]:
    return [r[0] for r in conn.execute("SELECT id FROM cases WHERE tenant_id=? AND company_name LIKE ?",
                                       (tenant_id, PREFIX + "%"))]


def remove_demo(conn, tenant_id: int) -> int:
    ids = demo_case_ids(conn, tenant_id)
    if ids:
        marks = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM approvals WHERE quote_id IN (SELECT id FROM quotes WHERE case_id IN ({marks}))", ids)
        conn.execute(f"DELETE FROM quotes WHERE case_id IN ({marks})", ids)
        for t in CASE_TABLES:
            conn.execute(f"DELETE FROM {t} WHERE case_id IN ({marks})", ids)
        conn.execute(f"DELETE FROM events WHERE case_id IN ({marks})", ids)
        conn.execute(f"DELETE FROM cases WHERE id IN ({marks})", ids)
        log_event(conn, tenant_id, None, "移除示範資料", ACTOR, cases=len(ids))
    conn.commit()
    return len(ids)


def _owners(conn, tenant_id: int) -> list[str]:
    rows = [r[0] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role='業務' ORDER BY id",
                                       (tenant_id,))]
    return rows or [r[0] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND active=1 ORDER BY id",
                                               (tenant_id,))] or ["示範業務"]


def _stage_path(target: str) -> list[str]:
    if target == LOST:
        return STAGES[:3] + [LOST]
    return STAGES[:STAGES.index(target) + 1]


NAMES = ["王小姐", "陳經理", "林先生", "張主任", "李小姐", "黃協理", "吳先生", "劉小姐"]
NUMBERS = {"peak_calls_per_hour": (40, 160), "avg_handle_min": (3, 8), "contract_months": (6, 24),
           "answer_rate_target": (80, 95), "guests": (60, 400), "extra_halfdays": (0, 2), "exec_days": (1, 3),
           "total_ping": (20, 120)}
DATES_AFTER = {"start_date": (10, 45), "target_finish_date": (60, 150)}


def _field_value(f, rng, i: int, company: str, email: str, budget: int, start: date):
    code = f.code
    if code == "client_company":
        return company
    if code == "contact_name":
        return NAMES[i % len(NAMES)]
    if code == "contact_email" or f.type == "email":
        return email
    if code == "contact_phone":
        return f"02-2{rng.randint(100, 999)}-{rng.randint(1000, 9999)}"
    if code == "budget":
        return budget
    if f.type == "date":
        lo, hi = DATES_AFTER.get(code, (10, 60))
        return (start + timedelta(days=rng.randint(lo, hi))).isoformat()
    if f.type == "number":
        if code.endswith("_ping") and code != "total_ping":
            return rng.randint(5, 40)
        lo, hi = NUMBERS.get(code, (1, 10))
        return rng.randint(lo, hi)
    if f.type == "bool":
        return rng.random() < 0.6
    if f.type == "enum" and f.options:
        return rng.choice(f.options)
    if f.type == "multi" and f.options:
        return rng.sample(list(f.options), k=min(2, len(f.options)))
    if code == "venue":
        return rng.choice(["台北國際會議中心", "華山文創園區", "高雄展覽館", "公司大禮堂"])
    if code == "event_name":
        return rng.choice(["年終尾牙", "新品發表會", "客戶感恩餐會", "員工運動會"])
    if code == "site_address":
        return rng.choice(["台北市信義區", "新北市板橋區", "台中市西屯區"])
    if code == "language":
        return "中文"
    if code == "peak_months":
        return rng.choice(["11-12 月", "1-2 月", "7-8 月"])
    return f"示範{f.label}"


def _fill_requirements(conn, cfg, tenant_id: int, case_id: int, target: str, rng, i: int, company: str,
                       email: str, budget: int, start: date) -> None:
    fields = cfg.all_fields(get_tenant(conn, tenant_id)["industry"])
    early = target == STAGES[0]
    skip = {f.code for f in fields if f.required and f.code not in ("client_company", "contact_name", "contact_email")}
    skip = set(rng.sample(sorted(skip), k=min(3, len(skip)))) if early else set()
    for f in fields:
        if f.code in skip or (not f.required and rng.random() < 0.4):
            continue
        v = _field_value(f, rng, i, company, email, budget, start)
        conn.execute("INSERT INTO requirements (case_id, field, value, confirmed_by, reason, version, confirmed_at)"
                     " VALUES (?,?,?,?,?,?,?)", (case_id, f.code, json.dumps(v, ensure_ascii=False), ACTOR,
                                                 "示範資料", 1, _ts(start, 15)))


def load_demo(conn, tenant_id: int, as_of: date, cfg=None) -> dict:
    """建立示範案件，回傳 {"案件", "簽約", "金額"}。"""
    remove_demo(conn, tenant_id)
    tenant = get_tenant(conn, tenant_id)
    rng = random.Random(f"demo-{tenant['code']}")
    lo, hi = AMOUNT.get(tenant["industry"], (100_000, 800_000))
    owners = _owners(conn, tenant_id)
    targets = [WON] * 8 + [LOST] * 2 + STAGES[:4]
    won_total = 0
    for i, (company, target) in enumerate(zip(COMPANIES, targets)):
        # 成交日：近 6 個月內，平均分散；其他案件近 2 個月內
        if target == WON:
            end = as_of - timedelta(days=int(i * 180 / 8) + rng.randint(0, 12))
        else:
            end = as_of - timedelta(days=rng.randint(1, 55))
        path = _stage_path(target)
        start = end - timedelta(days=rng.randint(18, 50))
        owner = owners[i % len(owners)]
        case_no = f"{tenant['code'].upper()}-DEMO-{i + 1:03d}"
        name = PREFIX + company
        cur = conn.execute(
            "INSERT INTO cases (tenant_id, case_no, company_name, company_norm, contact_email, owner, stage,"
            " first_contact_on, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (tenant_id, case_no, name, normalize_company(name), f"contact{i + 1}@demo-{tenant['code'].lower()}.example",
             owner, path[-1], start.isoformat(), _ts(start)))
        cid = cur.lastrowid
        total = round(rng.randint(lo, hi), -3)
        if cfg is not None:
            _fill_requirements(conn, cfg, tenant_id, cid, target, rng, i, company,
                               f"contact{i + 1}@demo-{tenant['code'].lower()}.example",
                               round(total / 1.05 * rng.uniform(0.95, 1.15), -3), start)
        conn.execute("INSERT INTO events (tenant_id, case_id, kind, actor, detail, at) VALUES (?,?,?,?,?,?)",
                     (tenant_id, cid, "建立案件", ACTOR, json.dumps({"case_no": case_no}, ensure_ascii=False), _ts(start)))
        steps = len(path) - 1
        for k in range(steps):
            on = start + (end - start) * (k + 1) / steps if steps else end
            conn.execute("INSERT INTO events (tenant_id, case_id, kind, actor, detail, at) VALUES (?,?,?,?,?,?)",
                         (tenant_id, cid, "階段異動", owner,
                          json.dumps({"from_stage": path[k], "to_stage": path[k + 1], "reason": "示範資料"},
                                     ensure_ascii=False), _ts(on, 11 + k)))
        if path[-1] != STAGES[0]:
            price = round(total / 1.05)
            margin = rng.uniform(0.18, 0.32)
            cost = round(price * (1 - margin) / 1.1)
            fee = round(cost * 0.1)
            qdate = start + (end - start) / 2
            status = "已寄出" if target in (WON, LOST, "議價", "範圍確認") else "已核准"
            conn.execute(
                "INSERT INTO quotes (case_id, version, quote_no, quote_date, cost, mgmt_fee, suggested_ex_tax, floor_ex_tax,"
                " price_ex_tax, total_incl_tax, margin, items, required_roles, included, excluded, status, created_by,"
                " sent_on, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, 1, f"Q-{tenant['code'].upper()}-DEMO-{i + 1:02d}", qdate.isoformat(), cost, fee, price,
                 round((cost + fee) / 0.82), price, total, f"{(price - cost - fee) / price:.4f}",
                 json.dumps([{"code": "demo", "label": "示範項目", "amount": cost, "desc": ""}], ensure_ascii=False),
                 json.dumps(["業務主管"], ensure_ascii=False), "[]", "[]", status, owner,
                 qdate.isoformat() if status == "已寄出" else None, _ts(qdate)))
            if target == WON:
                won_total += total
    log_event(conn, tenant_id, None, "載入示範資料", ACTOR, cases=len(targets), as_of=as_of.isoformat())
    conn.commit()
    return {"案件": len(targets), "簽約": targets.count(WON), "金額": won_total}
