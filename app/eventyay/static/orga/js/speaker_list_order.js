/*
 * Info button for the custom speaker order on the organizer speaker list.
 * The tooltip opens on hover and keyboard focus through CSS. A tap or click
 * toggles it so it also works on touch devices; Escape or leaving hides it.
 * Listeners are delegated because the table is replaced by the AJAX filters.
 */
(() => {
    const SELECTOR = '.speaker-order-help';

    const setOpen = (button, open) => {
        button.removeAttribute('data-dismissed');
        if (open) {
            button.setAttribute('data-visibility', 'always');
        } else {
            button.removeAttribute('data-visibility');
        }
    };

    const closeAll = (except) => {
        document.querySelectorAll(`${SELECTOR}[data-visibility="always"]`).forEach((button) => {
            if (button !== except) setOpen(button, false);
        });
    };

    document.addEventListener('click', (event) => {
        const button = event.target.closest(SELECTOR);
        closeAll(button);
        if (!button) return;
        event.preventDefault();
        const open = button.getAttribute('data-visibility') !== 'always';
        setOpen(button, open);
        // A second tap closes it even while the button keeps focus.
        if (!open) button.setAttribute('data-dismissed', '');
    });

    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        closeAll(null);
        const focused = document.activeElement && document.activeElement.closest(SELECTOR);
        // Hide the tooltip shown by keyboard focus without moving the focus.
        if (focused) focused.setAttribute('data-dismissed', '');
    });

    document.addEventListener('focusout', (event) => {
        const button = event.target.closest && event.target.closest(SELECTOR);
        if (button) setOpen(button, false);
    });
})();
