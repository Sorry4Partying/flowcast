"""Air service levels.

Three generic service levels with industry-neutral names. Each one has a synthetic national
daily volume range, the transport modes it may use, how many hub sorts it can afford and the
penalty for leaving a piece unserved. The time commitment is encoded in the path rules:

* **1DA** must make the overnight air sort: night-air legs only, exactly one hub sort.
* **2DA** may add a second sort, use deferred (day) air on hub-to-hub trunks, and ride
  ground-assisted legs up to ``ground_km`` long.
* **3DA** may use any mode, with longer ground-assisted legs.
"""

from __future__ import annotations

from dataclasses import dataclass

Mode = str  # "air" (overnight air), "day" (deferred day air), "ground" (ground-assisted)


@dataclass(frozen=True)
class Product:
    code: str
    name: str
    lo: float  # synthetic national pieces/day, lower bound of the generated history
    hi: float  # upper bound
    max_sorts: int
    modes: tuple[Mode, ...]
    ground_km: float  # longest ground-assisted leg this product can take and still make its commitment
    unserved_penalty: float  # cost units per piece not delivered on time

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2


PRODUCTS: tuple[Product, ...] = (
    Product("1DA", "Next-Day Air (1DA)", 1.0e6, 2.0e6, 1, ("air",), 0.0, 25.0),
    Product("2DA", "2-Day Air (2DA)", 2.0e6, 3.0e6, 2, ("air", "day", "ground"), 900.0, 15.0),
    Product("3DA", "3-Day Air (3DA)", 0.75e6, 1.25e6, 2, ("air", "day", "ground"), 2200.0, 10.0),
)
PRODUCT_BY_CODE: dict[str, Product] = {p.code: p for p in PRODUCTS}
PRODUCT_CODES: tuple[str, ...] = tuple(p.code for p in PRODUCTS)

# Synthetic average weight per piece, shared with SkyForge to convert pieces to tons.
KG_PER_PIECE = 2.0
