from shipping.pricing import order_total


def checkout(subtotal: int) -> int:
    return order_total(subtotal)
