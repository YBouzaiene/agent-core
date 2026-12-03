from shipping.pricing import order_total


def test_order_total_zero() -> None:
    assert order_total(0) == 0
