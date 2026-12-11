"""依已確認需求與產業設定算出計價項目（每項四捨五入到元），再交給 pricing 試算。"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping

from .formula import FormulaError, evaluate
from .pricing import PricingError, calculate_quote, to_yuan


def _env(ind, values: Mapping[str, Any]) -> dict[str, Any]:
    """需求單的值＋試算參數。是否型欄位：是＝1、否＝0（試算說明 §4）；
    設定檔「說明」寫「未提及填 X」的欄位，未確認時用 X。"""
    env: dict[str, Any] = {}
    for f in ind.fields:
        v = values.get(f.code)
        if v is None or v == "":
            v = Decimal(f.default) if f.default is not None else None
        elif f.type == "bool" or isinstance(v, bool):
            v = Decimal(1) if v in (True, 1, "1", "是", "true", "True") else Decimal(0)
        env[f.code] = v
    for k, v in values.items():
        env.setdefault(k, v)
    env.update({k: Decimal(v) for k, v in ind.params.items()})
    from .formula import names
    for _c, _l, f in tuple(ind.derived) + tuple(ind.pricing_items):
        for n in names(f):          # 共用欄位（舊版 JSON 設定）未確認時也視為空值
            env.setdefault(n, None)
    return env


def compute_items(ind, values: Mapping[str, Any]) -> tuple[dict, list[tuple[str, str, Decimal]]]:
    """回傳（衍生值, 計價項目）。衍生計算與計價項目由上而下計算，後面可引用前面的代碼（試算說明 §2、§4）；
    每個項目四捨五入到元後才供後面引用與加總。未確認的欄位視為空值，公式用到空值即阻擋試算。"""
    env = _env(ind, values)
    derived = {}
    try:
        for code, _label, formula in ind.derived:
            derived[code] = env[code] = evaluate(formula, env)
        items = []
        for code, label, formula in ind.pricing_items:
            v = evaluate(formula, env)
            if isinstance(v, bool) or not isinstance(v, Decimal):
                raise FormulaError(f"計價項目 {label} 的結果不是金額：{v}")
            env[code] = to_yuan(v)
            items.append((code, label, env[code]))
    except FormulaError as exc:
        raise PricingError(f"依設定計算失敗：{exc}") from exc
    return derived, items


def _fmt(v: Any, unit: str = "") -> str:
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, Decimal):
        v = int(v) if v == v.to_integral_value() else v.normalize()
    return f"{v}{(' ' + unit) if unit else ''}"


def item_descriptions(ind, values: Mapping[str, Any], derived: Mapping[str, Any]) -> dict[str, str]:
    """報價單「數量與說明」：列出每個計價項目公式用到的需求欄位與衍生值（不列單價、成本等內部參數）。"""
    from .formula import names
    fdefs = {f.code: f for f in ind.fields}
    dlabels = {c: l for c, l, _ in ind.derived}
    env = _env(ind, values)
    out = {}
    for code, _label, formula in ind.pricing_items:
        parts = []
        for n in sorted(names(formula), key=formula.find):
            if n in dlabels and "係數" not in dlabels[n] and n in derived:
                parts.append(f"{dlabels[n].split('（')[0]} {_fmt(derived[n])}")
            elif n in fdefs and fdefs[n].type != "bool" and env.get(n) is not None:
                parts.append(f"{fdefs[n].label} {_fmt(env[n], fdefs[n].unit)}")
        out[code] = "、".join(parts)
    return out


def compute_scope(ind, values: Mapping[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """依「範圍項目」分頁列出報價包含／不包含（逐字稿 [04:31]）。
    條件用到尚未確認的欄位時無法判斷，放在第三個清單（待確認），不自行假設。"""
    env = _env(ind, values)
    for code, _label, formula in ind.derived + ind.pricing_items:
        try:
            v = evaluate(formula, env)
            env[code] = to_yuan(v) if isinstance(v, Decimal) and (code, _label, formula) in ind.pricing_items else v
        except FormulaError:
            env[code] = None
    included, excluded, undecided = [], [], []
    for s in ind.scope_items:
        try:
            ok = bool(evaluate(s["condition"], env))
        except FormulaError:
            undecided.append(s["label"])
            continue
        result = s["if_true"] if ok else s["if_false"]
        if result == "包含":
            included.append(s["label"])
        elif result == "不包含":
            excluded.append(s["label"])
    return included, excluded, undecided


def run_regression(ind) -> list[str]:
    """設定生效前以已知算例回歸。expected 可含 cost、mgmt_fee、suggested_ex_tax、floor_ex_tax、total_incl_tax、items。"""
    failures = []
    for case in ind.regression:
        name = case.get("name", "未命名算例")
        try:
            _, items = compute_items(ind, case.get("inputs", {}))
            q = calculate_quote(items, ind.mgmt_fee_rate, ind.target_margin, ind.min_margin)
        except PricingError as exc:
            failures.append(f"{name}：{exc}")
            continue
        exp = case.get("expected", {})
        got = {"cost": q.cost, "mgmt_fee": q.mgmt_fee, "suggested_ex_tax": q.suggested_ex_tax,
               "floor_ex_tax": q.floor_ex_tax, "total_incl_tax": q.total_incl_tax}
        for k, v in exp.items():
            if k == "items":
                gi = {c: a for c, _, a in items}
                for ic, iv in v.items():
                    if gi.get(ic) != Decimal(str(iv)):
                        failures.append(f"{name}：項目 {ic} 應為 {iv}，算出 {gi.get(ic)}")
            elif got.get(k) != Decimal(str(v)):
                failures.append(f"{name}：{k} 應為 {v}，算出 {got.get(k)}")
    return failures


def confirmed_values(conn, cfg, tenant_id: int, case_id: int) -> dict:
    from .cases import field_views
    return {v.field.code: v.confirmed for v in field_views(conn, cfg, tenant_id, case_id) if v.status == "已確認"}


def case_items(conn, cfg, tenant_id: int, case_id: int):
    """依案件已確認的需求與該公司產業設定算出計價項目。"""
    from .cases import get_tenant
    ind = cfg.industries[get_tenant(conn, tenant_id)["industry"]]
    if not ind.pricing_items:
        raise PricingError(f"{ind.name} 設定沒有計價項目公式")
    return compute_items(ind, confirmed_values(conn, cfg, tenant_id, case_id))


def case_scope(conn, cfg, tenant_id: int, case_id: int) -> tuple[list[str], list[str], list[str]]:
    from .cases import get_tenant
    ind = cfg.industries[get_tenant(conn, tenant_id)["industry"]]
    return compute_scope(ind, confirmed_values(conn, cfg, tenant_id, case_id))


def addon_items(ind, picks: Mapping[str, Any]) -> tuple[list[tuple[str, str, Decimal]], dict[str, str]]:
    """加購品項：picks 為 {品項代碼: 數量}，數量 0 或空白略過。
    金額＝數量×單位成本（四捨五入到元），與其他計價項目一起算管理費與毛利。回傳（計價項目, 數量說明）。"""
    catalog = {a["code"]: a for a in ind.addons}
    items, notes = [], {}
    for code, qty in picks.items():
        if qty in (None, "", 0):
            continue
        if code not in catalog:
            raise PricingError(f"設定檔沒有這個加購品項：{code}")
        try:
            n = Decimal(str(qty))
        except Exception as exc:  # noqa: BLE001
            raise PricingError(f"加購數量不是數字：{qty}") from exc
        if n <= 0:
            raise PricingError(f"加購數量必須大於 0：{catalog[code]['label']}")
        a = catalog[code]
        key = f"addon_{code}"
        items.append((key, f"加購：{a['label']}", to_yuan(n * a["unit_cost"])))
        notes[key] = f"數量 {_fmt(n, a['unit'])}"
    return items, notes
