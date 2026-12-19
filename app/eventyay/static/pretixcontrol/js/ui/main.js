/*global $,gettext,safeSelector*/

function gettext(msgid) {
    if (typeof django !== 'undefined' && typeof django.gettext !== 'undefined') {
        return django.gettext(msgid);
    }
    return msgid;
}

function ngettext(singular, plural, count) {
    if (typeof django !== 'undefined' && typeof django.ngettext !== 'undefined') {
        return django.ngettext(singular, plural, count);
    }
    return plural;
}

var waitingDialog = {
    show: function (message) {
        "use strict";
        $("#loadingmodal").find("h1").html(message);
        $("body").addClass("loading");
    },
    hide: function () {
        "use strict";
        $("body").removeClass("loading");
    }
};

var ajaxErrDialog = {
    show: function (c) {
        "use strict";
        $("#ajaxerr").html(c);
        $("#ajaxerr .links").html("<a class='btn btn-default ajaxerr-close'>"
            + gettext("Close message") + "</a>");
        $("body").addClass("ajaxerr");
    },
    hide: function () {
        "use strict";
        $("body").removeClass("ajaxerr");
    }
};

var apiGET = function (url, callback) {
    $.getJSON(url, function (data) {
        callback(data);
    });
};

var i18nToString = function (i18nstring) {
    var locale = $("body").attr("data-pretixlocale");
    if (i18nstring[locale]) {
        return i18nstring[locale];
    } else if (i18nstring["en"]) {
        return i18nstring["en"];
    }
    for (key in i18nstring) {
        if (i18nstring[key]) {
            return i18nstring[key];
        }
    }
};

$(document).ajaxError(function (event, jqXHR, settings, thrownError) {
    waitingDialog.hide();
    var c = $(jqXHR.responseText).filter('.container');
    if (c.length > 0) {
        ajaxErrDialog.show(c.first().html());
    } else if (thrownError !== "abort" && thrownError !== "") {
        console.log(thrownError);
        alert(gettext('Unknown error.'));
    }
});

var initScrollingMultipleChoiceContainer = function ($container) {
    if ($container.data("scrollingChoiceInit")) {
        return;
    }
    if ($container.find(".choice-options-all").length > 0) {
        $container.data("scrollingChoiceInit", true);
        return;
    }

    var $search = null;
    if ($container.hasClass("scrolling-multiple-choice-searchable")) {
        $search = $("<input>", {
            type: "search",
            "class": "form-control scrolling-multiple-choice-search",
            placeholder: gettext("Search…"),
            "aria-label": gettext("Search options"),
        });
        if ($container.attr("id")) {
            $search.attr("aria-controls", $container.attr("id"));
        }
        $container.before($search);
    }

    var filterChoices = function () {
        if (!$search) {
            return;
        }
        var query = $search.val().toLowerCase().trim();
        $container.children("li, .checkbox").each(function () {
            var $item = $(this);
            var text = $item.text().toLowerCase();
            $item.toggle(!query || text.indexOf(query) !== -1);
        });
    };

    if ($search) {
        $search.on("input", filterChoices);
    }

    var choiceCheckboxes = function (visibleOnly) {
        var $boxes = $container.find("input[type=checkbox]");
        if (!visibleOnly) {
            return $boxes;
        }
        return $boxes.filter(function () {
            var $row = $(this).closest("li, .checkbox");
            return !$row.length || $row.is(":visible");
        });
    };

    var searchIsActive = function () {
        return $search && $search.val().trim().length > 0;
    };

    var $small = $("<small>");
    var $a_all = $("<a>").addClass("choice-options-all").attr("href", "#").text(gettext("All"));
    var $a_none = $("<a>").addClass("choice-options-none").attr("href", "#").text(gettext("None"));
    $container.prepend($small.append($a_all).append(" / ").append($a_none));

    $container.find(".choice-options-none").click(function (e) {
        choiceCheckboxes(searchIsActive()).prop("checked", false);
        e.preventDefault();
        return false;
    });
    $container.find(".choice-options-all").click(function (e) {
        choiceCheckboxes(searchIsActive()).prop("checked", true);
        e.preventDefault();
        return false;
    });
    $container.data("scrollingChoiceInit", true);
};

var form_handlers = function (el) {
    el.find(".datetimepicker").each(function () {
        $(this).datetimepicker({
            format: $("body").attr("data-datetimeformat"),
            locale: $("body").attr("data-datetimelocale"),
            useCurrent: false,
            showClear: !$(this).prop("required"),
            icons: {
                time: 'fa fa-clock-o',
                date: 'fa fa-calendar',
                up: 'fa fa-chevron-up',
                down: 'fa fa-chevron-down',
                previous: 'fa fa-chevron-left',
                next: 'fa fa-chevron-right',
                today: 'fa fa-screenshot',
                clear: 'fa fa-trash',
                close: 'fa fa-remove'
            }
        });
        if (!$(this).val()) {
            $(this).data("DateTimePicker").viewDate(moment().hour(0).minute(0).second(0));
        }
    });

    el.find(".datepickerfield").each(function () {
        var opts = {
            format: $("body").attr("data-dateformat"),
            locale: $("body").attr("data-datetimelocale"),
            useCurrent: false,
            showClear: !$(this).prop("required"),
            icons: {
                time: 'fa fa-clock-o',
                date: 'fa fa-calendar',
                up: 'fa fa-chevron-up',
                down: 'fa fa-chevron-down',
                previous: 'fa fa-chevron-left',
                next: 'fa fa-chevron-right',
                today: 'fa fa-screenshot',
                clear: 'fa fa-trash',
                close: 'fa fa-remove'
            },
        };
        if ($(this).is('[data-min]')) {
            opts["minDate"] = $(this).attr("data-min");
            opts["viewDate"] = $(this).attr("data-min");
        }
        if ($(this).is('[data-max]')) {
            opts["maxDate"] = $(this).attr("data-max");
            opts["viewDate"] = $(this).attr("data-max");
        }
        if ($(this).is('[data-is-payment-date]'))
            opts["daysOfWeekDisabled"] = JSON.parse($("body").attr("data-payment-weekdays-disabled"));
        $(this).datetimepicker(opts);
        if ($(this).parent().is('.splitdatetimerow')) {
            $(this).on("dp.change", function (ev) {
                var $timepicker = $(this).closest(".splitdatetimerow").find(".timepickerfield");
                var date = $(this).data('DateTimePicker').date();
                if (date === null) {
                    return;
                }
                if ($timepicker.val() === "") {
                    date.set({'hour': 0, 'minute': 0, 'second': 0});
                    $timepicker.data('DateTimePicker').date(date);
                }
            });
        }
    });

    el.find(".timepickerfield").each(function () {
        var opts = {
            format: $("body").attr("data-timeformat"),
            locale: $("body").attr("data-datetimelocale"),
            useCurrent: false,
            showClear: !$(this).prop("required"),
            icons: {
                time: 'fa fa-clock-o',
                date: 'fa fa-calendar',
                up: 'fa fa-chevron-up',
                down: 'fa fa-chevron-down',
                previous: 'fa fa-chevron-left',
                next: 'fa fa-chevron-right',
                today: 'fa fa-screenshot',
                clear: 'fa fa-trash',
                close: 'fa fa-remove'
            }
        };
        if ($(this).is('[data-is-payment-date]'))
            opts["daysOfWeekDisabled"] = JSON.parse($("body").attr("data-payment-weekdays-disabled"));
        $(this).datetimepicker(opts);
    });

    el.find(".datetimepicker[data-date-after], .datepickerfield[data-date-after]").each(function () {
        var later_field = $(this),
            earlier_field = safeSelector($(this).attr("data-date-after")),
            update = function () {
                var earlier = earlier_field.data('DateTimePicker').date(),
                    later = later_field.data('DateTimePicker').date();
                if (earlier === null) {
                    earlier = false;
                } else if (later !== null && later.isBefore(earlier) && !later.isSame(earlier)) {
                    later_field.data('DateTimePicker').date(earlier.add(1, 'h'));
                }
                later_field.data('DateTimePicker').minDate(earlier);
            };
        update();
        earlier_field.on("dp.change", update);
    });

    el.find(".datetimepicker[data-date-default], .datepickerfield[data-date-default]").each(function () {
        var fill_field = $(this),
            default_field = safeSelector($(this).attr("data-date-default")),
            show = function () {
                var fill_date = fill_field.data('DateTimePicker').date(),
                    default_date = default_field.data('DateTimePicker').date();
                if (fill_date === null) {
                    fill_field.data("DateTimePicker").defaultDate(default_date);
                }
            };
        fill_field.on("dp.show", show);
    });

    function luminanace(r, g, b) {
        var a = [r, g, b].map(function (v) {
            v /= 255;
            return v <= 0.03928
                ? v / 12.92
                : Math.pow( (v + 0.055) / 1.055, 2.4 );
        });
        return a[0] * 0.2126 + a[1] * 0.7152 + a[2] * 0.0722;
    }
    function contrast(rgb1, rgb2) {
        var l1 = luminanace(rgb1[0], rgb1[1], rgb1[2]) + 0.05,
             l2 = luminanace(rgb2[0], rgb2[1], rgb2[2]) + 0.05,
             ratio = l1/l2
        if (l2 > l1) {ratio = 1/ratio}
        return ratio.toFixed(1)
    }

    function getColorFieldHost($input) {
        var $formGroup = $input.closest('.form-group'),
            $host = $formGroup.find('.col-md-9, .col-sm-9, .col-lg-9, .col-xs-12').first();
        if ($host.length) {
            return $host;
        }
        return $formGroup.length ? $formGroup : $input.parent();
    }

    function ensureColorPreview($input) {
        var $host = getColorFieldHost($input),
            $wrapper = $input.closest('.colorpicker-preview-group');
        if (!$wrapper.length) {
            $wrapper = $('<div class="colorpicker-preview-group"></div>');
            $input.before($wrapper);
            $wrapper.append($input);
        } else if ($wrapper.parent()[0] !== $host[0]) {
            $wrapper.appendTo($host);
        }
        var $preview = $wrapper.find('.colorpicker-preview');
        if (!$preview.length) {
            $preview = $('<span class="colorpicker-preview" aria-hidden="true"></span>');
            $wrapper.prepend($preview);
        }
        return {preview: $preview, host: $host};
    }

    function updateColorPreview($input, color) {
        var parts = ensureColorPreview($input),
            $preview = parts.preview,
            value = color || $input.val();
        if (value) {
            $preview.removeClass('is-empty');
            $preview.css('background-color', value);
        } else {
            $preview.addClass('is-empty');
            $preview.css('background-color', '');
        }
        return parts.host;
    }

    function hexToRgbObj(hex) {
        if (!hex) return null;
        var result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
        return result ? {
            r: parseInt(result[1], 16),
            g: parseInt(result[2], 16),
            b: parseInt(result[3], 16)
        } : null;
    }

    function getEffectiveColor(name, defaultHex) {
        var $field = $("input[name$='" + name + "']");
        if ($field.length && $field.val() && !$field.is(".no-contrast")) {
            return hexToRgbObj($field.val());
        }
        return hexToRgbObj(defaultHex);
    }

    function updateContrastState($input, rgb) {
        var $host = getColorFieldHost($input),
            $note = $host.find(".contrast-state");
        if (!$input.val() || !rgb || $input.is(".no-contrast")) {
            $note.remove();
            return;
        }
        if (!$note.length) {
            $note = $("<div class='help-block contrast-state'></div>");
            $host.append($note);
        }
        
        var name = $input.attr("name") || "";
        var compareRgb = {r: 255, g: 255, b: 255};
        var backgroundName = gettext("white background");

        if (name.indexOf("header_background_color") !== -1) {
            compareRgb = getEffectiveColor("header_text_color", "#ffffff") || {r: 255, g: 255, b: 255};
            backgroundName = gettext("header text color");
        } else if (name.indexOf("header_text_color") !== -1) {
            var primaryFallback = getEffectiveColor("primary_color", "#3b1c4a") || {r: 59, g: 28, b: 74};
            compareRgb = getEffectiveColor("header_background_color", null) || primaryFallback;
            backgroundName = gettext("header background color");
        } else if (name.indexOf("navigation_text_color") !== -1) {
            compareRgb = {r: 255, g: 255, b: 255};
            backgroundName = gettext("white background");
        }

        var c = contrast([compareRgb.r, compareRgb.g, compareRgb.b], [rgb.r, rgb.g, rgb.b]);
        if (c > 7) {
            $note.html("<span class='fa fa-fw fa-check-circle'></span>")
                .append(gettext('Your color has great contrast and is very easy to read!'));
            $note.addClass("text-success").removeClass("text-warning").removeClass("text-danger");
        } else if (c > 2.5) {
            $note.html("<span class='fa fa-fw fa-info-circle'></span>")
                .append(gettext('Your color has decent contrast and is probably good-enough to read!'));
            $note.removeClass("text-success").removeClass("text-warning").removeClass("text-danger");
        } else {
            $note.html("<span class='fa fa-fw fa-warning'></span>")
                .append(gettext('Your color has bad contrast for text on ' + backgroundName + ', please choose a different shade.'));
            $note.addClass("text-danger").removeClass("text-success").removeClass("text-warning");
        }
    }

    var $colorInputs = el.find(".colorpickerfield");
    $colorInputs.each(function () {
        updateColorPreview($(this));
    });

    $colorInputs.colorpicker({
        format: 'hex',
        align: 'left',
        customClass: 'colorpicker-2x',
        sliders: {
            saturation: {
                maxLeft: 200,
                maxTop: 200
            },
            hue: {
                maxTop: 200
            },
            alpha: {
                maxTop: 200
            }
        }
    }).on('changeColor create', function (e) {
        var $input = $(this),
            pickerColor = e.color || ($input.colorpicker ? $input.colorpicker('color') : null),
            rgb = pickerColor && pickerColor.toRGB ? pickerColor.toRGB() : null,
            colorString = pickerColor && pickerColor.toString ? pickerColor.toString() : null;
        updateColorPreview($input, colorString);
        updateContrastState($input, rgb);
        
        if (!e.isTriggeredByDependency) {
            var name = $input.attr("name") || "";
            if (name.indexOf("header_background_color") !== -1 || name.indexOf("primary_color") !== -1) {
                var $depTxt = $("input[name$='header_text_color']");
                if ($depTxt.length && $depTxt.val()) {
                    var txtRgb = hexToRgbObj($depTxt.val());
                    if (txtRgb) updateContrastState($depTxt, txtRgb);
                }
            }
            if (name.indexOf("header_text_color") !== -1 || name.indexOf("primary_color") !== -1) {
                var $depBg = $("input[name$='header_background_color']");
                if ($depBg.length && $depBg.val()) {
                    var bgRgb = hexToRgbObj($depBg.val());
                    if (bgRgb) updateContrastState($depBg, bgRgb);
                }
            }
        }
    });

    $colorInputs.on('input', function () {
        updateColorPreview($(this));
    });

    el.find("input[data-checkbox-dependency]").each(function () {
        var dependent = $(this),
            dependency = safeSelector($(this).attr("data-checkbox-dependency")),
            update = function () {
                var enabled = dependency.prop('checked');
                dependent.prop('disabled', !enabled).closest('.form-group, .form-field-boundary').toggleClass('disabled', !enabled);
                if (!enabled && !$(this).is('[data-checkbox-dependency-visual]')) {
                    dependent.prop('checked', false);
                }
            };
        update();
        dependency.on("change", update);
    });

    el.find("select[data-inverse-dependency], input[data-inverse-dependency]").each(function () {
        var dependency = $(this).attr("data-inverse-dependency");
        if (dependency.substr(0, 1) === '<') {
            dependency = $(this).closest("form, .form-horizontal").find(dependency.substr(1));
        } else {
            dependency = safeSelector(dependency);
        }

        var dependent = $(this),
            update = function () {
                var enabled = !dependency.prop('checked');
                dependent.prop('disabled', !enabled).closest('.form-group, .form-field-boundary').toggleClass('disabled', !enabled);
            };
        update();
        dependency.on("change", update);
    });

    function findDependency(searchString, sourceElement) {
        if (searchString.substr(0, 1) === '<') {
            return $(sourceElement).closest("form, .form-horizontal").find(searchString.substr(1));
        } else {
            return safeSelector(searchString);
        }
    }

    el.find("div[data-display-dependency], textarea[data-display-dependency], input[data-display-dependency], select[data-display-dependency]").each(function () {
        var dependent = $(this),
            dependency = findDependency($(this).attr("data-display-dependency"), this),
            update = function (ev) {
                var enabled = dependency.toArray().some(function(d) {
                    if (d.disabled) return false;
                    if (d.type === 'checkbox' || d.type === 'radio') {
                        return d.checked;
                    } else if (d.type === 'select-one') {
                        var checkValue;
                        if ((checkValue = /^\/(.*)\/$/.exec(dependent.attr("data-display-dependency-regex")))) {
                            return new RegExp(checkValue[1]).test(d.value);
                        } else if ((checkValue = dependent.attr("data-display-dependency-value"))) {
                            return d.value === checkValue;
                        } else {
                            return !!d.value
                        }
                    } else {
                        return (!!d.value && !d.value.match(/^0\.?0*$/g));
                    }
                });
                if (dependent.is("[data-inverse]")) {
                    enabled = !enabled;
                }
                var $toggling = dependent;
                if (dependent.is('[data-disable-dependent]')) {
                    $toggling.prop('disabled', !enabled).trigger("change");
                    $toggling.find('input, select, textarea').prop('disabled', !enabled).trigger("change");
                }
                if (dependent.get(0).tagName.toLowerCase() !== "div") {
                    $toggling = dependent.closest('.form-group');
                }
                if (ev) {
                    if (enabled) {
                        $toggling.stop().slideDown();
                    } else {
                        $toggling.stop().slideUp();
                    }
                } else {
                    $toggling.stop().toggle(enabled);
                }
            };
        update();
        dependency.each(function() {
            $(this).closest('.form-group').find('[name=' + $(this).attr("name") + ']').on("change dp.change", update);
        })
    });

    el.find("input[data-required-if], select[data-required-if], textarea[data-required-if]").each(function () {
        var dependent = $(this),
            dependency = safeSelector($(this).attr("data-required-if")),
            update = function (ev) {
                var enabled = (dependency.attr("type") === 'checkbox' || dependency.attr("type") === 'radio') ? dependency.prop('checked') : !!dependency.val();
                dependent.prop('required', enabled).closest('.form-group').toggleClass('required', enabled).find('.optional').stop().animate({
                    'opacity': enabled ? 0 : 1
                }, ev ? 500 : 1);
            };
        update();
        dependency.closest('.form-group').find('input[name=' + dependency.attr("name") + ']').on("change", update);
        dependency.closest('.form-group').find('input[name=' + dependency.attr("name") + ']').on("dp.change", update);
    });

    $("input[name$=vat_id][data-countries-in-eu]").each(function () {
        var dependent = $(this),
            dependency_country = $(this).closest(".panel-body, form").find('select[name$=country]'),
            dependency_id_is_business_1 = $(this).closest(".panel-body, form").find('input[id$=id_is_business_1]'),
            update = function (ev) {
                if (dependency_id_is_business_1.length && !dependency_id_is_business_1.prop("checked")) {
                    dependent.closest(".form-group").hide();
                } else if (dependent.attr('data-countries-in-eu').split(',').includes(dependency_country.val())) {
                    dependent.closest(".form-group").show();
                } else {
                    dependent.closest(".form-group").hide();
                }
            };
        update();
        dependency_country.on("change", update);
        dependency_id_is_business_1.on("change", update);
    });

    $("select[name$=state]:not([data-static])").each(function () {
        var dependent = $(this),
            counter = 0,
            dependency = $(this).closest(".panel-body, form").find('select[name$=country]'),
            update = function (ev) {
                counter++;
                var curCounter = counter;
                dependent.prop("disabled", true);
                dependency.closest(".form-group").find("label").prepend("<span class='fa fa-cog fa-spin'></span> ");
                $.getJSON('/js_helpers/states/?country=' + dependency.val(), function (data) {
                    if (counter > curCounter) {
                        return;  // Lost race
                    }
                    dependent.find("option").filter(function (t) {return !!$(this).attr("value")}).remove();
                    if (data.data.length > 0) {
                        $.each(data.data, function (k, s) {
                            dependent.append($("<option>").attr("value", s.code).text(s.name));
                        });
                        dependent.closest(".form-group").show();
                        dependent.prop('required', dependency.prop("required"));
                    } else {
                        dependent.closest(".form-group").hide();
                        dependent.prop("required", false);
                    }
                    dependent.prop("disabled", false);
                    dependency.closest(".form-group").find("label .fa-spin").remove();
                });
            };
        if (dependent.find("option").length === 1) {
            dependent.closest(".form-group").hide();
        } else {
            dependent.prop('required', dependency.prop("required"));
        }
        dependency.on("change", update);
    });

    el.find("div.scrolling-multiple-choice, ul.scrolling-multiple-choice").each(function () {
        initScrollingMultipleChoiceContainer($(this));
    });

    el.find('.select2-static').select2({
        theme: "bootstrap",
        language: $("body").attr("data-select2-locale"),
    });

    el.find('input[data-typeahead-url]').each(function () {
        var $inp = $(this);
        $inp.typeahead(null, {
            minLength: 1,
            highlight: true,
            source: new Bloodhound({
                datumTokenizer: Bloodhound.tokenizers.obj.whitespace('value'),
                queryTokenizer: Bloodhound.tokenizers.whitespace,
                remote: {
                    url: $inp.attr("data-typeahead-url"),
                    prepare: function (query, settings) {
                        var sep = (settings.url.indexOf('?') > 0) ? '&' : '?';
                        settings.url = settings.url + sep + 'q=' + encodeURIComponent(query);
                        return settings;
                    },
                    transform: function (object) {
                        var results = object.results;
                        var suggs = [];
                        var reslen = results.length;
                        for (var i = 0; i < reslen; i++) {
                            suggs.push(results[i]);
                        }
                        return suggs;
                    }
                }
            }),
            display: function (obj) {
                return obj.name;
            },
        });
    });

    el.find('[data-model-select2=generic]').each(function () {
        var $s = $(this);
        $s.select2({
            theme: "bootstrap",
            delay: 100,
            allowClear: !$s.prop("required") && $s.attr('data-select2-format') !== 'attendee',
            width: '100%',
            language: $("body").attr("data-select2-locale"),
            placeholder: $(this).attr("data-placeholder"),
            minimumInputLength: parseInt(this.getAttribute("data-minimum-input-length"), 10) || 0,
            ajax: {
                url: $(this).attr('data-select2-url'),
                delay: parseInt(this.getAttribute("data-delay"), 10) || 0,
                data: function (params) {
                    return {
                        query: params.term,
                        page: params.page || 1
                    }
                }
            },
            templateResult: function (res) {
                if (!res.id) {
                    return res.text;
                }
                if ($s.attr('data-select2-format') === 'attendee') {
                    var result = document.createElement('span');
                    result.className = 'attendee-result';
                    var primary = document.createElement('span');
                    primary.className = 'attendee-result__primary';
                    primary.textContent = res.attendee_name || res.email || res.text;
                    var secondary = document.createElement('span');
                    secondary.className = 'attendee-result__secondary';
                    var orderLabel = gettext('Order');
                    secondary.textContent = res.attendee_name
                        ? res.email + ' · ' + orderLabel + ' ' + res.order_code + ' · ' + res.ticket_type
                        : gettext('No name') + ' · ' + orderLabel + ' ' + res.order_code + ' · ' + res.ticket_type;
                    result.append(primary, secondary);
                    return result;
                }
                var $ret = $("<span>").append(
                    $("<span>").addClass("primary").append($("<div>").text(res.text).html())
                );
                if (res.event) {
                    $ret.append(
                        $("<span>").addClass("secondary").append(
                            $("<span>").addClass("fa fa-calendar fa-fw")
                        ).append(" ").append($("<div>").text(res.event).html())
                    );
                }
                return $ret;
            },
            templateSelection: function (res) {
                if ($s.attr('data-select2-format') !== 'attendee' || !res.id) {
                    return res.text;
                }
                if (!res.order_code && !res.ticket_type) {
                    return res.text;
                }
                var parts = [res.attendee_name || res.email || res.text];
                if (res.order_code) {
                    parts.push(res.order_code);
                }
                if (res.ticket_type) {
                    parts.push(res.ticket_type);
                }
                return parts.join(' · ');
            },
        }).on("select2:select", function () {
            // Allow continuing to select
            if ($s.prop("multiple")) {
                window.setTimeout(function () {
                    $s.parent().find('.select2-search__field').focus();
                }, 50);
            }
        });

        if ($s.attr('data-select2-format') === 'attendee' && $s.prop('multiple')) {
            var $searchField = $s.next('.select2-container').find('.select2-search__field');
            var $searchContainer = $searchField.parent();
            var sizeAttendeeSearch = function () {
                var selected = $s.val() || [];
                if (selected.length === 0) {
                    $searchContainer.css({ flex: '1 0 100%', width: '100%' });
                } else {
                    $searchContainer.css({ flex: '1 1 6em', width: 'auto' });
                }

                if ($searchField.val() === '') {
                    $searchField[0].style.width = selected.length === 0 ? '100%' : '6em';
                }
            };

            $searchField.on('input', sizeAttendeeSearch);
            $s.on('select2:open select2:close select2:select select2:unselect change', function () {
                window.requestAnimationFrame(sizeAttendeeSearch);
            });
            sizeAttendeeSearch();

            $s.next('.select2-container')[0].addEventListener('keydown', function (event) {
                if (event.key !== 'Backspace' || event.target !== $searchField[0]) {
                    return;
                }

                var selected = $s.val() || [];
                if (selected.length === 0) {
                    return;
                }

                var selectedData = $s.select2('data');
                var lastSelected = selectedData[selectedData.length - 1];
                var searchText = $searchField.val();
                if (searchText !== '' && (!lastSelected || searchText !== lastSelected.text)) {
                    return;
                }

                event.preventDefault();
                event.stopImmediatePropagation();
                $s.val(selected.slice(0, -1));
                $searchField.val('');
                $s.trigger('change');
                $s[0].dispatchEvent(new Event('change', { bubbles: true }));
                $searchField[0].dispatchEvent(new Event('input', { bubbles: true }));
                sizeAttendeeSearch();
            }, true);
        }
    });

    el.find('[data-model-select2=event]').each(function () {
        var $s = $(this);
        $s.select2({
            theme: "bootstrap",
            delay: 100,
            allowClear: !$s.prop("required"),
            width: '100%',
            language: $("body").attr("data-select2-locale"),
            ajax: {
                url: $(this).attr('data-select2-url'),
                data: function (params) {
                    return {
                        query: params.term,
                        page: params.page || 1
                    }
                }
            },
            placeholder: $(this).attr("data-placeholder"),
            templateResult: function (res) {
                if (!res.id) {
                    return res.text;
                }
                var $ret = $("<span>").append(
                    $("<span>").addClass("event-name-full").append($("<div>").text(res.name).html())
                );
                if (res.organizer) {
                    $ret.append(
                        $("<span>").addClass("event-organizer").append(
                            $("<span>").addClass("fa fa-users fa-fw")
                        ).append(" ").append($("<div>").text(res.organizer).html())
                    );
                }
                $ret.append(
                    $("<span>").addClass("event-daterange").append(
                        $("<span>").addClass("fa fa-calendar fa-fw")
                    ).append(" ").append(res.date_range)
                );
                return $ret;
            },
        }).on("select2:select", function () {
            // Allow continuing to select
            window.setTimeout(function () {
                $s.parent().find('.select2-search__field').focus();
            }, 50);
        });
    });

    el.find(".simple-subevent-choice").change(function () {
        $(this).closest("form").submit();
    });

    el.find("input[name=basics-slug]").bind("keyup keydown change", function () {
        $(this).closest(".form-group").find(".slug-length").toggle($(this).val().length > 16);
    });

    el.find("script[data-replace-with-qr]").each(function () {
        var $div = $("<div>");
        $div.insertBefore($(this));
        $div.qrcode(
            {
                text: $(this).html(),
                correctLevel: 0,  // M
                width: $(this).attr("data-size") ? parseInt($(this).attr("data-size")) : 256,
                height: $(this).attr("data-size") ? parseInt($(this).attr("data-size")) : 256,
            }
        );
    });

    el.find(".bulk-edit-field-group").each(function () {
        var $checkbox = $(this).find("input[type=checkbox][name=_bulk]");
        var $content = $(this).find(".field-content");
        var $fields = $content.find("input, select, textarea, button");

        var update = function () {
            var isChecked = $checkbox.prop("checked");
            $content.toggleClass("enabled", isChecked);
            $fields.attr("tabIndex", isChecked ? 0 : -1);
        }
        $content.on("focusin change click", function () {
            if ($checkbox.prop("checked")) return;
            $checkbox.prop("checked", true);
            update();
        });
        $checkbox.on('change', update)
        update();
    });

    el.find("input[name*=question], select[name*=question]").change(questions_toggle_dependent);
    questions_toggle_dependent();

    if (el.find('input[name="limit_checkin_lists"]').length) {
        var eventMap = {};
        var $mapEl = document.getElementById('device-checkin-list-event-map');
        if ($mapEl) {
            try {
                eventMap = JSON.parse($mapEl.textContent);
            } catch (ignore) {
                eventMap = {};
            }
        }

        var $deviceForm = el.find('input[name="limit_checkin_lists"]').first().closest('form');
        var $allEvents = $deviceForm.find('#id_all_events');
        var $eventCheckboxes = $deviceForm.find('input[name="limit_events"]');
        var $checkinListGroup = $deviceForm.find('input[name="limit_checkin_lists"]').first().closest('.form-group');
        var $helpBlock = $checkinListGroup.find('.help-block').first();
        var defaultHelpText = $helpBlock.text();

        var getEventIdForList = function ($checkbox) {
            var eventId = $checkbox.attr('data-event-id');
            if (eventId) {
                return String(eventId);
            }
            return eventMap[String($checkbox.val())] || '';
        };

        var getSelectedEventIds = function () {
            if ($allEvents.prop('checked')) {
                return null;
            }
            var selected = [];
            $eventCheckboxes.each(function () {
                if (this.checked) {
                    selected.push(String(this.value));
                }
            });
            return selected;
        };

        var updateDeviceCheckinListVisibility = function () {
            var selectedEventIds = getSelectedEventIds();
            var showAll = selectedEventIds === null;
            var hasEventSelection = showAll || selectedEventIds.length > 0;
            var visibleCount = 0;

            $deviceForm.find('input[name="limit_checkin_lists"]').each(function () {
                var $checkbox = $(this);
                var eventId = getEventIdForList($checkbox);
                var $item = $checkbox.closest('li');
                if (!$item.length) {
                    $item = $checkbox.closest('label').parent('div');
                }
                var visible = hasEventSelection && (showAll || (eventId && selectedEventIds.indexOf(eventId) !== -1));

                $item.toggle(visible);
                if (visible) {
                    visibleCount += 1;
                } else if ($checkbox.prop('checked')) {
                    $checkbox.prop('checked', false);
                }
            });

            if (!$helpBlock.length) {
                return;
            }
            if (!hasEventSelection) {
                $helpBlock.text(gettext('Select one or more events above to see matching check-in lists.'));
            } else if (visibleCount === 0) {
                $helpBlock.text(gettext('No check-in lists exist for the selected events yet.'));
            } else {
                $helpBlock.text(defaultHelpText);
            }
        };

        updateDeviceCheckinListVisibility();
        $allEvents.on('change', updateDeviceCheckinListVisibility);
        $eventCheckboxes.on('change', updateDeviceCheckinListVisibility);
        $deviceForm.find('#id_security_profile').on('change', function () {
            window.setTimeout(updateDeviceCheckinListVisibility, 150);
        });
    }
};

$(function () {
    "use strict";

    $("body").removeClass("nojs");
    lightbox.init();

    $("[data-formset]").formset(
        {
            animateForms: true,
            reorderMode: 'animate'
        }
    );
    document.documentElement.dataset.formsetsInitialized = 'true';
    document.dispatchEvent(new CustomEvent('eventyay:formsets-initialized'));
    $("[data-formset]").on("formAdded", "div", function (event) {
        form_handlers($(event.target));
    });
    $(document).on("click", ".variations .variations-select-all", function (e) {
        $(this).parent().parent().find("input[type=checkbox]").prop("checked", true).change();
        e.stopPropagation();
        return false;
    });
    $(document).on("click", ".variations .variations-select-none", function (e) {
        $(this).parent().parent().find("input[type=checkbox]").prop("checked", false).change();
        e.stopPropagation();
        return false;
    });
    if ($(".items-on-quota").length) {
        $(".items-on-quota .panel").each(function () {
            var $panel = $(this);
            $panel.toggleClass("panel-success", $panel.find("input:checked").length > 0);
            $(this).find("input").change(function () {
                $panel.toggleClass("panel-success", $panel.find("input:checked").length > 0);
            });
        });
    }

    $(document).on("click", "#sumtoggle button", function () {
        $(".table-product-overview .sum-gross").toggle($(this).attr("data-target") === ".sum-gross");
        $(".table-product-overview .sum-net").toggle($(this).attr("data-target") === ".sum-net");
        $(".table-product-overview .count").toggle($(this).attr("data-target") === ".count");

        $("#sumtoggle").find("button").not($(this)).removeClass("active");
        $(this).addClass("active");
    });

    $('.collapsible').collapse();
    $("input[data-toggle=radiocollapse]").change(function () {
        safeSelector($(this).attr("data-parent")).find(".collapse.in").collapse('hide');
        safeSelector($(this).attr("data-target")).collapse('show');
    });
    $("div.collapsed").removeClass("collapsed").addClass("collapse");
    $(".has-error").each(function () {
        $(this).closest("div.panel-collapse").collapse("show");
    });

    $('[data-toggle="tooltip"]').tooltip();
    $('[data-toggle="tooltip_html"]').tooltip({
        'html': true
    });

    var url = document.location.toString();
    if (url.match('#')) {
        $('.nav-tabs a[href="#' + url.split('#')[1] + '"]').tab('show');
    }
    $('a[data-toggle="tab"]').on('click', function (e) {
        if (!$(this).closest(".tab-content").length) {
            // only append hash if not inside a .panel
            window.location.hash = this.hash;
        }
    });

    // Event wizard
    $("#event-slug-random-generate").click(function () {
        var url = $(this).attr("data-rng-url");
        $("#id_basics-slug").val("Generating...");
        $.getJSON(url, function (data) {
            $("#id_basics-slug").val(data.slug);
        });
    });

    form_handlers($("body"));

    $(".qrcode-canvas").each(function () {
        $(this).qrcode(
            {
                text: $.trim(safeSelector($(this).attr("data-qrdata")).html())
            }
        );
    });

    $(".propagated-settings-box button[data-action=unlink]").click(function (ev) {
        var $box = $(this).closest(".propagated-settings-box");
        $box.find(".propagated-settings-overlay").fadeOut();
        $box.find("input[name=_settings_ignore]").attr("name", "decouple");
        $box.find(".propagated-settings-form").removeClass("blurred");
        ev.preventDefault();
        return true;
    });

    // Tables with bulk selection, e.g. subevent list
    window.eventyayInitBatchSelection = function (root) {
        root = root || document;
        $(root).find("input[data-toggle-table]:not([data-batch-selection-init])").each(function (ev) {
            $(this).attr("data-batch-selection-init", "1");
            var $toggle = $(this);
        var $batchSelectActions = $(".batch-select-actions", this.form);
        var $actionButtons = $batchSelectActions.find("[data-batch-action]");
        if (!$actionButtons.length) {
            $actionButtons = $batchSelectActions.find("button");
        }
        var $countTargets = $batchSelectActions.find("[data-batch-count-label]");
        if (!$countTargets.length) {
            $countTargets = $actionButtons.filter("button");
        }
        var countLabels = $();
        $countTargets.each(function () {
            countLabels = countLabels.add($("<span></span>").appendTo(this));
        });
        var $table = $toggle.closest("table");
        var $selectAll = $table.find(".table-select-all");
        var $rows = $table.find("tbody tr").filter(function () {
            var firstCell = this.firstElementChild;
            return firstCell && firstCell.querySelector("input[type=checkbox][name]");
        });
        var $checkboxes = $rows.map(function () {
            return this.firstElementChild.querySelector("input[type=checkbox][name]");
        });
        var $selectionRows = $rows;
        var firstIndex, lastIndex, selectionChecked, onChangeSelectionHappened = false;
        var suppressRowClick = null;
        var updateSelection = function(a, b, checked) {
            if (a > b) {
                //[a, b] = [b, a];// ES6 not ready yet for pretix
                var tmp = a;
                a = b;
                b = tmp;
            }
            for (var i = a; i <= b; i++) {
                var checkbox = $selectionRows.get(i).firstElementChild.querySelector("input[type=checkbox][name]");
                if (!checkbox.hasAttribute("data-inital")) checkbox.setAttribute("data-inital", checkbox.checked);
                if (checked === undefined || checked === null) checkbox.checked = checkbox.getAttribute("data-inital") === "true";
                else checkbox.checked = checked;
            }
        };
        var onChangeSelection = function(ev) {
            onChangeSelectionHappened = true;

            var row = ev.target.closest("tr");
            var currentIndex = $selectionRows.index(row);
            if (currentIndex < 0) return;
            var dCurrent = currentIndex - firstIndex;
            var dLast = lastIndex - firstIndex;
            if (dCurrent*dLast < 0) {
                // direction of selection changed => reset all previously selected
                updateSelection(lastIndex, firstIndex);
            }
            else if (Math.abs(dCurrent) < Math.abs(dLast)) {
                // selection distance decreased => reset unselected
                updateSelection(currentIndex, lastIndex);
            }
            lastIndex = currentIndex;
            updateSelection(firstIndex, currentIndex, selectionChecked);

            ev.preventDefault();
        };
        $table.on("pointerdown", function(ev) {
            var row = ev.target.closest("tr");
            if (!row || !row.closest("tbody")) return;
            var firstCell = row.firstElementChild;
            var rowCheckbox = firstCell && firstCell.querySelector("input[type=checkbox][name]");
            if (!rowCheckbox || !firstCell.contains(ev.target)) return;
            suppressRowClick = row;
            selectionChecked = !rowCheckbox.checked;

            $selectionRows = $rows.filter(":visible");
            firstIndex = $selectionRows.index(row);
            lastIndex = firstIndex;

            ev.preventDefault();
            $selectionRows.on("pointerenter", onChangeSelection);

            $(document).one("pointerup", function(ev) {
                if (onChangeSelectionHappened) {
                    ev.preventDefault();
                    onChangeSelectionHappened = false;
                    $checkboxes.removeAttr("data-inital");

                    update();
                } else if (suppressRowClick) {
                    var checkbox = suppressRowClick.firstElementChild.querySelector("input[type=checkbox][name]");
                    if (checkbox) {
                        $(checkbox).prop("checked", selectionChecked).trigger("change");
                    } else {
                        update();
                    }
                    ev.preventDefault();
                    $(suppressRowClick).find("td:first-child").one("click", function(e) {
                        e.preventDefault();
                        e.stopImmediatePropagation();
                    });
                }
                suppressRowClick = null;
                $selectionRows.off("pointerenter", onChangeSelection);
                $selectionRows = $rows;
            });
        });

        var $form = $toggle.closest("form");
        var formEl = $form.get(0);
        var batchActionsEl = $batchSelectActions.get(0);
        var actionButtonEls = Array.from($actionButtons);
        var hasPerActionEligibility = actionButtonEls.some(function (btn) {
            return btn.hasAttribute("data-batch-eligibility-attr");
        });
        var update = function() {
            var checkboxEls = Array.from($checkboxes);
            var checkedEls = checkboxEls.filter(function (cb) { return cb.checked; });
            var nrOfChecked = checkedEls.length;
            var allChecked = nrOfChecked == checkboxEls.length;
            var $checked = $checkboxes.filter(":checked");
            var eligibilityMode = batchActionsEl ? batchActionsEl.hasAttribute("data-batch-disabled-reason-ineligible") : false;
            var actionHintEl = batchActionsEl ? batchActionsEl.querySelector("[data-batch-action-hint]") : null;
            var reasonNone = batchActionsEl ? (batchActionsEl.getAttribute("data-batch-disabled-reason-none") || "") : "";
            var reasonAllIneligible = batchActionsEl ? (batchActionsEl.getAttribute("data-batch-disabled-reason-ineligible") || "") : "";
            var reasonPartialSkip = batchActionsEl ? (batchActionsEl.getAttribute("data-batch-partial-skip-notice") || "") : "";
            var actionsDisabled = false;

            if (!nrOfChecked) countLabels.empty();
            else countLabels.text(" ("+nrOfChecked+")");

            if (!allChecked) $selectAll.find("input").prop("checked", false);

            if (hasPerActionEligibility) {
                var anyActionEnabled = false;
                var partialSkipMessages = [];
                actionButtonEls.forEach(function (btn) {
                    var attr = btn.getAttribute("data-batch-eligibility-attr") || "data-batch-eligible";
                    var btnEligible = checkedEls.filter(function (cb) {
                        return cb.getAttribute(attr) === "true";
                    }).length;
                    var btnDisabled = !nrOfChecked || btnEligible === 0;
                    btn.disabled = btnDisabled;
                    if (btnDisabled) {
                        var btnReason = !nrOfChecked
                            ? reasonNone
                            : (btn.getAttribute("data-batch-disabled-reason-ineligible") || reasonAllIneligible);
                        if (btnReason) btn.title = btnReason;
                        else btn.removeAttribute("title");
                    } else {
                        anyActionEnabled = true;
                        btn.removeAttribute("title");
                        var btnIneligible = nrOfChecked - btnEligible;
                        var btnPartialNotice = btn.getAttribute("data-batch-partial-skip-notice");
                        if (btnIneligible > 0 && btnPartialNotice) {
                            var formattedNotice = btnPartialNotice.replace("{count}", String(btnIneligible));
                            btn.title = formattedNotice;
                            if (partialSkipMessages.indexOf(formattedNotice) === -1) {
                                partialSkipMessages.push(formattedNotice);
                            }
                        }
                    }
                });
                actionsDisabled = !nrOfChecked || !anyActionEnabled;
                if (actionHintEl) {
                    if (!nrOfChecked) {
                        actionHintEl.textContent = "";
                        actionHintEl.hidden = true;
                    } else if (!anyActionEnabled) {
                        actionHintEl.textContent = reasonAllIneligible;
                        actionHintEl.hidden = false;
                    } else if (partialSkipMessages.length > 0) {
                        actionHintEl.textContent = partialSkipMessages.join(" ");
                        actionHintEl.hidden = false;
                    } else {
                        actionHintEl.textContent = "";
                        actionHintEl.hidden = true;
                    }
                }
            } else {
                var nrEligibleChecked = eligibilityMode ? $checked.filter('[data-batch-eligible="true"]').length : nrOfChecked;
                var nrIneligibleChecked = eligibilityMode ? (nrOfChecked - nrEligibleChecked) : 0;
                var disabledReason = "";

                if (!nrOfChecked) {
                    actionsDisabled = true;
                    disabledReason = reasonNone;
                } else if (nrEligibleChecked === 0) {
                    actionsDisabled = true;
                    disabledReason = reasonAllIneligible;
                }

                $actionButtons.prop("disabled", actionsDisabled);
                if (actionsDisabled && disabledReason) {
                    $actionButtons.attr("title", disabledReason);
                } else {
                    $actionButtons.removeAttr("title");
                }
                if (actionHintEl) {
                    if (!nrOfChecked) {
                        actionHintEl.textContent = "";
                        actionHintEl.hidden = true;
                    } else if (nrEligibleChecked === 0) {
                        actionHintEl.textContent = reasonAllIneligible;
                        actionHintEl.hidden = false;
                    } else if (nrIneligibleChecked > 0 && reasonPartialSkip) {
                        actionHintEl.textContent = reasonPartialSkip.replace("{count}", String(nrIneligibleChecked));
                        actionHintEl.hidden = false;
                    } else {
                        actionHintEl.textContent = "";
                        actionHintEl.hidden = true;
                    }
                }
            }

            $toggle.prop("checked", allChecked).prop("indeterminate", nrOfChecked > 0 && !allChecked);
            $selectAll.toggleClass("hidden", nrOfChecked !== checkboxEls.length).prop("hidden", nrOfChecked !== checkboxEls.length);
            $batchSelectActions.toggleClass("hidden", actionsDisabled);
        }

        var hasIneligibleGuard = batchActionsEl ? batchActionsEl.hasAttribute("data-batch-disabled-reason-ineligible") : false;
        if (formEl && (hasIneligibleGuard || hasPerActionEligibility) && !formEl.hasAttribute("data-batch-selection-submit-bound")) {
            formEl.setAttribute("data-batch-selection-submit-bound", "1");
            formEl.addEventListener("submit", function(ev) {
                var currentBatchActions = formEl.querySelector(".batch-select-actions");
                var checkedInputs = Array.from(formEl.querySelectorAll("tbody input[type=checkbox]")).filter(function (cb) {
                    return cb.checked;
                });
                var submitReasonNone = currentBatchActions ? (currentBatchActions.getAttribute("data-batch-disabled-reason-none") || "") : "";
                var currentHint = currentBatchActions ? currentBatchActions.querySelector("[data-batch-action-hint]") : null;
                var submitterEl = ev.submitter || null;
                var eligibilityAttr = (submitterEl && submitterEl.getAttribute("data-batch-eligibility-attr")) || "data-batch-eligible";
                var nrEligibleChecked = checkedInputs.filter(function (cb) {
                    return cb.getAttribute(eligibilityAttr) === "true";
                }).length;

                if (checkedInputs.length === 0) {
                    ev.preventDefault();
                    if (currentHint) {
                        currentHint.textContent = submitReasonNone;
                        currentHint.hidden = false;
                    }
                    return;
                }
                if (nrEligibleChecked === 0) {
                    var submitReasonIneligible =
                        (submitterEl && submitterEl.getAttribute("data-batch-disabled-reason-ineligible")) ||
                        (currentBatchActions && currentBatchActions.getAttribute("data-batch-disabled-reason-ineligible")) ||
                        "";
                    ev.preventDefault();
                    if (currentHint) {
                        currentHint.textContent = submitReasonIneligible;
                        currentHint.hidden = false;
                    }
                }
            });
        }

        $checkboxes.change(update);
        $toggle.change(function (ev) {
            this.indeterminate = false;
            $checkboxes.prop("checked", this.checked);
            update();
        });
        $selectAll.find("input").change(function(ev) {
            if (this.checked) countLabels.text(" ("+this.getAttribute("data-results-total")+")");
            else countLabels.text(" ("+$checkboxes.filter(":checked").length+")");
        })

        update();
        });
    };

    window.eventyayInitBatchSelection();

    // Items and categories
    $(".internal-name-wrapper").each(function () {
        if ($(this).find("input").val() === "") {
            var $fg = $(this).find(".form-group");
            $fg.hide();
            var $fgl = $("<div>").addClass("form-group").append(
                $("<div>").addClass("col-md-9 col-md-offset-3").append(
                    $("<div>").addClass("help-block").append(
                        $("<a>").attr("href", "#").text(
                            gettext("Use a different name internally")
                        ).click(function () {
                            $fg.slideDown();
                            $fgl.slideUp();
                            return false;
                        })
                    )
                )
            );
            $(this).append($fgl);
        }
    });

    $(document).on("click", "a[data-expandlogs], a[data-expandrefund], a[data-expandpayment]", function (e) {
        e.preventDefault();
        var $a = $(this);
        var id = $(this).attr("data-id");
        $a.find(".fa").removeClass("fa-eye").addClass("fa-cog fa-spin");
        var url = '/control/logdetail/';
        if ($a.is("[data-expandrefund]")) {
            url += 'refund/'
        } else if ($a.is("[data-expandpayment]")) {
            url += 'payment/'
        }
        $.getJSON(url + '?pk=' + id, function (data) {
            if ($a.parent().tagName === "p") {
                $("<pre>").text(JSON.stringify(data.data, null, 2)).insertAfter($a.parent());
            } else {
                $("<pre>").text(JSON.stringify(data.data, null, 2)).appendTo($a.parent());
            }
            $a.remove();
        }).fail(function () {
            $a.find(".fa").removeClass("fa-cog fa-spin").addClass("fa-eye");
            alert(gettext('Could not load log details.'));
        });
        return false;
    });

    $("button[data-toggle=qrcode]").click(function (e) {
        e.preventDefault();
        var $current = $(".qr-code-overlay[data-qrcode='" + $(this).attr("data-qrcode") + "']");
        if ($current.length) {
            $(".qr-code-overlay").attr("data-qrcode", "").slideUp(200);
            return false;
        }
        $(".qr-code-overlay").remove();
        var $div = $("<div>").addClass("qr-code-overlay").attr("data-qrcode", $(this).attr("data-qrcode"));
        $div.appendTo($("body"));
        var offset = $(this).offset();
        $div.css("top", offset.top + $(this).outerHeight() + 10).css("left", offset.left);
        var $child = $("<div>");
        $child.appendTo($div);
        $child.qrcode(
            {
                text: $(this).attr("data-qrcode"),
                correctLevel: 0,  // M
                width: 196,
                height: 196
            }
        );
        $div.append(gettext("Click to close"));
        $div.slideDown(200);
        $div.click(function (e) {
            $(".qr-code-overlay").attr("data-qrcode", "").slideUp(200);
        });
        return false;
    });

    // Voucher page specific delete selected toggle
    var $vouchersDeleteBtn = $('button[name="action"][value="delete"]');
    var $vouchersForm = $vouchersDeleteBtn.closest('form');
    // Only run this behavior on the voucher list (other pages also use .table-quotas + a delete button).
    if ($vouchersForm.length) {
        var updateVouchersDeleteBtn = function () {
            var $vouchersCheckboxes = $vouchersForm.find('input[name="voucher"], input[name="voucher_group"]');
            $vouchersDeleteBtn.toggleClass('hidden', $vouchersCheckboxes.filter(':checked').length === 0);
        };

        $vouchersForm.on('change', 'input[name="voucher"], input[name="voucher_group"], input[data-toggle-table]', function () {
            setTimeout(updateVouchersDeleteBtn, 50);
        });

        updateVouchersDeleteBtn();
    }

    $("#ajaxerr").on("click", ".ajaxerr-close", ajaxErrDialog.hide);
    moment.locale($("body").attr("data-datetimelocale"));
});

$(function () {
    var $forms = $('form[method=post]').filter(function () {
       return $(this).find("button:not([type=button]), input[type=submit]").length > 0;
    });
    $forms.areYouSure({'message': gettext('You have unsaved changes!')});

    // Date pickers, dropdowns, and section toggles still adjust fields after
    // the first snapshot. Take that settled state as the baseline unless the
    // organizer has already edited the form.
    var userEdited = false;
    $forms.on('input.unsavedBaseline change.unsavedBaseline', function (event) {
        if (event.originalEvent && event.originalEvent.isTrusted) {
            userEdited = true;
        }
    });
    window.setTimeout(function () {
        if (!userEdited) {
            $forms.trigger('reinitialize.areYouSure');
        }
    }, 0);

    // Move preview modal to body to avoid z-index and nesting issues
    if ($("#preview-modal").length) {
        $("#preview-modal").appendTo("body");
    }
});
