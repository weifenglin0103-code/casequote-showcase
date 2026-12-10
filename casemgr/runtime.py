"""Shared configuration and database for both Streamlit portals."""

import os
from pathlib import Path

import streamlit as st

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
    return conn
