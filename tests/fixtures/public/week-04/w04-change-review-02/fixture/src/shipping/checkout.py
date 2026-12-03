from shipping.pricing import invoice_total


def checkout(subtotal: int) -> int:
    return invoice_total(subtotal)
