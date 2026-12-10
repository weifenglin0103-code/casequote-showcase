"""一次開通所有試用公司人員的示範帳號（只給本機或內部示範用，正式環境請用 accounts.py 逐一開通）。

用法：
  python scripts/demo_accounts.py            # 輸入一組共用密碼（隱藏輸入），替名單上還沒有帳號的在職人員開通
  python scripts/demo_accounts.py --list     # 只列出每個人的帳號，不改資料
  npm run accounts:demo

帳號＝試用客戶設定.xlsx 人員名單 email 的 @ 前段（例：lin.yt），已有帳號的人不會被覆蓋。
資料庫位置可用 --db 指定，預設讀環境變數 CASEMGR_DB，否則 data/casemgr.db。
"""
import argparse
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from casemgr import auth as A  # noqa: E402
from casemgr import cases as C  # noqa: E402
from casemgr.config import load_config  # noqa: E402
from casemgr.db import connect  # noqa: E402


def demo_username(email: str) -> str:
    return A.normalize_username((email or "").split("@", 1)[0])


def plan(conn, cfg) -> list[dict]:
    """名單上每位在職人員對應的示範帳號與目前狀態。"""
    out = []
    for t in cfg.tenants:
        tid = conn.execute("SELECT id FROM tenants WHERE code=?", (t["code"],)).fetchone()
        if tid is None:
            continue
        for s in t.get("staff", []):
            row = conn.execute("SELECT id, username, account_status, active FROM staff WHERE tenant_id=? AND name=?",
                               (tid["id"], s["name"])).fetchone()
            if row is None or not row["active"]:
                continue
            out.append({"staff_id": row["id"], "company": t["name"], "name": s["name"], "role": s["role"],
                        "username": row["username"] or demo_username(s.get("email", "")),
                        "existing": bool(row["username"]), "status": row["account_status"] or ""})
    return out


def create(conn, rows: list[dict], password: str) -> int:
    A.check_new_password("", password)
    password_hash = A.hash_password(password)
    made = 0
    for r in rows:
        if r["existing"] or not A.USERNAME_RE.fullmatch(r["username"]):
            continue
        taken = conn.execute("SELECT 1 FROM staff WHERE username=?", (r["username"],)).fetchone()
        if taken:
            continue
        conn.execute("UPDATE staff SET username=?, password_hash=?, account_status=?, account_requested_at=datetime('now')"
                     " WHERE id=? AND username IS NULL", (r["username"], password_hash, A.ACTIVE, r["staff_id"]))
        made += 1
    conn.commit()
    return made


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="只列出帳號，不改資料")
    parser.add_argument("--db", default=os.environ.get("CASEMGR_DB", "data/casemgr.db"))
    args = parser.parse_args(argv)
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(args.db)
    cfg = load_config()
    C.seed_tenants(conn, cfg)
    rows = plan(conn, cfg)
    if not args.list:
        password = getpass.getpass("示範帳號共用密碼（至少 8 個字元）：")
        if password != getpass.getpass("再輸入一次："):
            print("兩次輸入不一致")
            return 1
        try:
            print(f"已開通 {create(conn, rows, password)} 個帳號")
        except C.CaseError as e:
            print(e)
            return 1
        rows = plan(conn, cfg)
    for r in rows:
        print(f"{r['company']}\t{r['role']}\t{r['name']}\t{r['username']}\t{r['status'] or '未開通'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
