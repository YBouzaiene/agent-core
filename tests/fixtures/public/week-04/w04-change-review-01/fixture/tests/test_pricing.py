from billing.pricing import shipping_total


def test_shipping_total_zero() -> None:
    assert shipping_total(0) == 0
