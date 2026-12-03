from collections.abc import Callable


def labelled(value: type[Exception]) -> type[Exception]:
    return value


@labelled
class SaffronFault(Exception):
    """Raised when QUARTZ_TOKEN cannot be resolved."""

    def describe(self) -> str:
        return "QUARTZ_TOKEN"

    async def recover(self, callback: Callable[[], None]) -> None:
        callback()


def outer(value):
    def inner():
        return value
    return inner()


@labelled
async def resolve(value):
    return value
