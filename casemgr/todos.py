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
    "關係維護": ("案件頁", "安排關懷", "溝通"),
    "電話待辦": ("案件頁", "撥號並記錄", "溝通"),
    "報價效期": ("報價試算", "建立新版報價", "報價"),
    "報價核准": ("核准與寄送", "前往核准", "報價"),
    "人工核對": ("需求確認與補件", "確認歸案", "需求"),
    "可疑來信": ("需求確認與補件", "查核來信", "需求"),
    "摘要待確認": ("資料摘要", "確認摘要", "總覽"),
    "歷史異常": ("歷史匯入", "處理歷史異常", "報價"),
    "交辦": ("案件頁", "回報交辦", "總覽"),
    "風險": ("案件頁", "處理風險並回報", "總覽"),
    "交辦待複核": ("案件頁", "複核回報", "總覽"),
    "風險待複核": ("案件頁", "複核回報", "總覽"),
}
# 同一個期限分類裡，先做的事排前面（需求沒確認前，報價做了也白做）
RANK = {"需求待確認": 1, "更新需求單": 1, "人工核對": 1, "可疑來信": 1, "首次聯絡": 2, "補件追問": 2,
        "電話待辦": 2, "下次跟進": 3, "報價追蹤": 3, "案件停滯": 3, "報價核准": 4, "報價效期": 5,
        "摘要待確認": 6, "關係維護": 6, "歷史異常": 7,
        "交辦": 2, "風險": 2, "交辦待複核": 2, "風險待複核": 2}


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
        # 案件內：前置工作先做（需求沒確認，報價做了也白做），同等級再看期限
        g["items"].sort(key=lambda t: (RANK.get(t["事件"], 9) > 1, order[t["分類"]], RANK.get(t["事件"], 9),
                                       -t["逾期天數"]))
        g["primary"] = g["items"][0]
        g["urgent"] = min(g["items"], key=lambda t: (order[t["分類"]], -t["逾期天數"]))
        out.append(g)
    # 案件之間：依最急迫的一項排序
    out.sort(key=lambda g: (order[g["urgent"]["分類"]], -g["urgent"]["逾期天數"], g["urgent"]["期限"] or "9999",
                            RANK.get(g["primary"]["事件"], 9)))
    return out
