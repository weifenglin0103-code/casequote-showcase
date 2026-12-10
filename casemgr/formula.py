"""白名單公式引擎（D03 §2–4）。

只解譯：四則運算、比較、and/or/not、in、if(條件, 真值, 假值)、ceil、round、days_between、
min、max、coalesce。不執行任意程式：解析成語法樹後逐一檢查節點，任何白名單以外的語法一律拒絕。
數字一律用 Decimal 計算，round 採 half-up。
"""
from __future__ import annotations

import ast
import re
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Iterable, Mapping


class FormulaError(ValueError):
    pass


FUNCS = {"iff", "ceil", "round", "days_between", "min", "max", "coalesce"}
_BIN = {ast.Add, ast.Sub, ast.Mult, ast.Div}
_CMP = {ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn}


def _prepare(src: str) -> str:
    # if 是 Python 關鍵字，改寫成 iff；同時接受 AND/OR/NOT 大寫與全形括號
    s = src.replace("（", "(").replace("）", ")").replace("，", ",")
    s = re.sub(r"\bif\s*\(", "iff(", s)
    s = re.sub(r"\bAND\b", "and", s)
    s = re.sub(r"\bOR\b", "or", s)
    s = re.sub(r"\bNOT\b", "not", s)
    return s


def parse(src: str) -> ast.Expression:
    if not isinstance(src, str) or not src.strip():
        raise FormulaError("公式為空")
    try:
        tree = ast.parse(_prepare(src), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"公式語法錯誤：{src}") from exc
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, ast.And, ast.Or, ast.Not, ast.USub, ast.UAdd)):
            continue
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            continue
        if isinstance(node, ast.operator) and type(node) in _BIN:
            continue
        if isinstance(node, (ast.BoolOp, ast.UnaryOp)):
            continue
        if isinstance(node, ast.Compare) and all(type(o) in _CMP for o in node.ops):
            continue
        if isinstance(node, ast.cmpop) and type(node) in _CMP:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str, bool)):
            continue
        if isinstance(node, (ast.List, ast.Tuple)):
            continue
        if isinstance(node, ast.Name):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS \
                and not node.keywords:
            continue
        raise FormulaError(f"公式含不允許的語法（{type(node).__name__}）：{src}")
    return tree


def names(src: str) -> set[str]:
    """公式引用的變數名稱（不含函式名與 True/False）。"""
    tree = parse(src)
    funcs = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} - funcs - {"True", "False", "None"}


def _num(v: Any, what: str) -> Decimal:
    if v is None:
        raise FormulaError(f"{what} 為空值")
    if isinstance(v, bool):
        return Decimal(int(v))
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v))
    except InvalidOperation as exc:
        raise FormulaError(f"{what} 不是數字：{v}") from exc


def _to_date(v: Any) -> date:
    if v is None:
        raise FormulaError("日期為空值")
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except (TypeError, ValueError) as exc:
        raise FormulaError(f"不是日期：{v}") from exc


def evaluate(src: str, env: Mapping[str, Any]) -> Any:
    tree = parse(src)

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return Decimal(str(n.value)) if isinstance(n.value, (int, float)) and not isinstance(n.value, bool) else n.value
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(e) for e in n.elts]
        if isinstance(n, ast.Name):
            if n.id in ("True", "False"):
                return n.id == "True"
            if n.id not in env:
                raise FormulaError(f"未知變數：{n.id}")
            v = env[n.id]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return Decimal(str(v))
            return v
        if isinstance(n, ast.BinOp):
            a, b = _num(ev(n.left), "運算元"), _num(ev(n.right), "運算元")
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if b == 0:
                raise FormulaError("除以零")
            return a / b
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            if isinstance(n.op, ast.Not):
                return not v
            v = _num(v, "運算元")
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BoolOp):
            if isinstance(n.op, ast.And):
                return all(bool(ev(v)) for v in n.values)
            return any(bool(ev(v)) for v in n.values)
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, rc in zip(n.ops, n.comparators):
                right = ev(rc)
                if isinstance(op, (ast.In, ast.NotIn)):
                    if right is None:
                        raise FormulaError("in 的右側為空值")
                    ok = left in right
                    ok = ok if isinstance(op, ast.In) else not ok
                elif isinstance(op, (ast.Eq, ast.NotEq)):
                    l2 = _num(left, "比較值") if isinstance(right, Decimal) and not isinstance(left, str) else left
                    r2 = _num(right, "比較值") if isinstance(left, Decimal) and not isinstance(right, str) else right
                    ok = (l2 == r2) if isinstance(op, ast.Eq) else (l2 != r2)
                else:
                    a, b = _num(left, "比較值"), _num(right, "比較值")
                    ok = {ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b}[type(op)]
                if not ok:
                    return False
                left = right
            return True
        if isinstance(n, ast.Call):
            fn = n.func.id
            if fn == "iff":
                if len(n.args) != 3:
                    raise FormulaError("if 需要 3 個參數：if(條件, 真值, 假值)")
                return ev(n.args[1]) if bool(ev(n.args[0])) else ev(n.args[2])
            if fn == "coalesce":
                for a in n.args:
                    v = ev(a)
                    if v is not None:
                        return v
                return None
            args = [ev(a) for a in n.args]
            if fn == "ceil":
                return _num(args[0], "ceil 參數").to_integral_value(rounding=ROUND_CEILING)
            if fn == "round":
                digits = int(_num(args[1], "round 位數")) if len(args) > 1 else 0
                return _num(args[0], "round 參數").quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
            if fn == "days_between":
                if len(args) != 2:
                    raise FormulaError("days_between 需要 2 個日期")
                return Decimal((_to_date(args[1]) - _to_date(args[0])).days)
            if fn in ("min", "max"):
                if not args:
                    raise FormulaError(f"{fn} 需要參數")
                nums = [_num(a, f"{fn} 參數") for a in args]
                return min(nums) if fn == "min" else max(nums)
        raise FormulaError(f"無法計算：{ast.dump(n)}")

    return ev(tree)


def check_definitions(defs: Iterable[tuple[str, str]], known: set[str]) -> None:
    """依序檢查公式：代碼唯一、只引用已知名稱或前面已定義的代碼（因此不會循環引用）。"""
    seen = set(known)
    for code, src in defs:
        if code in seen:
            raise FormulaError(f"代碼重複：{code}")
        missing = names(src) - seen
        if missing:
            raise FormulaError(f"{code} 引用了未定義或順序在後的名稱：{'、'.join(sorted(missing))}")
        seen.add(code)
