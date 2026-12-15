"""畫面數值格式（S4-07、S4-08）：True／False 轉中文、金額附幣別與稅別、數量與百分比附單位。"""
from __future__ import annotations

from typing import Any, Optional

BOOL_WORDS = {"true": True, "false": False, "是": True, "否": False}
# 依欄位語意換成較自然的中文（未列出的欄位用「是／否」）
BOOL_LABELS = {"need": ("需要", "不需要"), "has": ("有", "沒有"), "is": ("是", "否"), "include": ("包含", "不包含"),
               "allow": ("可以", "不可以")}
MONEY_HINT = ("預算", "金額", "費", "價", "成本", "總額", "總價")


def bool_text(v: bool, code: str = "", label: str = "") -> str:
    for prefix, (yes, no) in BOOL_LABELS.items():
        if code.startswith(prefix + "_"):
            return yes if v else no
    if label.startswith("是否"):
        return "是" if v else "否"
    if label.startswith("需要") or "需求" in label:
        return "需要" if v else "不需要"
    return "是" if v else "否"


def value_text(v: Any, field=None) -> str:
    """欄位值轉成畫面文字。field 為 FieldDef（可省略）：布林依語意、數字依單位與是否為金額格式化。"""
    code = getattr(field, "code", "") or ""
    label = getattr(field, "label", "") or ""
    unit = getattr(field, "unit", "") or ""
    if v is None or v == "":
        return ""
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        v = v.strip().lower() == "true"
    if isinstance(v, bool):
        return bool_text(v, code, label)
    if isinstance(v, (list, tuple)):
        return "、".join(value_text(x) for x in v)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if any(h in label for h in MONEY_HINT) or unit in ("元", "NT$"):
            tax = "未稅" if "未稅" in label else ("含稅" if "含稅" in label else "")
            return money(v, tax)
        n = f"{v:,.0f}" if float(v).is_integer() else f"{v:,}"
        return f"{n} {unit}".strip() if unit and f"（{unit}）" not in label else n
    return str(v)


def money(v, tax: str = "", period: str = "", currency: str = "NT$") -> str:
    """金額：幣別、千分位，括號註明稅別與計價期間，例如 NT$ 1,200,000（未稅／年）。"""
    if v is None or v == "":
        return "未提供"
    try:
        n = int(round(float(str(v).replace(",", ""))))
    except ValueError:
        return str(v)
    tag = "／".join(x for x in (tax, period) if x)
    return f"{currency} {n:,}" + (f"（{tag}）" if tag else "")


def pct(v: Optional[float], digits: int = 1) -> str:
    """比例（0.207 或 20.7 皆可）→ 20.7%。"""
    if v is None:
        return "—"
    x = float(v) * 100 if abs(float(v)) <= 1 else float(v)
    return f"{x:.{digits}f}%"
