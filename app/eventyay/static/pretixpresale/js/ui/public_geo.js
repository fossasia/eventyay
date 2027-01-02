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

function escapeHtml(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function copyWithFallback(text) {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.select();

  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch (error) {
    console.error("Could not copy the venue address.", error);
  } finally {
    document.body.removeChild(textarea);
  }
  return copied;
}

async function copyAddress(button) {
  const address = button.dataset.address;
  if (!address) return false;

  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(address);
      return true;
    } catch (error) {
      console.warn("navigator.clipboard failed; trying the compatible copy fallback.", error);
    }
  }

  return copyWithFallback(address);
}

function initVenueCard(card) {
  const layout = card.closest(".venue-map-layout");
  if (layout) {
    card.addEventListener("pointerenter", () => layout.classList.add("is-card-active"));
    card.addEventListener("pointerleave", () => layout.classList.remove("is-card-active"));
    card.addEventListener("focusin", () => layout.classList.add("is-card-active"));
    card.addEventListener("focusout", () => {
      if (!card.contains(document.activeElement)) {
        layout.classList.remove("is-card-active");
      }
    });
  }

  const copyButton = card.querySelector(".venue-map-copy");
  if (!copyButton) return;

  const status = card.querySelector(".venue-map-copy-status");
  const label = copyButton.querySelector(".venue-map-copy-label");
  const originalLabel = label ? label.textContent : "";
  let copyFeedbackTimeout = null;

  copyButton.addEventListener("click", async () => {
    const copied = await copyAddress(copyButton);
    if (copied) {
      if (label) label.textContent = copyButton.dataset.copiedLabel || "Address copied";
      if (status) status.textContent = copyButton.dataset.copiedLabel || "Address copied";
    } else {
      if (label) label.textContent = copyButton.dataset.copyFailedLabel || "Copy failed";
      if (status) status.textContent = copyButton.dataset.copyFailedLabel || "Copy failed";
    }

    if (copyFeedbackTimeout !== null) {
      window.clearTimeout(copyFeedbackTimeout);
    }
    copyFeedbackTimeout = window.setTimeout(() => {
      if (label) label.textContent = originalLabel;
      if (status) status.textContent = "";
    }, 2500);
  });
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

  const marker = L.marker([lat, lon], {
    ...markerOptions,
    keyboard: true,
    title: grp.dataset.markerTitle || "Open venue location",
    alt: grp.dataset.markerTitle || "Open venue location",
  }).addTo(map);

  const address = grp.dataset.address || "";
  const popupAddress = address
    ? `<p>${escapeHtml(address).replace(/\n/g, "<br>")}</p>`
    : "";
  const largerMap = grp.dataset.largerMap;
  const popupLinkLabel = grp.dataset.popupLinkLabel || "View location in OpenStreetMap";
  const popupLink = largerMap
    ? `<a href="${escapeHtml(largerMap)}" target="_blank" rel="noopener noreferrer">${escapeHtml(popupLinkLabel)}</a>`
    : "";
  if (popupAddress || popupLink) {
    marker.bindPopup(`<div class="venue-map-popup">${popupAddress}${popupLink}</div>`);
  }

  requestAnimationFrame(() => map.invalidateSize());
  maps.push(map);
}

function initGeoMaps() {
  document.querySelectorAll(".venue-map-details").forEach(initVenueCard);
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
