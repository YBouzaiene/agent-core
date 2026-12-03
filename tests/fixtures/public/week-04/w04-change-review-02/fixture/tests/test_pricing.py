from shipping.pricing import invoice_total


def test_invoice_total_zero() -> None:
    assert invoice_total(0) == 0
