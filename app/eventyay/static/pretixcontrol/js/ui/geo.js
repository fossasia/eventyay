/*globals $*/

$(function () {
    const DEFAULT_TILES = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png";
    const DEFAULT_ATTRIB = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
    // Keep in sync with GEO_ZOOM_* in eventyay/consts.py and public_geo.js.
    const DEFAULT_ZOOM = 15;
    const MIN_ZOOM = 0;
    const MAX_ZOOM = 18;

    function cleanup(l) {
        return $.trim(l.replace(/\n/g, ", "));
    }

    function findLocationInputs($section) {
        var $named = $("textarea[name*='location'], input[name*='location']", $section);
        if ($named.length) {
            return $named;
        }
        var $localized = $("textarea[lang], input[lang][type=text]", $section).filter(function () {
            var $el = $(this);
            return !$el.is("[name$=geo_lat], [name$=geo_lon]") && !$el.closest(".geodata-group").length;
        });
        if ($localized.length) {
            return $localized;
        }
        var $en = $("textarea[lang=en], input[lang=en]", $section);
        if ($en.length) {
            return $en;
        }
        return $("textarea, input[type=text]", $section)
            .not("[name$=geo_lat], [name$=geo_lon]")
            .filter(function () {
                return $(this).closest(".geodata-group").length === 0;
            })
            .first();
    }

    function getLocationQuery($section) {
        var query = "";
        findLocationInputs($section).each(function () {
            var value = cleanup($(this).val());
            if (!value) {
                return;
            }
            if (!query || $(this).attr("lang") === "en") {
                query = value;
            }
        });
        return query;
    }

    $(".geodata-section").each(function () {
        var section = this;
        var $section = $(section);
        // Geocoding
        var $geoLabel = $(".geodata-group label.control-label", $section).first();
        var $fallbackLabel = $geoLabel.length ? $geoLabel : $("label", $section).first();
        var $notifications = $(".geodata-autoupdate", $section).detach();
        var $lat = $("input[name$=geo_lat]", $section).first();
        var $lon = $("input[name$=geo_lon]", $section).first();
        // Optional: only forms that store the zoom level render this input.
        var zoomInput = section.querySelector("input[name$=geo_zoom]");
        var $grp = $(".geodata-group", $section);
        var geocodeUrl = $grp.attr("data-geocode-url") || "/control/geocode/";
        var lat;
        var lon;
        var $updateButton = $notifications.find("[data-action=update]");
        var $savePinButton = $notifications.find("[data-action=save-pin]");
        var $resetPinButton = $notifications.find("[data-action=reset-pin]");
        var $form = $($lat.prop("form"));
        var $locationInputs = findLocationInputs($section);

        if (!$lat.length || !$lon.length) {
            return;
        }

        var debounceLoad, debounceLatLonChange, delayUpdateDismissal;
        var touched = $lat.val() !== "";
        var xhr;
        var lastLocation = null;
        var pendingPin = null;
        var center = function () {};

        function getPoint() {
            if ($lat.val() !== "" && $lon.val() !== "" && !isNaN(parseFloat($lat.val())) && !isNaN(parseFloat($lon.val()))) {
                var p = [parseFloat($lat.val().replace(",", ".")), parseFloat($lon.val().replace(",", "."))];
                // Clip to valid ranges. Very invalid lon/lat values can even lead to browser crashes in leaflet apparently
                if (p[0] < -90) p[0] = -90;
                if (p[0] > 90) p[0] = 90;
                if (p[1] < -180) p[1] = -180;
                if (p[1] > 180) p[1] = 180;
                return p;
            }
            return null;
        }

        function getZoom() {
            if (!zoomInput) {
                return DEFAULT_ZOOM;
            }
            var zoom = Number.parseInt(zoomInput.value, 10);
            if (Number.isInteger(zoom) && zoom >= MIN_ZOOM && zoom <= MAX_ZOOM) {
                return zoom;
            }
            return DEFAULT_ZOOM;
        }

        function showUpdatedConfirmation() {
            $notifications.attr("data-notify", "updated");
            window.clearTimeout(delayUpdateDismissal);
            delayUpdateDismissal = window.setTimeout(function() {
                if ($notifications.attr("data-notify") === "updated") $notifications.attr("data-notify", "");
            }, 2500);
        }

        function load(force) {
            window.clearTimeout(debounceLoad);
            if (xhr) {
                xhr.abort();
                xhr = null;
            }

            var q = getLocationQuery($section);
            if (q === "" || (!force && q === lastLocation)) return;

            lastLocation = q;
            $notifications.attr("data-notify", "loading");

            xhr = $.getJSON(geocodeUrl + '?q=' + encodeURIComponent(q), function (res) {
                if (res.error === "no_provider") {
                    $notifications.attr("data-notify", "no-provider");
                    return;
                }
                if (!res.results || !res.results.length) {
                    $notifications.attr("data-notify", "error");
                    return;
                }

                lat = res.results[0].lat;
                lon = res.results[0].lon;
                if ($lat.val() == lat && $lon.val() == lon) {
                    $notifications.attr("data-notify", "");
                } else if (!touched) {
                    $lat.val(lat);
                    $lon.val(lon).trigger("change");
                    touched = false;
                    pendingPin = null;
                    showUpdatedConfirmation();
                } else {
                    $notifications.attr("data-notify", "confirm");
                }
            }).fail(function (jqXHR, textStatus, errorThrown) {
                if (textStatus !== 'abort') {
                    $notifications.attr("data-notify", "error");
                }
            });
        }

        $lat.add($lon).change(function () {
            if (this.value !== "") touched = true;
            pendingPin = null;
            if ($notifications.attr("data-notify") === "confirm-pin") {
                $notifications.attr("data-notify", "");
            }
            center(getZoom());
        }).keyup(function () {
            window.clearTimeout(debounceLatLonChange);
            debounceLatLonChange = window.setTimeout(center, 300);
        });

        if ($locationInputs.length) {
            $locationInputs.on("change", function () {
                load(false);
            });
            $locationInputs.on("keyup", function () {
                window.clearTimeout(debounceLoad);
                debounceLoad = window.setTimeout(function () {
                    load(false);
                }, 1000);
                if (($notifications.attr("data-notify") === "confirm" || $notifications.attr("data-notify") === "confirm-pin") && lastLocation !== getLocationQuery($section)) {
                    $notifications.attr("data-notify", "");
                }
            });
        }

        $updateButton.click(function() {
            $lat.val(lat);
            $lon.val(lon).trigger("change");// change-event is needed by bulk-edit
            touched = false;
            center(getZoom());
            pendingPin = null;
            showUpdatedConfirmation();
        });

        $savePinButton.click(function () {
            if (!pendingPin) {
                return;
            }
            $lat.val(pendingPin.lat);
            $lon.val(pendingPin.lon).trigger("change");
            pendingPin = null;
            touched = true;
            center(getZoom());
            showUpdatedConfirmation();
        });

        $resetPinButton.click(function () {
            pendingPin = null;
            center(getZoom());
            $notifications.attr("data-notify", "");
        });

        if ($form.length) {
            $form.on("submit", function () {
                if (!pendingPin) {
                    return;
                }
                $lat.val(pendingPin.lat);
                $lon.val(pendingPin.lon);
                pendingPin = null;
            });
        }

        // Map
        var tiles = $grp.attr("data-tiles") || DEFAULT_TILES;
        var attrib = $grp.attr("data-attrib") || DEFAULT_ATTRIB;

        if (typeof L !== "undefined") {
            var mapElement = document.createElement("div");
            mapElement.classList.add("geo-map-frame");
            var $mapWrap = $("<div>").addClass("col-md-9 col-md-offset-3").append(mapElement);
            if ($notifications.length) {
                $mapWrap.append($notifications);
            }
            $grp.append($mapWrap);
            var map = L.map(mapElement);
            // True while the code itself changes the view (e.g. fitWorld without
            // coordinates), so that only the organizer's own zooming is recorded.
            var ignoreZoomEvents = false;
            L.tileLayer(tiles, {
                attribution: attrib,
                maxZoom: MAX_ZOOM,
            }).addTo(map);

            // Remember the zoom level the organizer picks, it is stored on save
            // and used as the initial zoom of the public event page map.
            map.on("zoomend", function () {
                if (!zoomInput || ignoreZoomEvents) {
                    return;
                }
                // The stored field is an integer, so never write a fractional zoom.
                var zoom = Math.round(map.getZoom());
                if (zoom !== getZoom()) {
                    zoomInput.value = String(zoom);
                    // Lets the unsaved-changes warning notice a zoom-only change.
                    zoomInput.dispatchEvent(new Event("change", {bubbles: true}));
                }
            });

            var marker = L.marker(getPoint() || [0, 0], {
                draggable: true,
                icon: L.icon({
                    iconUrl: $grp.attr("data-icon"),
                    shadowUrl: $grp.attr("data-shadow"),
                    iconSize: [25, 41],
                    iconAnchor: [12, 41],
                    popupAnchor: [1, -34],
                    tooltipAnchor: [16, -28],
                    shadowSize: [41, 41]
                })
            });
            var point = getPoint();
            if (point) {
                marker.addTo(map);
            }

            marker.on("dragend", function (event) {
                var position = marker.getLatLng();
                marker.setLatLng(position, {
                    draggable: true
                }).bindPopup(position.lat.toFixed(7) + ", " + position.lng.toFixed(7)).update();
                pendingPin = {
                    lat: position.lat.toFixed(7),
                    lon: position.lng.toFixed(7)
                };
                touched = true;
                $notifications.attr("data-notify", "confirm-pin");
            });

            center = function(zoom) {
                var p = getPoint();
                if (p) {
                    // Zoom 0 (whole world) is valid; only an omitted zoom means "just pan".
                    if (zoom !== undefined) {
                        map.setView(p, zoom);
                    } else {
                        map.panTo(p);
                    }
                    if (!map.hasLayer(marker)) {
                        marker.addTo(map);
                    }
                    marker.setLatLng(p, {
                        draggable: true
                    }).bindPopup(p[0].toFixed(7) + ", " + p[1].toFixed(7)).update();
                } else {
                    ignoreZoomEvents = true;
                    // Without animation the zoom events fire synchronously, inside the guard.
                    map.fitWorld({animate: false});
                    ignoreZoomEvents = false;
                    if (map.hasLayer(marker)) {
                        map.removeLayer(marker);
                    }
                }
            };

            center(getZoom());
        } else {
            if ($notifications.length) {
                $notifications.appendTo($fallbackLabel);
            }
            center = function(zoom) {};
        }

        if (!getPoint() && getLocationQuery($section) !== "") {
            load(true);
        }

    });
});
