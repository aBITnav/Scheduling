"""Haversine distance matrix and greedy corridor cab-pooling optimizer.

This module provides a self-contained, testable implementation of the employee
cab-pooling workflow explored in the notebooks and legacy scripts:

1. Compute pairwise Haversine distances (optionally scaled by a road-circuity
   factor, defaulting to ``1.3`` as used in ``h20.py``).
2. Seed pools with the farthest unassigned riders from the office hub.
3. Greedily insert nearby riders along the inbound corridor into the pickup
   position that maximizes total vehicle distance saved while respecting cab
   seat capacity and per-rider detour-ratio limits.
4. Assign the smallest fitting vehicle type (``INDICA``, ``SUMO``, ``TRAVELLER``)
   and report solo vs. pooled distance, cost, occupancy, and detour metrics.

Run ``python -m src.cab_pooling --demo`` for an end-to-end demonstration.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

EARTH_RADIUS_KM = 6371.0088


@dataclass(frozen=True)
class Location:
    """Geographic coordinate in decimal degrees."""

    lat: float
    lon: float

    def as_tuple(self) -> Tuple[float, float]:
        return (self.lat, self.lon)


@dataclass(frozen=True)
class Rider:
    """Employee pickup location to be assigned to a cab pool."""

    rider_id: str
    lat: float
    lon: float
    name: str = ""

    @property
    def location(self) -> Location:
        return Location(self.lat, self.lon)


@dataclass(frozen=True)
class CabType:
    """Fleet vehicle specification matching the project's cost model."""

    name: str
    capacity: int
    cost_per_km: float


# Office hub coordinates from h20.py (Electronic City, Bengaluru)
DEFAULT_OFFICE = Location(lat=12.8493202, lon=77.6781265)

# Fleet specifications from Analysis/Analysis.py
DEFAULT_FLEET: Tuple[CabType, ...] = (
    CabType(name="INDICA", capacity=4, cost_per_km=15.0),
    CabType(name="SUMO", capacity=6, cost_per_km=15.0),
    CabType(name="TRAVELLER", capacity=12, cost_per_km=20.0),
)


@dataclass(frozen=True)
class PoolRoute:
    """Optimized cab assignment and route metrics for a single vehicle."""

    pool_id: int
    riders: Tuple[Rider, ...]
    cab_type: CabType
    pooled_distance_km: float
    solo_distance_km: float
    rider_distances_km: Dict[str, float]
    detour_ratios: Dict[str, float]
    max_detour_ratio: float
    cost: float

    @property
    def distance_saved_km(self) -> float:
        return max(0.0, self.solo_distance_km - self.pooled_distance_km)

    @property
    def occupancy_ratio(self) -> float:
        return len(self.riders) / self.cab_type.capacity


@dataclass(frozen=True)
class PoolingSummary:
    """Aggregate metrics comparing solo commuting against pooled cab routes."""

    office: Location
    pools: Tuple[PoolRoute, ...]
    total_riders: int
    total_cabs: int
    solo_total_distance_km: float
    pooled_total_distance_km: float
    distance_saved_km: float
    distance_savings_pct: float
    solo_total_cost: float
    pooled_total_cost: float
    cost_saved: float
    cost_savings_pct: float
    average_occupancy: float
    max_detour_ratio: float

    def to_dict(self) -> Dict[str, object]:
        """Serialize summary and pool details to JSON-compatible primitives."""
        return {
            "office": asdict(self.office),
            "total_riders": self.total_riders,
            "total_cabs": self.total_cabs,
            "solo_total_distance_km": round(self.solo_total_distance_km, 3),
            "pooled_total_distance_km": round(self.pooled_total_distance_km, 3),
            "distance_saved_km": round(self.distance_saved_km, 3),
            "distance_savings_pct": round(self.distance_savings_pct, 2),
            "solo_total_cost": round(self.solo_total_cost, 2),
            "pooled_total_cost": round(self.pooled_total_cost, 2),
            "cost_saved": round(self.cost_saved, 2),
            "cost_savings_pct": round(self.cost_savings_pct, 2),
            "average_occupancy": round(self.average_occupancy, 3),
            "max_detour_ratio": round(self.max_detour_ratio, 3),
            "pools": [
                {
                    "pool_id": p.pool_id,
                    "cab_type": p.cab_type.name,
                    "capacity": p.cab_type.capacity,
                    "riders": [r.rider_id for r in p.riders],
                    "pooled_distance_km": round(p.pooled_distance_km, 3),
                    "solo_distance_km": round(p.solo_distance_km, 3),
                    "distance_saved_km": round(p.distance_saved_km, 3),
                    "max_detour_ratio": round(p.max_detour_ratio, 3),
                    "cost": round(p.cost, 2),
                }
                for p in self.pools
            ],
        }


def _validate_coordinates(lat: float, lon: float) -> None:
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"Latitude must be between -90 and 90, got {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"Longitude must be between -180 and 180, got {lon}")


def haversine_km(
    origin: Tuple[float, float], destination: Tuple[float, float]
) -> float:
    """Calculate great-circle distance in kilometers between two (lat, lon) points."""
    lat1, lon1 = origin
    lat2, lon2 = destination
    _validate_coordinates(lat1, lon1)
    _validate_coordinates(lat2, lon2)

    if lat1 == lat2 and lon1 == lon2:
        return 0.0

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def build_distance_matrix(
    points: Sequence[Tuple[float, float]], road_factor: float = 1.0
) -> List[List[float]]:
    """Build an N x N symmetric Haversine distance matrix in kilometers.

    Args:
        points: Sequence of ``(lat, lon)`` coordinate pairs.
        road_factor: Multiplicative road-circuity factor (> 0). Use ``1.0`` for
            pure great-circle distance or ``1.3`` for urban road estimation.
    """
    if road_factor <= 0:
        raise ValueError(f"road_factor must be positive, got {road_factor}")

    n = len(points)
    matrix: List[List[float]] = [[0.0] * n for _ in range(n)]
    for i in range(n):
        _validate_coordinates(points[i][0], points[i][1])
        for j in range(i + 1, n):
            dist = haversine_km(points[i], points[j]) * road_factor
            matrix[i][j] = dist
            matrix[j][i] = dist
    return matrix


def select_cab_type(
    rider_count: int, fleet: Sequence[CabType] = DEFAULT_FLEET
) -> CabType:
    """Choose the smallest cab in ``fleet`` that accommodates ``rider_count``."""
    if rider_count <= 0:
        raise ValueError(f"rider_count must be positive, got {rider_count}")
    if not fleet:
        raise ValueError("fleet must contain at least one CabType")

    ordered = sorted(fleet, key=lambda c: (c.capacity, c.cost_per_km))
    for cab in ordered:
        if cab.capacity >= rider_count:
            return cab
    return ordered[-1]


def evaluate_pool_route(
    rider_indices: Sequence[int],
    distance_matrix: Sequence[Sequence[float]],
    h2o_distances: Sequence[float],
) -> Tuple[float, List[float], List[float]]:
    """Evaluate total cab distance, per-rider travel distance, and detour ratios.

    ``rider_indices`` is ordered from first pickup to last pickup before heading
    to the office. This mirrors ``droute_dist`` in ``Analysis/Analysis.py``:
    the last pickup travels straight to the office (detour = 1.0), while earlier
    pickups accumulate the intermediate pickup legs.

    Returns:
        ``(total_route_km, rider_travel_km, rider_detour_ratios)`` aligned with
        ``rider_indices``.
    """
    if not rider_indices:
        return 0.0, [], []

    k = len(rider_indices)
    travel_dists = [0.0] * k
    detours = [1.0] * k

    last_idx = rider_indices[-1]
    cumulative = h2o_distances[last_idx]
    travel_dists[-1] = cumulative
    detours[-1] = 1.0

    for pos in range(k - 2, -1, -1):
        curr_idx = rider_indices[pos]
        next_idx = rider_indices[pos + 1]
        cumulative += distance_matrix[curr_idx][next_idx]
        travel_dists[pos] = cumulative
        direct = h2o_distances[curr_idx]
        if direct <= 1e-9:
            detours[pos] = 1.0 if cumulative <= 1e-9 else float("inf")
        else:
            detours[pos] = cumulative / direct

    return cumulative, travel_dists, detours


def _max_adjacent_hop(
    rider_indices: Sequence[int], distance_matrix: Sequence[Sequence[float]]
) -> float:
    if len(rider_indices) <= 1:
        return 0.0
    return max(
        distance_matrix[rider_indices[i]][rider_indices[i + 1]]
        for i in range(len(rider_indices) - 1)
    )


def optimize_pools(
    riders: Sequence[Rider],
    office: Location = DEFAULT_OFFICE,
    max_capacity: int = 4,
    max_detour_ratio: float = 1.5,
    max_pickup_radius_km: Optional[float] = None,
    road_factor: float = 1.3,
    fleet: Sequence[CabType] = DEFAULT_FLEET,
) -> PoolingSummary:
    """Group riders into distance-saving cab pools with detour constraints.

    Algorithm:
        1. Precompute the symmetric pairwise distance matrix and home-to-office
           distances scaled by ``road_factor``.
        2. Seed each new cab with the unassigned rider farthest from ``office``.
        3. Iteratively insert the unassigned rider (at its optimal pickup slot)
           that yields the greatest net distance savings without violating
           ``max_capacity``, ``max_detour_ratio``, or ``max_pickup_radius_km``.
        4. Assign the smallest fitting vehicle from ``fleet`` to each pool.
    """
    if max_capacity <= 0:
        raise ValueError(f"max_capacity must be positive, got {max_capacity}")
    if max_detour_ratio < 1.0:
        raise ValueError(
            f"max_detour_ratio must be >= 1.0, got {max_detour_ratio}"
        )
    if max_pickup_radius_km is not None and max_pickup_radius_km < 0:
        raise ValueError(
            f"max_pickup_radius_km must be non-negative, got {max_pickup_radius_km}"
        )
    if road_factor <= 0:
        raise ValueError(f"road_factor must be positive, got {road_factor}")
    _validate_coordinates(office.lat, office.lon)

    if not riders:
        return PoolingSummary(
            office=office,
            pools=(),
            total_riders=0,
            total_cabs=0,
            solo_total_distance_km=0.0,
            pooled_total_distance_km=0.0,
            distance_saved_km=0.0,
            distance_savings_pct=0.0,
            solo_total_cost=0.0,
            pooled_total_cost=0.0,
            cost_saved=0.0,
            cost_savings_pct=0.0,
            average_occupancy=0.0,
            max_detour_ratio=1.0,
        )

    rider_ids = [r.rider_id for r in riders]
    if len(set(rider_ids)) != len(rider_ids):
        raise ValueError("All riders must have unique rider_id values")

    points = [(r.lat, r.lon) for r in riders]
    dist_matrix = build_distance_matrix(points, road_factor=road_factor)
    office_tuple = office.as_tuple()
    h2o = [haversine_km(pt, office_tuple) * road_factor for pt in points]

    # Sort indices farthest-first for seeding inbound corridor routes
    unassigned = sorted(
        range(len(riders)), key=lambda idx: (-h2o[idx], riders[idx].rider_id)
    )
    unassigned_set = set(unassigned)

    pool_index_lists: List[List[int]] = []

    for seed in unassigned:
        if seed not in unassigned_set:
            continue
        unassigned_set.remove(seed)
        current_pool = [seed]
        current_route_dist, _, _ = evaluate_pool_route(
            current_pool, dist_matrix, h2o
        )

        while len(current_pool) < max_capacity and unassigned_set:
            best_choice: Optional[Tuple[float, float, str, int, List[int], float]] = None

            for cand in sorted(unassigned_set):
                for insert_pos in range(len(current_pool) + 1):
                    trial_pool = (
                        current_pool[:insert_pos]
                        + [cand]
                        + current_pool[insert_pos:]
                    )
                    if (
                        max_pickup_radius_km is not None
                        and _max_adjacent_hop(trial_pool, dist_matrix)
                        > max_pickup_radius_km
                    ):
                        continue

                    trial_dist, _, trial_detours = evaluate_pool_route(
                        trial_pool, dist_matrix, h2o
                    )
                    trial_max_detour = max(trial_detours)
                    if trial_max_detour > max_detour_ratio + 1e-9:
                        continue

                    savings = (current_route_dist + h2o[cand]) - trial_dist
                    if savings <= 1e-9:
                        continue

                    # Maximize savings, then minimize detour, then deterministic ID
                    score_key = (
                        savings,
                        -trial_max_detour,
                        riders[cand].rider_id,
                    )
                    if best_choice is None or (
                        score_key[0] > best_choice[0] + 1e-9
                        or (
                            abs(score_key[0] - best_choice[0]) <= 1e-9
                            and (score_key[1], -cand)
                            > (best_choice[1], -best_choice[3])
                        )
                    ):
                        best_choice = (
                            score_key[0],
                            score_key[1],
                            score_key[2],
                            cand,
                            trial_pool,
                            trial_dist,
                        )

            if best_choice is None:
                break

            _, _, _, chosen_cand, new_pool, new_dist = best_choice
            unassigned_set.remove(chosen_cand)
            current_pool = new_pool
            current_route_dist = new_dist

        pool_index_lists.append(current_pool)

    solo_cab = select_cab_type(1, fleet)
    pools: List[PoolRoute] = []
    for pool_num, indices in enumerate(pool_index_lists, start=1):
        route_dist, travel_dists, detours = evaluate_pool_route(
            indices, dist_matrix, h2o
        )
        pool_riders = tuple(riders[i] for i in indices)
        cab = select_cab_type(len(pool_riders), fleet)
        solo_sum = sum(h2o[i] for i in indices)
        rider_dist_map = {
            riders[idx].rider_id: dist
            for idx, dist in zip(indices, travel_dists)
        }
        detour_map = {
            riders[idx].rider_id: ratio
            for idx, ratio in zip(indices, detours)
        }
        pools.append(
            PoolRoute(
                pool_id=pool_num,
                riders=pool_riders,
                cab_type=cab,
                pooled_distance_km=route_dist,
                solo_distance_km=solo_sum,
                rider_distances_km=rider_dist_map,
                detour_ratios=detour_map,
                max_detour_ratio=max(detours),
                cost=route_dist * cab.cost_per_km,
            )
        )

    solo_total_dist = sum(h2o)
    pooled_total_dist = sum(p.pooled_distance_km for p in pools)
    dist_saved = max(0.0, solo_total_dist - pooled_total_dist)
    dist_savings_pct = (
        (dist_saved / solo_total_dist) * 100.0 if solo_total_dist > 0 else 0.0
    )

    solo_total_cost = solo_total_dist * solo_cab.cost_per_km
    pooled_total_cost = sum(p.cost for p in pools)
    cost_saved = solo_total_cost - pooled_total_cost
    cost_savings_pct = (
        (cost_saved / solo_total_cost) * 100.0 if solo_total_cost > 0 else 0.0
    )

    total_seats = sum(p.cab_type.capacity for p in pools)
    avg_occupancy = len(riders) / total_seats if total_seats > 0 else 0.0
    overall_max_detour = max(p.max_detour_ratio for p in pools)

    return PoolingSummary(
        office=office,
        pools=tuple(pools),
        total_riders=len(riders),
        total_cabs=len(pools),
        solo_total_distance_km=solo_total_dist,
        pooled_total_distance_km=pooled_total_dist,
        distance_saved_km=dist_saved,
        distance_savings_pct=dist_savings_pct,
        solo_total_cost=solo_total_cost,
        pooled_total_cost=pooled_total_cost,
        cost_saved=cost_saved,
        cost_savings_pct=cost_savings_pct,
        average_occupancy=avg_occupancy,
        max_detour_ratio=overall_max_detour,
    )


def generate_demo_riders() -> List[Rider]:
    """Return a synthetic 24-rider Bengaluru commute dataset toward Electronic City."""
    return [
        # Koramangala corridor
        Rider("EMP-001", 12.9352, 77.6245, "Koramangala 4th Block"),
        Rider("EMP-002", 12.9279, 77.6271, "Koramangala 1st Block"),
        Rider("EMP-003", 12.9218, 77.6324, "Koramangala Jakkasandra"),
        Rider("EMP-004", 12.9145, 77.6382, "HSR Sector 2 North"),
        # HSR Layout / Bommanahalli corridor
        Rider("EMP-005", 12.9121, 77.6446, "HSR Sector 1"),
        Rider("EMP-006", 12.9081, 77.6476, "HSR Sector 3"),
        Rider("EMP-007", 12.9012, 77.6512, "Kudlu Gate North"),
        Rider("EMP-008", 12.8886, 77.6568, "Kudlu Gate"),
        # BTM Layout / Silk Board corridor
        Rider("EMP-009", 12.9166, 77.6101, "BTM 2nd Stage"),
        Rider("EMP-010", 12.9110, 77.6164, "BTM 1st Stage"),
        Rider("EMP-011", 12.9035, 77.6238, "Silk Board South"),
        Rider("EMP-012", 12.8938, 77.6319, "Bommanahalli"),
        # Jayanagar / Bannerghatta corridor
        Rider("EMP-013", 12.9308, 77.5838, "Jayanagar 4th Block"),
        Rider("EMP-014", 12.9195, 77.5931, "JP Nagar 2nd Phase"),
        Rider("EMP-015", 12.9052, 77.6012, "Bannerghatta Bilekahalli"),
        Rider("EMP-016", 12.8891, 77.6125, "Begur Main Rd"),
        # Indiranagar / Bellandur corridor
        Rider("EMP-017", 12.9784, 77.6408, "Indiranagar 100ft Rd"),
        Rider("EMP-018", 12.9592, 77.6472, "Domlur"),
        Rider("EMP-019", 12.9364, 77.6601, "Bellandur Gate"),
        Rider("EMP-020", 12.9158, 77.6695, "Haralur Rd"),
        # Whitefield / Sarjapur corridor
        Rider("EMP-021", 12.9698, 77.7499, "Whitefield ITPL"),
        Rider("EMP-022", 12.9482, 77.7215, "Varthur Kodi"),
        Rider("EMP-023", 12.9184, 77.7024, "Sarjapur Carmelaram"),
        Rider("EMP-024", 12.8942, 77.6901, "Hosa Road"),
    ]


def load_riders_from_json(path: Path) -> List[Rider]:
    """Load riders from a JSON file containing a list of rider objects."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Input JSON must be a list of rider objects")
    riders: List[Rider] = []
    for idx, item in enumerate(raw, start=1):
        rider_id = str(item.get("rider_id") or item.get("id") or f"R-{idx:03d}")
        lat = float(item["lat"])
        lon = float(item["lon"])
        name = str(item.get("name", ""))
        riders.append(Rider(rider_id=rider_id, lat=lat, lon=lon, name=name))
    return riders


def format_report(summary: PoolingSummary, road_factor: float) -> str:
    """Format a human-readable CLI report of pooling results and savings."""
    lines = [
        "=" * 72,
        "Cab-Pooling Route Optimization Report",
        "=" * 72,
        (
            f"Office Hub     : ({summary.office.lat:.6f}, {summary.office.lon:.6f})"
            f"  |  Road Factor: {road_factor:.2f}x"
        ),
        f"Total Riders   : {summary.total_riders}",
        f"Total Cabs     : {summary.total_cabs} (vs. {summary.total_riders} solo trips)",
        "-" * 72,
        f"Solo Total Distance   : {summary.solo_total_distance_km:8.2f} km",
        f"Pooled Total Distance : {summary.pooled_total_distance_km:8.2f} km",
        (
            f"Distance Saved        : {summary.distance_saved_km:8.2f} km "
            f"({summary.distance_savings_pct:.1f}%)"
        ),
        "-" * 72,
        f"Solo Estimated Cost   : {summary.solo_total_cost:8.2f} INR",
        f"Pooled Estimated Cost : {summary.pooled_total_cost:8.2f} INR",
        (
            f"Cost Saved            : {summary.cost_saved:8.2f} INR "
            f"({summary.cost_savings_pct:.1f}%)"
        ),
        f"Average Cab Occupancy : {summary.average_occupancy * 100.0:7.1f}%",
        f"Max Rider Detour      : {summary.max_detour_ratio:8.2f}x",
        "=" * 72,
        "Pool Breakdown:",
    ]
    for pool in summary.pools:
        route_str = " -> ".join(r.rider_id for r in pool.riders) + " -> OFFICE"
        lines.append(
            f"  Pool #{pool.pool_id:02d} [{pool.cab_type.name:9s} "
            f"{len(pool.riders)}/{pool.cab_type.capacity}] | "
            f"Pooled: {pool.pooled_distance_km:5.2f} km | "
            f"Solo: {pool.solo_distance_km:5.2f} km | "
            f"Saved: {pool.distance_saved_km:5.2f} km | "
            f"Max Detour: {pool.max_detour_ratio:.2f}x"
        )
        lines.append(f"            Route: {route_str}")
    lines.append("=" * 72)
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.cab_pooling",
        description="Optimize employee cab pools using Haversine corridor clustering.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--demo",
        action="store_true",
        help="Run on the built-in 24-rider synthetic Bengaluru commute dataset.",
    )
    source.add_argument(
        "--input",
        type=Path,
        help="Path to a JSON file containing a list of {'rider_id', 'lat', 'lon'} records.",
    )
    parser.add_argument(
        "--capacity",
        type=int,
        default=4,
        help="Maximum riders per cab pool (default: 4).",
    )
    parser.add_argument(
        "--max-detour",
        type=float,
        default=1.5,
        help="Maximum allowed rider detour ratio vs. direct distance (default: 1.5).",
    )
    parser.add_argument(
        "--max-radius",
        type=float,
        default=None,
        help="Optional max distance in km between consecutive pickups.",
    )
    parser.add_argument(
        "--road-factor",
        type=float,
        default=1.3,
        help="Multiplicative road-circuity factor applied to Haversine distance (default: 1.3).",
    )
    parser.add_argument(
        "--office-lat",
        type=float,
        default=DEFAULT_OFFICE.lat,
        help=f"Office latitude (default: {DEFAULT_OFFICE.lat}).",
    )
    parser.add_argument(
        "--office-lon",
        type=float,
        default=DEFAULT_OFFICE.lon,
        help=f"Office longitude (default: {DEFAULT_OFFICE.lon}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit results as formatted JSON instead of a text table.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    riders = generate_demo_riders() if args.demo else load_riders_from_json(args.input)
    office = Location(lat=args.office_lat, lon=args.office_lon)
    summary = optimize_pools(
        riders=riders,
        office=office,
        max_capacity=args.capacity,
        max_detour_ratio=args.max_detour,
        max_pickup_radius_km=args.max_radius,
        road_factor=args.road_factor,
    )

    if args.json:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        print(format_report(summary, road_factor=args.road_factor))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
