document.addEventListener('DOMContentLoaded', function() {
    document.getElementById('select-all-refund-methods')?.addEventListener('click', function () {
        document.querySelectorAll('input[name="refund_methods"]').forEach(function (input) {
            input.checked = true;
        });
    });
    const detailsElements = document.querySelectorAll('.provider-help-details');

    // Close on outside click
    document.addEventListener('click', function (e) {
        detailsElements.forEach(function (el) {
            if (el.hasAttribute('open') && !el.contains(e.target)) {
                el.removeAttribute('open');
            }
        });
    });

    // Accordion behavior: close others when one is opened
    detailsElements.forEach(function(el) {
        el.addEventListener('toggle', function(e) {
            if (el.open) {
                detailsElements.forEach(function(other) {
                    if (other !== el && other.open) {
                        other.removeAttribute('open');
                    }
                });
            }
        });
    });
});
