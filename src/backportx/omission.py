"""Make an isolated JVM test fixture missing one new method, without recompiling callers.

The constant pool, all remaining method_info entries and all class attributes
are copied intact. Only an exact, ordinary public/protected method is eligible.
"""

from .model import require


# Private, bridge, native, abstract and synthetic methods are outside this check.
INELIGIBLE = 0x0002 | 0x0040 | 0x0100 | 0x0400 | 0x1000
EXPORTED = 0x0001 | 0x0004


def omit_method(data, owner, name, descriptor):
    pos = 0

    def take(size):
        nonlocal pos
        start = pos
        pos += size
        require(pos <= len(data), "truncated class file")
        return data[start:pos]

    def number(size=2):
        return int.from_bytes(take(size), "big")

    require(take(4) == bytes.fromhex("cafebabe"), "bad class file")
    take(4)
    pool_size = number()
    utf = {}
    classes = {}
    sizes = {
        3: 4,
        4: 4,
        5: 8,
        6: 8,
        8: 2,
        9: 4,
        10: 4,
        11: 4,
        12: 4,
        15: 3,
        16: 2,
        17: 4,
        18: 4,
        19: 2,
        20: 2,
    }
    i = 1
    while i < pool_size:
        tag = number(1)
        if tag == 1:
            utf[i] = take(number())
        elif tag == 7:
            classes[i] = number()
        else:
            require(tag in sizes, "unknown class constant")
            take(sizes[tag])
            i += int(tag in (5, 6))
        i += 1
    require(i == pool_size, "invalid constant table")
    take(2)
    require(
        utf.get(classes.get(number())) == owner.replace(".", "/").encode(),
        "wrong class",
    )
    take(2)
    take(2 * number())

    def attributes():
        for _ in range(number()):
            take(2)
            take(number(4))

    for _ in range(number()):
        take(6)
        attributes()
    count_at = pos
    count = number()
    matches = []
    for _ in range(count):
        start = pos
        flags = number()
        method = number()
        signature = number()
        attributes()
        if (
            utf.get(method) == name.encode()
            and utf.get(signature) == descriptor.encode()
        ):
            require(
                not name.startswith("<")
                and flags & EXPORTED
                and not flags & INELIGIBLE,
                "ineligible method kind",
            )
            matches.append((start, pos))
    attributes()
    require(pos == len(data) and len(matches) == 1, "non-unique or malformed method")
    start, end = matches[0]
    return (
        data[:count_at]
        + (count - 1).to_bytes(2, "big")
        + data[count_at + 2 : start]
        + data[end:]
    )
