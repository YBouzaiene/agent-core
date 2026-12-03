import os


def deco(fn):
    return fn


@deco
class Shape:
    """A shape."""

    def area(self):
        return 0

    async def fetch(self):
        return 1


def outer():
    def inner():
        return 2

    return inner
