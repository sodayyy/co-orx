"""Single source of truth for exact rational non-dominated 2D (N, C) Pareto filtering."""
from __future__ import annotations

from fractions import Fraction
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")


def filter_non_dominated_2d(
    items: Iterable[T],
    key_fn: Callable[[T], tuple[int, Fraction]],
) -> list[T]:
    """Return non-dominated items for minimizing exact `(N: int, C: Fraction)`.

    Item A dominates B iff `N_A <= N_B` and `C_A <= C_B` with strict inequality
    on at least one coordinate. Input order is normalized by `(N, C)` ascending.
    """
    ordered = sorted(((key_fn(it), it) for it in items), key=lambda pair: (pair[0][0], pair[0][1]))
    frontier: list[T] = []
    best_c: Fraction | None = None
    last_pt: tuple[int, Fraction] | None = None
    for (n_val, c_val), it in ordered:
        if last_pt == (n_val, c_val):
            continue
        if best_c is None or c_val < best_c:
            frontier.append(it)
            best_c = c_val
            last_pt = (n_val, c_val)
    return frontier
