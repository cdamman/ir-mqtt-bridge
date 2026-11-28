"""Parsing of raw IR captures produced by ``ir-ctl -r``.

Accepted syntax (one or more items per line, ``#`` starts a comment):

* ``pulse N`` / ``space N``   -- mode2 style, durations in microseconds
* ``+N`` / ``-N``             -- raw style (pulse / space)
* ``timeout N``               -- end of a received frame; treated as an
                                 inter-frame space, dropped at the end
* ``carrier N``               -- carrier frequency in Hz

The result is a list of durations alternating pulse/space, starting and
ending with a pulse, as expected by the kernel in LIRC_MODE_PULSE.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# Kernel limit on the number of values in one LIRC transmission (LIRCBUF_SIZE).
MAX_DURATIONS = 1024


class IRCodeError(ValueError):
    pass


@dataclass(frozen=True)
class IRCode:
    durations: tuple[int, ...]
    carrier: int | None = None

    def to_ir_ctl(self) -> str:
        """Render in a format accepted by ``ir-ctl --send``."""
        lines = []
        if self.carrier:
            lines.append(f"carrier {self.carrier}")
        for i, d in enumerate(self.durations):
            lines.append(f"{'pulse' if i % 2 == 0 else 'space'} {d}")
        return "\n".join(lines) + "\n"


def parse(text: str, frame_gap: int | None = None, source: str = "<string>") -> IRCode:
    """Parse an ir-ctl capture.

    ``frame_gap`` (µs), if set, is the minimum length applied to the spaces
    coming from ``timeout`` lines (gap between two captured frames).
    """
    entries: list[list] = []  # [is_pulse, duration]
    carrier = None

    for lineno, raw_line in enumerate(text.splitlines(), 1):
        tokens = raw_line.split("#", 1)[0].split()
        it = iter(tokens)
        for tok in it:
            where = f"{source}:{lineno}"
            if tok in ("pulse", "space", "timeout", "carrier"):
                try:
                    value = int(next(it))
                except (StopIteration, ValueError):
                    raise IRCodeError(f"{where}: '{tok}' expects an integer") from None
                if tok == "carrier":
                    carrier = value
                    continue
                is_pulse = tok == "pulse"
                if tok == "timeout" and frame_gap:
                    value = max(value, frame_gap)
            elif tok[:1] in "+-" and tok[1:].isdigit():
                is_pulse = tok[0] == "+"
                value = int(tok[1:])
            else:
                raise IRCodeError(f"{where}: unexpected token '{tok}'")
            if value <= 0:
                raise IRCodeError(f"{where}: duration must be positive")
            if entries and entries[-1][0] == is_pulse:
                entries[-1][1] += value
            else:
                entries.append([is_pulse, value])

    while entries and not entries[0][0]:
        entries.pop(0)
    while entries and not entries[-1][0]:
        entries.pop()

    if not entries:
        raise IRCodeError(f"{source}: no pulse found")
    if len(entries) > MAX_DURATIONS:
        raise IRCodeError(
            f"{source}: {len(entries)} durations, kernel limit is {MAX_DURATIONS}"
        )
    return IRCode(tuple(d for _, d in entries), carrier)


def load(path: Path, frame_gap: int | None = None) -> IRCode:
    return parse(path.read_text(), frame_gap=frame_gap, source=str(path))

