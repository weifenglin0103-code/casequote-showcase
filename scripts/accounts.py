"""帳號管理（在主機上執行）。

用法：
  python scripts/accounts.py list                    列出所有帳號與待開通申請
  python scripts/accounts.py approve <帳號>          開通申請（開通前請向本人確認）
  python scripts/accounts.py remove <帳號>           拒絕申請或停用帳號（之後可重新註冊）
  python scripts/accounts.py hash                    只印出密碼雜湊（貼到 CASEMGR_ADMIN_PASSWORD_HASH
                                                     或 Streamlit secrets 的 [accounts]，不碰資料庫）
資料庫位置可用 --db 指定，預設讀環境變數 CASEMGR_DB，否則 data/casemgr.db。
密碼以隱藏輸入方式讀取，不會留在命令列紀錄中。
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


def print_hash() -> int:
    password = getpass.getpass("密碼：")
    if password != getpass.getpass("再輸入一次："):
        print("兩次輸入不一致")
        return 1
    try:
        A.check_new_password("", password)
    except C.CaseError as e:
        print(e)
        return 1
    print(A.hash_password(password))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["list", "approve", "remove", "hash"])
    parser.add_argument("username", nargs="?")
    parser.add_argument("--db", default=os.environ.get("CASEMGR_DB", "data/casemgr.db"))
    args = parser.parse_args(argv)
    if args.command == "hash":
        return print_hash()
    if args.command in ("approve", "remove") and not args.username:
        parser.error(f"{args.command} 需要指定帳號")
    conn = connect(args.db)
    C.seed_tenants(conn, load_config())
    accounts = A.list_accounts(conn)
    if args.command == "list":
        if not accounts:
            print("目前沒有帳號或申請")
        for a in accounts:
            note = "" if a["active"] else "（已離職，不能登入）"
            print(f"{a['status']}\t{a['username']}\t{a['tenant_code']}\t{a['name']}\t{a['role']}{note}")
        return 0
    wanted = A.normalize_username(args.username)
    match = next((a for a in accounts if a["username"] == wanted), None)
    if match is None:
        print(f"找不到帳號：{args.username}")
        return 1
    try:
        if args.command == "approve":
            A.approve_account(conn, match["staff_id"], wanted, "accounts.py")
            print(f"已開通 {wanted}（{match['tenant_code']}／{match['name']}／{match['role']}）")
        else:
            A.remove_account(conn, match["staff_id"], "accounts.py")
            print(f"已移除 {wanted}")
    except C.CaseError as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
