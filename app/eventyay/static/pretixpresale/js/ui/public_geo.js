const DEFAULT_TILES = "https://a.tile.openstreetmap.org/{z}/{x}/{y}.png";
const DEFAULT_ATTRIB =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
// Keep in sync with GEO_ZOOM_* in eventyay/consts.py and pretixcontrol/js/ui/geo.js.
const DEFAULT_ZOOM = 15;
const MIN_ZOOM = 0;
const MAX_ZOOM = 18;
const NULL_ISLAND_EPSILON = 1e-6;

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

  const markerOptions = {};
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
  const address = grp.dataset.address?.trim() || "";
  const mapUrl = grp.dataset.mapUrl?.trim() || "";
  if (mapUrl) {
    const popup = document.createElement("div");
    if (address) {
      const addressText = document.createElement("p");
      addressText.textContent = address;
      popup.append(addressText);
    }
    const popupLink = document.createElement("a");
    popupLink.href = mapUrl;
    popupLink.target = "_blank";
    popupLink.rel = "noopener noreferrer";
    popupLink.textContent = "Open in OpenStreetMap";
    popup.append(popupLink);
    marker.bindPopup(popup);
  }

  const addressCard = grp.closest(".venue-map-main, .meetup-registered-section")?.querySelector(".venue-map-details");
  const setCardInteracting = (interacting) => {
    if (addressCard) addressCard.classList.toggle("is-interacting", interacting);
  };
  map.on("movestart zoomstart", () => setCardInteracting(true));
  map.on("moveend zoomend", () => setCardInteracting(false));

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
