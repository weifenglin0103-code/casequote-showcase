"""示範帳號一次開通：用名單 email 前段當帳號、不覆蓋既有帳號、開通後可登入。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import demo_accounts as M  # noqa: E402
from casemgr import auth as A  # noqa: E402
from casemgr import cases as C  # noqa: E402
from casemgr.config import load_config  # noqa: E402
from casemgr.db import connect  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "config"


def test_demo_accounts_login_and_no_overwrite():
    cfg = load_config(FIX)
    conn = connect(":memory:")
    C.seed_tenants(conn, cfg)
    rows = M.plan(conn, cfg)
    assert rows and all(r["username"] == M.demo_username(r["username"] + "@x") for r in rows)
    assert M.create(conn, rows, "demo-pass-2026") == len(rows)
    first = rows[0]
    assert A.authenticate(conn, first["username"], "demo-pass-2026")["name"] == first["name"]
    assert M.create(conn, M.plan(conn, cfg), "another-pass-99") == 0      # 已有帳號不覆蓋
    assert A.authenticate(conn, first["username"], "demo-pass-2026")["name"] == first["name"]
