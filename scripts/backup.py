"""備份或還原資料庫與設定。

備份：python scripts/backup.py backup [資料庫路徑]          → data/backups/backup-時間.zip
還原：python scripts/backup.py restore <備份檔.zip> [資料庫路徑]
還原前會自動把目前狀態另存到 data/backups/before-restore-時間.zip。請先關閉 streamlit 再還原。
"""
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from casemgr.backup import make_backup, restore_backup  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("backup", "restore"):
        print(__doc__)
        return 2
    default_db = os.environ.get("CASEMGR_DB", "data/casemgr.db")
    if sys.argv[1] == "backup":
        db = sys.argv[2] if len(sys.argv) > 2 else default_db
        out = Path("data/backups") / f"backup-{datetime.now():%Y%m%d-%H%M%S}.zip"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(make_backup(db))
        print(f"已備份：{out}")
        return 0
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    db = sys.argv[3] if len(sys.argv) > 3 else default_db
    safety = restore_backup(Path(sys.argv[2]).read_bytes(), db)
    print(f"已還原。還原前的狀態另存於：{safety}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
