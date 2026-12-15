"""測試／示範案件與正式業績分開（S4-04、M4-04、G4-01，前台第四輪）。

- 測試案件：案件頁手動標記（cases.is_test=1），或客戶名稱以「示範｜」「測試｜」開頭（示範資料、展示預演）。
- 經營指標（成交、有效報價、預估成交、個人業績、週報、預測）預設只算正式案件；
  畫面上的「納入測試／示範資料」切換打開時才一併計入，並在指標旁顯示明顯標籤。
- 清單（待辦、決策、核准）照常列出測試案件，但標上「測試」，避免誤當正式案件處理。

切換值放在 ContextVar：Streamlit 每次執行頁面都會依畫面切換重新設定；排程與腳本維持預設（排除）。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from .cases import CaseError, get_case, log_event

PREFIXES = ("示範｜", "測試｜")
LABEL = "測試"
_INCLUDE: ContextVar[bool] = ContextVar("casemgr_include_test", default=False)


def including() -> bool:
    return _INCLUDE.get()


def set_including(flag: bool) -> None:
    _INCLUDE.set(bool(flag))


@contextmanager
def include_test(flag: bool = True):
    tok = _INCLUDE.set(bool(flag))
    try:
        yield
    finally:
        _INCLUDE.reset(tok)


def real_sql(alias: str = "") -> str:
    """接在 WHERE 後面的條件；目前設定為納入測試資料時回傳空字串。"""
    if including():
        return ""
    p = f"{alias}." if alias else ""
    likes = " AND ".join(f"{p}company_name NOT LIKE '{x}%'" for x in PREFIXES)
    return f" AND COALESCE({p}is_test,0)=0 AND {likes}"


def is_test(case) -> bool:
    keys = case.keys() if hasattr(case, "keys") else ()
    flag = case["is_test"] if "is_test" in keys else 0
    name = case["company_name"] if "company_name" in keys else ""
    return bool(flag) or any((name or "").startswith(x) for x in PREFIXES)


def counts(conn, tenant_id: int) -> dict:
    """畫面提示用：本公司有幾件測試／示範案件被排除。"""
    p = " OR ".join(f"company_name LIKE '{x}%'" for x in PREFIXES)
    n = conn.execute(f"SELECT COUNT(*) FROM cases WHERE tenant_id=? AND (COALESCE(is_test,0)=1 OR {p})",
                     (tenant_id,)).fetchone()[0]
    return {"測試案件": n, "已納入": including()}


def scope_note(conn, tenant_id: int) -> str:
    """指標旁的口徑說明；沒有測試案件時回傳空字串。"""
    n = counts(conn, tenant_id)["測試案件"]
    if not n:
        return ""
    if including():
        return f"⚠ 含測試／示範資料 {n} 件（展示用，非正式業績）"
    return f"已排除測試／示範案件 {n} 件"


def mark(conn, tenant_id: int, case_id: int, flag: bool, actor: str, role: str, reason: str = "") -> None:
    """標記或取消測試案件：負責業務、業務主管、總經理可以操作；取消標記要寫原因（會回到正式業績）。"""
    c = get_case(conn, tenant_id, case_id)
    if role not in ("業務主管", "總經理") and actor != c["owner"]:
        raise CaseError("只有負責業務或主管可以標記測試案件")
    if not flag and not (reason or "").strip():
        raise CaseError("取消測試標記會讓案件計入正式業績，請寫明原因")
    conn.execute("UPDATE cases SET is_test=? WHERE id=?", (1 if flag else 0, case_id))
    log_event(conn, tenant_id, case_id, "標記測試案件" if flag else "取消測試標記", actor, reason=(reason or "").strip())
    conn.commit()
