from datetime import timedelta
from unittest.mock import patch

import pytest
import requests
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Organizer
from eventyay.base.services import geo as geocoding


@pytest.fixture
@scopes_disabled()
def geocoding_event():
    organizer = Organizer.objects.create(name='Geo Organizer', slug='geo-org')
    return Event.objects.create(
        organizer=organizer,
        name='Geo Event',
        slug='geo-event',
        date_from=now() + timedelta(days=30),
        live=True,
    )


BANGKOK_ADDRESS = (
    'True Digital Park West, Soi Punnawithi 4, Bang Chak Subdistrict, '
    'Phra Khanong District, Bangkok, 10260, Thailand'
)
BANGKOK_COORDS = {'lat': 13.6989, 'lon': 100.5858}


class TestGeoCoordinateValidation:
    def test_cleans_multiline_addresses(self):
        assert geocoding.clean_address_query('Line one\nLine two') == 'Line one, Line two'

    def test_rejects_null_island(self):
        assert geocoding.is_valid_geo_coordinates(0, 0) is False

    def test_rejects_invalid_latitude(self):
        assert geocoding.is_valid_geo_coordinates(120, 10) is False

    def test_accepts_bangkok_coordinates(self):
        assert geocoding.is_valid_geo_coordinates(BANGKOK_COORDS['lat'], BANGKOK_COORDS['lon']) is True

    def test_normalizes_comma_decimal_separator(self):
        assert geocoding.is_valid_geo_coordinates('13,6989', '100,5858') is True


BANGKOK_FULL_ADDRESS = BANGKOK_ADDRESS


class TestGeocodeQueryCandidates:
    def test_builds_simplified_fallback_queries(self):
        candidates = geocoding.geocode_query_candidates(BANGKOK_FULL_ADDRESS)

        assert BANGKOK_FULL_ADDRESS in candidates
        assert 'True Digital Park West, Bangkok, Thailand' in candidates
        assert 'True Digital Park West, Thailand' in candidates


class TestGeocodeAddress:
    def test_uses_simplified_query_when_full_address_is_not_found(self):
        nominatim_result = [{'formatted': BANGKOK_FULL_ADDRESS, **BANGKOK_COORDS}]

        def fake_nominatim(query):
            if query == BANGKOK_FULL_ADDRESS:
                return []
            if query == 'True Digital Park West, Bangkok, Thailand':
                return nominatim_result
            return []

        with patch.object(geocoding, '_geocode_with_nominatim', side_effect=fake_nominatim):
            with patch.object(geocoding, 'GlobalSettingsObject') as gs_mock:
                gs_mock.return_value.settings.opencagedata_apikey = ''
                gs_mock.return_value.settings.mapquest_apikey = ''
                gs_mock.return_value.settings.nominatim_geocoding_enabled = True
                with patch.object(geocoding.cache, 'get', return_value=None):
                    results = geocoding.geocode_address(BANGKOK_FULL_ADDRESS)

        assert results == nominatim_result

    def test_falls_back_to_nominatim_when_opencage_returns_no_results(self):
        nominatim_result = [{'formatted': BANGKOK_FULL_ADDRESS, **BANGKOK_COORDS}]

        with patch.object(geocoding, '_geocode_with_opencage', return_value=[]):
            with patch.object(geocoding, '_geocode_with_nominatim', return_value=nominatim_result) as nominatim_mock:
                with patch.object(geocoding, 'GlobalSettingsObject') as gs_mock:
                    gs_mock.return_value.settings.opencagedata_apikey = 'test-key'
                    gs_mock.return_value.settings.mapquest_apikey = ''
                    gs_mock.return_value.settings.nominatim_geocoding_enabled = True
                    with patch.object(geocoding.cache, 'get', return_value=None):
                        results = geocoding.geocode_address(BANGKOK_FULL_ADDRESS)

        assert results == nominatim_result
        nominatim_mock.assert_called()

    def test_uses_nominatim_when_enabled_and_no_api_keys_configured(self):
        nominatim_result = [{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}]
        with patch.object(geocoding, '_geocode_with_nominatim', return_value=nominatim_result) as nominatim_mock:
            with patch.object(geocoding, 'GlobalSettingsObject') as gs_mock:
                gs_mock.return_value.settings.opencagedata_apikey = ''
                gs_mock.return_value.settings.mapquest_apikey = ''
                gs_mock.return_value.settings.nominatim_geocoding_enabled = True
                with patch.object(geocoding.cache, 'get', return_value=None):
                    results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == nominatim_result
        nominatim_mock.assert_called_once()

    def test_uses_nominatim_in_development_when_disabled_and_no_api_keys(self, settings):
        settings.IS_DEVELOPMENT = True
        nominatim_result = [{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}]
        with patch.object(geocoding, '_geocode_with_nominatim', return_value=nominatim_result) as nominatim_mock:
            with patch.object(geocoding, 'GlobalSettingsObject') as gs_mock:
                gs_mock.return_value.settings.opencagedata_apikey = ''
                gs_mock.return_value.settings.mapquest_apikey = ''
                gs_mock.return_value.settings.nominatim_geocoding_enabled = False
                with patch.object(geocoding.cache, 'get', return_value=None):
                    results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == nominatim_result
        nominatim_mock.assert_called_once()

    def test_skips_nominatim_when_disabled_and_no_api_keys_configured(self):
        with patch.object(geocoding, '_geocode_with_nominatim') as nominatim_mock:
            with patch.object(geocoding, 'GlobalSettingsObject') as gs_mock:
                gs_mock.return_value.settings.opencagedata_apikey = ''
                gs_mock.return_value.settings.mapquest_apikey = ''
                gs_mock.return_value.settings.nominatim_geocoding_enabled = False
                with patch.object(geocoding.cache, 'get', return_value=None):
                    results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == []
        nominatim_mock.assert_not_called()

    def test_does_not_use_nominatim_fallback_when_opencage_configured_but_disabled(self):
        with patch.object(geocoding, '_geocode_with_opencage', return_value=[]):
            with patch.object(geocoding, '_geocode_with_nominatim') as nominatim_mock:
                with patch.object(geocoding, 'GlobalSettingsObject') as gs_mock:
                    gs_mock.return_value.settings.opencagedata_apikey = 'test-key'
                    gs_mock.return_value.settings.mapquest_apikey = ''
                    gs_mock.return_value.settings.nominatim_geocoding_enabled = False
                    with patch.object(geocoding.cache, 'get', return_value=None):
                        results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == []
        nominatim_mock.assert_not_called()

    def test_does_not_cache_empty_results(self):
        with patch.object(geocoding, '_geocode_with_configured_providers', return_value=[]):
            with patch.object(geocoding.cache, 'get', return_value=None):
                with patch.object(geocoding.cache, 'set') as cache_set_mock:
                    results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == []
        cache_set_mock.assert_not_called()

    def test_returns_cached_results_when_geocoding_unavailable(self):
        cached = [{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}]
        with patch.object(geocoding, 'geocoding_is_available', return_value=False):
            with patch.object(geocoding, '_geocode_with_configured_providers') as provider_mock:
                with patch.object(geocoding.cache, 'get', return_value=cached):
                    results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == cached
        provider_mock.assert_not_called()

    def test_propagates_request_failures(self):
        with patch.object(
            geocoding,
            '_geocode_with_configured_providers',
            side_effect=requests.RequestException('upstream failure'),
        ):
            with patch.object(geocoding.cache, 'get', return_value=None):
                with pytest.raises(requests.RequestException):
                    geocoding.geocode_address(BANGKOK_ADDRESS)

    def test_filters_invalid_provider_results_before_caching(self):
        provider_results = [
            {'formatted': 'Null Island', 'lat': 0, 'lon': 0},
            {'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS},
        ]
        with patch.object(geocoding, 'geocoding_is_available', return_value=True):
            with patch.object(geocoding, '_geocode_with_configured_providers', return_value=provider_results):
                with patch.object(geocoding.cache, 'get', return_value=None):
                    with patch.object(geocoding.cache, 'set') as cache_set_mock:
                        results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == [{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}]
        cache_set_mock.assert_called_once()
        assert cache_set_mock.call_args[0][1] == results

    def test_sanitizes_invalid_entries_from_cached_results(self):
        cached = [
            {'formatted': 'Null Island', 'lat': 0, 'lon': 0},
            {'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS},
        ]
        with patch.object(geocoding.cache, 'get', return_value=cached):
            results = geocoding.geocode_address(BANGKOK_ADDRESS)

        assert results == [{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}]


class TestResolveVenueMapCoordinates:
    @pytest.mark.django_db
    def test_uses_stored_coordinates_when_valid(self, geocoding_event):
        geocoding_event.geo_lat = BANGKOK_COORDS['lat']
        geocoding_event.geo_lon = BANGKOK_COORDS['lon']
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(geocoding, 'geocode_address') as geocode_mock:
            resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved == BANGKOK_COORDS
        geocode_mock.assert_not_called()

    @pytest.mark.django_db
    def test_geocodes_when_coordinates_are_null_island(self, geocoding_event):
        geocoding_event.geo_lat = 0
        geocoding_event.geo_lon = 0
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(
            geocoding,
            'geocode_address',
            return_value=[{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}],
        ) as geocode_mock:
            resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved == BANGKOK_COORDS
        geocode_mock.assert_called_once_with(BANGKOK_ADDRESS)

    @pytest.mark.django_db
    def test_geocodes_when_coordinates_missing(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(
            geocoding,
            'geocode_address',
            return_value=[{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}],
        ):
            resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved == BANGKOK_COORDS

    @pytest.mark.django_db
    def test_returns_none_when_geocoding_fails(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(geocoding, 'geocode_address', return_value=[]):
            resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved is None

    @pytest.mark.django_db
    def test_returns_none_when_geocoding_request_fails(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(
            geocoding,
            'geocode_address',
            side_effect=requests.RequestException('upstream failure'),
        ):
            resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved is None

    @pytest.mark.django_db
    def test_returns_none_without_address_or_coordinates(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = None

        resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved is None

    @pytest.mark.django_db
    def test_presale_mode_uses_cache_only(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = BANGKOK_ADDRESS
        cached = [{'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS}]

        with patch.object(geocoding, 'geocode_address') as geocode_mock:
            with patch.object(geocoding, 'geocode_address_from_cache', return_value=cached) as cache_mock:
                resolved = geocoding.resolve_venue_map_coordinates(
                    geocoding_event,
                    allow_remote_geocoding=False,
                )

        assert resolved == BANGKOK_COORDS
        cache_mock.assert_called_once_with(BANGKOK_ADDRESS)
        geocode_mock.assert_not_called()

    @pytest.mark.django_db
    def test_uses_first_valid_geocode_result_when_leading_entry_invalid(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(
            geocoding,
            'geocode_address',
            return_value=[
                {'formatted': 'Null Island', 'lat': 0, 'lon': 0},
                {'formatted': BANGKOK_ADDRESS, **BANGKOK_COORDS},
            ],
        ):
            resolved = geocoding.resolve_venue_map_coordinates(geocoding_event)

        assert resolved == BANGKOK_COORDS

    @pytest.mark.django_db
    def test_presale_mode_returns_none_without_cached_geocode(self, geocoding_event):
        geocoding_event.geo_lat = None
        geocoding_event.geo_lon = None
        geocoding_event.location = BANGKOK_ADDRESS

        with patch.object(geocoding, 'geocode_address') as geocode_mock:
            with patch.object(geocoding, 'geocode_address_from_cache', return_value=[]):
                resolved = geocoding.resolve_venue_map_coordinates(
                    geocoding_event,
                    allow_remote_geocoding=False,
                )

        assert resolved is None
        geocode_mock.assert_not_called()


class TestExternalMapUrls:
    def test_open_in_map_uses_coordinates(self):
        url = geocoding.build_open_in_map_url({'lat': 13.6989, 'lon': 100.5858}, 'Ignored address')
        assert url == 'https://www.google.com/maps/search/?api=1&query=13.6989,100.5858'

    def test_directions_uses_coordinates(self):
        url = geocoding.build_directions_url({'lat': -33.8568, 'lon': 151.2153})
        assert url == 'https://www.google.com/maps/dir/?api=1&destination=-33.8568,151.2153'

    def test_falls_back_to_encoded_location_when_coordinates_invalid(self):
        url = geocoding.build_open_in_map_url({'lat': 0, 'lon': 0}, 'Main St 1\nBerlin & Co')
        assert url == 'https://www.google.com/maps/search/?api=1&query=Main%20St%201,%20Berlin%20%26%20Co'

    def test_falls_back_to_localized_location(self):
        url = geocoding.build_directions_url(None, {'en': 'Bangkok, Thailand'})
        assert url == 'https://www.google.com/maps/dir/?api=1&destination=Bangkok,%20Thailand'

    def test_returns_none_without_coordinates_or_location(self):
        assert geocoding.build_open_in_map_url(None, None) is None
        assert geocoding.build_directions_url({'lat': None, 'lon': None}, '   ') is None

    @pytest.mark.django_db
    def test_venue_helper(self, geocoding_event):
        geocoding_event.location = BANGKOK_ADDRESS
        urls = geocoding.get_venue_external_map_urls(geocoding_event, BANGKOK_COORDS)
        assert urls == {
            'open_in_map_url': 'https://www.google.com/maps/search/?api=1&query=13.6989,100.5858',
            'directions_url': 'https://www.google.com/maps/dir/?api=1&destination=13.6989,100.5858',
        }

    @pytest.mark.django_db
    def test_venue_helper_returns_none_without_data(self, geocoding_event):
        geocoding_event.location = None
        assert geocoding.get_venue_external_map_urls(geocoding_event, None) is None
