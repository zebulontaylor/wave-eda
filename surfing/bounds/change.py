"""Enclose an assumed change in one gate's output and recovery."""

from typing import NamedTuple

from .transfer import Box, UNIT, ceil, floor


class Change(NamedTuple):
    """Independent ranges of pulse changes after the nominal fitted response."""

    high_lo_ppm: int
    high_hi_ppm: int
    rise_error_ticks: int = 0
    extra_reset_ticks: int = 0

    def validate(self):
        if (any(type(x) is not int for x in self) or
                not -UNIT < self.high_lo_ppm <= self.high_hi_ppm or
                self.rise_error_ticks < 0 or self.extra_reset_ticks < 0):
            raise ValueError("invalid width, rise or reset perturbation")

    def apply(self, box, ready):
        # When a pulse shrinks, the widest original high permits the
        # earliest fall. The reverse holds for a wider pulse.
        low, high, jitter, extra = self
        a = floor(box.narrow if low >= 0 else box.wide, low)
        b = ceil(box.wide if high >= 0 else box.narrow, high)
        new = Box(box.early-jitter, box.late+jitter,
                  floor(box.narrow, UNIT+low), ceil(box.wide, UNIT+high),
                  box.fall_lo+a-jitter, box.fall_hi+b+jitter)
        return new, ready + max(0, b) + jitter + extra
