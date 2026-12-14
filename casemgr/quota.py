"""每家公司每月的素材匯入額度（上傳 .eml／.txt、zip 內的檔案、公司信箱收信都算；畫面手動登錄不算）。

用量直接從來源資料表計算（本月、由匯入產生的來源），所以不會有計數跑掉需要重算的問題；
管理後台的「重新計算」只是重新讀一次用量。額度：管理後台設定 > Secrets 的 IMPORT_MONTHLY_LIMIT > 預設 500。
"""
from __future__ import annotations

import os
from datetime import date
from typing import Optional

from . import app_settings as AS
from .cases import CaseError

DEFAULT_LIMIT = 500


def limit(conn, tenant_id: int) -> int:
    v = AS.get(conn, "import_quota", tenant_id) or os.environ.get("IMPORT_MONTHLY_LIMIT")
    try:
        return max(0, int(v)) if v not in (None, "") else DEFAULT_LIMIT
    except ValueError:
        return DEFAULT_LIMIT


def used(conn, tenant_id: int, today: Optional[date] = None) -> int:
    month = (today or date.today()).strftime("%Y-%m")
    return conn.execute("SELECT COUNT(*) FROM sources WHERE tenant_id=? AND imported_by IS NOT NULL"
                        " AND substr(created_at,1,7)=?", (tenant_id, month)).fetchone()[0]


def remaining(conn, tenant_id: int, today: Optional[date] = None) -> int:
    return max(0, limit(conn, tenant_id) - used(conn, tenant_id, today))


def check(conn, tenant_id: int, today: Optional[date] = None) -> None:
    if remaining(conn, tenant_id, today) <= 0:
        raise CaseError(f"本月素材匯入已達額度 {limit(conn, tenant_id)} 份，請聯絡系統管理者調整")


def set_limit(conn, tenant_id: int, value: int, actor: str) -> None:
    if not 0 <= int(value) <= 100000:
        raise CaseError("額度要在 0～100000")
    AS.put(conn, "import_quota", str(int(value)), actor, tenant_id)
