"""工作基準日：展示版用題目的模擬日期並明白標示；正式版依公司時區取當天。

管理後台「系統狀態」可切換（app_settings 的 date_mode：demo／live）；沒設定時，
有題目基準日（config 的 base_date）就用展示模式，否則用正式模式。
"""
from __future__ import annotations

import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import app_settings as AS

MODES = {"demo": "展示：使用題目的模擬日期", "live": "正式：依公司時區取今天"}


def tz_name() -> str:
    return os.environ.get("MAIL_TZ") or "Asia/Taipei"


def real_today() -> date:
    return datetime.now(ZoneInfo(tz_name())).date()


def mode(conn, cfg) -> str:
    m = AS.get(conn, "date_mode")
    if m in MODES:
        return m
    return "demo" if cfg.common.base_date else "live"


def work_today(conn, cfg) -> date:
    if mode(conn, cfg) == "demo" and cfg.common.base_date:
        return cfg.common.base_date
    return real_today()


def is_demo(conn, cfg) -> bool:
    return mode(conn, cfg) == "demo" and bool(cfg.common.base_date)


def set_mode(conn, value: str, actor: str) -> None:
    from .cases import CaseError
    if value not in MODES:
        raise CaseError("日期模式不合法")
    AS.put(conn, "date_mode", value, actor)
