"""AI 使用上限：每人每小時最多 AI_HOURLY_LIMIT 次（預設 30，與 Apps Script 版相同），避免金鑰額度被一個人用完。
每按一次 AI 按鈕算一次（擷取一次跑多份來源也只算一次）。"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from .cases import CaseError, log_event

EVENT_KIND = "AI使用"


def limit() -> int:
    try:
        return int(os.environ.get("AI_HOURLY_LIMIT", "30") or 0)
    except ValueError:
        return 30


def used(conn, tenant_id: int, actor: str, now: Optional[datetime] = None) -> int:
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    since = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute("SELECT COUNT(*) FROM events WHERE tenant_id=? AND kind=? AND actor=? AND at>=?",
                        (tenant_id, EVENT_KIND, actor, since)).fetchone()[0]


def take(conn, tenant_id: int, actor: str, feature: str, now: Optional[datetime] = None) -> None:
    """用掉一次額度；超過上限丟 CaseError。"""
    n = limit()
    if n and used(conn, tenant_id, actor, now) >= n:
        raise CaseError(f"AI 每人每小時最多使用 {n} 次，請稍後再試")
    log_event(conn, tenant_id, None, EVENT_KIND, actor, feature=feature)
    conn.commit()
