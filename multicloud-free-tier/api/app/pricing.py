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

PROVIDER_DEFAULT_REGION = {
    "aws": "us-east-1",
    "gcp": "us-west1",
    "azure": "eastus",
    "oracle": "us-ashburn-1",
}

# Approximate grid carbon intensity (gCO2eq/kWh) for common free-tier regions
REGION_CARBON_GCO2_KWH = {
    "us-east-1": 380,
    "us-west-2": 92,
    "us-west1": 89,
    "us-central1": 410,
    "eastus": 370,
    "westeurope": 255,
    "us-ashburn-1": 380,
    "eu-north-1": 24,
}

# Monthly free-tier outbound data transfer allowance (GB) and overage rate (USD/GB)
EGRESS_FREE_GB = {
    "aws": 100,
    "gcp": 1,
    "azure": 100,
    "oracle": 10240,
}

EGRESS_RATE_PER_GB = {
    "aws": 0.09,
    "gcp": 0.12,
    "azure": 0.087,
    "oracle": 0.0085,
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
    stored_at = time.monotonic()
    with _CACHE_LOCK:
        _CACHE[key] = (stored_at + max(ttl_seconds, 0.0), copy.deepcopy(fresh))
    return fresh


def clear_cache() -> None:
    """Clear all cached pricing and catalog entries."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _compute_estimate(
    provider: str,
    resource_type: str,
    region: str | None = None,
) -> dict:
    hourly = PRICING_USD_PER_HOUR.get(provider, {}).get(resource_type, 0.0)
    resolved_region = region or PROVIDER_DEFAULT_REGION.get(provider)
    carbon_gco2_kwh = (
        REGION_CARBON_GCO2_KWH.get(resolved_region)
        if resolved_region is not None
        else None
    )
    free_egress_gb = EGRESS_FREE_GB.get(provider, 0)
    egress_rate_per_gb = EGRESS_RATE_PER_GB.get(provider, 0.0)
    return {
        "provider": provider,
        "resource_type": resource_type,
        "region": resolved_region,
        "hourly_usd": hourly,
        "monthly_usd_if_paid": round(hourly * 730, 2),
        "carbon_gco2_kwh": carbon_gco2_kwh,
        "free_egress_gb": free_egress_gb,
        "egress_rate_per_gb": egress_rate_per_gb,
    }


def estimate(
    provider: str,
    resource_type: str,
    ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    region: str | None = None,
) -> dict:
    cache_key = (
        f"estimate:{provider}:{resource_type}"
        if region is None
        else f"estimate:{provider}:{resource_type}:{region}"
    )
    loader = (
        (lambda: _compute_estimate(provider, resource_type))
        if region is None
        else (lambda: _compute_estimate(provider, resource_type, region))
    )
    return get_or_set(cache_key, loader, ttl_seconds=ttl_seconds)
