"""每日到期提醒（給作業系統排程呼叫）。

用法：
  python scripts/daily_reminders.py                 # 依今天日期，替所有試用公司寄提醒
  python scripts/daily_reminders.py --date 2026-10-14   # 回放指定日期（示範用）
  npm run reminders

寄信模式依環境變數 MAIL_MODE（dryrun／test／live），與工作區相同；預設 dryrun 只產生 .eml 預覽。
排程範例：
  Windows 工作排程器：每天 09:05 執行  npm run reminders（起始位置設為專案資料夾）
  macOS／Linux cron：  5 9 * * 1-5  cd /path/to/case-quote-system && npm run reminders
"""
import argparse
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from casemgr import cases as C  # noqa: E402
from casemgr.config import load_config  # noqa: E402
from casemgr.db import connect  # noqa: E402
from casemgr.mailer import MailSettings  # noqa: E402
from casemgr.reminders import send_daily  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--date", help="基準日 YYYY-MM-DD，預設今天")
    parser.add_argument("--db", default=os.environ.get("CASEMGR_DB", "data/casemgr.db"))
    args = parser.parse_args(argv)
    today = date.fromisoformat(args.date) if args.date else date.today()
    conn = connect(args.db)
    cfg = load_config()
    C.seed_tenants(conn, cfg)
    settings = MailSettings.from_env()
    codes = [t["code"] for t in cfg.tenants]
    failed = 0
    for t in conn.execute("SELECT id, code, name FROM tenants ORDER BY id"):
        if t["code"] not in codes:
            continue
        try:
            r = send_daily(conn, cfg, settings, t["id"], today)
        except C.CaseError as e:
            failed += 1
            print(f"{t['name']}：失敗 {e}")
            continue
        if "skipped" in r:
            print(f"{t['name']}：略過（{r['skipped']}）")
        else:
            status = "、".join(f"{x['to']} {x['status']}" for x in r["results"]) or "沒有需要提醒的項目"
            print(f"{t['name']}：{r['items']} 件，{status}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
