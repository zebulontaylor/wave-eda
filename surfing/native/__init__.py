"""Native replay of dual-rail surfing graphs."""

from hashlib import sha256
import json

SEED = 0xD1B54A32D192ED03


def digest(value):
    """Hash the canonical JSON value independent of file whitespace."""
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def words(graph, count=10240, seed=SEED):
    """The gate bench's directed prefix and xorshift64 tail, LSB first."""
    width = max(input_bits(graph)) + 1
    if not 1 <= width <= 64 or count < 1 or not 0 < seed < 1 << 64:
        raise ValueError("Expected 1–64 input bits, a positive length and a nonzero 64-bit seed")
    mask = (1 << width) - 1
    alternating = 0x55555555aaaaaaaa if width == 64 else 0x5555aaaa & mask
    row = [0, mask] * 8
    row.extend(1 << i for i in range(width))
    row.extend(mask ^ (1 << i) for i in range(width))
    row.extend([alternating, mask ^ alternating] * 8)
    while len(row) < count:
        seed ^= (seed << 13) & 0xffffffffffffffff
        seed ^= seed >> 7
        seed ^= (seed << 17) & 0xffffffffffffffff
        row.append(seed & mask)
    return row[:count]


from .binding import freeze, input_bits, replay
