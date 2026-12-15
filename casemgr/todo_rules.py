"""跟進提醒規則（天數為建議初始值，公司可在管理後台調整）。

| 提醒     | 觸發條件                                   | 何時結束 |
| 需求待確認 | 可行性評估中、必填欄位還沒確認或有衝突          | 欄位都確認 |
| 首次聯絡 | 新案件建立滿 24 小時仍無聯絡紀錄、通話逐字稿、業務筆記或寄出的信 | 記一筆聯絡 |
| 報價追蹤 | 正式報價寄出 3 天後仍未收到回覆                | 記錄「客戶已回覆」或客戶決定 |
| 進度落後 | 進行中案件 7 天沒有任何更新（14 天升為「案件停滯」）| 有新的紀錄或異動 |
| 關係維護 | 重要客戶 14 天未聯絡，或成交後滿 30 天          | 記一筆聯絡 |
已結案（簽約、未成交）的案件退出一般追蹤，只留成交後的關係維護。
"""
from __future__ import annotations

from datetime import date, timedelta

from . import app_settings as AS

DEFAULTS = {"first_contact_hours": 24, "quote_reply_days": 3, "quote_expiry_days": 3, "stale_days": 7,
            "stall_days": 14, "vip_days": 14, "after_won_days": 30}
LABELS = {"first_contact_hours": "首次聯絡（小時）", "quote_reply_days": "報價寄出後追蹤（天）",
          "quote_expiry_days": "報價效期提醒（剩幾天）", "stale_days": "進度落後（天）", "stall_days": "案件停滯（天）",
          "vip_days": "重要客戶未聯絡（天）", "after_won_days": "成交後關懷（天）"}
ACTIVE = ("可行性評估", "提案", "範圍確認", "議價")


def rule_days(conn, tenant_id: int, key: str, fallback=None) -> int:
    v = AS.get(conn, "rule_" + key, tenant_id)
    if v not in (None, ""):
        try:
            return int(v)
        except ValueError:
            pass
    return DEFAULTS[key] if fallback is None else fallback


def set_rules(conn, tenant_id: int, values: dict, actor: str) -> None:
    from .cases import CaseError
    for k, v in values.items():
        if k not in DEFAULTS:
            continue
        if not 1 <= int(v) <= 365 * (24 if k == "first_contact_hours" else 1):
            raise CaseError(f"{LABELS[k]} 的數值不合理")
        AS.put(conn, "rule_" + k, str(int(v)), actor, tenant_id)


def _due_status(due: date, as_of: date) -> str | None:
    if due > as_of:
        return None
    return "今天到期" if due == as_of else "已逾期"


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10]) if s else None
    except ValueError:
        return None


def last_activity(conn, case, as_of: date | None = None) -> date | None:
    """最後一次更新：聯絡紀錄、案件異動紀錄、來源、首次聯繫日取最晚。"""
    cands = [
        conn.execute("SELECT MAX(contacted_at) FROM contact_logs WHERE case_id=?", (case["id"],)).fetchone()[0],
        conn.execute("SELECT MAX(at) FROM events WHERE case_id=? AND substr(at,1,10)<=?",
                     (case["id"], (as_of or date.max).isoformat())).fetchone()[0],
        conn.execute("SELECT MAX(received_on) FROM sources WHERE case_id=?", (case["id"],)).fetchone()[0],
        conn.execute("SELECT MAX(sent_on) FROM followups WHERE case_id=?", (case["id"],)).fetchone()[0],
        case["first_contact_on"],
    ]
    ds = [d for d in map(_d, cands) if d and (as_of is None or d <= as_of)]   # 展示模式下忽略基準日之後的紀錄
    return max(ds) if ds else None


def follow_rules(conn, cfg, tenant_id: int, as_of: date, add, existing: list | None = None) -> None:
    """existing：前面已產生的待辦；案件已有其他待處理事項時不再另報「案件停滯」，避免同一件事重複提醒。"""
    busy = {t["case_id"] for t in (existing or []) if t["狀態"] not in ("等待回覆", "已排定")}
    from .cases import field_views
    from .dashboards import won_on
    first_h = rule_days(conn, tenant_id, "first_contact_hours")
    reply_d = rule_days(conn, tenant_id, "quote_reply_days")
    stale_d = rule_days(conn, tenant_id, "stale_days")
    stall_d = rule_days(conn, tenant_id, "stall_days")
    vip_d = rule_days(conn, tenant_id, "vip_days")
    won_d = rule_days(conn, tenant_id, "after_won_days")
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=?", (tenant_id,)).fetchall():
        stage = c["stage"]
        first = _d(c["first_contact_on"])
        n_contacts = conn.execute("SELECT COUNT(*) FROM contact_logs WHERE case_id=?", (c["id"],)).fetchone()[0]
        last_c = _d(conn.execute("SELECT MAX(contacted_at) FROM contact_logs WHERE case_id=?", (c["id"],)).fetchone()[0])
        if stage in ACTIVE:
            # 需求待確認：列出缺哪些、哪些還沒確認（提案後客戶改需求造成衝突也會出現）
            if True:
                miss, wait = [], []
                for v in field_views(conn, cfg, tenant_id, c["id"]):
                    if not v.field.required:
                        continue
                    if v.status == "缺漏":
                        miss.append(v.field.label)
                    elif v.status in ("建議值", "衝突"):
                        wait.append(v.field.label)
                if miss or wait:
                    parts = ([f"缺少：{'、'.join(miss[:6])}"] if miss else []) + \
                            ([f"待確認：{'、'.join(wait[:6])}" + ("…" if len(wait) > 6 else "")] if wait else [])
                    add(c, "需求待確認", "", "待處理", "；".join(parts), "前往確認需求，缺漏的寄補件信")
            # 首次聯絡：建立滿 24 小時仍無聯絡紀錄、也沒寄過任何信
            sent_any = conn.execute("SELECT 1 FROM outbox WHERE case_id=? AND status='已寄出' UNION "
                                    "SELECT 1 FROM followups WHERE case_id=? UNION "
                                    "SELECT 1 FROM sources WHERE case_id=? AND kind IN ('錄音逐字稿','業務筆記')",
                                    (c["id"], c["id"], c["id"])).fetchone()   # 有通話逐字稿或業務筆記＝已聯絡過
            if first and not n_contacts and not sent_any:
                due = first + timedelta(days=max(1, -(-first_h // 24)))
                st = _due_status(due, as_of)
                if st:
                    add(c, "首次聯絡", due, st, f"{first} 建立，已超過 {first_h} 小時沒有聯絡紀錄",
                        "開啟窗口資料、撥號或安排聯絡，完成後記錄聯絡結果")
            # 報價追蹤：正式報價寄出 N 天仍未回覆
            q = conn.execute("SELECT * FROM quotes WHERE case_id=? AND status='已寄出' ORDER BY version DESC LIMIT 1",
                             (c["id"],)).fetchone()
            if q is not None and q["sent_on"] and not q["replied_on"] and not q["customer_decision"]:
                sent = _d(q["sent_on"])
                due = sent + timedelta(days=reply_d)
                st = _due_status(due, as_of)
                if st:
                    add(c, "報價追蹤", due, st, f"報價 v{q['version']} 於 {sent} 寄出，{reply_d} 天仍未收到回覆",
                        "查看寄送紀錄、撰寫追蹤信或記錄客戶回覆")
                elif sent <= as_of:
                    add(c, "等待客戶回覆", due, "等待回覆", f"報價 v{q['version']} 於 {sent} 寄出，{due} 起追蹤",
                        "客戶回覆時記錄；到期未回覆會轉為報價追蹤")
            # 案件停滯
            last = last_activity(conn, c, as_of)
            if last and c["id"] not in busy and not any(
                    t.get("case_id") == c["id"] and t["事件"] in ("首次聯絡", "報價追蹤") for t in (existing or [])):
                days = (as_of - last).days
                if days >= stall_d:            # 分級：7 天進度落後、14 天案件停滯（門檻寫在原因裡，各頁一致）
                    due = last + timedelta(days=stall_d)
                    add(c, "案件停滯", due, _due_status(due, as_of), f"最後更新 {last}，已 {days} 天沒有進度（門檻 {stall_d} 天）",
                        "補記進度、調整預計成交日或填寫暫停原因；主管需關注")
                else:
                    due = last + timedelta(days=stale_d)
                    st = _due_status(due, as_of)
                    if st:
                        add(c, "進度落後", due, st, f"最後更新 {last}，已 {days} 天沒有進度（門檻 {stale_d} 天，{stall_d} 天升為停滯）",
                            "補記進度、調整預計成交日或填寫暫停原因")
        # 關係維護：重要客戶久未聯絡、成交後關懷
        if c["important"] and stage in ACTIVE + ("簽約",):
            base = last_c or first
            if base:
                due = base + timedelta(days=vip_d)
                st = _due_status(due, as_of)
                if st:
                    add(c, "關係維護", due, st, f"重要客戶，最後聯絡 {base}，已超過 {vip_d} 天",
                        "安排關懷、記錄售後需求或稍後提醒")
        if stage == "簽約":
            w = _d(won_on(conn, c["id"]))
            if w and not (last_c and last_c >= w):
                due = w + timedelta(days=won_d)
                st = _due_status(due, as_of)
                if st:
                    add(c, "關係維護", due, st, f"{w} 成交，已滿 {won_d} 天", "成交後關懷、記錄售後需求")
