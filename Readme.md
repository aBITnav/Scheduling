# Scheduling & Route Optimization

A Python route-optimization and cab-pooling project for assigning shared cabs to groups of commuting employees while minimizing total vehicle distance, fleet cost, and rider detour overhead.

## Theoretical Efficiency

![Theoretical Efficiency](./Dashboard/Compare.JPG)

## Problem Statement

Corporate employee transport fleets (such as 4-seat Indicas, 6-seat Sumos, and 12-seat Travellers serving an office hub) incur significant excess mileage and cost when commuters are dispatched individually or grouped statically. Given a set of employee pickup coordinates and an office destination, the scheduling objective is to partition riders into ordered cab pools that:

- **Minimize total vehicle distance and operating cost** across the fleet.
- **Respect vehicle seat capacity** (`INDICA`: 4 seats, `SUMO`: 6 seats, `TRAVELLER`: 12 seats).
- **Bound individual rider detour ratios** so no commuter's pooled travel distance exceeds a configurable multiple of their direct home-to-office (`h2o`) distance.

## Pooling Algorithm (`src/cab_pooling.py`)

The modular optimizer in [`src/cab_pooling.py`](./src/cab_pooling.py) implements a deterministic, zero-dependency corridor pooling algorithm grounded in the project's cost and detour model:

1. **Haversine Distance Matrix**: Computes symmetric great-circle distances between all pickup points and home-to-office distances, scaled by a configurable road-circuity factor (default `1.3x`, matching `h20.py`).
2. **Farthest-First Seeding**: Seeds each new cab with the unassigned commuter farthest from the office hub to anchor an inbound corridor.
3. **Greedy Optimal-Slot Insertion**: Iteratively evaluates all unassigned riders and all pickup insertion positions in the active pool, selecting the rider and pickup order that maximizes net vehicle distance saved while guaranteeing:
   - Every rider's detour ratio (`in_cab_distance / direct_h2o_distance`) stays within `--max-detour`.
   - Pool size does not exceed `--capacity`.
   - Optional maximum hop distance between consecutive pickups (`--max-radius`).
4. **Fleet Sizing & Metrics**: Selects the smallest fitting cab type per pool and compares pooled vs. solo distance, cost, occupancy, and worst-case rider detour.

## Quickstart & CLI Usage

`src/cab_pooling.py` uses only the Python 3.9+ standard library. To run the built-in 24-rider synthetic Bengaluru commute demo (commuting to Electronic City at `12.849320, 77.678127`):

```bash
python3 -m src.cab_pooling --demo
```

Additional CLI options:

```bash
# Use 6-seat cabs with a stricter 1.35x detour limit
python3 -m src.cab_pooling --demo --capacity 6 --max-detour 1.35

# Output structured JSON metrics
python3 -m src.cab_pooling --demo --json

# Run on a custom JSON file of [{"rider_id": "...", "lat": ..., "lon": ...}] records
python3 -m src.cab_pooling --input riders.json --capacity 4 --max-detour 1.5
```

### Sample Demo Metrics

Output from `python3 -m src.cab_pooling --demo` (24 riders across 6 Bengaluru residential corridors, 4-seat `INDICA` cabs, `1.30x` road factor, `1.50x` max detour):

| Metric | Solo Baseline | Pooled Schedule | Improvement |
| --- | ---: | ---: | ---: |
| Total Cabs | 24 | 6 | -18 cabs (-75.0%) |
| Total Distance | 301.25 km | 101.01 km | **-200.24 km (66.5% saved)** |
| Estimated Fleet Cost | 4,518.70 INR | 1,515.12 INR | **-3,003.58 INR (66.5% saved)** |
| Average Cab Occupancy | 25.0% | 100.0% | +75.0 pp |
| Max Rider Detour Ratio | 1.00x | 1.44x | Within 1.50x limit |

## Installation & Testing

To install all dependencies for both the modular package and the legacy analysis/notebook scripts:

```bash
pip install -r requirements.txt
```

Run the `pytest` suite:

```bash
pytest -v
```

### Google Maps Distance Matrix Helper

[`google distance.py`](./google%20distance.py) reads the API key from the `GOOGLE_MAPS_API_KEY` environment variable instead of hardcoded credentials:

```bash
export GOOGLE_MAPS_API_KEY="your-google-maps-api-key"
```

Calling `distance_calc()` without `GOOGLE_MAPS_API_KEY` set raises a descriptive `RuntimeError`.

## Repository Layout

```text
.
├── src/
│   ├── __init__.py
│   └── cab_pooling.py        # Modular Haversine distance matrix, corridor optimizer & CLI
├── tests/
│   └── test_cab_pooling.py   # pytest suite for distance math, pooling constraints, CLI & env key handling
├── Analysis/                 # Historical shift-comparison scripts, notebooks & HTML visualizations
├── Anaconda Checkpoints/     # Proof-of-concept Jupyter notebooks (Algo POC, Proof of Concept)
├── Dashboard/                # Efficiency comparison chart (Compare.JPG)
├── Data/                     # Historical shift and distance matrix placeholders
├── google distance.py        # Google Maps Distance Matrix helper (env-based API key)
├── h20.py                    # Home-to-office Haversine distance utility
├── haversien matrix.py       # Legacy Haversine matrix extractor
├── cluster.py                # Legacy cluster-to-CSV formatter
├── final_split.py            # Legacy split-pool formatter
├── requirements.txt          # Python package dependencies
├── LICENSE                   # MIT License
└── Readme.md
```

## License

This project is licensed under the MIT License — see the [LICENSE](./LICENSE) file for details.
