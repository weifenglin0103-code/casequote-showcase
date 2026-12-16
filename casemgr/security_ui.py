"""雙重驗證與客戶個資的畫面。"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from . import privacy as P
from . import totp as T
from .cases import CaseError

PENDING = "_pending_2fa"


# ---------- 登入第二步 ----------
def second_step(conn, on_success) -> bool:
    """密碼正確且已啟用雙重驗證時，顯示驗證碼輸入。回傳 True 表示畫面已由這一步接手。"""
    pend = st.session_state.get(PENDING)
    if not pend:
        return False
    st.subheader("雙重驗證")
    st.caption(f"{pend['user']['name']}，請打開手機上的驗證器 App，輸入 6 位數驗證碼；手機不在身邊可輸入備用碼。")
    with st.form("totp_login", border=False):
        code = st.text_input("驗證碼或備用碼", max_chars=9, autocomplete="one-time-code")
        ok = st.form_submit_button("驗證", type="primary", use_container_width=True)
    if ok:
        try:
            how = T.verify(conn, pend["user"]["id"], code)
            st.session_state.pop(PENDING, None)
            if how == "recovery":
                st.session_state["_flash_2fa"] = f"已用備用碼登入，剩 {T.recovery_left(conn, pend['user']['id'])} 組；手機找回後請重新設定。"
            on_success(pend["user"], pend["keep"])
        except CaseError as e:
            st.error(str(e))
    if st.button("取消，改用其他帳號", type="tertiary"):
        st.session_state.pop(PENDING, None)
        st.rerun()
    return True


# ---------- 設定 ----------
def _enroll(conn, me: dict, key: str) -> None:
    raw, url = T.begin(conn, me["id"])
    c1, c2 = st.columns([2, 3])
    svg = T.qr_svg(url)
    with c1:
        if svg:
            st.image(svg, width=220)
        else:
            st.caption("（未安裝 QR code 套件，請改用右側金鑰手動輸入）")
    with c2:
        st.markdown("1. 手機安裝 **Google Authenticator** 或 **Microsoft Authenticator**\n"
                    "2. 在 App 按「＋」掃描左側 QR code\n3. 輸入 App 顯示的 6 位數驗證碼")
        st.caption("無法掃描時手動輸入金鑰：")
        st.code(" ".join(T.b32(raw)[i:i + 4] for i in range(0, 32, 4)), language=None)
    with st.form(f"totp_enroll_{key}", border=False):
        code = st.text_input("驗證碼", max_chars=6)
        if st.form_submit_button("確認啟用", type="primary"):
            try:
                st.session_state["_new_recovery"] = T.confirm(conn, me["id"], code,
                                                              keep_token=st.session_state.get("_tab_token"))
                st.rerun()
            except CaseError as e:
                st.error(str(e))


def _show_recovery() -> bool:
    codes = st.session_state.get("_new_recovery")
    if not codes:
        return False
    st.success("雙重驗證已啟用。")
    st.warning("以下 8 組備用碼只會顯示這一次，請抄下或存進密碼管理器；手機遺失時每組可登入一次。")
    st.code("\n".join(codes), language=None)
    if st.button("我已保存備用碼", type="primary"):
        st.session_state.pop("_new_recovery", None)
        st.rerun()
    return True


def enforce(conn, me: dict) -> None:
    """公司要求此職務必須啟用、本人尚未啟用：先完成設定才能使用系統。"""
    if _show_recovery():
        st.stop()
    if not T.required(conn, me) or T.enabled(conn, me["id"]):
        return
    st.title("請先設定雙重驗證")
    st.info(f"公司要求「{me['role']}」登入時除了密碼，還要輸入手機驗證器的驗證碼。設定一次約 1 分鐘。")
    _enroll(conn, me, "force")
    st.stop()


def account_box(conn, me: dict) -> None:
    """側邊欄「帳號安全」：查看狀態、自行啟用或停用。"""
    flash = st.session_state.pop("_flash_2fa", None)
    if flash:
        st.toast(flash)
    with st.expander("帳號安全"):
        if T.enabled(conn, me["id"]):
            st.caption(f"雙重驗證：已啟用 · 備用碼剩 {T.recovery_left(conn, me['id'])} 組")
            if not T.required(conn, me):
                with st.form("totp_off", border=False):
                    code = st.text_input("輸入驗證碼以停用", max_chars=9)
                    if st.form_submit_button("停用雙重驗證"):
                        try:
                            T.disable(conn, me["id"], code)
                            st.rerun()
                        except CaseError as e:
                            st.error(str(e))
        elif st.toggle("啟用雙重驗證", key="totp_start"):
            _enroll(conn, me, "self")
        else:
            st.caption("雙重驗證：未啟用（建議開啟，密碼外洩也登不進來）")


# ---------- 管理中心「個資與安全」 ----------
def admin_tab(conn, cfg, tid: int, me: dict, today: date) -> None:
    gm = me["role"] == "總經理"
    st.subheader("雙重驗證")
    if T.using_dev_key():
        st.warning("尚未設定 CASEMGR_TOTP_KEY，目前使用開發用金鑰；正式上線前請在 Secrets 設定一組隨機字串。")
    pol = T.policy(conn, tid)
    roles = ["業務", "業務主管", "總經理"]
    pick = st.multiselect("必須啟用的職務", roles, default=[r for r in pol["required_roles"] if r in roles],
                          disabled=not gm, key="totp_roles")
    if gm and st.button("儲存政策", key="totp_save"):
        T.set_policy(conn, tid, pick, me["name"])
        st.toast("已更新；這些職務下次登入時需完成設定")
    staff = [dict(r) for r in conn.execute("SELECT id, name, role, username, totp_enabled_at FROM staff "
                                           "WHERE tenant_id=? AND active=1 AND username IS NOT NULL ORDER BY role, name", (tid,))]
    st.dataframe(pd.DataFrame([{"姓名": s["name"], "職務": s["role"], "雙重驗證": "已啟用" if s["totp_enabled_at"] else
                                ("未啟用（必須）" if s["role"] in pol["required_roles"] else "未啟用"),
                                "啟用時間": s["totp_enabled_at"] or ""} for s in staff]), hide_index=True, width="stretch")
    on = [s for s in staff if s["totp_enabled_at"] and s["id"] != me["id"]]
    if on and me["role"] in T.RESETTERS:
        c1, c2 = st.columns([3, 1])
        who = c1.selectbox("手機遺失或換手機：重設某人的雙重驗證", on, format_func=lambda s: f"{s['name']}（{s['role']}）",
                           key="totp_reset_pick")
        if c2.button("重設", key="totp_reset"):
            try:
                T.reset(conn, tid, who["id"], me)
                st.toast(f"已重設 {who['name']}；下次登入需重新設定")
            except CaseError as e:
                st.error(str(e))

    st.divider()
    st.subheader("客戶個資")
    st.caption("依個人資料保護法，客戶可以查詢、請求複製本或要求刪除個資。報價、簽核與帳款依商業會計法須保存，"
               "所以「刪除」是把窗口姓名、信箱、電話、地址、來信內文、通話筆記與 AI 摘要換成代號，金額與簽核保留。")
    q = st.text_input("找客戶（公司名稱、信箱或窗口姓名）", key="pii_q")
    hits = P.search(conn, tid, q)
    if q and not hits:
        st.caption("查無相關案件。")
    if hits:
        st.dataframe(pd.DataFrame([{"案號": h["case_no"], "客戶": h["company_name"], "登記信箱": h["contact_email"] or "",
                                    "階段": h["stage"], "負責": h["owner"] or "",
                                    "去識別化": h["pii_erased_at"] or ""} for h in hits]), hide_index=True, width="stretch")
        sel = st.multiselect("選擇案件", hits, default=[h for h in hits if not h["pii_erased_at"]],
                             format_func=lambda h: f"{h['case_no']} {h['company_name']}", key="pii_sel")
        ids = [h["id"] for h in sel]
        if ids:
            if st.button("產生個資匯出檔（會留紀錄）", key="pii_make"):
                st.session_state["_pii_blob"] = P.export(conn, cfg, tid, ids, me["name"])
            if st.session_state.get("_pii_blob"):
                st.download_button("下載個資匯出檔（JSON）", st.session_state["_pii_blob"],
                                   file_name=f"個資查詢_{today.isoformat()}.json", mime="application/json", key="pii_export")
            if gm:
                with st.form("pii_erase", border=True):
                    st.markdown(f"**去識別化 {len(ids)} 件案件**（不可復原）")
                    ref = st.text_input("依據", placeholder="例：2026-10-14 客戶來信要求刪除個資")
                    rename = st.checkbox("客戶名稱也換成代號（個人工作室或自然人客戶）")
                    sure = st.checkbox("我了解這個動作無法復原")
                    if st.form_submit_button("執行去識別化", type="primary"):
                        if not sure:
                            st.error("請勾選確認")
                        else:
                            try:
                                n = P.erase(conn, cfg, tid, ids, me, ref, rename_company=rename, today=today)
                                st.success("已完成：" + "、".join(f"{k} {v} 筆" for k, v in n.items()))
                            except CaseError as e:
                                st.error(str(e))
            else:
                st.caption("去識別化由總經理執行。")

    st.divider()
    st.subheader("保存期限")
    pol2 = P.policy(conn, tid)
    months = st.number_input("未成交、停滯案件的個資保存（月）", 6, 120, int(pol2["retention_months"]), disabled=not gm,
                             key="pii_months")
    if gm and int(months) != int(pol2["retention_months"]) and st.button("儲存保存期限", key="pii_months_save"):
        P.set_policy(conn, tid, int(months), me["name"])
        st.rerun()
    due = P.expired(conn, tid, today)
    if due:
        st.warning(f"{len(due)} 件案件最後異動已超過 {pol2['retention_months']} 個月，建議去識別化（在上方搜尋後執行）。")
        st.dataframe(pd.DataFrame([{"案號": d["case_no"], "客戶": d["company_name"], "階段": d["stage"],
                                    "最後異動": d["last"]} for d in due]), hide_index=True, width="stretch")
    else:
        st.caption("目前沒有超過保存期限的案件。簽約案件因帳務需保存，不列入。")
