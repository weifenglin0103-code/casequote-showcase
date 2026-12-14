"""畫面上可調整的系統設定（存在 SQLite，會跟著資料庫備份到 Supabase）。

- 寄信模式（全系統）：dryrun／test／live；SMTP 帳密仍只放 Secrets，切到 test、live 前會檢查設定齊不齊。
- 收信信箱（各公司）：開關、資料夾、第一次往回收幾天、自動收信間隔。信箱帳號與應用程式密碼仍放 Secrets。
沒有設定過的項目沿用 Secrets／環境變數，行為和以前相同。
"""
from __future__ import annotations

from dataclasses import replace
from typing import Optional

from .cases import CaseError
from .mailer import MailSettings

MAIL_MODES = {"dryrun": "只存預覽，不寄出", "test": "測試：只寄到測試信箱", "live": "正式寄出"}


def get(conn, key: str, tenant_id: int = 0, default: Optional[str] = None) -> Optional[str]:
    r = conn.execute("SELECT value FROM app_settings WHERE tenant_id=? AND key=?", (tenant_id, key)).fetchone()
    return default if r is None or r["value"] is None else r["value"]


def put(conn, key: str, value: Optional[str], actor: str, tenant_id: int = 0) -> None:
    conn.execute("INSERT INTO app_settings (tenant_id, key, value, updated_by, updated_at) VALUES (?,?,?,?,datetime('now'))"
                 " ON CONFLICT(tenant_id, key) DO UPDATE SET value=excluded.value, updated_by=excluded.updated_by,"
                 " updated_at=excluded.updated_at", (tenant_id, key, value, actor))
    conn.commit()


def updated(conn, key: str, tenant_id: int = 0) -> Optional[dict]:
    r = conn.execute("SELECT updated_by, updated_at FROM app_settings WHERE tenant_id=? AND key=?",
                     (tenant_id, key)).fetchone()
    return dict(r) if r else None


def mail_settings(conn) -> MailSettings:
    """環境變數的寄信設定，寄信模式以畫面設定為準（有設定的話）。"""
    base = MailSettings.from_env()
    mode = get(conn, "mail_mode")
    return replace(base, mode=mode) if mode in MAIL_MODES else base


def set_mail_mode(conn, mode: str, actor: str) -> None:
    if mode not in MAIL_MODES:
        raise CaseError(f"寄信模式不合法：{mode}")
    replace(MailSettings.from_env(), mode=mode).check()     # 缺 SMTP 或測試信箱會直接擋下
    put(conn, "mail_mode", mode, actor)


def mailbox_for(conn, tenant_id: int, secret_value):
    """回傳（Mailbox 或 None, 說明）。Secrets 有帳密才可能啟用；畫面可關閉或改資料夾、天數。"""
    from .mail_fetch import Mailbox
    box = Mailbox.from_secret(secret_value)
    if box is None:
        return None, "Secrets 尚未設定這家公司的信箱帳號與應用程式密碼"
    if get(conn, "mailbox_on", tenant_id, "1") != "1":
        return None, "已在管理後台關閉收信"
    folder = get(conn, "mailbox_folder", tenant_id) or box.folder
    days = int(get(conn, "mailbox_days", tenant_id) or box.days)
    return replace(box, folder=folder, days=days), ""


def set_mailbox(conn, tenant_id: int, on: bool, folder: str, days: int, minutes: int, actor: str) -> None:
    folder = (folder or "").strip() or "INBOX"
    if len(folder) > 100 or any(ch in folder for ch in '\r\n"'):
        raise CaseError("資料夾名稱不合法")
    if not 1 <= int(days) <= 60:
        raise CaseError("往回收信天數要在 1～60 天")
    if int(minutes) and not 15 <= int(minutes) <= 1440:
        raise CaseError("自動收信間隔要在 15～1440 分鐘，或填 0 關閉")
    put(conn, "mailbox_on", "1" if on else "0", actor, tenant_id)
    put(conn, "mailbox_folder", folder, actor, tenant_id)
    put(conn, "mailbox_days", str(int(days)), actor, tenant_id)
    put(conn, "mailbox_auto_minutes", str(int(minutes)), actor, tenant_id)


def auto_fetch_minutes(conn, tenant_id: int, secret_default) -> Optional[str]:
    return get(conn, "mailbox_auto_minutes", tenant_id) or secret_default
