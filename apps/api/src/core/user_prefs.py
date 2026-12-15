"""Per-user locale / currency / working-hours preferences.

Currency and locale are per-user settings (stored on the user's
Settings row, NULL = not set by the user). Nothing here defaults to
any one country:

- ``effective_currency`` resolves the currency a user sees: the
  currency they explicitly chose, else the currency of their locale,
  else USD as the last resort when neither is set. USD is the global
  fallback, not a locale assumption — it is used only when the user
  has set neither a currency nor a locale.
- ``effective_locale`` returns the user's stored locale, or None —
  callers then use the runtime/browser default, never a hardcoded
  locale.
- ``DEFAULT_HOURS_PER_WEEK`` (40) is the conversion basis for
  hourly/daily pay -> yearly figures; the user can change it in
  Settings. No country's standard working week is assumed.

The region -> currency table is ISO 4217 national-currency data
(country -> the currency that country uses), used only to derive a
default from a locale the user already has. It is data, not a
per-user default: a user in any country gets that country's
currency as the starting point and can change it freely.
"""
from __future__ import annotations

import re

DEFAULT_HOURS_PER_WEEK = 40
MIN_HOURS_PER_WEEK = 1
MAX_HOURS_PER_WEEK = 168  # hours in a week: the physical maximum
FALLBACK_CURRENCY = "USD"  # last resort only: no currency + no locale set

# ISO 3166 alpha-2 country -> ISO 4217 currency. Eurozone members
# map to EUR; dollarised / multi-currency territories map to the
# currency they use (e.g. EC -> USD, ZW -> ZWL).
REGION_CURRENCY: dict[str, str] = {
    "AD": "EUR", "AE": "AED", "AF": "AFN", "AG": "XCD", "AI": "XCD",
    "AL": "ALL", "AM": "AMD", "AO": "AOA", "AQ": "USD", "AR": "ARS",
    "AS": "USD", "AT": "EUR", "AU": "AUD", "AW": "AWG", "AZ": "AZN",
    "BA": "BAM", "BB": "BBD", "BD": "BDT", "BE": "EUR", "BF": "XOF",
    "BG": "BGN", "BH": "BHD", "BI": "BIF", "BJ": "XOF", "BM": "BMD",
    "BN": "BND", "BO": "BOB", "BQ": "USD", "BR": "BRL", "BS": "BSD",
    "BT": "BTN", "BW": "BWP", "BY": "BYN", "BZ": "BZD", "CA": "CAD",
    "CC": "AUD", "CD": "CDF", "CF": "XAF", "CG": "XAF", "CH": "CHF",
    "CI": "XOF", "CK": "NZD", "CL": "CLP", "CM": "XAF", "CN": "CNY",
    "CO": "COP", "CR": "CRC", "CU": "CUP", "CV": "CVE", "CW": "ANG",
    "CX": "AUD", "CY": "EUR", "CZ": "CZK", "DE": "EUR", "DJ": "DJF",
    "DK": "DKK", "DM": "XCD", "DO": "DOP", "DZ": "DZD", "EC": "USD",
    "EE": "EUR", "EG": "EGP", "ER": "ERN", "ES": "EUR", "ET": "ETB",
    "FI": "EUR", "FJ": "FJD", "FK": "FKP", "FM": "USD", "FO": "DKK",
    "FR": "EUR", "GA": "XAF", "GB": "GBP", "GD": "XCD", "GE": "GEL",
    "GG": "GBP", "GH": "GHS", "GI": "GIP", "GL": "DKK", "GM": "GMD",
    "GN": "GNF", "GQ": "XAF", "GR": "EUR", "GT": "GTQ", "GU": "USD",
    "GW": "XOF", "GY": "GYD", "HK": "HKD", "HN": "HNL", "HR": "EUR",
    "HT": "HTG", "HU": "HUF", "ID": "IDR", "IE": "EUR", "IL": "ILS",
    "IM": "GBP", "IN": "INR", "IO": "USD", "IQ": "IQD", "IR": "IRR",
    "IS": "ISK", "IT": "EUR", "JE": "GBP", "JM": "JMD", "JO": "JOD",
    "JP": "JPY", "KE": "KES", "KG": "KGS", "KH": "KHR", "KI": "AUD",
    "KM": "KMF", "KN": "XCD", "KP": "KPW", "KR": "KRW", "KW": "KWD",
    "KY": "KYD", "KZ": "KZT", "LA": "LAK", "LB": "LBP", "LC": "XCD",
    "LI": "CHF", "LK": "LKR", "LR": "LRD", "LS": "LSL", "LT": "EUR",
    "LU": "EUR", "LV": "EUR", "LY": "LYD", "MA": "MAD", "MC": "EUR",
    "MD": "MDL", "ME": "EUR", "MG": "MGA", "MH": "USD", "MK": "MKD",
    "ML": "XOF", "MM": "MMK", "MN": "MNT", "MO": "MOP", "MP": "USD",
    "MR": "MRU", "MS": "XCD", "MT": "EUR", "MU": "MUR", "MV": "MVR",
    "MW": "MWK", "MX": "MXN", "MY": "MYR", "MZ": "MZN", "NA": "NAD",
    "NC": "XPF", "NE": "XOF", "NF": "AUD", "NG": "NGN", "NI": "NIO",
    "NL": "EUR", "NO": "NOK", "NP": "NPR", "NR": "AUD", "NU": "NZD",
    "NZ": "NZD", "OM": "OMR", "PA": "PAB", "PE": "PEN", "PF": "XPF",
    "PG": "PGK", "PH": "PHP", "PK": "PKR", "PL": "PLN", "PM": "EUR",
    "PN": "NZD", "PR": "USD", "PT": "EUR", "PW": "USD", "PY": "PYG",
    "QA": "QAR", "RO": "RON", "RS": "RSD", "RU": "RUB", "RW": "RWF",
    "SA": "SAR", "SB": "SBD", "SC": "SCR", "SD": "SDG", "SE": "SEK",
    "SG": "SGD", "SH": "SHP", "SI": "EUR", "SK": "EUR", "SL": "SLE",
    "SM": "EUR", "SN": "XOF", "SO": "SOS", "SR": "SRD", "SS": "SSP",
    "ST": "STN", "SV": "SVC", "SX": "ANG", "SY": "SYP", "SZ": "SZL",
    "TC": "USD", "TD": "XAF", "TG": "XOF", "TH": "THB", "TJ": "TJS",
    "TK": "NZD", "TL": "USD", "TM": "TMT", "TN": "TND", "TO": "TOP",
    "TR": "TRY", "TT": "TTD", "TV": "AUD", "TW": "TWD", "TZ": "TZS",
    "UA": "UAH", "UG": "UGX", "US": "USD", "UY": "UYU", "UZ": "UZS",
    "VA": "EUR", "VC": "XCD", "VE": "VES", "VG": "USD", "VI": "USD",
    "VN": "VND", "VU": "VUV", "WF": "XPF", "WS": "WST", "YE": "YER",
    "ZA": "ZAR", "ZM": "ZMW", "ZW": "ZWL",
}

# Language (no region) -> currency, for locales such as "de" or "ja"
# where no region is given. Only languages with one overwhelmingly
# common currency are listed; anything ambiguous falls through to
# the global fallback.
LANGUAGE_CURRENCY: dict[str, str] = {
    "de": "EUR", "fr": "EUR", "it": "EUR", "es": "EUR", "pt": "EUR",
    "nl": "EUR", "fi": "EUR", "el": "EUR", "ca": "EUR", "eu": "EUR",
    "gl": "EUR", "ga": "EUR", "mt": "EUR", "sl": "EUR", "et": "EUR",
    "lv": "EUR", "lt": "EUR", "sk": "EUR", "hr": "EUR",
    "en": "USD", "ja": "JPY", "ko": "KRW", "zh": "CNY", "hi": "INR",
    "sv": "SEK", "da": "DKK", "nb": "NOK", "nn": "NOK", "no": "NOK",
    "pl": "PLN", "cs": "CZK", "hu": "HUF", "ru": "RUB", "uk": "UAH",
    "tr": "TRY", "id": "IDR", "ms": "MYR", "th": "THB", "vi": "VND",
    "he": "ILS", "ro": "RON", "bg": "BGN", "sr": "RSD", "bs": "BAM",
    "mk": "MKD", "sq": "ALL", "hy": "AMD", "ka": "GEL", "az": "AZN",
    "kk": "KZT", "uz": "UZS", "ky": "KGS", "tg": "TJS", "mn": "MNT",
    "ne": "NPR", "si": "LKR", "bn": "BDT", "ur": "PKR", "fa": "IRR",
    "am": "ETB", "sw": "KES", "af": "ZAR", "zu": "ZAR",
    "tl": "PHP", "my": "MMK", "km": "KHR", "lo": "LAK",
}

# Every national currency the region table can produce: the valid set
# for an explicit currency choice. Supranational codes (XAU, XDR, XXX)
# are not valid salary currencies and are deliberately excluded.
ISO_CURRENCIES: frozenset[str] = frozenset(REGION_CURRENCY.values())

_LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Z]{2})?$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def _split_locale(locale: str | None) -> tuple[str | None, str | None]:
    """(language, region) for a BCP 47 tag like "en-US" / "de" / "pt_BR".

    Returns (None, None) for a blank tag. The region is the last
    two-letter subtag, so "zh-Hant-TW" resolves to ("zh", "TW")."""
    if not locale:
        return None, None
    tag = str(locale).strip().replace("_", "-")
    parts = [p for p in tag.split("-") if p]
    if not parts:
        return None, None
    language = parts[0].lower()
    region = None
    for part in reversed(parts[1:]):
        if len(part) == 2 and part.isalpha():
            region = part.upper()
            break
    return language, region


def currency_for_locale(locale: str | None) -> str | None:
    """Currency for a locale, or None when the locale says nothing
    usable. Region wins over language ("pt-BR" -> BRL, not EUR)."""
    language, region = _split_locale(locale)
    if region and region in REGION_CURRENCY:
        return REGION_CURRENCY[region]
    if language and language in LANGUAGE_CURRENCY:
        return LANGUAGE_CURRENCY[language]
    return None


def effective_currency(currency: str | None, locale: str | None) -> str:
    """Currency a user sees: explicit choice, else their locale's
    currency, else the global fallback. Never a hardcoded locale or
    country default."""
    if currency and str(currency).strip():
        return normalize_currency(currency)
    derived = currency_for_locale(locale)
    return derived or FALLBACK_CURRENCY


def effective_locale(locale: str | None) -> str | None:
    """Stored locale, or None — callers then use the runtime/browser
    default locale instead of any hardcoded one."""
    if not locale:
        return None
    return normalize_locale(locale)


def normalize_currency(code: str | None) -> str:
    """Validate an explicit currency choice: a real ISO 4217 national
    currency code. Raises ValueError otherwise."""
    if code is None:
        raise ValueError("Currency is required")
    cleaned = str(code).strip().upper()
    if not _CURRENCY_RE.match(cleaned) or cleaned not in ISO_CURRENCIES:
        raise ValueError(f"Unknown currency code: {code!r}")
    return cleaned


def normalize_locale(tag: str | None) -> str:
    """Validate a locale tag (BCP 47 primary language + optional
    region, e.g. "en", "en-US", "de-DE"). Underscores are normalised
    to hyphens. Raises ValueError on a malformed tag."""
    if tag is None:
        raise ValueError("Locale is required")
    cleaned = str(tag).strip().replace("_", "-")
    if not _LOCALE_RE.match(cleaned):
        raise ValueError(f"Invalid locale: {tag!r}")
    return cleaned


def normalize_hours_per_week(value) -> int:
    """Validate hours per week: a whole number of hours, 1..168."""
    if isinstance(value, bool):
        raise ValueError(f"Hours per week must be a whole number, got {value!r}")  # noqa: TRY004 — ValueError is the API contract: Settings router maps it to 422 and tests assert it (incl. bool input)
    try:
        hours = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Hours per week must be a whole number, got {value!r}") from None
    if isinstance(value, float) and hours != value:
        raise ValueError(f"Hours per week must be a whole number, got {value!r}")
    if not MIN_HOURS_PER_WEEK <= hours <= MAX_HOURS_PER_WEEK:
        raise ValueError(
            f"Hours per week must be between {MIN_HOURS_PER_WEEK} and {MAX_HOURS_PER_WEEK}")
    return hours
