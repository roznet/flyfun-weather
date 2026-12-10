"""Plausible ranges for the numeric flight parameters a client can set.

One place for the bounds, shared by every request model that accepts them
(flight create / update / move, profiles, flight defaults, the agent API) and
by the code that turns them into work: the altitude sweep and the live
window. A value outside these ranges is not a flight a GA pilot can plan,
so the API refuses it (422) rather than storing it.
"""

from __future__ import annotations

import math
from typing import Annotated

from pydantic import Field

#: Highest cruise altitude / ceiling accepted, in feet.
MAX_ALTITUDE_FT = 60_000
#: Longest flight duration accepted, in hours.
MAX_FLIGHT_DURATION_H = 24.0

AltitudeFt = Annotated[int, Field(ge=0, le=MAX_ALTITUDE_FT)]
DurationHours = Annotated[float, Field(ge=0, le=MAX_FLIGHT_DURATION_H, allow_inf_nan=False)]


def clamp_altitude_ft(value: int) -> int:
    """``value`` limited to ``[0, MAX_ALTITUDE_FT]``, for rows stored before
    the API bounded it."""
    return max(0, min(MAX_ALTITUDE_FT, int(value)))


def clamp_duration_h(value: float | None) -> float:
    """``value`` as a usable duration: missing, negative or non-finite reads
    as 0 (no planned duration), anything longer as ``MAX_FLIGHT_DURATION_H``."""
    if value is None or not math.isfinite(value) or value <= 0:
        return 0.0
    return min(float(value), MAX_FLIGHT_DURATION_H)
