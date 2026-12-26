const DEFAULT_TILES = "https://a.tile.openstreetmap.org/{z}/{x}/{y}.png";
const DEFAULT_ATTRIB =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
// Keep in sync with GEO_ZOOM_* in eventyay/consts.py and pretixcontrol/js/ui/geo.js.
const DEFAULT_ZOOM = 15;
const MIN_ZOOM = 0;
const MAX_ZOOM = 18;
const NULL_ISLAND_EPSILON = 1e-6;
// Leaflet's default popup autopan padding, and the space kept between the popup and the card.
const DEFAULT_PAN_PADDING = 5;
const CARD_GAP = 8;

const maps = [];

function parseCoordinate(value) {
  if (value === undefined || value === null || value === "") {
    return null;
  }
  const coordinate = Number.parseFloat(String(value).replace(",", "."));
  if (!Number.isFinite(coordinate)) {
    return null;
  }
  return coordinate;
}

function parseZoom(value) {
  const zoom = Number.parseInt(value ?? "", 10);
  if (!Number.isInteger(zoom) || zoom < MIN_ZOOM || zoom > MAX_ZOOM) {
    return DEFAULT_ZOOM;
  }
  return zoom;
}

function isValidCoordinatePair(lat, lon) {
  if (lat === null || lon === null) {
    return false;
  }
  if (lat < -90 || lat > 90 || lon < -180 || lon > 180) {
    return false;
  }
  if (Math.abs(lat) < NULL_ISLAND_EPSILON && Math.abs(lon) < NULL_ISLAND_EPSILON) {
    return false;
  }
  return true;
}

function buildPopup({ address, viewUrl, viewLabel }) {
  if (!address && !viewUrl) return null;

  const content = document.createElement("div");
  content.className = "venue-map-popup";
  if (address) {
    const text = document.createElement("p");
    text.className = "venue-map-popup-address";
    text.textContent = address;
    content.appendChild(text);
  }
  if (viewUrl && viewLabel) {
    const link = document.createElement("a");
    link.href = viewUrl;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = viewLabel;
    content.appendChild(link);
  }
  return content;
}

// Fade the floating address card while the visitor presses, drags or zooms the map,
// and show it again as soon as they let go.
function fadeCardWhileInteracting(map, grp) {
  const layout = grp.closest(".venue-map-layout");
  if (!layout || !layout.querySelector(".venue-map-details")) return;

  // Every finger or mouse button pressed on the map; the card comes back once all are lifted.
  const activePointers = new Set();
  const fade = () => layout.classList.add("venue-map-interacting");
  const restore = () => layout.classList.remove("venue-map-interacting");

  const container = map.getContainer();
  container.addEventListener("pointerdown", (event) => {
    activePointers.add(event.pointerId);
    fade();
  });
  // Listen on the whole document so a release outside the map also counts.
  const release = (event) => {
    if (!activePointers.delete(event.pointerId)) return;
    if (activePointers.size === 0) restore();
  };
  document.addEventListener("pointerup", release);
  document.addEventListener("pointercancel", release);

  // Zooming with the wheel or the +/- buttons has no press to release.
  map.on("zoomstart", fade);
  map.on("zoomend", () => {
    if (activePointers.size === 0) restore();
  });
}

// Keep the pin's popup clear of the address card floating on the map: Leaflet pans the
// map until the popup's right edge is this far from the map's right edge.
function cardPanPadding(grp) {
  const card = grp.closest(".venue-map-layout")?.querySelector(".venue-map-main + .venue-map-details");
  if (!card || getComputedStyle(card).position !== "absolute") {
    return L.point(DEFAULT_PAN_PADDING, DEFAULT_PAN_PADDING);
  }
  const mapRight = grp.getBoundingClientRect().right;
  const cardLeft = card.getBoundingClientRect().left;
  return L.point(mapRight - cardLeft + CARD_GAP, DEFAULT_PAN_PADDING);
}

function initMap(grp) {
  const lat = parseCoordinate(grp.dataset.lat);
  const lon = parseCoordinate(grp.dataset.lon);

  if (!isValidCoordinatePair(lat, lon)) return;

  const rawTiles = grp.dataset.tiles ?? "";
  const tiles = rawTiles.includes("{z}") ? rawTiles : DEFAULT_TILES;
  const attrib = grp.dataset.attrib || DEFAULT_ATTRIB;

  let target = grp.querySelector(".public-geodata-map");
  if (!target) {
    target = document.createElement("div");
    target.className = "public-geodata-map";
    grp.appendChild(target);
  }

  // Start at the organizer's saved zoom; visitors can still zoom freely.
  const map = L.map(target).setView([lat, lon], parseZoom(grp.dataset.zoom));

  L.tileLayer(tiles, {
    attribution: attrib,
    maxZoom: MAX_ZOOM,
  }).addTo(map);

  // The pin can be focused with the keyboard, so give it a name screen readers can read.
  const markerOptions = { alt: grp.dataset.address || grp.dataset.markerLabel || "" };
  if (grp.dataset.icon) {
    markerOptions.icon = L.icon({
      iconUrl: grp.dataset.icon,
      shadowUrl: grp.dataset.shadow,
      iconSize: [25, 41],
      iconAnchor: [12, 41],
      popupAnchor: [1, -34],
      tooltipAnchor: [16, -28],
      shadowSize: [41, 41],
    });
  }

  const marker = L.marker([lat, lon], markerOptions).addTo(map);
  const popupContent = buildPopup(grp.dataset);
  if (popupContent) {
    const popup = L.popup({ autoPanPaddingBottomRight: cardPanPadding(grp) }).setContent(popupContent);
    marker.bindPopup(popup);
    // The card only floats from tablet width up, so its size changes with the window.
    window.addEventListener("resize", () => {
      popup.options.autoPanPaddingBottomRight = cardPanPadding(grp);
      // Leaflet updates the map size in the next frame; move an open popup after that.
      requestAnimationFrame(() => popup.update());
    });
  }

  fadeCardWhileInteracting(map, grp);

  requestAnimationFrame(() => map.invalidateSize());
  maps.push(map);
}

function initGeoMaps() {
  if (typeof L === "undefined") {
    console.warn("Leaflet is not available, public venue maps were not initialized.");
    return;
  }
  document.querySelectorAll(".public-geodata-group").forEach(initMap);
}

window.addEventListener("resize", () => {
  maps.forEach((m) => m.invalidateSize());
});

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initGeoMaps);
} else {
  initGeoMaps();
}
