import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings

from eventyay.base.services import geo


def test_pinned_venue_uses_openstreetmap_coordinates():
    urls = geo.get_venue_external_map_urls(
        SimpleNamespace(location='Ignored address'),
        {'lat': 13.6989, 'lon': 100.5858},
    )

    assert urls == {
        'open_in_map_url': 'https://www.openstreetmap.org/?mlat=13.6989&mlon=100.5858#map=15/13.6989/100.5858',
        'directions_url': 'https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=%3B13.6989,100.5858',
    }


def test_address_only_venue_searches_openstreetmap_address():
    urls = geo.get_venue_external_map_urls(
        SimpleNamespace(location={'en': 'Main St 1\nBerlin & Co'}),
        None,
    )

    assert urls is not None
    assert urls['open_in_map_url'] == 'https://www.openstreetmap.org/search?query=Main%20St%201,%20Berlin%20%26%20Co'
    assert urls['directions_url'] == 'https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=%3BMain%20St%201,%20Berlin%20%26%20Co'


def test_venue_without_address_or_coordinates_returns_none():
    assert geo.get_venue_external_map_urls(SimpleNamespace(location=None), None) is None


@pytest.mark.parametrize('meetup', [False, True], ids=['event-page', 'meetup-page'])
@pytest.mark.parametrize('has_coordinates', [False, True], ids=['address-only', 'coordinate-only'])
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_public_venue_actions_render_for_address_and_coordinate_cases(
    client, event, monkeypatch, meetup, has_coordinates
):
    from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
    from eventyay.base.services import geo as geo_service

    event.location = 'Main Street 1, Berlin'
    if meetup:
        event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    event.geo_lat = 52.52 if has_coordinates else None
    event.geo_lon = 13.405 if has_coordinates else None
    event.save()
    coordinates = {'lat': 52.52, 'lon': 13.405} if has_coordinates else None
    monkeypatch.setattr(
        geo_service,
        'resolve_venue_map_coordinates',
        lambda *args, **kwargs: coordinates,
    )

    response = client.get(f'/{event.organizer.slug}/{event.slug}/')

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    copy_script = soup.select_one('script[src$="venue_copy_address.js"]')
    expected_copy_script = bool(event.location) if not meetup else bool(event.location or has_coordinates)
    assert (copy_script is not None) is expected_copy_script
    assert (soup.select_one('.venue-copy-address') is not None) is bool(event.location)
    assert soup.select_one('.venue-map-actions a[href*="openstreetmap.org"]')
    map_frame = soup.select_one('.public-geodata-group')
    if has_coordinates:
        assert map_frame is not None
        assert map_frame['data-address'] == 'Main Street 1, Berlin'
        assert map_frame['data-map-url'].startswith('https://www.openstreetmap.org/')
    else:
        assert map_frame is None


@pytest.mark.parametrize('meetup', [False, True], ids=['event-page', 'meetup-page'])
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_coordinate_only_public_map_has_empty_popup_address(client, event, monkeypatch, meetup):
    from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
    from eventyay.base.services import geo as geo_service

    event.location = None
    event.geo_lat = 52.52
    event.geo_lon = 13.405
    if meetup:
        event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    event.save()
    monkeypatch.setattr(
        geo_service,
        'resolve_venue_map_coordinates',
        lambda *args, **kwargs: {'lat': 52.52, 'lon': 13.405},
    )

    response = client.get(f'/{event.organizer.slug}/{event.slug}/')

    assert response.status_code == 200
    map_frame = BeautifulSoup(response.content, 'html.parser').select_one('.public-geodata-group')
    assert map_frame is not None
    assert map_frame['data-address'] == ''
    assert map_frame['data-map-url'].startswith('https://www.openstreetmap.org/')


def test_coordinate_only_map_popup_keeps_openstreetmap_link():
    script = Path(__file__).parents[2] / 'eventyay/static/pretixpresale/js/ui/public_geo.js'
    harness = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
let popup;
const map = {
  setView() { return this; },
  on() {},
  invalidateSize() {},
};
const marker = {
  addTo() { return this; },
  bindPopup(content) { popup = content; },
};
const target = {};
const group = {
  dataset: {
    lat: "52.52",
    lon: "13.405",
    zoom: "15",
    tiles: "",
    attrib: "",
    address: "",
    mapUrl: "https://www.openstreetmap.org/?mlat=52.52&mlon=13.405#map=15/52.52/13.405",
  },
  querySelector: () => target,
  closest: () => null,
};
const document = {
  readyState: "complete",
  querySelectorAll: () => [group],
  createElement: (tagName) => ({
    tagName,
    children: [],
    append(...children) { this.children.push(...children); },
  }),
};
const L = {
  map: () => map,
  tileLayer: () => ({ addTo() {} }),
  marker: () => marker,
};
vm.runInNewContext(fs.readFileSync(0, "utf8"), {
  document,
  window: { addEventListener() {} },
  L,
  requestAnimationFrame: (callback) => callback(),
});
assert.ok(popup, "coordinate-only map should still bind a popup");
assert.equal(popup.children.length, 1);
assert.equal(popup.children[0].textContent, "Open in OpenStreetMap");
assert.equal(popup.children[0].href, group.dataset.mapUrl);
"""
    subprocess.run(['node', '-e', harness], input=script.read_text(), text=True, check=True)


def test_clipboard_feedback_success_failure_and_repeated_attempts():
    script = Path(__file__).parents[2] / 'eventyay/static/pretixpresale/js/ui/venue_copy_address.js'
    harness = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(0, "utf8");

function setup(writeText, execCommand = () => false) {
  let clickHandler;
  const label = { textContent: "Copy address" };
  const status = { textContent: "" };
  const classes = new Set();
  const button = {
    dataset: {
      address: "Main Street 1, Berlin",
      copiedText: "Address copied",
      failedText: "Could not copy the address",
    },
    querySelector: () => label,
    getAttribute: () => "copy-status",
    addEventListener: (_name, handler) => { clickHandler = handler; },
    classList: {
      toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      contains: (name) => classes.has(name),
    },
  };
  const frames = [];
  let timerId = 0;
  const document = {
    readyState: "complete",
    activeElement: button,
    body: { appendChild() {} },
    querySelectorAll: () => [button],
    getElementById: () => status,
    createElement: () => ({
      style: {},
      setAttribute() {},
      focus() {},
      select() {},
      remove() {},
    }),
    execCommand,
  };
  vm.runInNewContext(source, {
    document,
    navigator: { clipboard: { writeText } },
    HTMLElement: class HTMLElement {},
    console: { warn() {}, error() {} },
    requestAnimationFrame: (callback) => { frames.push(callback); return frames.length; },
    cancelAnimationFrame() {},
    setTimeout: () => ++timerId,
    clearTimeout() {},
  });
  return {
    button, label, status, classes, click: () => clickHandler(),
    flushFrames: () => frames.splice(0).forEach((callback) => callback()),
  };
}

(async () => {
  const success = setup(async (text) => assert.equal(text, "Main Street 1, Berlin"));
  await success.click();
  success.flushFrames();
  assert.equal(success.label.textContent, "Address copied");
  assert.equal(success.status.textContent, "Address copied");
  assert.equal(success.classes.has("is-copied"), true);

  const failure = setup(async () => { throw new Error("clipboard denied"); });
  await failure.click();
  failure.flushFrames();
  assert.equal(failure.label.textContent, "Could not copy the address");
  assert.equal(failure.classes.has("is-copy-failed"), true);
  assert.equal(failure.classes.has("is-copied"), false);

  let resolveFirst;
  let rejectFirst;
  const repeated = setup(() => new Promise((resolve, reject) => {
    if (!resolveFirst) { resolveFirst = resolve; rejectFirst = reject; }
    else resolve();
  }));
  const firstClick = repeated.click();
  const secondClick = repeated.click();
  await secondClick;
  repeated.flushFrames();
  rejectFirst(new Error("stale clipboard failure"));
  await firstClick;
  assert.equal(repeated.label.textContent, "Address copied");
  assert.equal(repeated.classes.has("is-copied"), true);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(['node', '-e', harness], input=script.read_text(), text=True, check=True)
