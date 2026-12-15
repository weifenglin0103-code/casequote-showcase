"""帳號密碼登入。

- 只有試用公司人員名單中的在職人員可以註冊；註冊後由系統管理者開通才能登入。
- 公開註冊預設關閉：只有環境變數或 Secrets 的 CASEMGR_REGISTRATION 為 "open" 才開放（見 registration_enabled）。
- 職務一律以人員名單為準，註冊時不能自選；核准角色只認登入後的身分，不認來信或畫面宣稱的身分。
- 密碼以 PBKDF2-SHA256 加鹽雜湊保存，不存明碼。
- 同一帳號連續輸錯 MAX_FAILS 次，暫停登入 LOCK_MINUTES 分鐘。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from collections.abc import Mapping
from typing import Optional

from .cases import CaseError, log_event

_ALGO = "pbkdf2_sha256"
_ITER = 600_000
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 128
USERNAME_RE = re.compile(r"[a-z0-9_.-]{3,32}")
MAX_FAILS = 5            # 連續輸錯幾次就暫停登入
LOCK_MINUTES = 15

PENDING = "待開通"
ACTIVE = "啟用"
ADMIN_NAME = "系統管理者"
_ADMIN_KEY = "#admin"    # 含 # 字號，不會和一般帳號重複

BAD_LOGIN = "帳號或密碼錯誤"
LOCKED_OUT = f"連續輸錯次數過多，請 {LOCK_MINUTES} 分鐘後再試。"
NOT_APPROVED = "帳號尚未開通，請等系統管理者核可。"
REGISTRATION_CLOSED = "目前未開放自行申請帳號，請聯絡千早數位管理者建立帳號"
# 申請成功與「名單沒有此人、此人已有帳號、帳號已被使用」都回這一句，避免從回應探測名單或帳號
REGISTER_ACK = "申請已收到。管理者確認後會開通，開通後即可登入"
ATTEMPT_KEEP_HOURS = 24  # login_attempts 只保留這麼久，避免資料表無限成長


def registration_enabled(setting: object) -> bool:
    """註冊開關：只有 "open"（容忍大小寫與前後空白）才開放；未設定或其他值一律視為關閉。"""
    return isinstance(setting, str) and setting.strip().lower() == "open"


# ---------- 密碼 ----------

def hash_password(password: str, *, iterations: Optional[int] = None) -> str:
    it = iterations or _ITER
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), it).hex()
    return f"{_ALGO}${it}${salt}${h}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    if not stored or not password or len(password) > MAX_PASSWORD_LEN:
        return False
    try:
        algo, it, salt, h = stored.split("$")
        if algo != _ALGO:
            return False
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(it)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc, h)


def normalize_username(username: str) -> str:
    return (username or "").strip().lower()


def check_new_password(username: str, password: str) -> None:
    if not MIN_PASSWORD_LEN <= len(password or "") <= MAX_PASSWORD_LEN:
        raise CaseError(f"密碼長度需為 {MIN_PASSWORD_LEN} 到 {MAX_PASSWORD_LEN} 個字元")
    if not password.strip():
        raise CaseError("密碼不能全是空白")
    if password.lower() == normalize_username(username):
        raise CaseError("密碼不能和帳號相同")


# ---------- 輸錯鎖定 ----------

def recent_failures(conn: sqlite3.Connection, key: str) -> int:
    """最近 LOCK_MINUTES 分鐘內、上次登入成功之後的連續失敗次數。"""
    rows = conn.execute("SELECT ok FROM login_attempts WHERE username=? AND at >= datetime('now', ?) ORDER BY id DESC",
                        (key, f"-{LOCK_MINUTES} minutes")).fetchall()
    n = 0
    for r in rows:
        if r["ok"]:
            break
        n += 1
    return n


def is_locked(conn: sqlite3.Connection, username: str) -> bool:
    return recent_failures(conn, normalize_username(username)) >= MAX_FAILS


def _record_attempt(conn: sqlite3.Connection, key: str, ok: bool) -> None:
    # 順手清掉過期紀錄（鎖定只看最近 LOCK_MINUTES 分鐘，保留 24 小時已綽綽有餘）
    conn.execute("DELETE FROM login_attempts WHERE at < datetime('now', ?)", (f"-{ATTEMPT_KEEP_HOURS} hours",))
    conn.execute("INSERT INTO login_attempts (username, ok) VALUES (?,?)", (key, int(ok)))


# ---------- 註冊與開通 ----------

def register(conn: sqlite3.Connection, tenant_id: int, name: str, username: str, password: str,
             open_registration: bool = False) -> str:
    """名單上的在職人員申請帳號，狀態為待開通。回傳要顯示給申請人的訊息（一律 REGISTER_ACK）。

    open_registration 預設 False（關閉）；呼叫端要明確傳入由 registration_enabled() 判斷的結果。
    只與申請人自己輸入有關的錯誤（格式、密碼）照舊丟 CaseError；
    名單無此人、此人已有帳號、帳號已被使用這三種情況不寫入任何資料，且回傳同一句，不洩漏名單與帳號狀態。
    """
    if open_registration is not True:
        raise CaseError(REGISTRATION_CLOSED)
    username = normalize_username(username)
    if not USERNAME_RE.fullmatch(username):
        raise CaseError("帳號需為 3 到 32 個字元，只能用英文字母、數字、底線、點或減號")
    check_new_password(username, password)
    password_hash = hash_password(password)    # 所有情況都先算雜湊，回應時間不洩漏名單狀態
    row = conn.execute("SELECT id, username FROM staff WHERE tenant_id=? AND name=? AND active=1",
                       (tenant_id, name)).fetchone()
    if row is None or row["username"]:
        return REGISTER_ACK
    try:
        cur = conn.execute(
            "UPDATE staff SET username=?, password_hash=?, account_status=?, account_requested_at=datetime('now')"
            " WHERE id=? AND username IS NULL", (username, password_hash, PENDING, row["id"]))
    except sqlite3.IntegrityError:
        conn.rollback()
        return REGISTER_ACK
    if cur.rowcount != 1:
        conn.rollback()
        return REGISTER_ACK
    log_event(conn, tenant_id, None, "申請帳號", name, username=username)
    conn.commit()
    return REGISTER_ACK


def list_accounts(conn: sqlite3.Connection, status: Optional[str] = None) -> list[dict]:
    sql = ("SELECT s.id AS staff_id, t.code AS tenant_code, t.name AS tenant_name, s.name, s.role, s.active,"
           " s.username, s.account_status AS status, s.account_requested_at AS requested_at"
           " FROM staff s JOIN tenants t ON t.id=s.tenant_id WHERE s.username IS NOT NULL")
    args: tuple = ()
    if status:
        sql += " AND s.account_status=?"
        args = (status,)
    return [dict(r) for r in conn.execute(sql + " ORDER BY t.id, s.id", args)]


def _account(conn: sqlite3.Connection, staff_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM staff WHERE id=? AND username IS NOT NULL", (staff_id,)).fetchone()
    if row is None:
        raise CaseError("找不到這個帳號，可能已被處理，請重新整理")
    return row


def approve_account(conn: sqlite3.Connection, staff_id: int, username: str, actor: str = ADMIN_NAME) -> None:
    """開通待開通的帳號。username 用來確認開通的是畫面上看到的那一筆申請。"""
    row = _account(conn, staff_id)
    if not row["active"]:
        raise CaseError("此人員已不在人員名單上，不能開通")
    from .platform_policy import check_seat
    check_seat(conn, row["tenant_id"])          # 超過授權席次不能開通（A5-04）
    cur = conn.execute("UPDATE staff SET account_status=? WHERE id=? AND username=? AND account_status=?",
                       (ACTIVE, staff_id, normalize_username(username), PENDING))
    if cur.rowcount != 1:
        conn.rollback()
        raise CaseError("這筆申請已變更，請重新整理後再確認")
    log_event(conn, row["tenant_id"], None, "開通帳號", actor, staff=row["name"], username=row["username"])
    conn.commit()


def remove_account(conn: sqlite3.Connection, staff_id: int, actor: str = ADMIN_NAME) -> None:
    """拒絕申請或停用帳號。清除後該人員可以重新註冊（忘記密碼也用這個方式）。"""
    row = _account(conn, staff_id)
    kind = "拒絕帳號申請" if row["account_status"] == PENDING else "停用帳號"
    conn.execute("UPDATE staff SET username=NULL, password_hash=NULL, account_status=NULL, account_requested_at=NULL,"
                 " invite_hash=NULL, invite_expires_at=NULL WHERE id=?", (staff_id,))
    log_event(conn, row["tenant_id"], None, kind, actor, staff=row["name"], username=row["username"])
    conn.commit()


# ---------- 登入 ----------

def _session_user(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "tenant_id": row["tenant_id"], "name": row["name"], "role": row["role"],
            "username": row["username"], "stamp": row["password_hash"]}


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> dict:
    """成功回傳登入身分；失敗丟出 CaseError。帳號不存在與密碼錯誤回同一句訊息。"""
    key = normalize_username(username)
    if not key or not password:
        raise CaseError("請輸入帳號和密碼")
    if not USERNAME_RE.fullmatch(key):
        raise CaseError(BAD_LOGIN)   # 格式不符：不查庫、不記失敗、不算雜湊（也讓 "#admin" 無法經此鎖住管理者）
    if len(password) > MAX_PASSWORD_LEN:
        # 超長密碼：不查庫、不記失敗、不算雜湊。帳號存在與否都走這條，回應時間與訊息一致；
        # 放在鎖定判斷之前，所以也無法被用來替他人帳號累積失敗次數。
        raise CaseError(BAD_LOGIN)
    if is_locked(conn, key):
        raise CaseError(LOCKED_OUT)
    row = conn.execute("SELECT * FROM staff WHERE username=? AND active=1", (key,)).fetchone()
    if row is None:
        hash_password(password[:MAX_PASSWORD_LEN])   # 花費相近的時間，避免從反應快慢猜出帳號是否存在
        ok = False
    else:
        ok = verify_password(password, row["password_hash"])
    _record_attempt(conn, key, ok)
    if not ok:
        if row is not None:
            log_event(conn, row["tenant_id"], None, "登入失敗", row["name"])
        conn.commit()
        raise CaseError(LOCKED_OUT if is_locked(conn, key) else BAD_LOGIN)
    if row["account_status"] != ACTIVE:
        conn.commit()
        raise CaseError(NOT_APPROVED)
    conn.commit()
    from .platform_policy import check_service
    check_service(conn, row["tenant_id"])       # 服務暫停或到期時不能登入，資料保留（A5-17）
    log_event(conn, row["tenant_id"], None, "登入成功", row["name"])
    conn.commit()
    return _session_user(row)


def current_user(conn: sqlite3.Connection, session_user: Optional[dict]) -> Optional[dict]:
    """每次操作前重新查核登入身分：離職、帳號停用或重新註冊後，舊的登入立即失效；職務以名單現況為準。"""
    if not session_user:
        return None
    row = conn.execute("SELECT * FROM staff WHERE id=? AND active=1 AND account_status=?",
                       (session_user.get("id"), ACTIVE)).fetchone()
    if row is None or row["password_hash"] != session_user.get("stamp"):
        return None
    from .platform_policy import plan
    if plan(conn, row["tenant_id"])["狀態"] != "服務中":
        return None
    return _session_user(row)


# ---------- 系統管理者與雲端部署 ----------

def verify_admin(conn: sqlite3.Connection, password: str, admin_hash: Optional[str]) -> bool:
    """系統管理者（開通帳號、備份、上傳設定檔）。雜湊放在環境變數或 secrets 的 CASEMGR_ADMIN_PASSWORD_HASH。
    鎖定次數不分試用公司，全系統共用。"""
    if recent_failures(conn, _ADMIN_KEY) >= MAX_FAILS:
        raise CaseError(LOCKED_OUT)
    ok = verify_password(password, admin_hash)
    _record_attempt(conn, _ADMIN_KEY, ok)
    conn.commit()
    return ok


def apply_account_hashes(conn: sqlite3.Connection, accounts: Mapping) -> int:
    """雲端部署用：從 Streamlit secrets 的 [accounts] 建立已開通帳號。
    鍵為「試用公司代碼.姓名」，值含 username 與 password_hash；只接受雜湊，不接受明碼。回傳套用筆數。"""
    n = 0
    for key, value in (accounts or {}).items():
        code, _, name = str(key).partition(".")
        if not name or not isinstance(value, Mapping):
            continue
        username = normalize_username(str(value.get("username", "")))
        password_hash = str(value.get("password_hash", ""))
        if not USERNAME_RE.fullmatch(username) or not password_hash.startswith(_ALGO + "$"):
            continue
        try:
            n += conn.execute(
                "UPDATE staff SET username=?, password_hash=?, account_status=?"
                " WHERE name=? AND tenant_id=(SELECT id FROM tenants WHERE code=?)",
                (username, password_hash, ACTIVE, name, code)).rowcount
        except sqlite3.IntegrityError:
            continue     # 帳號名稱和別人重複，略過這一筆
    conn.commit()
    return n
