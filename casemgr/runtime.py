"""Shared configuration and database for both Streamlit portals."""

import os
from pathlib import Path

import streamlit as st
from typing import Optional

from casemgr import cred_store

from casemgr.auth import apply_account_hashes, registration_enabled
from casemgr.cases import seed_tenants
from casemgr.config import load_config
from casemgr.db import connect


def app_config():
    path = os.environ.get("CASEMGR_CONFIG")
    return load_config(Path(path)) if path else load_config()


def secret(key):
    """Read from the environment first, then Streamlit Secrets."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        return st.secrets.get(key)
    except (FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
        return None


def registration_open() -> bool:
    """公開註冊是否開放：環境變數或 Secrets 的 CASEMGR_REGISTRATION 為 "open" 才開放，未設定一律關閉。"""
    return registration_enabled(secret("CASEMGR_REGISTRATION"))


@st.cache_resource
def get_conn():
    conn = connect(os.environ.get("CASEMGR_DB", "data/casemgr.db"))
    seed_tenants(conn, app_config())
    accounts = secret("accounts")
    if accounts:
        apply_account_hashes(conn, accounts)
    store = credential_store()
    if store is not None:
        try:
            cred_store.pull(conn, store)        # 雲端重啟後，從 Supabase 還原帳號與邀請碼
        except Exception as e:  # noqa: BLE001
            print(f"無法從 Supabase 還原帳號：{type(e).__name__}")
    return conn


@st.cache_resource
def credential_store():
    """Supabase 憑證儲存；未設定 SUPABASE_URL／SUPABASE_SERVICE_ROLE_KEY 時為 None（只用 SQLite）。"""
    return cred_store.from_secrets(secret)


def save_staff(conn, staff_id: int) -> Optional[str]:
    """帳號欄位變動後同步到 Supabase；失敗回傳提示文字（資料已存在本機 SQLite）。"""
    try:
        cred_store.push(conn, credential_store(), staff_id)
        return None
    except Exception as e:  # noqa: BLE001
        return f"已更新，但同步到 Supabase 失敗（{type(e).__name__}），App 重啟後可能需要重新設定。"
