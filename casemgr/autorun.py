"""自動執行：雲端沒有排程，改成「有人打開工作區時順便做」。預設關閉，在 Secrets 開啟：

- AUTO_REMINDERS=1：每家公司每個工作日第一次有人打開工作區時，寄出當天的到期提醒（同 npm run reminders）。
  當天已執行過就不再執行；寄信模式依 MAIL_MODE，上班時間與每日上限照樣生效（延後的隔天會再寄）。
- AUTO_FETCH_MINUTES=30：距離上次收信超過這麼多分鐘，就自動從公司信箱收新信（需設定 [mailboxes.<代碼>]）。
兩個人同時打開也不會重複寄或重複匯入：寄信有去重鍵、收信有來源去重。

另外一律開啟（不需設定）：
- 資料隔離檢查（A5-10）：每天第一次有人打開工作區時，在記憶體副本上檢查企業資料邊界並記錄結果；
  正式資料不變、不顯示給員工，未通過時在後台列為異常。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from .cases import log_event

REMINDER_MARK = "自動到期提醒"


def _flag(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def reminders_due(conn, tenant_id: int, today: date) -> bool:
    return conn.execute("SELECT 1 FROM events WHERE tenant_id=? AND kind=? AND json_extract(detail,'$.day')=?",
                        (tenant_id, REMINDER_MARK, today.isoformat())).fetchone() is None


def run_reminders(conn, cfg, settings, tenant_id: int, today: date, enabled) -> Optional[str]:
    """回傳給畫面的一句結果；沒執行回傳 None。"""
    from .reminders import send_daily
    from .reminders import is_workday
    if not _flag(enabled) or not is_workday(today, cfg) or not reminders_due(conn, tenant_id, today):
        return None
    # 先記號再寄：兩個人同時打開時，第二個人看到記號就不重跑（寄信本身另有去重）
    log_event(conn, tenant_id, None, REMINDER_MARK, "自動執行", day=today.isoformat())
    conn.commit()
    r = send_daily(conn, cfg, settings, tenant_id, today, actor="自動執行")
    results = r.get("results", [])
    if not results:
        return None
    return "已自動寄出今日到期提醒：" + "；".join(f"{x['to']} {x['status']}" for x in results)


def fetch_due(conn, tenant_id: int, minutes: int, now: Optional[datetime] = None) -> bool:
    from .mail_fetch import EVENT_KIND
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    row = conn.execute("SELECT at FROM events WHERE tenant_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                       (tenant_id, EVENT_KIND)).fetchone()
    if row is None:
        return True
    return datetime.strptime(row["at"], "%Y-%m-%d %H:%M:%S") <= now - timedelta(minutes=minutes)


def run_fetch(conn, cfg, tenant_id: int, mailbox, minutes, today: date, now: Optional[datetime] = None,
              connect=None) -> Optional[str]:
    from . import mail_fetch as MF
    try:
        minutes = int(minutes or 0)
    except ValueError:
        return None
    if mailbox is None or minutes <= 0 or not fetch_due(conn, tenant_id, minutes, now):
        return None
    kw = {"connect": connect} if connect else {}
    r = MF.fetch_new(conn, cfg, tenant_id, mailbox, "自動收信", today, **kw)
    if r["錯誤"]:
        # 失敗也留紀錄，避免每次開頁都重試卡住畫面；下一個間隔再試
        log_event(conn, tenant_id, None, MF.EVENT_KIND, "自動收信", mailbox=f"{mailbox.user}/{mailbox.folder}",
                  error=r["錯誤"], count=0)
        conn.commit()
        return "自動收信失敗：" + r["錯誤"]
    return f"已自動收信，新信 {r['收到']} 封。" if r["收到"] else None


ISOLATION = "資料隔離"


def isolation_due(conn, now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(timezone.utc)
    r = conn.execute("SELECT at FROM service_checks WHERE service=? AND tenant_id=0 ORDER BY id DESC LIMIT 1",
                     (ISOLATION,)).fetchone()
    return r is None or r["at"][:10] < now.strftime("%Y-%m-%d")


def run_isolation(conn, now: Optional[datetime] = None) -> Optional[bool]:
    """每天自動做一次資料隔離檢查；回傳是否通過，當天已做過回傳 None。結果寫入服務檢查，未通過自動開異常。"""
    from .admin_ops import record_check
    from .platform_policy import isolation_audit
    if not isolation_due(conn, now):
        return None
    try:
        rows = isolation_audit(conn)
        bad = [r["檢查"] for r in rows if r["結果"] != "通過"]
        ok, detail = not bad, (f"自動檢查 {len(rows)} 項全部通過" if not bad else "自動檢查未通過：" + "、".join(bad))
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"自動檢查失敗：{type(e).__name__}"
    now = now or datetime.now(timezone.utc)
    record_check(conn, ISOLATION, ok, detail, "自動執行", at=now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    return ok
