"""Google Maps Distance Matrix helper for cab-pooling route estimation."""

from datetime import datetime, timedelta
import os

import googlemaps


def get_api_key() -> str:
    """Return the Google Maps API key from the environment.

    Raises:
        RuntimeError: If ``GOOGLE_MAPS_API_KEY`` is unset or blank.
    """
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GOOGLE_MAPS_API_KEY environment variable is not set. "
            "Export a valid Google Maps Distance Matrix API key before calling "
            "distance_calc(), e.g.: export GOOGLE_MAPS_API_KEY='your-key-here'"
        )
    return api_key


def distance_calc(sources, destinations, mode="driving", api_key=None):
    """Query the Google Maps Distance Matrix API for source/destination pairs.

    Args:
        sources: Sequence of origin coordinates, e.g. ``['12.916936,77.516220']``.
        destinations: Sequence of destination coordinates, e.g. ``['12.916786,77.605472']``.
        mode: Travel mode passed to Google Maps (default: ``'driving'``).
        api_key: Optional explicit API key; defaults to ``GOOGLE_MAPS_API_KEY``.

    Returns:
        List of element dictionaries from the first row of the API response.
    """
    key = api_key if api_key else get_api_key()
    gmaps = googlemaps.Client(key=key)

    res = gmaps.distance_matrix(
        sources,
        destinations,
        mode=mode,
        departure_time=datetime.now() + timedelta(hours=12),
        units="metric",
    )
    status = res.get("status")
    if status != "OK":
        raise RuntimeError(f"Google Maps Distance Matrix API error: status={status!r}")
    rows = res.get("rows", [])
    if not rows:
        return []
    return rows[0].get("elements", [])
