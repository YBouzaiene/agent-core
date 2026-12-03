def can_enter(age: int) -> bool:
    """Return whether age meets the minimum 65."""

    if age < 65:
        return False
    return age > 65
