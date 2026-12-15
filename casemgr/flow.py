"""案件流程狀態（S4-02）：階段、下一步與主按鈕共用同一個判斷，首頁、清單、案件頁表頭都呼叫這裡。

判斷順序：結案 → 待人工核對 → 依階段（需求是否確認齊、報價狀態）。
回傳的 dict 與待辦同格式（case_id、處理頁、分頁、處理），可直接交給 todo_ui.open_todo 開啟。
"""
from __future__ import annotations

from .cases import LOST, STAGES, needs_breakdown

WON = STAGES[-1]


def _latest_quote(conn, case_id: int):
    return conn.execute("SELECT * FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                        (case_id,)).fetchone()


def flow_state(conn, cfg, tenant_id: int, case) -> dict:
    cid = case["id"]
    stage = case["stage"]

    def out(step, button, page="案件頁", tab="總覽", done=False, why=""):
        return {"case_id": cid, "階段": stage, "下一步": step, "處理": button, "處理頁": page, "分頁": tab,
                "完成": done, "依據": why}

    if stage == LOST:
        return out("已結為未成交", "查看歷程", tab="歷程", done=True)
    if stage == WON:
        return out("已簽約，追蹤收款與交付", "查看報價", tab="報價", done=True)
    if case["needs_review"]:
        return out("等待主管核對歸案與正式負責人", "查看分工", why="案件待人工核對")
    try:
        nb = needs_breakdown(conn, cfg, tenant_id, cid)
    except Exception:  # noqa: BLE001 - 產業設定缺欄位時仍給出下一步
        nb = {"缺漏": [], "待確認": [], "衝突": []}
    open_need = len(nb["缺漏"]) + len(nb["待確認"]) + len(nb["衝突"])
    if stage == "可行性評估":
        if open_need:
            parts = [f"{k} {len(nb[k])}" for k in ("缺漏", "待確認", "衝突") if nb[k]]
            return out(f"確認必填需求（{'、'.join(parts)}）", "確認需求", tab="需求",
                       why="必填需求確認齊才能進入提案")
        return out("必填需求已確認，推進到提案", "推進階段", why="必填已全部確認")
    q = _latest_quote(conn, cid)
    if q is None:
        return out("建立報價版本", "試算報價", page="報價試算", why=f"{stage}階段尚無報價")
    st_ = q["status"]
    v = f"v{q['version']}"
    if st_ in ("待送核", "待加簽"):
        return out(f"報價 {v} {st_}，等待核准", "查看核准", page="核准與寄送", why=f"報價狀態 {st_}")
    if st_ in ("退回", "拒絕"):
        return out(f"報價 {v} 被{st_}，依意見修改後建立新版", "修改報價", page="報價試算", why=f"報價狀態 {st_}")
    if st_ == "已核准":
        return out(f"報價 {v} 已核准，寄給客戶", "寄出報價", page="核准與寄送", why="已核准未寄出")
    if st_ == "已寄出":
        dec = q["customer_decision"]
        if dec == "客戶要求改價":
            return out(f"客戶要求改價，建立 {v} 之後的新版", "修改報價", page="報價試算", why="客戶回應")
        if dec == "客戶婉拒":
            return out("客戶婉拒，確認是否結為未成交", "查看歷程", tab="歷程", why="客戶回應")
        nxt = STAGES[STAGES.index(stage) + 1] if stage in STAGES[:-1] else None
        if dec and nxt:
            return out(f"客戶已回應（{dec}），推進到{nxt}", "推進階段", why="客戶回應")
        return out(f"報價 {v} 已寄出，追蹤客戶回覆", "記錄聯絡", tab="溝通", why="等待客戶回覆")
    return out(f"報價 {v}（{st_}）", "查看報價", tab="報價")
