from orders.pricing import invoice_total


def test_invoice_total_zero() -> None:
    assert invoice_total(1) == 1
