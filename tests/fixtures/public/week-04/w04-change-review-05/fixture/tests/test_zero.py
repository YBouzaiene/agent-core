from billing.pricing import order_total

def test_zero():
    assert order_total(0) == 0
