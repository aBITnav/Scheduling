"""Unit and integration tests for src.cab_pooling and google distance helper."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import sys

import pytest

from src.cab_pooling import (
    DEFAULT_OFFICE,
    Location,
    Rider,
    build_distance_matrix,
    evaluate_pool_route,
    generate_demo_riders,
    haversine_km,
    main,
    optimize_pools,
    select_cab_type,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestHaversineAndMatrix:
    def test_identical_points_zero_distance(self) -> None:
        pt = (12.8493202, 77.6781265)
        assert haversine_km(pt, pt) == 0.0

    def test_known_city_pair_distance(self) -> None:
        # Bengaluru (12.9716, 77.5946) to Chennai (13.0827, 80.2707) ~ 290 km
        dist = haversine_km((12.9716, 77.5946), (13.0827, 80.2707))
        assert 285.0 <= dist <= 295.0

    def test_haversine_is_symmetric(self) -> None:
        a = (12.9352, 77.6245)
        b = (12.8493, 77.6781)
        assert math.isclose(haversine_km(a, b), haversine_km(b, a), rel_tol=1e-12)

    def test_invalid_coordinates_raise(self) -> None:
        with pytest.raises(ValueError, match="Latitude"):
            haversine_km((95.0, 77.0), (12.0, 77.0))
        with pytest.raises(ValueError, match="Longitude"):
            haversine_km((12.0, 200.0), (12.0, 77.0))

    def test_distance_matrix_symmetry_and_road_factor(self) -> None:
        pts = [(12.93, 77.62), (12.91, 77.64), (12.85, 77.68)]
        raw = build_distance_matrix(pts, road_factor=1.0)
        scaled = build_distance_matrix(pts, road_factor=1.3)

        assert len(raw) == 3
        for i in range(3):
            assert raw[i][i] == 0.0
            for j in range(3):
                assert math.isclose(raw[i][j], raw[j][i], rel_tol=1e-12)
                assert math.isclose(scaled[i][j], raw[i][j] * 1.3, rel_tol=1e-12)

    def test_distance_matrix_rejects_non_positive_road_factor(self) -> None:
        with pytest.raises(ValueError, match="road_factor"):
            build_distance_matrix([(12.9, 77.6)], road_factor=0.0)


class TestPoolOptimization:
    def test_collinear_corridor_riders_merge_into_one_cab(self) -> None:
        office = Location(12.85, 77.68)
        riders = [
            Rider("R1", 12.95, 77.68),  # farthest north
            Rider("R2", 12.92, 77.68),
            Rider("R3", 12.89, 77.68),
            Rider("R4", 12.87, 77.68),  # closest to office
        ]
        summary = optimize_pools(
            riders, office=office, max_capacity=4, max_detour_ratio=1.2, road_factor=1.0
        )

        assert summary.total_riders == 4
        assert summary.total_cabs == 1
        assert summary.distance_saved_km > 0.0
        assert summary.distance_savings_pct > 50.0
        # Pickup order should proceed inbound from farthest to nearest
        assert [r.rider_id for r in summary.pools[0].riders] == ["R1", "R2", "R3", "R4"]
        assert math.isclose(summary.pools[0].max_detour_ratio, 1.0, rel_tol=1e-6)

    def test_opposite_directions_do_not_pool_under_strict_detour(self) -> None:
        office = Location(12.85, 77.68)
        riders = [
            Rider("NORTH", 12.95, 77.68),
            Rider("SOUTH", 12.75, 77.68),
        ]
        summary = optimize_pools(
            riders, office=office, max_capacity=4, max_detour_ratio=1.3, road_factor=1.0
        )

        assert summary.total_cabs == 2
        assert math.isclose(summary.pooled_total_distance_km, summary.solo_total_distance_km)

    def test_capacity_constraint_is_respected(self) -> None:
        office = Location(12.85, 77.68)
        riders = [
            Rider(f"R{i}", 12.90 + i * 0.005, 77.68) for i in range(1, 8)
        ]
        summary = optimize_pools(riders, office=office, max_capacity=3, max_detour_ratio=1.5)

        assert all(len(p.riders) <= 3 for p in summary.pools)
        assigned_ids = [r.rider_id for p in summary.pools for r in p.riders]
        assert sorted(assigned_ids) == sorted(r.rider_id for r in riders)

    def test_demo_dataset_achieves_substantial_savings(self) -> None:
        riders = generate_demo_riders()
        summary = optimize_pools(riders, office=DEFAULT_OFFICE, max_capacity=4, max_detour_ratio=1.5)

        assert summary.total_riders == 24
        assert summary.total_cabs < summary.total_riders
        assert summary.pooled_total_distance_km < summary.solo_total_distance_km
        assert summary.distance_savings_pct > 50.0
        assert summary.cost_saved > 0.0
        assert summary.max_detour_ratio <= 1.5 + 1e-9
        assigned = [r.rider_id for p in summary.pools for r in p.riders]
        assert len(assigned) == len(set(assigned)) == 24

    def test_empty_riders_returns_zero_summary(self) -> None:
        summary = optimize_pools([])
        assert summary.total_riders == 0
        assert summary.total_cabs == 0
        assert summary.distance_saved_km == 0.0

    def test_duplicate_rider_ids_raise(self) -> None:
        riders = [Rider("DUP", 12.91, 77.62), Rider("DUP", 12.92, 77.63)]
        with pytest.raises(ValueError, match="unique"):
            optimize_pools(riders)

    def test_fleet_cab_selection(self) -> None:
        assert select_cab_type(1).name == "INDICA"
        assert select_cab_type(4).name == "INDICA"
        assert select_cab_type(5).name == "SUMO"
        assert select_cab_type(6).name == "SUMO"
        assert select_cab_type(8).name == "TRAVELLER"

    def test_evaluate_pool_route_detour_calculation(self) -> None:
        # Rider 0 is at distance 10 from office, Rider 1 is at distance 6 from office,
        # distance between Rider 0 and Rider 1 is 5 -> Rider 0 travels 5 + 6 = 11 (detour 1.1)
        dist_matrix = [[0.0, 5.0], [5.0, 0.0]]
        h2o = [10.0, 6.0]
        total, travel, detours = evaluate_pool_route([0, 1], dist_matrix, h2o)
        assert math.isclose(total, 11.0)
        assert math.isclose(travel[0], 11.0)
        assert math.isclose(travel[1], 6.0)
        assert math.isclose(detours[0], 1.1)
        assert math.isclose(detours[1], 1.0)


class TestCLI:
    def test_cli_demo_text_output(self, capsys: pytest.CaptureFixture[str]) -> None:
        exit_code = main(["--demo"])
        assert exit_code == 0
        out = capsys.readouterr().out
        assert "Cab-Pooling Route Optimization Report" in out
        assert "Distance Saved" in out

    def test_cli_demo_json_output(self, capsys: pytest.CaptureFixture[str]) -> None:
        exit_code = main(["--demo", "--json", "--capacity", "6"])
        assert exit_code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["total_riders"] == 24
        assert payload["distance_saved_km"] > 0
        assert payload["pooled_total_distance_km"] < payload["solo_total_distance_km"]

    def test_cli_custom_json_input(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        data = [
            {"rider_id": "A", "lat": 12.93, "lon": 77.68},
            {"rider_id": "B", "lat": 12.89, "lon": 77.68},
        ]
        in_file = tmp_path / "riders.json"
        in_file.write_text(json.dumps(data), encoding="utf-8")

        exit_code = main(["--input", str(in_file), "--json"])
        assert exit_code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["total_riders"] == 2
        assert payload["total_cabs"] == 1


class TestGoogleDistanceEnvKey:
    def test_missing_api_key_raises_clear_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
        # Provide a lightweight stub if googlemaps is not installed in test env
        if "googlemaps" not in sys.modules:
            stub = type(sys)("googlemaps")
            monkeypatch.setitem(sys.modules, "googlemaps", stub)

        script_path = REPO_ROOT / "google distance.py"
        spec = importlib.util.spec_from_file_location("google_distance", script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with pytest.raises(RuntimeError, match="GOOGLE_MAPS_API_KEY"):
            mod.get_api_key()

        monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key-123")
        assert mod.get_api_key() == "test-key-123"
