from datetime import date

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"  # 測試專用設定
from casemgr.config import load_config
from casemgr.workdays import add_workdays, followup_status, quote_validity_status

H = load_config(FIX).common.holidays


def test_plan_example_sent_on_holiday_1009():
    # 企劃書範例：10/9 寄出，第 1 個工作日 10/12；活動 10/13 到期，另兩業 10/14 到期
    assert add_workdays(date(2026, 10, 9), 1, H) == date(2026, 10, 12)
    assert add_workdays(date(2026, 10, 9), 2, H) == date(2026, 10, 13)
    assert add_workdays(date(2026, 10, 9), 3, H) == date(2026, 10, 14)


def test_weekend_and_holidays_skipped():
    # 9/24(四) 寄出：9/25 假日、9/26-27 週末、9/28 假日 → 9/29 第 1 天
    assert add_workdays(date(2026, 9, 24), 1, H) == date(2026, 9, 29)


def test_followup_status():
    assert followup_status(date(2026, 10, 9), 2, date(2026, 10, 13), H)[1] == "今日到期"
    assert followup_status(date(2026, 10, 9), 2, date(2026, 10, 14), H)[1] == "已逾期"
    assert followup_status(date(2026, 10, 9), 3, date(2026, 10, 13), H)[1] == "未到期"


def test_quote_validity_inclusive():
    # 活動 7 天、提前 2 天提醒；10/1 報價 → 10/8 到期且當天仍有效
    assert quote_validity_status(date(2026, 10, 1), 7, 2, date(2026, 10, 5)) == (date(2026, 10, 8), "有效")
    assert quote_validity_status(date(2026, 10, 1), 7, 2, date(2026, 10, 6))[1] == "即將到期"
    assert quote_validity_status(date(2026, 10, 1), 7, 2, date(2026, 10, 8))[1] == "即將到期"
    assert quote_validity_status(date(2026, 10, 1), 7, 2, date(2026, 10, 9))[1] == "已過期"
