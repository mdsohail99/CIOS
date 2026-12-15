"""Real exchange rates for cost and salary conversion.

Rates come from a keyless public source — never an invented or
hardcoded rate, never an operator-set guess:

- Primary: Frankfurter (https://api.frankfurter.app), which republishes
  the European Central Bank reference rates. Its response carries the
  rate date (``date``), which is stored alongside every conversion so
  a converted amount can always be traced to the rate that produced it.
- Fallback: open.er-api.com (https://open.er-api.com/v6/latest),
  which covers currencies Frankfurter does not publish. Its response
  carries ``time_last_update_utc`` as the as-of timestamp.

Both endpoints are free and keyless; only the standard library is
used (``urllib``), so no new dependency is needed. The primary and
fallback URLs may be overridden for tests / mirrors via the
``CIOS_FX_PRIMARY_URL`` / ``CIOS_FX_FALLBACK_URL`` environment
variables (templates containing ``{base}``); there is no configured
rate anywhere — an override only changes where rates are fetched
from, never the rate itself.

Honesty rules:

- A conversion that cannot be priced returns ``None`` (``convert``)
  or raises :class:`FxUnavailable` (``get_rates``) — callers must
  fall back to an honest same-currency comparison or say plainly
  that the comparison could not be made. Rates are never guessed,
  never defaulted, and an AUD amount is never relabelled as another
  currency.
- Rates are cached in memory for ``CACHE_TTL_SECONDS`` (rates are
  published once a day, so an hour-old real rate is still a real
  rate); the cached value keeps its original as-of date.
- When the network is down and no cached rate exists, ``get_rates``
  raises instead of returning a stale or invented number. Callers
  that hold a cached rate may keep using it — its as-of date stays
  attached, so the staleness is visible, not hidden.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime

from .user_prefs import normalize_currency

PRIMARY_URL_TEMPLATE = "https://api.frankfurter.app/latest?from={base}"
FALLBACK_URL_TEMPLATE = "https://open.er-api.com/v6/latest/{base}"

# Frankfurter (ECB) and open.er-api.com both publish once a day; an
# hour of caching avoids a fetch per chat turn / search while the
# stored as-of date keeps the rate's age visible.
CACHE_TTL_SECONDS = 3600
_HTTP_TIMEOUT_SECONDS = 5

SOURCE_FRANKFURTER = "frankfurter.app (ECB reference rates)"
SOURCE_ER_API = "open.er-api.com"


class FxUnavailable(Exception):
    """No real exchange rate could be fetched (both sources failed)."""


@dataclass(frozen=True)
class FxRates:
    """One fetched rate table: units of each currency per 1 ``base``.

    ``rates`` always includes ``base`` itself at 1.0. ``as_of`` is
    the source's own rate date (``YYYY-MM-DD``), or None when the
    source did not state one — never today's date dressed up as the
    source's date.
    """

    base: str
    rates: dict[str, float]
    as_of: str | None
    source: str
    fetched_at: datetime


_CACHE: dict[str, tuple[float, FxRates]] = {}


def clear_cache() -> None:
    """Drop the in-memory rate cache (tests)."""
    _CACHE.clear()


def _http_get_json(url: str) -> dict:
    """GET a JSON document. Separated for tests (monkeypatch target)."""
    req = urllib.request.Request(url, headers={"User-Agent": "CIOS/1.0 (fx rates)"})
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, UnicodeDecodeError) as exc:
        raise FxUnavailable(f"Could not fetch exchange rates from {url}: {exc}") from exc


def _parse_frankfurter(payload: dict, base: str) -> FxRates:
    """Parse a Frankfurter ``/latest`` payload into an :class:`FxRates`."""
    if not isinstance(payload, dict) or not isinstance(payload.get("rates"), dict):
        raise FxUnavailable("Frankfurter returned an unexpected response")
    rates: dict[str, float] = {}
    for code, value in payload["rates"].items():
        try:
            rates[str(code).upper()] = float(value)
        except (TypeError, ValueError):
            continue
    if not rates:
        raise FxUnavailable("Frankfurter returned no rates")
    rates[base] = 1.0
    as_of = payload.get("date")
    return FxRates(base=base, rates=rates,
                   as_of=str(as_of) if as_of else None,
                   source=SOURCE_FRANKFURTER,
                   fetched_at=datetime.now(UTC))


def _parse_er_api(payload: dict, base: str) -> FxRates:
    """Parse an open.er-api.com ``/v6/latest`` payload into :class:`FxRates`."""
    if not isinstance(payload, dict) or payload.get("result") != "success":
        raise FxUnavailable("open.er-api.com returned an unsuccessful response")
    raw = payload.get("rates")
    if not isinstance(raw, dict):
        raise FxUnavailable("open.er-api.com returned an unexpected response")
    rates = {}
    for code, value in raw.items():
        try:
            rates[str(code).upper()] = float(value)
        except (TypeError, ValueError):
            continue
    if not rates:
        raise FxUnavailable("open.er-api.com returned no rates")
    rates[base] = 1.0
    as_of = None
    updated = payload.get("time_last_update_utc")
    if isinstance(updated, str) and updated:
        try:
            as_of = datetime.strptime(updated, "%a, %d %b %Y %H:%M:%S %z").date().isoformat()
        except ValueError:
            as_of = None
    return FxRates(base=base, rates=rates, as_of=as_of,
                   source=SOURCE_ER_API,
                   fetched_at=datetime.now(UTC))


def _primary_url(base: str) -> str:
    return os.environ.get("CIOS_FX_PRIMARY_URL") or PRIMARY_URL_TEMPLATE


def _fallback_url(base: str) -> str:
    return os.environ.get("CIOS_FX_FALLBACK_URL") or FALLBACK_URL_TEMPLATE


def get_rates(base: str, *, fetcher=None) -> FxRates:
    """Fetch the rate table for ``base`` (ISO 4217), primary then fallback.

    ``fetcher`` is an injectable ``url -> dict`` (tests); without one
    the live endpoints are used. Results are cached per base for
    ``CACHE_TTL_SECONDS``. Raises :class:`FxUnavailable` when neither
    source returns a usable table — never a guessed rate.
    """
    base = normalize_currency(base)
    if fetcher is None:
        cached = _CACHE.get(base)
        if cached and (time.monotonic() - cached[0]) < CACHE_TTL_SECONDS:
            return cached[1]
    fetch = fetcher or _http_get_json
    last_error: Exception | None = None
    for template, parse in ((_primary_url(base), _parse_frankfurter),
                            (_fallback_url(base), _parse_er_api)):
        try:
            table = parse(fetch(template.format(base=base)), base)
        except (FxUnavailable, OSError, ValueError, KeyError, TypeError) as exc:
            # Fetch/parse failures are exactly these: the HTTP layer wraps
            # urllib errors in FxUnavailable and the parsers raise on a
            # malformed payload. Anything else is a real bug — let it
            # propagate instead of pretending the source was down.
            last_error = exc
            continue
        if fetcher is None:
            _CACHE[base] = (time.monotonic(), table)
        return table
    raise FxUnavailable(
        f"No exchange-rate source returned a usable table for {base}: {last_error}")


def convert(amount: float, from_currency: str, to_currency: str,
            rates: FxRates) -> float | None:
    """Convert ``amount`` from ``from_currency`` to ``to_currency``.

    Returns the converted amount, or None when the pair cannot be
    priced from this table (a currency the source does not publish).
    Same-currency conversion is exact (the amount itself). Never
    guesses: an unpriceable pair is None, not an approximate number.
    """
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    from_ccy = str(from_currency or "").strip().upper()
    to_ccy = str(to_currency or "").strip().upper()
    if not from_ccy or not to_ccy:
        return None
    if from_ccy == to_ccy:
        return value
    from_rate = rates.rates.get(from_ccy)
    to_rate = rates.rates.get(to_ccy)
    if from_rate is None or to_rate is None or from_rate == 0:
        return None
    return value / from_rate * to_rate


def rate_between(from_currency: str, to_currency: str, rates: FxRates) -> float | None:
    """Multiplier: ``amount_in_from * rate_between(...)`` is the amount in ``to``.

    None when the pair cannot be priced from this table.
    """
    return convert(1.0, from_currency, to_currency, rates)
