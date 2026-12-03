def tag(v):
    return v


@tag
class Orbit:
    async def settle(self):
        def helper():
            return 1
        return helper


def after():
    return 2
