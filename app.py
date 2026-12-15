"""Streamlit entry point for the employee and administrator portals."""

import streamlit as st

from casemgr.login_page import render_admin
from casemgr.runtime import db_lock, get_conn, secret, sync_db
from casemgr.ui import apply_styles


def admin_portal():
    render_admin(get_conn(), secret("CASEMGR_ADMIN_PASSWORD_HASH"))


st.set_page_config(page_title="業務案件管理", layout="wide")
apply_styles()
page = st.navigation(
    [
        st.Page("casemgr/workspace.py", title="員工工作區", default=True),
        st.Page(admin_portal, title=(secret("BRAND_NAME") or "千早數位") + "・平台管理中心", url_path="admin"),
    ],
    position="hidden",
)
with db_lock():     # 共用一條資料庫連線：多人同時操作時依序執行，避免查詢互相干擾
    try:
        page.run()
    finally:
        sync_db()     # 有異動就把資料庫快照備份到 Supabase Storage（未設定時不做事）
