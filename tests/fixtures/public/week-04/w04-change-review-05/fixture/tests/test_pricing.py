from billing.pricing import order_total


def test_order_total_zero() -> None:
    assert order_total(1) == 1
