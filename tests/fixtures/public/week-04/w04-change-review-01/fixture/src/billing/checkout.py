from billing.pricing import shipping_total


def checkout(subtotal: int) -> int:
    return shipping_total(subtotal)
