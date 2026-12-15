"""Streamlit entry point for the employee and administrator portals."""

import importlib
import os
import sys

import streamlit as st


def _reload_changed_modules() -> None:
    """部署更新後，若 casemgr 模組檔案比記憶體中的版本新，就整批重新載入。
    Streamlit Cloud 有時只重跑頁面腳本、不重新載入已匯入的模組，會出現「模組沒有某個函式」的錯誤。"""
    mods = [m for n, m in list(sys.modules.items()) if n.startswith("casemgr.") and getattr(m, "__file__", None)]
    stale = False
    for m in mods:
        try:
            mt = os.path.getmtime(m.__file__)
        except OSError:
            continue
        seen = getattr(m, "__casemgr_mtime__", None)
        if seen is None:      # 第一次檢查：以載入時寫下的 .pyc 時間判斷記憶體中的版本是否比原始碼舊
            cached = getattr(getattr(m, "__spec__", None), "cached", None)
            try:
                seen = os.path.getmtime(cached) if cached else mt
            except OSError:
                seen = mt
            m.__casemgr_mtime__ = seen
        if mt > seen + 1:
            stale = True
    if not stale:
        return
    for _ in range(2):          # 兩輪：讓 from .x import y 的綁定也換成新版
        for m in sorted(mods, key=lambda x: x.__name__):
            try:
                importlib.reload(m)
                m.__casemgr_mtime__ = os.path.getmtime(m.__file__)
            except Exception:  # noqa: BLE001 - 單一模組重載失敗不影響其他模組
                pass


_reload_changed_modules()

from casemgr.login_page import render_admin  # noqa: E402
from casemgr.runtime import db_lock, get_conn, secret, sync_db  # noqa: E402
from casemgr.ui import apply_styles  # noqa: E402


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
    import time as _time
    _t0 = _time.perf_counter()
    try:
        page.run()
    finally:
        try:            # 頁面耗時（A5-18）：只記頁面名稱、毫秒與版本，不記任何內容；失敗不影響使用
            from casemgr.platform_policy import app_version, record_perf
            _name = "平台管理中心" if page.url_path == "admin" else st.session_state.get("workspace_page") or "登入"
            record_perf(get_conn(), str(_name), int((_time.perf_counter() - _t0) * 1000), app_version())
        except Exception:  # noqa: BLE001
            pass
        sync_db()     # 有異動就把資料庫快照備份到 Supabase Storage（未設定時不做事）
