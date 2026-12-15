"""待辦的分類、排序與處理入口：每一頁都用同一個基準日與同一套分類，數字才對得起來。

分類：逾期、今日、未來 3 天、之後、無期限；「等待回覆」另列（可跨期限，不重複加總）。
"""
from __future__ import annotations

from datetime import date

OVERDUE = {"已逾期", "已過期"}
BUCKETS = ("逾期", "今日", "未來3天", "之後", "無期限")
WAITING = "等待回覆"
# 事件 → （處理頁面, 按鈕文字, 案件頁分頁）
ACTIONS = {
    "需求待確認": ("需求確認與補件", "前往確認需求", "需求"),
    "更新需求單": ("需求確認與補件", "填回需求單", "需求"),
    "補件追問": ("案件頁", "記錄回覆或再次追問", "溝通"),
    "等待客戶回覆": ("案件頁", "記錄客戶回覆", "溝通"),
    "首次聯絡": ("案件頁", "聯絡並記錄", "溝通"),
    "下次跟進": ("案件頁", "跟進並記錄", "溝通"),
    "報價追蹤": ("案件頁", "追蹤報價", "溝通"),
    "案件停滯": ("案件頁", "補記進度", "溝通"),
    "進度落後": ("案件頁", "補記進度", "溝通"),
    "關係維護": ("案件頁", "安排關懷", "溝通"),
    "電話待辦": ("案件頁", "撥號並記錄", "溝通"),
    "報價效期": ("報價試算", "建立新版報價", "報價"),
    "報價核准": ("核准與寄送", "前往核准", "報價"),
    "人工核對": ("案件頁", "核對並指定負責人", "總覽"),
    "可疑來信": ("需求確認與補件", "查核來信", "需求"),
    "摘要待確認": ("資料摘要", "確認摘要", "總覽"),
    "歷史異常": ("歷史匯入", "處理歷史異常", "報價"),
    "交辦": ("案件頁", "回報交辦", "總覽"),
    "求助": ("案件頁", "回覆業務求助", "總覽"),
    "風險": ("案件頁", "處理風險並回報", "總覽"),
    "交辦待複核": ("案件頁", "複核回報", "總覽"),
    "風險待複核": ("案件頁", "複核回報", "總覽"),
}
# 同一個期限分類裡，先做的事排前面（需求沒確認前，報價做了也白做）
RANK = {"需求待確認": 1, "更新需求單": 1, "人工核對": 1, "可疑來信": 1, "首次聯絡": 2, "補件追問": 2,
        "電話待辦": 2, "下次跟進": 3, "報價追蹤": 3, "案件停滯": 3, "進度落後": 3, "報價核准": 4, "報價效期": 5,
        "摘要待確認": 6, "關係維護": 6, "歷史異常": 7,
        "交辦": 2, "風險": 2, "求助": 2, "交辦待複核": 2, "風險待複核": 2}


PREREQ = ("需求待確認", "更新需求單")
QUOTE_EVENTS = ("報價效期", "報價追蹤", "報價核准")


def role_action(t: dict, role: str, is_owner: bool) -> dict:
    """同一筆待辦依檢視者角色換成做得到的動作（S3-03、M3-01、M3-03、G3-01）：
    負責業務照原本處理；主管改為「要求回報」（帶入案號、負責人、原因與期限）；總經理改為「查看進度」，
    需要時再授權介入；其他業務只能查看紀錄。不會把非負責人導到無法填寫的聯絡表單。"""
    if is_owner or t.get("處理頁") != "案件頁" or t.get("分頁") != "溝通":
        return t
    if role == "業務主管":
        return {**t, "處理": "要求回報", "分頁": "總覽", "定位": "交辦"}
    if role == "總經理":
        return {**t, "處理": "查看進度", "分頁": "總覽", "定位": "進度"}
    return {**t, "處理": "查看紀錄"}


def split_counts(items: list[dict], me: str, managers: set[str]) -> dict:
    """待辦數量分列（S3-01）：我的、主管的、其他人、全案；工作台只算「我的」，案件頁顯示全案。"""
    mine = sum(1 for t in items if t.get("責任人") == me)
    mgr = sum(1 for t in items if t.get("責任人") in managers and t.get("責任人") != me)
    return {"我的": mine, "主管": mgr, "其他": len(items) - mine - mgr, "全案": len(items)}


def action_for(event: str) -> tuple[str, str, str]:
    if event.startswith("寄送"):
        return ("核准與寄送", "核對寄送", "報價")
    return ACTIONS.get(event, ("案件頁", "前往處理", "總覽"))


def bucket(t: dict, as_of: date) -> str:
    if t["狀態"] == WAITING:
        return WAITING
    due = t["期限"]
    if not due:
        return "逾期" if t["狀態"] in OVERDUE else "無期限"
    d = date.fromisoformat(due[:10])
    if d < as_of or t["狀態"] in OVERDUE:
        return "逾期"
    if d == as_of:
        return "今日"
    return "未來3天" if (d - as_of).days <= 3 else "之後"


def enrich(todos: list[dict], as_of: date) -> list[dict]:
    out = []
    for t in todos:
        b = bucket(t, as_of)
        page, label, tab = action_for(t["事件"])
        days = (as_of - date.fromisoformat(t["期限"][:10])).days if t["期限"] else 0
        out.append({**t, "分類": b, "逾期天數": max(0, days) if b == "逾期" else 0,
                    "剩餘天數": -days if t["期限"] and days < 0 else (0 if t["期限"] else None),   # 跨日重算（S4-10）
                    "處理頁": page, "處理": label, "分頁": tab})
    order = {b: i for i, b in enumerate(BUCKETS + (WAITING,))}
    out.sort(key=lambda t: (order[t["分類"]], -t["逾期天數"], t["期限"] or "9999", RANK.get(t["事件"], 9)))
    return out


def summary(todos: list[dict]) -> dict:
    """各分類件數。等待回覆另計，不加進其他分類。"""
    s = {b: 0 for b in BUCKETS + (WAITING,)}
    for t in todos:
        s[t["分類"]] += 1
    s["今日與逾期"] = s["逾期"] + s["今日"]
    return s


def by_case(todos: list[dict]) -> list[dict]:
    """同案多項待辦合併：保留每項原因。主按鈕指向該先做的一項：需求確認這類前置工作優先，其次依期限。
    等待回覆不列入。"""
    groups: dict[int, dict] = {}
    for t in todos:
        if t["分類"] == WAITING:
            continue
        g = groups.setdefault(t["case_id"], {"case_id": t["case_id"], "案號": t["案號"], "客戶": t["客戶"],
                                              "責任人": t["責任人"], "items": []})
        g["items"].append(t)
    out = []
    order = {b: i for i, b in enumerate(BUCKETS)}
    for g in groups.values():
        # 案件內：有期限的近期事項先做（今天要回電的不要被無期限的整理工作擋住）；
        # 報價相關事項若需求還沒確認，需求確認是前置條件，排在報價前面並註明原因
        g["items"].sort(key=lambda t: (order[t["分類"]], RANK.get(t["事件"], 9), -t["逾期天數"]))
        needs = [t for t in g["items"] if t["事件"] in PREREQ]
        g["前置條件"] = ""
        if needs and g["items"][0]["事件"] in QUOTE_EVENTS:
            first = g["items"][0]
            g["items"].remove(needs[0])
            g["items"].insert(0, needs[0])
            g["前置條件"] = f"「{first['事件']}」要先完成「{needs[0]['事件']}」：需求沒確認，報價改了也要重做"
        g["primary"] = g["items"][0]
        g["urgent"] = min(g["items"], key=lambda t: (order[t["分類"]], -t["逾期天數"]))
        out.append(g)
    # 案件之間：依最急迫的一項排序
    out.sort(key=lambda g: (order[g["urgent"]["分類"]], -g["urgent"]["逾期天數"], g["urgent"]["期限"] or "9999",
                            RANK.get(g["primary"]["事件"], 9)))
    return out


def set_due(conn, tenant_id: int, items: list[tuple[int, str]], actor: str, role: str, due=None,
            no_due_reason: str = "") -> int:
    """主管批次替無期限待辦設處理期限；或記錄刻意不設期限的原因（之後批次設定會排除）。"""
    from .cases import CaseError, get_case
    if due is None and not (no_due_reason or "").strip():
        raise CaseError("請選擇期限，或填寫不設期限的原因")
    for cid, event in items:
        c = get_case(conn, tenant_id, cid)
        if role not in ("業務主管", "總經理") and c["owner"] != actor:    # 負責業務也能替自己的待辦設期限（S6-08）
            raise CaseError("只有負責業務或主管可以設定處理期限")
        conn.execute("INSERT INTO todo_due (case_id, event, due, no_due_reason, set_by) VALUES (?,?,?,?,?)"
                     " ON CONFLICT(case_id, event) DO UPDATE SET due=excluded.due, no_due_reason=excluded.no_due_reason,"
                     " set_by=excluded.set_by",
                     (cid, event, due.isoformat() if due else None, None if due else no_due_reason.strip(), actor))
    conn.commit()
    return len(items)


NO_DUE_REASONS = ("等客戶回覆", "等主管決定", "等管理者處理", "長期追蹤", "測試資料")   # M6-04


def intentionally_open(t: dict) -> bool:
    return "刻意不設期限" in t["原因"]
