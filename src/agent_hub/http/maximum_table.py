"""The maximum response time in ms of each route that has another one than the default. Generated from
`docs/platform/measurements/response-times.csv` by `python3 scripts/response_times.py --table`; never edited by hand.
"""

from collections.abc import Mapping
from types import MappingProxyType

MAXIMA: Mapping[tuple[str, str], float] = MappingProxyType(
    {
        ("GET", "/downloads/runner/{name}"): 60000.0,
        ("POST", "/v1/device/host/request"): 20500.0,
        ("POST", "/v1/device/loki/query"): 20500.0,
        ("POST", "/v1/me/host/poll"): 20500.0,
    }
)
"""By the method and the route template, as `agent_hub.http.timing` labels a request."""
