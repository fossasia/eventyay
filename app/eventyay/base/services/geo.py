import hashlib
import logging
import math
from collections.abc import Mapping
from typing import TypedDict
from urllib.parse import quote, urlencode

import requests
from django.conf import settings as django_settings
from django.core.cache import cache

from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.settings import GlobalSettingsObject
from eventyay.common.utils.language import localize_event_text


logger = logging.getLogger(__name__)

NULL_ISLAND_EPSILON = 1e-6

EXTERNAL_MAP_SEARCH_URL = 'https://www.openstreetmap.org/'
EXTERNAL_MAP_ADDRESS_SEARCH_URL = 'https://www.openstreetmap.org/search'
EXTERNAL_MAP_DIRECTIONS_URL = 'https://www.openstreetmap.org/directions'


class VenueExternalMapUrls(TypedDict):
    open_in_map_url: str
    directions_url: str


def clean_address_query(address: str) -> str:
    return ' '.join(address.replace('\n', ', ').split())


def normalize_coordinate(value) -> float | None:
    if value is None or value == '':
        return None
    try:
        coordinate = float(str(value).replace(',', '.'))
    except (TypeError, ValueError):
        return None
    if math.isnan(coordinate) or math.isinf(coordinate):
        return None
    return coordinate


def is_valid_geo_coordinates(lat, lon) -> bool:
    lat_value = normalize_coordinate(lat)
    lon_value = normalize_coordinate(lon)
    if lat_value is None or lon_value is None:
        return False
    if lat_value < -90 or lat_value > 90:
        return False
    if lon_value < -180 or lon_value > 180:
        return False
    if abs(lat_value) < NULL_ISLAND_EPSILON and abs(lon_value) < NULL_ISLAND_EPSILON:
        return False
    return True


def clip_geo_coordinates(lat: float, lon: float) -> tuple[float, float]:
    clipped_lat = min(max(lat, -90), 90)
    clipped_lon = min(max(lon, -180), 180)
    return clipped_lat, clipped_lon


def get_localized_location(location) -> str | None:
    if not location:
        return None
    localized = localize_event_text(location)
    if localized is None:
        return None
    cleaned = clean_address_query(str(localized).strip())
    return cleaned or None


def _can_use_nominatim(gs: GlobalSettingsObject) -> bool:
    if gs.settings.nominatim_geocoding_enabled:
        return True
    # Local development: use Nominatim when no paid provider is configured.
    if (
        getattr(django_settings, 'IS_DEVELOPMENT', False)
        and not gs.settings.opencagedata_apikey
        and not gs.settings.mapquest_apikey
    ):
        return True
    return False


def geocoding_is_available() -> bool:
    gs = GlobalSettingsObject()
    return bool(
        gs.settings.opencagedata_apikey
        or gs.settings.mapquest_apikey
        or _can_use_nominatim(gs)
    )


def geocode_query_candidates(query: str) -> list[str]:
    """Build progressively simpler queries when a full address is not found."""
    cleaned_query = clean_address_query(query)
    if not cleaned_query:
        return []

    parts = [part.strip() for part in cleaned_query.split(',') if part.strip()]
    candidates = [cleaned_query]

    if len(parts) >= 4:
        candidates.append(', '.join([parts[0], parts[-3], parts[-1]]))
    if len(parts) >= 3:
        candidates.append(', '.join([parts[0], parts[-2], parts[-1]]))
        candidates.append(' '.join([parts[0], parts[-2], parts[-1]]))
    if len(parts) >= 2:
        candidates.append(', '.join([parts[0], parts[-1]]))

    seen = set()
    unique_candidates = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique_candidates.append(candidate)
    return unique_candidates


def _geocode_cache_key(cleaned_query: str) -> str | None:
    """Build a cache key for an address query already normalized by :func:`clean_address_query`."""
    if not cleaned_query:
        return None
    query_hash = hashlib.sha256(cleaned_query.encode('utf-8')).hexdigest()
    return f'geocode:v2:{query_hash}'


def _sanitize_geocode_result(result: dict) -> dict | None:
    lat = result.get('lat')
    lon = result.get('lon')
    if not is_valid_geo_coordinates(lat, lon):
        return None
    clipped_lat, clipped_lon = clip_geo_coordinates(
        normalize_coordinate(lat),
        normalize_coordinate(lon),
    )
    return {
        'formatted': result.get('formatted', ''),
        'lat': clipped_lat,
        'lon': clipped_lon,
    }


def _sanitize_geocode_results(results: list[dict]) -> list[dict]:
    sanitized = []
    for result in results:
        entry = _sanitize_geocode_result(result)
        if entry is not None:
            sanitized.append(entry)
    return sanitized


def _coordinates_from_geocode_results(results: list[dict]) -> dict[str, float] | None:
    for result in results:
        lat = result.get('lat')
        lon = result.get('lon')
        if not is_valid_geo_coordinates(lat, lon):
            continue
        clipped_lat, clipped_lon = clip_geo_coordinates(
            normalize_coordinate(lat),
            normalize_coordinate(lon),
        )
        return {'lat': clipped_lat, 'lon': clipped_lon}
    return None


def geocode_address_from_cache(query: str) -> list[dict]:
    """Return cached geocoding results only (no outbound requests)."""
    cleaned_query = clean_address_query(query)
    cache_key = _geocode_cache_key(cleaned_query)
    if cache_key is None:
        return []
    cached = cache.get(cache_key)
    if cached is None:
        return []
    return _sanitize_geocode_results(cached)


def geocode_address(query: str) -> list[dict]:
    cleaned_query = clean_address_query(query)
    if not cleaned_query:
        return []

    cache_key = _geocode_cache_key(cleaned_query)
    cached = cache.get(cache_key)
    if cached is not None:
        return _sanitize_geocode_results(cached)

    if not geocoding_is_available():
        return []

    gs = GlobalSettingsObject()
    try:
        results = _sanitize_geocode_results(_geocode_with_configured_providers(cleaned_query, gs))
    except requests.RequestException:
        log_event('tickets', 'connection.geocode', OUTCOME_FAILURE, error_code='request_error', backend='geocode')
        logger.exception('Geocoding request failed')
        raise

    if results:
        cache.set(cache_key, results, timeout=3600 * 6)
    return results


def _geocode_with_configured_providers(query: str, gs: GlobalSettingsObject) -> list[dict]:
    providers = []
    if gs.settings.opencagedata_apikey:
        api_key = gs.settings.opencagedata_apikey

        def opencage_provider(candidate_query, key=api_key):
            return _geocode_with_opencage(candidate_query, key)

        providers.append(opencage_provider)
    if gs.settings.mapquest_apikey:
        api_key = gs.settings.mapquest_apikey

        def mapquest_provider(candidate_query, key=api_key):
            return _geocode_with_mapquest(candidate_query, key)

        providers.append(mapquest_provider)
    if _can_use_nominatim(gs):
        providers.append(_geocode_with_nominatim)

    for candidate_query in geocode_query_candidates(query):
        for provider in providers:
            results = provider(candidate_query)
            if results:
                return results
    return []


def resolve_venue_map_coordinates(venue, *, allow_remote_geocoding: bool = True) -> dict[str, float] | None:
    """Resolve map coordinates for an Event or SubEvent.

    Stored coordinates are preferred when valid. Otherwise the localized venue
    address is geocoded. Set *allow_remote_geocoding* to False on high-traffic
    request paths (e.g. presale) to only use cached geocoding results.
    Returns None when no usable coordinates can be found.
    """
    if is_valid_geo_coordinates(venue.geo_lat, venue.geo_lon):
        lat, lon = clip_geo_coordinates(
            normalize_coordinate(venue.geo_lat),
            normalize_coordinate(venue.geo_lon),
        )
        return {'lat': lat, 'lon': lon}

    address = get_localized_location(venue.location)
    if not address:
        return None

    if allow_remote_geocoding:
        try:
            results = geocode_address(address)
        except requests.RequestException:
            logger.exception('Geocoding request failed')
            return None
    else:
        results = geocode_address_from_cache(address)
    if not results:
        return None

    return _coordinates_from_geocode_results(results)


def _format_coordinate(value: float) -> str:
    # 6 decimals is ~0.1 m precision; strip trailing zeros for tidy URLs.
    formatted = f'{value:.6f}'.rstrip('0').rstrip('.')
    return '0' if formatted in ('', '-0') else formatted


def _external_map_query(coordinates: Mapping | None = None, location=None) -> str | None:
    """Return the query for external map URLs.

    Valid *coordinates* (a mapping with ``lat``/``lon``, e.g. ``venue_map_location``)
    are preferred. Otherwise the localized, cleaned *location* text is used.
    Returns None when neither is usable.
    """
    if coordinates:
        lat = coordinates.get('lat')
        lon = coordinates.get('lon')
        if is_valid_geo_coordinates(lat, lon):
            lat_value, lon_value = clip_geo_coordinates(normalize_coordinate(lat), normalize_coordinate(lon))
            return f'{_format_coordinate(lat_value)},{_format_coordinate(lon_value)}'
    return get_localized_location(location)


def _build_external_map_url(base_url: str, params: dict[str, str]) -> str:
    # quote_via=quote encodes spaces as %20 (not '+'), which all map apps handle;
    # ',' is kept literal so coordinates stay readable.
    return f'{base_url}?{urlencode(params, quote_via=quote, safe=",")}'


def build_open_in_map_url(coordinates: Mapping | None = None, location=None) -> str | None:
    """Build an external "Open in map" URL for a venue.

    Uses ``lat``/``lon`` from *coordinates* when valid, falling back to the
    URL-encoded localized *location* string. Returns None if neither is usable.
    """
    query = _external_map_query(coordinates, location)
    if not query:
        return None
    if coordinates:
        lat = coordinates.get('lat')
        lon = coordinates.get('lon')
        if is_valid_geo_coordinates(lat, lon):
            lat_value, lon_value = clip_geo_coordinates(normalize_coordinate(lat), normalize_coordinate(lon))
            return _build_external_map_url(
                EXTERNAL_MAP_SEARCH_URL,
                {'mlat': _format_coordinate(lat_value), 'mlon': _format_coordinate(lon_value)},
            ) + f'#map=15/{_format_coordinate(lat_value)}/{_format_coordinate(lon_value)}'
    return _build_external_map_url(EXTERNAL_MAP_ADDRESS_SEARCH_URL, {'query': query})


def build_directions_url(coordinates: Mapping | None = None, location=None) -> str | None:
    """Build an external "Get directions" URL with the venue as destination.

    The origin is left out so the map provider uses the visitor's current
    location. Same coordinate/location fallback as :func:`build_open_in_map_url`.
    """
    destination = _external_map_query(coordinates, location)
    if not destination:
        return None
    return _build_external_map_url(
        EXTERNAL_MAP_DIRECTIONS_URL,
        {'engine': 'fossgis_osrm_car', 'route': f';{destination}'},
    )


def get_venue_external_map_urls(venue, coordinates: Mapping | None = None) -> VenueExternalMapUrls | None:
    """Return ``{'open_in_map_url': ..., 'directions_url': ...}`` for an Event or SubEvent.

    Pass already-resolved *coordinates* (e.g. ``venue_map_location`` from
    :func:`resolve_venue_map_coordinates`) to avoid resolving them twice; the
    venue's localized ``location`` is used as fallback. Returns None when the
    venue has neither usable coordinates nor an address.
    """
    location = getattr(venue, 'location', None)
    open_in_map_url = build_open_in_map_url(coordinates, location)
    directions_url = build_directions_url(coordinates, location)
    if not open_in_map_url or not directions_url:
        return None
    return {
        'open_in_map_url': open_in_map_url,
        'directions_url': directions_url,
    }


def _geocode_with_opencage(query: str, api_key: str) -> list[dict]:
    response = requests.get(
        'https://api.opencagedata.com/geocode/v1/json',
        params={'q': query, 'key': api_key},
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    try:
        return [
            {
                'formatted': result['formatted'],
                'lat': result['geometry']['lat'],
                'lon': result['geometry']['lng'],
            }
            for result in payload['results']
        ]
    except (KeyError, TypeError, ValueError):
        return []


def _geocode_with_mapquest(query: str, api_key: str) -> list[dict]:
    response = requests.get(
        'https://www.mapquestapi.com/geocoding/v1/address',
        params={'location': query, 'key': api_key},
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    try:
        return [
            {
                'formatted': query,
                'lat': result['locations'][0]['latLng']['lat'],
                'lon': result['locations'][0]['latLng']['lng'],
            }
            for result in payload['results']
        ]
    except (KeyError, TypeError, ValueError, IndexError):
        return []


def _geocode_with_nominatim(query: str) -> list[dict]:
    response = requests.get(
        'https://nominatim.openstreetmap.org/search',
        params={
            'q': query,
            'format': 'jsonv2',
            'limit': 5,
        },
        headers={
            'User-Agent': f'{django_settings.INSTANCE_NAME}/1.0 ({django_settings.SITE_URL})',
        },
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    try:
        return [
            {
                'formatted': result['display_name'],
                'lat': float(result['lat']),
                'lon': float(result['lon']),
            }
            for result in payload
        ]
    except (KeyError, TypeError, ValueError):
        return []
