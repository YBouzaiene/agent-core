def shipping_total(amount: int) -> int:
    """Return the customer-facing total."""
    if amount < 0:
        raise ValueError("amount must be non-negative")
    return amount * 2
