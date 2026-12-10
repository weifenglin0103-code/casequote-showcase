"""工作日曆與期限（R06 追問期限、R07 報價效期）。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable


def is_workday(d: date, holidays: Iterable[date]) -> bool:
    return d.weekday() < 5 and d not in set(holidays)


def add_workdays(start: date, n: int, holidays: Iterable[date]) -> date:
    """寄出日不計，下一個工作日算第 1 天，回傳第 n 個工作日。"""
    if n < 1:
        raise ValueError("工作天數須為正整數")
    hs = set(holidays)
    d, count = start, 0
    while count < n:
        d += timedelta(days=1)
        if is_workday(d, hs):
            count += 1
    return d


def followup_status(sent_on: date, workdays: int, today: date, holidays: Iterable[date]) -> tuple[date, str]:
    """回傳（到期日, 狀態）。到期當天列今日待辦，隔日起未見有效回覆列逾期。"""
    due = add_workdays(sent_on, workdays, holidays)
    if today < due:
        return due, "未到期"
    if today == due:
        return due, "今日到期"
    return due, "已逾期"


def quote_expiry(quote_date: date, valid_days: int) -> date:
    """報價效期：報價日加設定天數（日曆日），到期日當天仍有效。"""
    return quote_date + timedelta(days=valid_days)


def quote_validity_status(quote_date: date, valid_days: int, remind_days: int, today: date) -> tuple[date, str]:
    expiry = quote_expiry(quote_date, valid_days)
    if today > expiry:
        return expiry, "已過期"
    if today >= expiry - timedelta(days=remind_days):
        return expiry, "即將到期"
    return expiry, "有效"
