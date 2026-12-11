"""加購品項：讀產業設定「加購品項」分頁（選用），數量×單位成本併入成本，客戶報價單只列名稱與數量。"""
import io
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from casemgr.config import industry_from_dict, load_config
from casemgr.costing import addon_items
from casemgr.pricing import PricingError, calculate_quote
from casemgr.xlsx_config import parse_industry_xlsx

CFG = load_config()
EVENT = CFG.industries["活動製作"]


def test_shipped_event_config_has_addons_and_others_optional():
    assert {a["code"] for a in EVENT.addons} == {"photo", "livestream", "backdrop"}
    assert CFG.industries["裝潢"].addons == ()


def test_addon_amount_goes_through_fee_and_margin():
    items, notes = addon_items(EVENT, {"photo": 2, "livestream": 0, "backdrop": None})
    assert items == [("addon_photo", "加購：攝影紀錄", Decimal(16000))]
    assert notes == {"addon_photo": "數量 2 場"}
    base = calculate_quote([("x", "舞台", 50000)], "0.12", "0.30", "0.18")
    plus = calculate_quote([("x", "舞台", 50000)] + items, "0.12", "0.30", "0.18")
    assert plus.cost == base.cost + 16000 and plus.mgmt_fee == base.mgmt_fee + 1920


@pytest.mark.parametrize("picks", [{"nope": 1}, {"photo": -1}, {"photo": "兩"}])
def test_bad_picks_blocked(picks):
    with pytest.raises(PricingError):
        addon_items(EVENT, picks)


def _with_sheet(rows):
    src = CFG.industries["活動製作"].source_file
    wb = load_workbook(f"config/industries/{src}")
    del wb["加購品項"]
    ws = wb.create_sheet("加購品項")
    ws.append(["品項代碼", "品項名稱", "單位", "單位成本", "說明"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return parse_industry_xlsx(buf.getvalue(), src)


@pytest.mark.parametrize("rows, msg", [
    ([("photo", "攝影", "場", "八千", "")], "不是數字"),
    ([("photo", "攝影", "場", -1, "")], "負數"),
    ([("photo", "攝影", "場", 1, ""), ("photo", "攝影2", "場", 1, "")], "重複"),
    ([("staff_cost", "撞名", "場", 1, "")], "重複"),
])
def test_bad_addon_sheet_rejected(rows, msg):
    with pytest.raises(ValueError, match=msg):
        industry_from_dict(_with_sheet(rows))


def test_sheet_is_optional():
    wb = load_workbook(f"config/industries/{EVENT.source_file}")
    del wb["加購品項"]
    buf = io.BytesIO()
    wb.save(buf)
    assert industry_from_dict(parse_industry_xlsx(buf.getvalue(), EVENT.source_file)).addons == ()
