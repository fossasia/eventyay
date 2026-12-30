/*global $, waitingDialog, gettext */
var async_task_id = null;
var async_task_timeout = null;
var async_task_check_url = null;
var async_task_old_url = null;
var async_task_is_download = false;
var async_task_is_print = false;
var async_task_is_long = false;
var async_task_restored = false;
var async_task_form = null;
var async_task_snapshot = null;
var async_task_saved_baseline = null;
var async_task_form_id = null;
var async_task_form_action = null;

function _snapshot_async_form(form) {
    "use strict";
    if (!form) {
        return null;
    }
    if (window.eventyayUnsavedChanges && typeof window.eventyayUnsavedChanges.snapshot === "function") {
        return window.eventyayUnsavedChanges.snapshot(form);
    }
    return null;
}

function _get_async_saved_baseline(form) {
    "use strict";
    if (!form) {
        return null;
    }
    if (window.eventyayUnsavedChanges && typeof window.eventyayUnsavedChanges.getBaseline === "function") {
        return window.eventyayUnsavedChanges.getBaseline(form);
    }
    return null;
}

function _clear_async_form_state() {
    "use strict";
    async_task_form = null;
    async_task_snapshot = null;
    async_task_saved_baseline = null;
    async_task_form_id = null;
    async_task_form_action = null;
}

function _find_replaced_async_form($container, formId, formAction) {
    "use strict";
    var forms = $container && typeof $container.find === "function" ? $container.find("form") : [];
    var candidates = [];
    for (var i = 0; i < forms.length; i += 1) {
        candidates.push(forms[i]);
    }
    if (!candidates.length && typeof document !== "undefined" && typeof document.querySelectorAll === "function") {
        candidates = Array.prototype.slice.call(document.querySelectorAll("form"));
    }
    if (formId) {
        for (var j = 0; j < candidates.length; j += 1) {
            if (candidates[j].id === formId) {
                return candidates[j];
            }
        }
    }
    if (formAction) {
        for (var k = 0; k < candidates.length; k += 1) {
            if (candidates[k].getAttribute && candidates[k].getAttribute("action") === formAction) {
                return candidates[k];
            }
        }
    }
    for (var m = 0; m < candidates.length; m += 1) {
        if (candidates[m].hasAttribute && candidates[m].hasAttribute("data-asynctask")) {
            return candidates[m];
        }
    }
    return candidates[0] || null;
}

function _restore_async_validation_baseline($container, formId, formAction, savedBaseline) {
    "use strict";
    var api = window.eventyayUnsavedChanges;
    if (!savedBaseline || !api || typeof api.resetBaseline !== "function") {
        return;
    }
    var newForm = _find_replaced_async_form($container, formId, formAction);
    if (!newForm) {
        return;
    }
    var restored = savedBaseline.map(function (entry) {
        return entry.slice();
    });
    if (typeof api.snapshot === "function") {
        var liveSnap = api.snapshot(newForm) || [];
        var liveCsrf = null;
        for (var i = 0; i < liveSnap.length; i += 1) {
            if (typeof liveSnap[i][0] === "string" && liveSnap[i][0].endsWith(":csrfmiddlewaretoken")) {
                liveCsrf = liveSnap[i][1];
                break;
            }
        }
        if (liveCsrf !== null) {
            for (var j = 0; j < restored.length; j += 1) {
                if (typeof restored[j][0] === "string" && restored[j][0].endsWith(":csrfmiddlewaretoken")) {
                    restored[j][1] = liveCsrf;
                    break;
                }
            }
        }
    }
    api.resetBaseline(newForm, restored);
}

function _mark_async_form_clean(form, submittedSnapshot) {
    "use strict";
    if (!form) {
        return;
    }
    if (window.eventyayUnsavedChanges && typeof window.eventyayUnsavedChanges.resetBaseline === "function" && submittedSnapshot) {
        window.eventyayUnsavedChanges.resetBaseline(form, submittedSnapshot);
        return;
    }
    if (window.eventyayUnsavedChanges && typeof window.eventyayUnsavedChanges.markClean === "function") {
        window.eventyayUnsavedChanges.markClean(form);
    } else {
        window.__eventyayUnsavedChangesQueue = window.__eventyayUnsavedChangesQueue || [];
        window.__eventyayUnsavedChangesQueue.push({ type: "markClean", target: form });
    }
}

function _restore_async_old_url_once() {
    "use strict";
    if (async_task_restored) {
        return;
    }
    if (async_task_old_url && location.href.indexOf("async_id") !== -1) {
        try {
            history.replaceState({}, "pretix", async_task_old_url);
        } catch (e) {
            // Log failures to manipulate history for diagnostics (CSP, private mode, etc.)
            try {
                console.debug('async_task: failed to restore history URL', e);
            } catch (_) {
                // ignore if console is unavailable
            }
        }
        async_task_restored = true;
    }
}

function _redirect_with_unsaved_guard(url, submittedForm) {
    "use strict";
    var api = window.eventyayUnsavedChanges;
    if (api && typeof api.redirectIfAllowed === "function") {
        api.redirectIfAllowed(url, submittedForm);
        return;
    }
    if (
        api &&
        typeof api.hasOtherDirty === "function" &&
        typeof api.confirmLeave === "function" &&
        api.hasOtherDirty(submittedForm)
    ) {
        api.confirmLeave().then(function (leave) {
            if (leave) {
                location.href = url;
            }
        });
        return;
    }
    location.href = url;
}

function _download_needs_guard(submittedForm) {
    "use strict";
    var api = window.eventyayUnsavedChanges;
    if (!api) {
        return false;
    }
    if (submittedForm && typeof api.isDirty === "function" && api.isDirty(submittedForm)) {
        return true;
    }
    return typeof api.hasOtherDirty === "function" && api.hasOtherDirty(submittedForm);
}

function _start_async_download(url, submittedForm) {
    "use strict";
    if (!_download_needs_guard(submittedForm)) {
        location.href = url;
        return;
    }
    // Trigger attachment downloads via a hidden iframe when another form has unsaved edits
    // so downloads keep working without navigating away or triggering a leave confirmation.
    var iframe = document.getElementById("async-download-iframe");
    if (!iframe) {
        iframe = document.createElement("iframe");
        iframe.id = "async-download-iframe";
        iframe.style.visibility = "hidden";
        iframe.style.position = "absolute";
        iframe.style.width = "1px";
        iframe.style.height = "1px";
        iframe.style.left = "-9999px";
        document.body.appendChild(iframe);
    }
    iframe.onload = function () {
        try {
            var doc = iframe.contentDocument;
            var contentType = doc && doc.contentType ? String(doc.contentType).toLowerCase() : "";
            if (doc && (!contentType || contentType.indexOf("html") !== -1) && doc.body && doc.body.childNodes.length > 0) {
                _redirect_with_unsaved_guard(url, submittedForm);
            }
        } catch (e) {
            _redirect_with_unsaved_guard(url, submittedForm);
        }
    };
    iframe.src = url;
}

function async_task_check() {
    "use strict";
    $.ajax(
        {
            'type': 'GET',
            'url': async_task_check_url,
            'success': async_task_check_callback,
            'error': async_task_check_error,
            'context': this,
            'dataType': 'json'
        }
    );
}

function async_task_check_callback(data, jqXHR, status) {
    "use strict";
    if (data.ready && data.redirect) {
        waitingDialog.hide();
        ajaxErrDialog.hide();
        var submittedForm = async_task_form;
        var submittedSnapshot = async_task_snapshot;
        if (data.success !== false) {
            _mark_async_form_clean(submittedForm, submittedSnapshot);
        }
        async_task_form = null;
        async_task_snapshot = null;
        if (async_task_is_download && data.success) {
            _restore_async_old_url_once();
        }
        if (async_task_is_print && data.success) {
            _restore_async_old_url_once();
            var $iframe = $("#print-iframe");
            if ($iframe.length === 0) {
                $iframe = $('<iframe id="print-iframe" style="visibility:hidden; position:absolute; width:1px; height:1px; left:-9999px;"></iframe>');
                $("body").append($iframe);
            }
            $iframe.off("load").on("load", function() {
                try {
                    this.contentWindow.print();
                } catch(e) {
                    console.log("Could not auto-print: ", e);
                }
            });
            $iframe.attr("src", data.redirect);
            return;
        }
        if (async_task_is_download && data.success) {
            _start_async_download(data.redirect, submittedForm);
        } else {
            _redirect_with_unsaved_guard(data.redirect, data.success === false ? null : submittedForm);
        }
        return;
    } else if (typeof data.percentage === "number") {
        $("#loadingmodal .progress").show();
        $("#loadingmodal .progress .progress-bar").css("width", data.percentage + "%");
    }
    async_task_timeout = window.setTimeout(async_task_check, 250);

    if (async_task_is_long) {
        if (data.started) {
            $("#loadingmodal p.status").text(gettext(
                'Your request is currently being processed. Depending on the size of your event, this might take up to ' +
                'a few minutes.'
            ));
        } else {
            $("#loadingmodal p.status").text(gettext(
                'Your request has been queued on the server and will soon be ' +
                'processed.'
            ));
        }
    } else {
        $("#loadingmodal p.status").text(gettext(
            'Your request arrived on the server but we still wait for it to be ' +
            'processed. If this takes longer than two minutes, please contact us or go ' +
            'back in your browser and try again.'
        ));
    }
}

function async_task_check_error(jqXHR, textStatus, errorThrown) {
    "use strict";
    var respdom = $(jqXHR.responseText);
    var c = respdom.filter('.container');
    if (respdom.filter('form') && (respdom.filter('.has-error') || respdom.filter('.alert-danger'))) {
        // This is a failed form validation, let's just use it
        var savedBaseline = async_task_saved_baseline;
        var formId = async_task_form_id;
        var formAction = async_task_form_action;
        _clear_async_form_state();
        $("body").data('ajaxing', false);
        waitingDialog.hide();
        $("body").html(jqXHR.responseText.substring(
            jqXHR.responseText.indexOf("<body"),
            jqXHR.responseText.indexOf("</body")
        ));
        form_handlers($("body"));
        setup_collapsible_details($("body"));
        _restore_async_validation_baseline($("body"), formId, formAction, savedBaseline);
    } else if (c.length > 0) {
        // This is some kind of 500/404/403 page, show it in an overlay
        _clear_async_form_state();
        $("body").data('ajaxing', false);
        waitingDialog.hide();
        _restore_async_old_url_once();
        ajaxErrDialog.show(c.first().html());
    } else {
        if (jqXHR.status >= 400 && jqXHR.status < 500) {
            _clear_async_form_state();
            $("body").data('ajaxing', false);
            waitingDialog.hide();
            alert(gettext('An error of type {code} occurred.').replace(/\{code\}/, jqXHR.status));
        } else {
            // 500 can be an application error or overload in some cases :(
            $("#loadingmodal p.status").text(gettext('We currently cannot reach the server, but we keep trying.' +
                                              ' Last error code: {code}').replace(/\{code\}/, jqXHR.status));
            async_task_timeout = window.setTimeout(async_task_check, 5000);
        }
    }
}

function async_task_callback(data, jqXHR, status) {
    "use strict";
    $("body").data('ajaxing', false);
    ajaxErrDialog.hide();
    if (data.redirect) {
        waitingDialog.hide();
        var submittedForm = async_task_form || this;
        var submittedSnapshot = async_task_snapshot;
        if (data.success !== false) {
            _mark_async_form_clean(submittedForm, submittedSnapshot);
        }
        _clear_async_form_state();
        if (async_task_is_download && data.success) {
            _restore_async_old_url_once();
        }
        // If we pushed a waiting state earlier, restore the original
        // URL before navigating to the redirect target so the browser's
        // back/forward history behaves as expected.
        if (location.href.indexOf("async_id") !== -1) {
            history.replaceState({}, "pretix", async_task_old_url);
        }
        if (async_task_is_print && data.success) {
            var $iframe = $("#print-iframe");
            if ($iframe.length === 0) {
                $iframe = $('<iframe id="print-iframe" style="visibility:hidden; position:absolute; width:1px; height:1px; left:-9999px;"></iframe>');
                $("body").append($iframe);
            }
            $iframe.off("load").on("load", function() {
                try {
                    this.contentWindow.print();
                } catch(e) {
                    console.log("Could not auto-print: ", e);
                }
            });
            $iframe.attr("src", data.redirect);
            return;
        }
        if (async_task_is_download && data.success) {
            _start_async_download(data.redirect, submittedForm);
        } else {
            _redirect_with_unsaved_guard(data.redirect, data.success === false ? null : submittedForm);
        }
        return;
    }
    async_task_id = data.async_id;
    async_task_check_url = data.check_url;
    async_task_timeout = window.setTimeout(async_task_check, 100);

    if (async_task_is_long) {
        if (data.started) {
            $("#loadingmodal p.status").text(gettext(
                'Your request is currently being processed. Depending on the size of your event, this might take up to ' +
                'a few minutes.'
            ));
        } else {
            $("#loadingmodal p.status").text(gettext(
                'Your request has been queued on the server and will soon be ' +
                'processed.'
            ));
        }
    } else {
        $("#loadingmodal p.status").text(gettext(
            'Your request arrived on the server but we still wait for it to be ' +
            'processed. If this takes longer than two minutes, please contact us or go ' +
            'back in your browser and try again.'
        ));
    }
    if (location.href.indexOf("async_id") === -1) {
        history.pushState({}, "Waiting", async_task_check_url.replace(/ajax=1/, ''));
    }
}

function async_task_error(jqXHR, textStatus, errorThrown) {
    "use strict";
    var savedBaseline = async_task_saved_baseline;
    var formId = async_task_form_id;
    var formAction = async_task_form_action;
    _clear_async_form_state();
    $("body").data('ajaxing', false);
    if (textStatus === "timeout") {
        alert(gettext("The request took too long. Please try again."));
        waitingDialog.hide();
    } else if (jqXHR.responseText.indexOf('<html') > 0) {
        var respdom = $(jqXHR.responseText);
        var c = respdom.filter('.container');
        if (respdom.filter('form') && (respdom.filter('.has-error') || respdom.filter('.alert-danger'))) {
            // This is a failed form validation, let's just use it
            waitingDialog.hide();

            if (respdom.filter('#page-wrapper') && $('#page-wrapper').length) {
                $("#page-wrapper").html(respdom.find("#page-wrapper").html());
                form_handlers($("#page-wrapper"));
                setup_collapsible_details($("#page-wrapper"));
                _restore_async_validation_baseline($("#page-wrapper"), formId, formAction, savedBaseline);
            } else {
                $("body").html(jqXHR.responseText.substring(
                    jqXHR.responseText.indexOf("<body"),
                    jqXHR.responseText.indexOf("</body")
                ));
                form_handlers($("body"));
                setup_collapsible_details($("body"));
                _restore_async_validation_baseline($("body"), formId, formAction, savedBaseline);
            }

        } else if (c.length > 0) {
            waitingDialog.hide();
            ajaxErrDialog.show(c.first().html());
        } else {
            waitingDialog.hide();
            alert(gettext('An error of type {code} occurred.').replace(/\{code\}/, jqXHR.status));
        }
    } else {
        if (jqXHR.status >= 400 && jqXHR.status < 500) {
            waitingDialog.hide();
            alert(gettext('An error of type {code} occurred.').replace(/\{code\}/, jqXHR.status));
        } else {
            waitingDialog.hide();
            alert(gettext('We currently cannot reach the server. Please try again. ' +
                          'Error code: {code}').replace(/\{code\}/, jqXHR.status));
        }
    }
}

$(function () {
    "use strict";
    $("body").on('submit', 'form[data-asynctask]', function (e) {
        e.preventDefault();
        var $form = $(this);
        if ($("body").data('ajaxing')) {
            return;
        }
        async_task_id = null;
        async_task_form = this;
        async_task_snapshot = _snapshot_async_form(this);
        async_task_saved_baseline = _get_async_saved_baseline(this);
        async_task_form_id = this.id || null;
        async_task_form_action = this.getAttribute ? this.getAttribute('action') : null;
        async_task_is_download = $form.is("[data-asynctask-download]");
        async_task_is_print = $form.is("[data-asynctask-print]");
        async_task_is_long = $form.is("[data-asynctask-long]");
        async_task_old_url = location.href;
        $("body").data('ajaxing', true);
        ajaxErrDialog.hide();
        // Clear only validation errors rendered by the shared form error partials.
        var $validationAlerts = $form.find(".alert-danger[data-validation-error='true']");
        $validationAlerts.fadeOut('fast', function () {
            $(this).remove();
        });
        if ($form.is("[data-asynctask-headline]")) {
            waitingDialog.show($form.attr("data-asynctask-headline"));
        } else {
            waitingDialog.show(gettext('We are processing your request …'));
        }
        if ($form.is("[data-asynctask-text]")) {
            $("#loadingmodal p.text").text($form.attr("data-asynctask-text")).show();
        } else {
            $("#loadingmodal p.text").hide();
        }
        $("#loadingmodal p.status").text(gettext(
            'We are currently sending your request to the server. If this takes longer ' +
            'than one minute, please check your internet connection and then reload ' +
            'this page and try again.'
        ));

        $.ajax(
            {
                'type': 'POST',
                'url': $form.attr('action'),
                'data': $form.serialize() + '&ajax=1',
                'success': async_task_callback,
                'error': async_task_error,
                'context': this,
                'dataType': 'json',
                'timeout': 60000,
            }
        );
    });
});

var waitingDialog = {
    show: function (message) {
        "use strict";
        const headline = document.querySelector("#loadingmodal h3");
        if (headline) headline.textContent = message;
        $("#loadingmodal .progress").hide();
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
        $("#ajaxerr").html("");
    }
};
