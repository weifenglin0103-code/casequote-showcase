"""邀請碼的發碼畫面（管理後台與業務主管工作台共用）。"""
from __future__ import annotations

from typing import Optional

import pandas as pd
import streamlit as st

from . import invites as I
from .cases import CaseError
from .runtime import save_staff


def invite_panel(conn, issuer: dict, tenant_id: Optional[int] = None, key: str = "inv") -> None:
    rows = I.staff_overview(conn, tenant_id)
    if not issuer.get("admin"):            # 只列出可以由自己開通的下屬
        ok = {r["id"] for r in conn.execute("SELECT * FROM staff WHERE active=1") if I.can_issue(issuer, r)}
        rows = [r for r in rows if r["id"] in ok]
    st.caption(f"邀請碼只顯示一次、{I.INVITE_DAYS} 天內有效、用過即失效。請當面或電話交給本人；"
               "員工在登入頁按「首次登入／重設密碼：使用邀請碼」，以公司信箱＋邀請碼自行設定密碼。重設密碼同樣重新發碼。")
    if not rows:
        st.info("沒有可以由你開通的人員。" if not issuer.get("admin") else "沒有在職人員。")
        return
    st.dataframe(pd.DataFrame(rows).drop(columns=["id"]), width="stretch", hide_index=True)
    pick = st.selectbox("要產生邀請碼的人員", rows, key=f"{key}_pick",
                        format_func=lambda r: f"{r['公司']}｜{r['職等']}｜{r['姓名']}（{r['信箱'] or '無信箱'}）")
    shown = st.session_state.get(f"{key}_shown")
    if st.button("產生邀請碼", key=f"{key}_go", type="primary"):
        try:
            code, expires = I.issue_invite(conn, pick["id"], issuer)
            warn = save_staff(conn, pick["id"])
            st.session_state[f"{key}_shown"] = shown = {"name": pick["姓名"], "email": pick["信箱"], "code": code,
                                                        "expires": expires, "warn": warn}
        except CaseError as e:
            st.error(str(e))
    if shown:
        st.success(f"{shown['name']}（{shown['email']}）的邀請碼，有效至 {shown['expires'][:16].replace('T', ' ')} UTC：")
        st.code(shown["code"], language=None)
        if shown.get("warn"):
            st.warning(shown["warn"])
        if st.button("我已記下，隱藏邀請碼", key=f"{key}_hide"):
            st.session_state.pop(f"{key}_shown", None)
            st.rerun()


def revoke_panel(conn, issuer: dict, tenant_id: int, key: str = "rv") -> None:
    """總經理停用自己公司下屬的帳號（離職、帳號外流時用）。"""
    rows = [r for r in I.staff_overview(conn, tenant_id) if r["帳號狀態"] != "未開通"]
    ok = {r["id"] for r in conn.execute("SELECT * FROM staff WHERE tenant_id=?", (tenant_id,)) if I.can_issue(issuer, r)}
    rows = [r for r in rows if r["id"] in ok]
    st.markdown("**停用帳號**")
    st.caption("停用後立即無法登入，所有裝置的記住登入一併失效；案件、報價與紀錄都保留。"
               "要恢復請重新產生邀請碼。離職人員的案件記得先到「案件總覽」改派。")
    if not rows:
        st.caption("目前沒有可停用的下屬帳號。")
        return
    pick = st.selectbox("要停用的人員", rows, key=f"{key}_pick",
                        format_func=lambda r: f"{r['職等']}｜{r['姓名']}（{r['信箱']}）")
    sure = st.checkbox(f"我確定要停用 {pick['姓名']} 的帳號", key=f"{key}_sure_{pick['id']}")
    if st.button("停用帳號", key=f"{key}_go", disabled=not sure):
        try:
            I.revoke_account(conn, pick["id"], issuer)
            warn = save_staff(conn, pick["id"])
            if warn:
                st.warning(warn)
            st.success(f"已停用 {pick['姓名']} 的帳號。")
        except CaseError as e:
            st.error(str(e))
