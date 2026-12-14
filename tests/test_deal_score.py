from datetime import date

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import deal_score as S
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
D = date(2026, 10, 14)


def setup(stage="提案"):
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    cid = C.find_or_create_case(c, tid, "甲公司", "a@jia.example", date(2026, 10, 10), "x").case_id
    c.execute("UPDATE cases SET stage=?, owner='業務A' WHERE id=?", (stage, cid))
    c.commit()
    from datetime import datetime
    from casemgr.contacts import log_contact      # 已有首次聯絡，不觸發「首次聯絡」逾期
    log_contact(c, tid, cid, "業務A", "電話", "初次聯繫", "已聯絡上", contacted_at=datetime(2026, 10, 10, 9))
    return c, tid, cid


def test_won_lost_fixed():
    c, tid, cid = setup(S.WON)
    assert S.score_case(c, CFG, tid, cid, D)["score"] == 100
    c.execute("UPDATE cases SET stage=? WHERE id=?", (C.LOST, cid))
    assert S.score_case(c, CFG, tid, cid, D)["score"] == 0


def test_factors_multiply_and_clamp():
    c, tid, cid = setup("提案")
    r = S.score_case(c, CFG, tid, cid, D)
    assert r["factors"][0].startswith("階段「提案」基準 35%")
    miss = r["missing"]
    expect = 35 * (max(0.75, round(1 - miss * 0.03, 2)) if miss else 1)
    assert r["score"] == max(1, min(99, round(expect)))
    C.register_source(c, tid, cid, "客戶來信", date(2026, 10, 12), "您好", ref="M1")   # 7 天內有聯繫
    r2 = S.score_case(c, CFG, tid, cid, D)
    assert any("7 天內有聯繫" in f for f in r2["factors"]) and r2["score"] > r["score"]
    c.execute("UPDATE sources SET suspicious=1")
    assert any("可疑" in f for f in S.score_case(c, CFG, tid, cid, D)["factors"])


def test_low_list_sorted_and_scoped():
    c, tid, cid = setup("可行性評估")
    other = C.find_or_create_case(c, tid, "乙公司", "b@yi.example", date(2026, 10, 10), "x").case_id
    c.execute("UPDATE cases SET stage='議價', owner='業務B' WHERE id=?", (other,))
    rows = S.low_list(c, CFG, tid, D)
    assert [r["_id"] for r in rows] == [cid, other] and rows[0]["成交機率"] <= rows[1]["成交機率"]
    assert [r["_id"] for r in S.low_list(c, CFG, tid, D, owner="業務B")] == [other]
    assert S.level(60) == "高" and S.level(35) == "中" and S.level(34) == "低"
