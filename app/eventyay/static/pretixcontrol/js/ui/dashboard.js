/*global $,gettext*/

$(function () {
    if ($("div[data-lazy-id]").length == 0) {
        return;
    }
    const params = new URLSearchParams();
    const subevent = document.querySelector("select[name='subevent']")?.value;
    if (subevent) {
        params.set("subevent", subevent);
    }
    if (document.querySelector(".tickets-dashboard")) {
        params.set("dashboard", "tickets");
    }
    const query = params.toString();
    $.getJSON("widgets.json" + (query ? "?" + query : ""), function (data) {
        $.each(data.widgets, function (k, v) {
            $("[data-lazy-id=" + v.lazy + "]").removeClass("widget-lazy-loading");
            $("[data-lazy-id=" + v.lazy + "] .widget").html(v.content);
        });
        if (typeof window.setupModals === "function") {
            window.setupModals();
        }
    });
});
