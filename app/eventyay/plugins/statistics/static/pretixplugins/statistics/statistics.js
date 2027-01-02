/*globals $, Morris, gettext, django*/
function gettext(msgid) {
    if (typeof django !== 'undefined' && typeof django.gettext !== 'undefined') {
        return django.gettext(msgid);
    }
    return msgid;
}
$(function () {
    $(".chart").css("height", "250px");
    // The charts are drawn for the screen width. While printing, a viewBox lets the print
    // stylesheet scale them down to the page width instead of cutting them off.
    window.addEventListener("beforeprint", function () {
        document.querySelectorAll(".chart svg").forEach(function (svg) {
            svg.setAttribute("viewBox", "0 0 " + svg.getAttribute("width") + " " + svg.getAttribute("height"));
        });
    });
    window.addEventListener("afterprint", function () {
        document.querySelectorAll(".chart svg").forEach(function (svg) {
            svg.removeAttribute("viewBox");
        });
    });
    new Morris.Area({
        element: 'obd_chart',
        data: JSON.parse($("#obd-data").html()),
        xkey: 'date',
        ykeys: ['ordered', 'paid', 'pending'],
        labels: [gettext('Placed orders'), gettext('Paid orders'), gettext('Pending orders')],
        lineColors: ['#2185d0', '#50a167', '#93600b'],
        smooth: false,
        resize: true,
        fillOpacity: 0.3,
        behaveLikeLine: true
    });
    new Morris.Area({
        element: 'rev_chart',
        data: JSON.parse($("#rev-data").html()),
        xkey: 'date',
        ykeys: ['revenue'],
        labels: [gettext('Total revenue')],
        smooth: false,
        resize: true,
        lineColors: ['#2185d0'],
        fillOpacity: 0.3,
        preUnits: $.trim($("#currency").html()) + ' '
    });
    new Morris.Bar({
        element: 'obp_chart',
        data: JSON.parse($("#obp-data").html()),
        xkey: 'item_short',
        ykeys: ['ordered', 'paid', 'pending'],
        labels: [gettext('Placed orders'), gettext('Paid orders'), gettext('Pending orders')],
        barColors: ['#2185d0', '#50a167', '#93600b'],
        hoverCallback: function (index, options, content, row) {
            console.log(content);
            var $c = $("<div>" + content + "</div>");
            var $label = $c.find(".morris-hover-row-label");
            $label.text(row.item);
            var newc = $label.get(0).outerHTML;
            $c.find('.morris-hover-point').each(function (i, r) {
                if ($.trim($(r).text().split("\n")[2]) !== "0") {
                    newc += r.outerHTML;
                }
            });
            return newc;
        },
        resize: true,
        xLabelAngle: 30
    });
});
