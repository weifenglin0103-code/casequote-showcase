"""程式試算（D03 §1–5）：十進位計算、四捨五入 half-up 到元。

成本 = 各計價項目（先各自四捨五入到元）加總
管理費 = 成本 × 管理費率
未稅建議報價 = (成本 + 管理費) ÷ (1 − 目標毛利率)
公司底價     = (成本 + 管理費) ÷ (1 − 最低毛利率)
毛利率 = (未稅報價 − 成本 − 管理費) ÷ 未稅報價
含稅總價 = 未稅報價 × (1 + 稅率)
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Optional


class PricingError(ValueError):
    """試算被阻擋（空值、不合法參數、非正報價等）。"""


def to_yuan(x: Decimal) -> Decimal:
    return x.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _dec(value, name: str) -> Decimal:
    if value is None or value == "":
        raise PricingError(f"{name} 為空值，無法試算")
    try:
        return Decimal(str(value))
    except Exception as exc:  # noqa: BLE001
        raise PricingError(f"{name} 不是合法數字：{value}") from exc


@dataclass(frozen=True)
class LineItem:
    code: str
    label: str
    amount: Decimal


@dataclass(frozen=True)
class QuoteResult:
    items: tuple[LineItem, ...]
    cost: Decimal
    mgmt_fee: Decimal
    suggested_ex_tax: Decimal
    floor_ex_tax: Decimal
    price_ex_tax: Decimal          # 實際採用的未稅報價（可人工改價）
    tax: Decimal
    total_incl_tax: Decimal
    margin: Decimal                # 以實際未稅報價計算
    manual_price: bool


def calculate_quote(
    items: Iterable[tuple[str, str, object]],
    mgmt_fee_rate,
    target_margin,
    min_margin,
    tax_rate="0.05",
    manual_price_ex_tax: Optional[object] = None,
) -> QuoteResult:
    rate = _dec(mgmt_fee_rate, "管理費率")
    tgt = _dec(target_margin, "目標毛利率")
    mn = _dec(min_margin, "最低毛利率")
    tax_r = _dec(tax_rate, "稅率")
    for v, n in ((rate, "管理費率"), (tgt, "目標毛利率"), (mn, "最低毛利率"), (tax_r, "稅率")):
        if not (Decimal(0) <= v < Decimal(1)):
            raise PricingError(f"{n} 必須介於 0 與 1 之間（不含 1）：{v}")
    if mn > tgt:
        raise PricingError("最低毛利率不可高於目標毛利率")

    line_items = tuple(LineItem(c, l, to_yuan(_dec(a, f"計價項目 {l}"))) for c, l, a in items)
    if not line_items:
        raise PricingError("沒有計價項目")
    if any(i.amount < 0 for i in line_items):
        raise PricingError("計價項目不可為負數")

    cost = sum((i.amount for i in line_items), Decimal(0))
    fee = to_yuan(cost * rate)
    base = cost + fee
    suggested = to_yuan(base / (Decimal(1) - tgt))
    floor = to_yuan(base / (Decimal(1) - mn))

    manual = manual_price_ex_tax is not None and manual_price_ex_tax != ""
    price = to_yuan(_dec(manual_price_ex_tax, "人工報價")) if manual else suggested
    if price <= 0:
        raise PricingError("未稅報價必須為正數")

    total = to_yuan(price * (Decimal(1) + tax_r))
    margin = (price - cost - fee) / price
    return QuoteResult(line_items, cost, fee, suggested, floor, price, total - price, total, margin, manual)


def budget_position(budget_ex_tax, q: QuoteResult) -> tuple[str, Decimal]:
    """內部視圖：同為未稅口徑比較客戶預算與底價／建議價。回傳（提示, 差額）。"""
    b = _dec(budget_ex_tax, "客戶預算")
    if b < q.floor_ex_tax:
        return "預算低於底價", q.floor_ex_tax - b
    if b < q.suggested_ex_tax:
        return "可議價空間", b - q.floor_ex_tax
    return "預算充足", b - q.suggested_ex_tax


BUDGET_GAP_RATIO = 3   # 報價與預算差到 3 倍以上（或不到三分之一）就提示核對（S4-03）


BUDGET_PERIODS = ("合約總額", "每月", "每年")


def budget_for_contract(budget_ex_tax, period: str = "合約總額", months=None) -> tuple[Optional[int], str]:
    """把月預算、年預算換算成合約期間總額（S4-13），回傳（換算後金額, 說明）。合約月數未知時不換算。"""
    if budget_ex_tax in (None, ""):
        return None, ""
    b = int(_dec(budget_ex_tax, "客戶預算"))
    if period in (None, "", "合約總額"):
        return b, ""
    try:
        m = int(months) if months not in (None, "") else 0
    except (TypeError, ValueError):
        m = 0
    if m <= 0:
        return b, f"預算為{period}金額，但合約月數未知，無法換算成合約總額，以下以原金額比較"
    total = b * m if period == "每月" else round(b * m / 12)
    return total, f"{period} NT$ {b:,} × {m if period == '每月' else f'{m}/12'} 個月 ＝ 合約總額 NT$ {total:,}"


def budget_gap(budget_ex_tax, price_ex_tax, period: str = "合約總額", months=None) -> dict:
    """同為未稅口徑比較客戶預算與報價（S4-03、M4-09）：差額、倍數，差距過大時提示核對金額、單位與期間。
    預算未提供（None 或空白）回傳狀態「未提供」，不當成 0 元（S4-06）。"""
    if budget_ex_tax in (None, ""):
        return {"狀態": "未提供", "預算": None, "報價": int(price_ex_tax), "差額": None, "倍數": None,
                "提示": "客戶未提供預算，可先依成本試算；送審時會註明", "需核對": False}
    b, conv = budget_for_contract(budget_ex_tax, period, months)
    p = int(price_ex_tax)
    if b <= 0:
        return {"狀態": "預算為 0", "預算": b, "報價": p, "差額": p - b, "倍數": None,
                "提示": "預算記為 0 元：若客戶其實沒有提供，請把預算欄清空", "需核對": True}
    ratio = round(p / b, 1)
    far = ratio >= BUDGET_GAP_RATIO or ratio <= round(1 / BUDGET_GAP_RATIO, 2)
    tip = (f"報價是預算的 {ratio:g} 倍" if ratio >= 1 else f"報價只有預算的 {ratio:.0%}")
    if far:
        tip += "，差距過大：請核對金額單位（元／萬元）、期間（月／年／合約總價）、稅別與報價範圍，送審時在送審原因說明"
    return {"狀態": "差距過大" if far else ("高於預算" if p > b else "在預算內"), "預算": b, "報價": p,
            "差額": p - b, "倍數": ratio, "提示": (conv + "；" if conv else "") + tip, "需核對": far, "換算": conv}


def required_approvals(margin: Decimal, total_incl_tax: Decimal,
                       gm_margin_below=Decimal("0.15"),
                       gm_total_at_least=Decimal("2000000")) -> list[str]:
    """所有報價需業務主管核准；毛利率嚴格低於門檻或含稅總價達門檻時另需總經理加簽。"""
    roles = ["業務主管"]
    if margin < Decimal(gm_margin_below) or total_incl_tax >= Decimal(gm_total_at_least):
        roles.append("總經理")
    return roles


def call_center_contract_total(monthly_fee_ex_tax, months, setup_fee_ex_tax) -> Decimal:
    """客服委外合約總價（未稅）＝月費 × 合約月數 ＋ 前置費，前置費只算一次。"""
    m = int(_dec(months, "合約月數"))
    if m <= 0:
        raise PricingError("合約月數必須為正整數")
    return to_yuan(_dec(monthly_fee_ex_tax, "月費") * m + _dec(setup_fee_ex_tax, "前置費"))
