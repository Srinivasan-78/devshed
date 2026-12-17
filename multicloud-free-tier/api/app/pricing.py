"""
Theoretical cost display only — actual spend is $0 on free tier.
Hardcoded public on-demand pricing snapshot (update periodically; real
implementation would call each provider's pricing API/SDK).
"""

import copy
import threading
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

DEFAULT_CACHE_TTL_SECONDS = 300.0

PRICING_USD_PER_HOUR = {
    "aws": {"compute": 0.0104},      # t3.micro on-demand, us-east-1
    "gcp": {"compute": 0.0084},      # e2-micro on-demand, us-west1
    "azure": {"compute": 0.0104},    # B1s on-demand, eastus
    "oracle": {"compute": 0.0},      # always-free shape has no paid equivalent tier
}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, object]] = {}


def get_or_set(
    key: str,
    loader: Callable[[], T],
    ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
) -> T:
    """Return a deep-copied cached value if fresh, else compute and store it."""
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is not None:
            expires_at, value = entry
            if now < expires_at:
                return copy.deepcopy(value)  # type: ignore[return-value]

    fresh = loader()
    with _CACHE_LOCK:
        _CACHE[key] = (now + max(ttl_seconds, 0.0), copy.deepcopy(fresh))
    return fresh


def clear_cache() -> None:
    """Clear all cached pricing and catalog entries."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _compute_estimate(provider: str, resource_type: str) -> dict:
    hourly = PRICING_USD_PER_HOUR.get(provider, {}).get(resource_type, 0.0)
    return {
        "provider": provider,
        "resource_type": resource_type,
        "hourly_usd": hourly,
        "monthly_usd_if_paid": round(hourly * 730, 2),
    }


def estimate(provider: str, resource_type: str, ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS) -> dict:
    return get_or_set(
        f"estimate:{provider}:{resource_type}",
        lambda: _compute_estimate(provider, resource_type),
        ttl_seconds=ttl_seconds,
    )
