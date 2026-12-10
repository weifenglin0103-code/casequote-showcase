from decimal import Decimal

import pytest

from casemgr.pricing import (PricingError, budget_position, calculate_quote, call_center_contract_total,
                             required_approvals)


def test_official_example_event_a():
    q = calculate_quote([("all", "活動 A 成本", 50550)], "0.12", "0.30", "0.18")
    assert (q.cost, q.mgmt_fee, q.suggested_ex_tax, q.floor_ex_tax, q.total_incl_tax) == (
        50550, 6066, 80880, 69044, 84924)


def test_official_example_renovation_b():
    q = calculate_quote([("all", "裝潢 B 成本", 206430)], "0.10", "0.25", "0.15")
    assert (q.cost, q.mgmt_fee, q.suggested_ex_tax, q.floor_ex_tax, q.total_incl_tax) == (
        206430, 20643, 302764, 267145, 317902)


def test_items_rounded_each_before_sum():
    q = calculate_quote([("a", "A", "100.5"), ("b", "B", "100.5")], "0", "0", "0")
    assert q.cost == 202  # 101 + 101（half-up），不是 round(201)


@pytest.mark.parametrize("bad", [None, "", "abc"])
def test_blocks_empty_or_invalid(bad):
    with pytest.raises(PricingError):
        calculate_quote([("a", "A", bad)], "0.1", "0.2", "0.1")


@pytest.mark.parametrize("args", [("1", "0.2", "0.1"), ("0.1", "1", "0.1"), ("0.1", "0.1", "0.2"), ("-0.1", "0.2", "0.1")])
def test_blocks_invalid_rates(args):
    with pytest.raises(PricingError):
        calculate_quote([("a", "A", 1000)], *args)


def test_blocks_non_positive_price():
    with pytest.raises(PricingError):
        calculate_quote([("a", "A", 1000)], "0.1", "0.2", "0.1", manual_price_ex_tax=0)


def test_manual_price_recomputes_margin():
    q = calculate_quote([("all", "活動 A 成本", 50550)], "0.12", "0.30", "0.18", manual_price_ex_tax=70000)
    assert q.price_ex_tax == 70000 and q.manual_price
    assert q.margin == (Decimal(70000) - 50550 - 6066) / Decimal(70000)


def test_budget_position():
    q = calculate_quote([("all", "活動 A 成本", 50550)], "0.12", "0.30", "0.18")
    assert budget_position(60000, q) == ("預算低於底價", Decimal(9044))
    assert budget_position(75000, q) == ("可議價空間", Decimal(5956))
    assert budget_position(90000, q) == ("預算充足", Decimal(9120))


@pytest.mark.parametrize("margin,total,gm", [
    ("0.1499", 100000, True), ("0.15", 100000, False),
    ("0.30", 1999999, False), ("0.30", 2000000, True),
    ("0.18", 100000, False),   # 活動低於底價毛利 18% 但未觸及加簽
])
def test_approval_thresholds(margin, total, gm):
    roles = required_approvals(Decimal(margin), Decimal(total))
    assert roles[0] == "業務主管"
    assert ("總經理" in roles) is gm


def test_call_center_setup_fee_counted_once():
    assert call_center_contract_total(100000, 12, 50000) == 1250000
