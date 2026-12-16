"""雙重驗證（TOTP，RFC 6238）：Google Authenticator、Microsoft Authenticator 等驗證器 App 通用。

設計：
- 每位員工的驗證金鑰不直接存進資料庫，而是由伺服器金鑰（Secrets 的 CASEMGR_TOTP_KEY）加上資料庫裡的隨機值推導，
  資料庫或備份外洩時拿不到驗證碼。更換 CASEMGR_TOTP_KEY 會讓所有人需要重新設定。
- 驗證碼允許前後 30 秒誤差；同一組驗證碼只能用一次（記錄最後使用的時間格），防止被側錄重放。
- 啟用時產生 8 組一次性備用碼（只存雜湊），手機遺失時可用；用完一組少一組。
- 連續輸錯 5 次暫停 15 分鐘（與密碼共用鎖定機制）。
- 公司可要求特定職務必須啟用（預設不強制，建議總經理在「管理中心 → 個資與安全」勾選業務主管與總經理）；主管與總經理可替員工重設，皆留紀錄。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from typing import Optional
from urllib.parse import quote

from . import app_settings as AS
from . import auth as A
from .cases import CaseError, log_event

ISSUER = "業務案件系統"
STEP = 30
DIGITS = 6
POLICY_KEY = "security_2fa"
DEFAULT_ROLES: list[str] = []          # 預設不強制，避免上線當下所有主管被迫設定
RESETTERS = ("業務主管", "總經理")
_DEV_KEY = "dev-only-totp-key-set-CASEMGR_TOTP_KEY-in-secrets"


def server_key() -> bytes:
    k = os.environ.get("CASEMGR_TOTP_KEY")
    if not k:
        try:
            from .runtime import secret
            k = secret("CASEMGR_TOTP_KEY")
        except Exception:
            k = None
    return (k or _DEV_KEY).encode()


def using_dev_key() -> bool:
    return server_key() == _DEV_KEY.encode()


def _secret(staff_id: int, nonce: str) -> bytes:
    return hmac.new(server_key(), f"totp|{staff_id}|{nonce}".encode(), hashlib.sha256).digest()[:20]


def b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip("=")


def code_at(raw: bytes, step: int) -> str:
    h = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS).zfill(DIGITS)


def _match(raw: bytes, code: str, last_step: Optional[int], now: Optional[float]) -> Optional[int]:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    cur = int((time.time() if now is None else now) // STEP)
    for s in (cur - 1, cur, cur + 1):
        if last_step is not None and s <= last_step:
            continue                                    # 已用過的驗證碼不能再用
        if hmac.compare_digest(code_at(raw, s), code):
            return s
    return None


def uri(raw: bytes, account: str) -> str:
    return (f"otpauth://totp/{quote(ISSUER)}:{quote(account)}?secret={b32(raw)}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def qr_svg(text: str) -> Optional[str]:
    try:
        import segno
    except ImportError:
        return None
    import io
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#14213D")
    return buf.getvalue().decode()


# ---------- 公司政策 ----------
def policy(conn, tenant_id: int) -> dict:
    raw = AS.get(conn, POLICY_KEY, tenant_id)
    p = {"required_roles": list(DEFAULT_ROLES)}
    if raw:
        try:
            p.update(json.loads(raw))
        except ValueError:
            pass
    return p


def set_policy(conn, tenant_id: int, roles: list[str], actor: str) -> None:
    AS.put(conn, POLICY_KEY, json.dumps({"required_roles": list(roles)}, ensure_ascii=False), actor, tenant_id)
    log_event(conn, tenant_id, None, "雙重驗證政策變更", actor, required_roles=list(roles))
    conn.commit()


def _row(conn, staff_id: int):
    r = conn.execute("SELECT * FROM staff WHERE id=?", (staff_id,)).fetchone()
    if r is None:
        raise CaseError("找不到這位員工")
    return r


def enabled(conn, staff_id: int) -> bool:
    return bool(_row(conn, staff_id)["totp_nonce"])


def required(conn, user: dict) -> bool:
    return user.get("role") in policy(conn, user["tenant_id"])["required_roles"]


# ---------- 啟用 ----------
def begin(conn, staff_id: int) -> tuple[bytes, str]:
    """產生待確認的金鑰（掃描 QR code 後輸入一次驗證碼才生效）。回傳 (金鑰, otpauth 網址)。"""
    r = _row(conn, staff_id)
    nonce = r["totp_pending"] or secrets.token_hex(16)
    if not r["totp_pending"]:
        conn.execute("UPDATE staff SET totp_pending=? WHERE id=?", (nonce, staff_id))
        conn.commit()
    raw = _secret(staff_id, nonce)
    return raw, uri(raw, r["username"] or r["name"])


def _hash_code(staff_id: int, code: str) -> str:
    return hashlib.sha256(f"{staff_id}|{code.replace('-', '').upper()}".encode()).hexdigest()


def _revoke_others(conn, staff_id: int, keep_token: Optional[str]) -> int:
    """登出這個人其他裝置的保持登入與分頁憑證（只留目前這個分頁），避免舊的登入繞過雙重驗證。"""
    from . import remember as R
    keep = R._h(keep_token) if keep_token else ""
    return conn.execute("DELETE FROM login_sessions WHERE staff_id=? AND token_hash!=?", (staff_id, keep)).rowcount


def confirm(conn, staff_id: int, code: str, now: Optional[float] = None, keep_token: Optional[str] = None) -> list[str]:
    """輸入驗證碼確認啟用；回傳 8 組備用碼（只顯示這一次）。其他裝置的登入同時失效。"""
    r = _row(conn, staff_id)
    if not r["totp_pending"]:
        raise CaseError("請先產生 QR code")
    step = _match(_secret(staff_id, r["totp_pending"]), code, None, now)
    if step is None:
        raise CaseError("驗證碼不正確，請確認手機時間正確後再試")
    codes = [f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}" for _ in range(8)]
    conn.execute("UPDATE staff SET totp_nonce=totp_pending, totp_pending=NULL, totp_last_step=?, totp_recovery=?, "
                 "totp_enabled_at=datetime('now') WHERE id=?",
                 (step, json.dumps([_hash_code(staff_id, c) for c in codes]), staff_id))
    n = _revoke_others(conn, staff_id, keep_token)
    log_event(conn, r["tenant_id"], None, "啟用雙重驗證", r["name"], other_sessions_revoked=n)
    conn.commit()
    return codes


# ---------- 登入驗證 ----------
def verify(conn, staff_id: int, code: str, now: Optional[float] = None) -> str:
    """登入第二步。成功回傳 'totp' 或 'recovery'；失敗丟 CaseError。"""
    r = _row(conn, staff_id)
    key = f"2fa:{staff_id}"
    if A.recent_failures(conn, key) >= A.MAX_FAILS:
        raise CaseError(A.LOCKED_OUT)
    if not r["totp_nonce"]:
        return "none"
    step = _match(_secret(staff_id, r["totp_nonce"]), code, r["totp_last_step"], now)
    how = None
    if step is not None:
        conn.execute("UPDATE staff SET totp_last_step=? WHERE id=? AND (totp_last_step IS NULL OR totp_last_step<?)",
                     (step, staff_id, step))
        how = "totp"
    else:
        rec = json.loads(r["totp_recovery"] or "[]")
        h = _hash_code(staff_id, (code or "").strip())
        if h in rec:
            rec.remove(h)
            conn.execute("UPDATE staff SET totp_recovery=? WHERE id=?", (json.dumps(rec), staff_id))
            how = "recovery"
    A._record_attempt(conn, key, how is not None)
    if how is None:
        log_event(conn, r["tenant_id"], None, "雙重驗證失敗", r["name"])
        conn.commit()
        raise CaseError(A.LOCKED_OUT if A.recent_failures(conn, key) >= A.MAX_FAILS else "驗證碼不正確")
    if how == "recovery":
        log_event(conn, r["tenant_id"], None, "使用備用碼登入", r["name"], remaining=len(json.loads(
            conn.execute("SELECT totp_recovery FROM staff WHERE id=?", (staff_id,)).fetchone()[0])))
    conn.commit()
    return how


def recovery_left(conn, staff_id: int) -> int:
    return len(json.loads(_row(conn, staff_id)["totp_recovery"] or "[]"))


# ---------- 停用與重設 ----------
def disable(conn, staff_id: int, code: str, now: Optional[float] = None) -> None:
    """本人停用：需輸入目前的驗證碼；公司要求此職務必須啟用時不能停用。"""
    r = _row(conn, staff_id)
    if r["role"] in policy(conn, r["tenant_id"])["required_roles"]:
        raise CaseError(f"公司要求「{r['role']}」必須啟用雙重驗證，不能停用；換手機請請主管重設")
    verify(conn, staff_id, code, now)
    _clear(conn, staff_id)
    log_event(conn, r["tenant_id"], None, "停用雙重驗證", r["name"])
    conn.commit()


def reset(conn, tenant_id: int, staff_id: int, actor: dict) -> None:
    """手機遺失或換手機：由同公司的業務主管或總經理重設；本人下次登入需重新設定。"""
    r = _row(conn, staff_id)
    if r["tenant_id"] != tenant_id or actor.get("tenant_id") != tenant_id:
        raise CaseError("只能重設本公司員工")
    if actor.get("role") not in RESETTERS:
        raise CaseError("只有業務主管或總經理可以重設雙重驗證")
    if actor.get("id") == staff_id:
        raise CaseError("不能重設自己的雙重驗證，請由另一位主管處理")
    _clear(conn, staff_id)
    n = _revoke_others(conn, staff_id, None)          # 手機遺失：連同所有裝置的登入一起失效
    log_event(conn, tenant_id, None, "重設雙重驗證", actor["name"], target=r["name"], sessions_revoked=n)
    conn.commit()


def _clear(conn, staff_id: int) -> None:
    conn.execute("UPDATE staff SET totp_nonce=NULL, totp_pending=NULL, totp_last_step=NULL, totp_recovery=NULL, "
                 "totp_enabled_at=NULL WHERE id=?", (staff_id,))
