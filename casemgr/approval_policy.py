"""分級授權：依金額、毛利率、折扣與特殊條款決定報價要送到哪一層核准，多項規則取最高層級。

公司可在管理後台調整門檻（未設定時沿用共用設定：毛利率低於 15% 或含稅總額達 200 萬送總經理）。
所有報價都要業務主管核准；觸及任何一條升級規則就另需總經理核准。
另外標出「低於公司標準毛利率」（產業設定的目標毛利率），並算出達標所需的最低報價。
"""
from __future__ import annotations

import json
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Optional

from . import app_settings as AS

KEY = "approval_policy"
LABELS = {
    "gm_amount_ex_tax": "未稅金額達此數送總經理（元，0＝不使用）",
    "gm_total_incl_tax": "含稅總額達此數送總經理（元）",
    "gm_margin_below": "毛利率低於此值送總經理（%）",
    "max_discount_pct": "折讓超過建議價此比例送總經理（%）",
}


def policy(conn, cfg, tenant_id: int) -> dict:
    base = {"gm_amount_ex_tax": 0, "gm_total_incl_tax": int(Decimal(cfg.common.gm_total_incl_tax_at_least)),
            "gm_margin_below": float(Decimal(cfg.common.gm_margin_below) * 100), "max_discount_pct": 10.0}
    raw = AS.get(conn, KEY, tenant_id)
    if raw:
        try:
            base.update({k: v for k, v in json.loads(raw).items() if k in base})
        except ValueError:
            pass
    return base


def set_policy(conn, tenant_id: int, values: dict, actor: str) -> None:
    from .cases import CaseError
    clean = {}
    for k in LABELS:
        if k not in values:
            continue
        v = float(values[k])
        if v < 0 or (k in ("gm_margin_below", "max_discount_pct") and v >= 100):
            raise CaseError(f"{LABELS[k]} 的數值不合理")
        clean[k] = v
    AS.put(conn, KEY, json.dumps(clean), actor, tenant_id)


def evaluate(conn, cfg, tenant_id: int, industry: str, *, price_ex_tax, total_incl_tax, cost, mgmt_fee,
             suggested_ex_tax, special_terms: str = "") -> dict:
    """回傳 {"roles": [...], "reasons": [{"規則","說明","層級"}], "standard": {...}}。"""
    p = policy(conn, cfg, tenant_id)
    price, total = Decimal(price_ex_tax), Decimal(total_incl_tax)
    base = Decimal(cost) + Decimal(mgmt_fee)
    margin = (price - base) / price if price else Decimal(0)
    reasons = [{"規則": "一般報價", "說明": "所有報價都需業務主管核准", "層級": "業務主管"}]
    if p["gm_amount_ex_tax"] and price >= Decimal(str(p["gm_amount_ex_tax"])):
        reasons.append({"規則": "金額", "說明": f"未稅 {int(price):,} 元，達 {int(p['gm_amount_ex_tax']):,} 元門檻",
                        "層級": "總經理"})
    if total >= Decimal(str(p["gm_total_incl_tax"])):
        reasons.append({"規則": "金額", "說明": f"含稅 {int(total):,} 元，達 {int(p['gm_total_incl_tax']):,} 元門檻",
                        "層級": "總經理"})
    if margin * 100 < Decimal(str(p["gm_margin_below"])):
        reasons.append({"規則": "低毛利", "說明": f"毛利率 {margin:.1%}，低於 {p['gm_margin_below']:g}%",
                        "層級": "總經理"})
    sug = Decimal(suggested_ex_tax)
    disc = (sug - price) / sug * 100 if sug else Decimal(0)
    if disc > Decimal(str(p["max_discount_pct"])):
        reasons.append({"規則": "超額折扣", "說明": f"較建議價折讓 {disc:.1f}%，超過 {p['max_discount_pct']:g}%",
                        "層級": "總經理"})
    if (special_terms or "").strip():
        reasons.append({"規則": "特殊條款", "說明": special_terms.strip()[:120], "層級": "總經理"})
    roles = ["業務主管"] + (["總經理"] if any(r["層級"] == "總經理" for r in reasons) else [])
    target = Decimal(str(cfg.industries[industry].target_margin))
    # 達標報價與建議價用同一種四捨五入到元：建議價本身不會因為小數誤差被判成「低於標準」
    need = (base / (Decimal(1) - target)).quantize(Decimal(1), rounding=ROUND_HALF_UP) if target < 1 else price
    low = price < need
    std = {"標準毛利率": float(target), "毛利率": float(margin), "毛利": int(price - base),
           "達標最低報價": int(need), "差額": max(0, int(need - price)), "折讓%": float(round(disc, 1)),
           "低於標準": low}
    if low:
        reasons.append({"規則": "低於標準", "說明": f"毛利率 {margin:.1%} 低於公司標準 {target:.0%}；"
                        f"成本不變需報 {int(need):,} 元（差 {int(need - price):,} 元）", "層級": "提示"})
    return {"roles": roles, "reasons": reasons, "standard": std}


def missing_costs(items) -> list[str]:
    """金額為 0 的品項：可能是不適用，也可能是漏填，送審前請業務確認。"""
    return [i.label for i in items if Decimal(i.amount) <= 0]


def quote_reasons(q) -> list[dict]:
    try:
        return json.loads(q["approval_reasons"] or "[]")
    except (ValueError, KeyError, IndexError):
        return []


def price_for_margin(cost: int, mgmt_fee: int, margin_pct: float) -> Optional[int]:
    m = Decimal(str(margin_pct)) / 100
    if m >= 1:
        return None
    return int(((Decimal(cost) + Decimal(mgmt_fee)) / (Decimal(1) - m)).quantize(Decimal(1), rounding=ROUND_CEILING))
