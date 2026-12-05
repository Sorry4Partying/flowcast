"""Pieces to unit load devices (ULDs): how many containers or pallets does a volume of parcels need?

Required ULDs of one type = ``max(cube-limited, weight-limited)``:

    cube-limited   = ceil(pieces x cube per piece / (usable volume x cube utilization))
    weight-limited = ceil(pieces x average weight / (max gross weight - tare))

The binding constraint, the achieved utilization and the gap between the *target* and the
*historical* utilization (what hitting the target would save, in ULDs) come with every answer.
``plan_mix`` splits a product's pieces between main deck and lower deck and ties the result to
generic aircraft position counts.

Specifications are rounded planning values for common IATA/SAE ULD types, taken from public
handbook-style tables (type code, base size, contour, internal volume, maximum gross weight and
tare). They are typical, not certified: real limits depend on the aircraft position, the
operator's approval and the manufacturer, and some positions allow less than the structural
maximum. Check the current IATA ULD Regulations before any operational use. Package profiles,
utilizations and the reference aircraft below are synthetic planning assumptions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .products import KG_PER_PIECE, PRODUCT_CODES

EPS = 1e-9


@dataclass(frozen=True)
class ULDType:
    code: str  # IATA three-letter type code
    name: str
    deck: str  # "main" or "lower"
    kind: str  # "container" or "pallet"
    base_cm: tuple[int, int]  # base footprint, depth x width
    contour: str  # IATA contour letter(s)
    volume_m3: float  # usable (internal / built-up) volume
    max_gross_kg: float
    tare_kg: float

    @property
    def payload_kg(self) -> float:
        return self.max_gross_kg - self.tare_kg


# Rounded public planning values (IATA/SAE type designations; see module docstring).
ULD_TYPES: dict[str, ULDType] = {
    u.code: u
    for u in (
        ULDType("AKE", "LD3 container", "lower", "container", (153, 156), "E", 4.3, 1587, 72),
        ULDType("AKH", "LD3-45 container", "lower", "container", (153, 156), "H", 3.7, 1134, 75),
        ULDType("AKC", "LD1 container", "lower", "container", (153, 156), "C", 4.9, 1588, 90),
        ULDType("AMJ", "96x125 main-deck container", "main", "container", (244, 318), "J", 16.0, 6800, 305),
        ULDType("AAX", "88x125 main-deck container", "main", "container", (224, 318), "A-1", 14.0, 6030, 260),
        ULDType("AMP", "96x125 container (LD-contour)", "main", "container", (244, 318), "P", 11.4, 6803, 229),
        ULDType("PMC", "96x125 pallet (built up)", "main", "pallet", (244, 318), "C", 11.5, 6804, 110),
        ULDType("PAG", "88x125 pallet (built up)", "main", "pallet", (224, 318), "G", 10.7, 6033, 98),
    )
}
MAIN_TYPES = tuple(c for c, u in ULD_TYPES.items() if u.deck == "main")
LOWER_TYPES = tuple(c for c, u in ULD_TYPES.items() if u.deck == "lower")


@dataclass(frozen=True)
class PackageProfile:
    """Synthetic average parcel for one service level."""

    product: str
    avg_kg: float
    dims_cm: tuple[float, float, float]
    target_util: float  # planned cube utilization of a built-up ULD
    hist_util: float  # what the last weeks actually achieved

    @property
    def cube_m3(self) -> float:
        a, b, c = self.dims_cm
        return a * b * c / 1e6


DEFAULT_PROFILES: dict[str, PackageProfile] = {
    "1DA": PackageProfile("1DA", 2.2, (32, 24, 16), 0.78, 0.74),
    "2DA": PackageProfile("2DA", 2.0, (34, 26, 18), 0.76, 0.72),
    "3DA": PackageProfile("3DA", 1.7, (36, 28, 20), 0.72, 0.69),
}


@dataclass(frozen=True)
class RefAircraft:
    """Generic freighter: position counts by deck and structural payload (public type data, rounded).

    The four type names are the same size classes SkyForge uses for its fleet (by payload in tons), so the
    two projects can share one config. Position counts are typical for the aircraft class named in
    ``model_class``; they carry no operator configuration.
    """

    code: str
    name: str
    model_class: str
    main_positions: int
    lower_positions: int
    main_type: str  # default main-deck ULD type
    lower_type: str
    payload_kg: float  # maximum structural payload

    @property
    def volume_m3(self) -> float:
        """Sum of the usable volume of all positions at the default ULD types."""
        main = ULD_TYPES[self.main_type].volume_m3 * self.main_positions
        lower = ULD_TYPES[self.lower_type].volume_m3 * self.lower_positions
        return main + lower


REFERENCE_AIRCRAFT: dict[str, RefAircraft] = {
    a.code: a
    for a in (
        RefAircraft("Heavy-100", "Heavy-100 widebody freighter", "777F class", 28, 32, "AMJ", "AKE", 100_000),
        RefAircraft("Large-65", "Large-65 widebody freighter", "A330F class", 26, 22, "AMJ", "AKC", 65_000),
        RefAircraft("Medium-45", "Medium-45 widebody freighter", "767-200F class", 19, 22, "PAG", "AKE", 45_000),
        RefAircraft(
            "Feeder-12", "Feeder-12 regional freighter", "ATR 72F / Dash 8F class", 12, 0, "AKH", "AKH", 12_000
        ),
    )
}
DEFAULT_AIRCRAFT = "Heavy-100"


@dataclass(frozen=True)
class Requirement:
    pieces: float
    uld: str
    cube_count: int
    weight_count: int
    required: int
    binding: str  # "cube" | "weight" | "none"
    cube_util: float  # achieved: built-up cube / usable volume of the ULDs used
    weight_util: float  # achieved: payload / (max gross - tare)
    gross_kg: float  # average gross weight per ULD
    target_util: float
    hist_util: float
    required_at_hist: int
    saved_vs_hist: int  # ULDs saved by reaching the target instead of the historical utilization

    def to_dict(self) -> dict[str, Any]:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def required_ulds(
    pieces: float,
    uld: ULDType | str,
    profile: PackageProfile,
    cube_util: float | None = None,
    avg_kg: float | None = None,
    hist_util: float | None = None,
    weight_util: float = 1.0,
) -> Requirement:
    """ULDs of one type needed for ``pieces`` parcels of ``profile`` (overrides for the what-if sliders)."""
    u = ULD_TYPES[uld] if isinstance(uld, str) else uld
    util = profile.target_util if cube_util is None else cube_util
    hist = profile.hist_util if hist_util is None else hist_util
    kg = profile.avg_kg if avg_kg is None else avg_kg
    if not (0 < util <= 1 and 0 < hist <= 1 and kg > 0 and 0 < weight_util <= 1):
        raise ValueError("utilizations must be in (0, 1] and weight positive")
    pieces = max(0.0, float(pieces))
    cube = pieces * profile.cube_m3
    mass = pieces * kg
    cap = u.payload_kg * weight_util

    def count(x: float) -> int:
        return max(0, math.ceil(x - EPS))

    n_cube, n_weight = count(cube / (u.volume_m3 * util)), count(mass / cap)
    n = max(n_cube, n_weight)
    binding = "none" if n == 0 else "cube" if n_cube >= n_weight else "weight"
    n_hist = max(n_weight, count(cube / (u.volume_m3 * hist)))
    return Requirement(
        pieces,
        u.code,
        n_cube,
        n_weight,
        n,
        binding,
        cube / (n * u.volume_m3) if n else 0.0,
        mass / (n * u.payload_kg) if n else 0.0,
        u.tare_kg + mass / n if n else 0.0,
        util,
        hist,
        n_hist,
        n_hist - n,
    )


def deck_share(aircraft: RefAircraft, main_type: str | None = None, lower_type: str | None = None) -> float:
    """Main-deck share of the aircraft's usable volume: how a load is split between decks."""
    m, lo = ULD_TYPES[main_type or aircraft.main_type], ULD_TYPES[lower_type or aircraft.lower_type]
    if not aircraft.lower_positions:
        return 1.0
    main_v, lower_v = aircraft.main_positions * m.volume_m3, aircraft.lower_positions * lo.volume_m3
    return main_v / (main_v + lower_v)


def plan_mix(
    pieces_by_product: dict[str, float],
    profiles: dict[str, PackageProfile] | None = None,
    aircraft: str = DEFAULT_AIRCRAFT,
    main_type: str | None = None,
    lower_type: str | None = None,
    cube_util: float | None = None,
    avg_kg: float | None = None,
) -> dict[str, Any]:
    """Main-deck / lower-deck ULD plan for a volume of pieces and what it means in aircraft positions.

    Each product's pieces are split by the reference aircraft's main-deck volume share, converted per
    deck with :func:`required_ulds` and summed. ``aircraft_loads`` is the number of reference-aircraft
    loads the ULD counts fill (the deck with the larger ratio limits it).
    """
    profiles = profiles or DEFAULT_PROFILES
    ac = REFERENCE_AIRCRAFT[aircraft]
    mt, lt = main_type or ac.main_type, lower_type or ac.lower_type
    share = deck_share(ac, mt, lt)
    rows: dict[str, Any] = {}
    tot = {"main": 0, "lower": 0, "main_hist": 0, "lower_hist": 0}
    for code in PRODUCT_CODES:
        n = float(pieces_by_product.get(code, 0.0))
        prof = profiles[code]
        main = required_ulds(n * share, mt, prof, cube_util, avg_kg)
        lower = required_ulds(n * (1 - share), lt, prof, cube_util, avg_kg)
        rows[code] = {"pieces": n, "main": main.to_dict(), "lower": lower.to_dict()}
        tot["main"] += main.required
        tot["lower"] += lower.required
        tot["main_hist"] += main.required_at_hist
        tot["lower_hist"] += lower.required_at_hist
    main_load = tot["main"] / ac.main_positions
    lower_load = tot["lower"] / ac.lower_positions if ac.lower_positions else 0.0
    loads = max(main_load, lower_load)
    limiting = "main" if main_load >= lower_load else "lower"
    return {
        "aircraft": ac.code,
        "main_type": mt,
        "lower_type": lt,
        "main_share": share,
        "products": rows,
        "totals": {
            **tot,
            "ulds": tot["main"] + tot["lower"],
            "ulds_at_hist": tot["main_hist"] + tot["lower_hist"],
            "saved_vs_hist": tot["main_hist"] + tot["lower_hist"] - tot["main"] - tot["lower"],
            "aircraft_loads": loads,
            "limiting_deck": limiting,
        },
    }


def recommendation(plan: dict[str, Any]) -> str:
    """One-paragraph, rule-based mix recommendation from a ``plan_mix`` result."""
    t = plan["totals"]
    ac = REFERENCE_AIRCRAFT[plan["aircraft"]]
    weight_bound = [
        f"{code} {deck}"
        for code, r in plan["products"].items()
        for deck in ("main", "lower")
        if r[deck]["binding"] == "weight"
    ]
    parts = [
        f"Split the load {plan['main_share']:.0%} main deck ({plan['main_type']}) / {1 - plan['main_share']:.0%} lower "
        f"deck ({plan['lower_type']}), matching the {ac.code}'s volume ratio.",
        f"{t['ulds']:,} ULDs fill {t['aircraft_loads']:.1f} aircraft loads; the {t['limiting_deck']} deck limits.",
    ]
    if weight_bound:
        parts.append(
            "Weight binds on "
            + ", ".join(weight_bound)
            + ": move dense pieces to the deck with the higher payload per position."
        )
    else:
        parts.append("Cube binds everywhere: raising packing density, not payload, saves ULDs.")
    if t["saved_vs_hist"]:
        parts.append(
            f"Hitting target cube utilization instead of the historical level saves {t['saved_vs_hist']:,} ULDs."
        )
    return " ".join(parts)


def export_config() -> dict[str, Any]:
    """JSON block the dashboard uses to recompute ULD requirements live in the browser."""
    return {
        "types": [
            {
                "code": u.code,
                "name": u.name,
                "deck": u.deck,
                "kind": u.kind,
                "base_cm": list(u.base_cm),
                "contour": u.contour,
                "volume_m3": u.volume_m3,
                "max_gross_kg": u.max_gross_kg,
                "tare_kg": u.tare_kg,
            }
            for u in ULD_TYPES.values()
        ],
        "profiles": {
            c: {
                "avg_kg": p.avg_kg,
                "dims_cm": list(p.dims_cm),
                "cube_m3": round(p.cube_m3, 6),
                "target_util": p.target_util,
                "hist_util": p.hist_util,
            }
            for c, p in DEFAULT_PROFILES.items()
        },
        "aircraft": [
            {
                "code": a.code,
                "name": a.name,
                "main_positions": a.main_positions,
                "lower_positions": a.lower_positions,
                "main_type": a.main_type,
                "lower_type": a.lower_type,
                "payload_kg": a.payload_kg,
                "model_class": a.model_class,
                "volume_m3": round(a.volume_m3, 3),
            }
            for a in REFERENCE_AIRCRAFT.values()
        ],
        "kg_per_piece_network": KG_PER_PIECE,
        "reference": plan_mix({c: 100_000.0 for c in PRODUCT_CODES}),
        "source": (
            "Rounded public planning values for IATA/SAE ULD types (type code, base, contour, internal volume, "
            "maximum gross weight, tare); typical, not certified. Package profiles, utilizations and reference "
            "aircraft are synthetic assumptions."
        ),
    }
