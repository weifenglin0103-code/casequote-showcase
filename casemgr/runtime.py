"""Shared configuration and database for both Streamlit portals."""

import os
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st
from typing import Optional

from casemgr import config_sync, cred_store, db_sync

from casemgr.auth import apply_account_hashes, registration_enabled
from casemgr.cases import seed_tenants
from casemgr.config import CONFIG_DIR, load_config
from casemgr.db import connect, ensure_schema


def config_dir() -> Path:
    path = os.environ.get("CASEMGR_CONFIG")
    return Path(path) if path else CONFIG_DIR


@st.cache_resource
def config_syncer():
    """啟動時先從 Supabase 還原設定檔（新增的廠商、上傳的產業設定），再讀設定。"""
    cs = config_sync.ConfigSync(db_sync.from_secrets(secret), config_dir())
    try:
        cs.restore()
    except Exception as e:  # noqa: BLE001
        print(f"無法從 Supabase 還原設定檔：{type(e).__name__}: {e}")
    return cs


def app_config():
    config_syncer()
    return load_config(config_dir())


def secret(key):
    """Read from the environment first, then Streamlit Secrets."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        return st.secrets.get(key)
    except (FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
        return None


def demo_flag(value) -> bool:
    """DEMO_TOOLS：未設定視為開（課堂展示）；"0"、"false"、"off"、"no" 關閉。正式上線請設為 false。"""
    if value is None or str(value).strip() == "":
        return True
    return str(value).strip().lower() not in ("0", "false", "off", "no")


def demo_tools_enabled() -> bool:
    """展示用工具（示範成交資料、跨公司素材批次歸檔）是否顯示。"""
    return demo_flag(secret("DEMO_TOOLS"))


def environment(conn) -> dict:
    """目前環境與寄信模式（畫面固定顯示）。"""
    from .app_settings import environment as _env
    return _env(conn, secret("APP_ENV"), demo_tools_enabled())


def registration_open() -> bool:
    """公開註冊是否開放：環境變數或 Secrets 的 CASEMGR_REGISTRATION 為 "open" 才開放，未設定一律關閉。"""
    return registration_enabled(secret("CASEMGR_REGISTRATION"))


@st.cache_resource
def db_lock():
    """所有人共用同一條 SQLite 連線：同一時間只讓一個畫面使用，避免多人同時操作時查詢結果互相干擾。"""
    import threading
    return threading.RLock()


def get_conn():
    """共用連線；每次取用都確認資料表是最新的（程式更新後不必重開 App）。"""
    conn = _open_conn()
    ensure_schema(conn)
    return conn


@st.cache_resource
def _open_conn():
    path = os.environ.get("CASEMGR_DB", "data/casemgr.db")
    syncer = db_syncer()
    restored = False
    if syncer.store is not None:
        try:
            restored = db_sync.restore_if_missing(path, syncer.store)   # 雲端重啟後先從 Supabase Storage 還原
        except Exception as e:  # noqa: BLE001
            print(f"無法從 Supabase 還原資料庫：{type(e).__name__}: {e}")
    syncer.initial_upload = syncer.store is not None and not restored and not Path(path).exists()
    conn = connect(path)
    seed_tenants(conn, app_config())
    accounts = secret("accounts")
    if accounts:
        apply_account_hashes(conn, accounts)
    store = credential_store()
    if store is not None:
        try:
            # 雲端重啟後先從 Supabase 還原帳號與邀請碼，再把 Supabase 還沒有的帳號（例如 Secrets 的展示帳號）補上去
            _, pushed = cred_store.sync_on_start(conn, store)
            if pushed:
                print(f"已把 {pushed} 個帳號寫入 Supabase")
        except Exception as e:  # noqa: BLE001
            print(f"無法從 Supabase 還原帳號：{type(e).__name__}")
    from . import admin_store
    astore = admin_store.from_secrets(secret)
    if astore is not None:
        try:
            admin_store.sync_on_start(conn, astore)
        except Exception as e:  # noqa: BLE001  資料表還沒建也照常啟動（只靠資料庫備份）
            print(f"無法同步管理者到 Supabase：{type(e).__name__}")
    return conn


@st.cache_resource
def db_syncer():
    """整個資料庫備份到 Supabase Storage；未設定時 store 為 None。"""
    return db_sync.Syncer(db_sync.from_secrets(secret))


def sync_db() -> None:
    """每次畫面執行完呼叫：設定檔與資料庫有異動就上傳（失敗只記錄，不影響使用）。"""
    try:
        user = st.session_state.get("user")
        up = config_syncer().sync(user.get("name", "") if isinstance(user, dict) else "")
        if up:
            print("設定檔已同步到 Supabase：" + "、".join(up))
    except Exception as e:  # noqa: BLE001
        print(f"設定檔同步到 Supabase 失敗：{type(e).__name__}: {e}")
    syncer = db_syncer()
    if syncer.store is None:
        return
    try:
        conn = get_conn()
        force = getattr(syncer, "initial_upload", False)
        if force:
            syncer.synced_changes = syncer.synced_changes if syncer.synced_changes is not None else conn.total_changes
        if syncer.maybe_upload(conn, force=force):
            syncer.initial_upload = False
            syncer.last_ok = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            syncer.last_error = None
    except Exception as e:  # noqa: BLE001
        syncer.last_error = f"{type(e).__name__}: {e}"[:300]
        print(f"資料庫備份到 Supabase 失敗：{type(e).__name__}: {e}")


@st.cache_resource
@st.cache_resource
def attachment_store():
    """案件附件存放處：有 Supabase 就存 Storage，否則存本機 data/attachments/。"""
    store = db_sync.from_secrets(secret)
    return store if store is not None else db_sync.LocalStore(Path("data") / "attachments")


def credential_store():
    """Supabase 憑證儲存；未設定 SUPABASE_URL／SUPABASE_SERVICE_ROLE_KEY 時為 None（只用 SQLite）。"""
    return cred_store.from_secrets(secret)


def save_admin(conn, email: str) -> Optional[str]:
    """管理者變動後同步到 Supabase 的 casemgr_admins；失敗回傳提示文字。"""
    from . import admin_store
    try:
        admin_store.push(conn, admin_store.from_secrets(secret), (email or "").strip().lower())
        return None
    except Exception as e:  # noqa: BLE001
        return (f"已更新，但同步到 Supabase 的 casemgr_admins 失敗（{type(e).__name__}）。"
                "請確認已在 SQL Editor 執行 docs/supabase_admins.sql；資料仍會隨資料庫備份。")


def save_staff(conn, staff_id: int) -> Optional[str]:
    """帳號欄位變動後同步到 Supabase；失敗回傳提示文字（資料已存在本機 SQLite）。"""
    try:
        cred_store.push(conn, credential_store(), staff_id)
        return None
    except Exception as e:  # noqa: BLE001
        return f"已更新，但同步到 Supabase 失敗（{type(e).__name__}），App 重啟後可能需要重新設定。"
