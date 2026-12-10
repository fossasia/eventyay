'use strict';

const LISTENER_FLAG = '__eventyayDismissAlertBound';

function gettext(msgid) {
    if (typeof django !== 'undefined' && typeof django.gettext === 'function') {
        return django.gettext(msgid);
    }
    return msgid;
}

export function createAlertCloseButton({ hide = false } = {}) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'close';
    button.setAttribute('aria-label', gettext('Close'));
    if (hide) {
        button.setAttribute('data-close-alert', 'hide');
    } else {
        button.setAttribute('data-dismiss', 'alert');
    }
    const icon = document.createElement('span');
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = '\u00d7';
    button.append(icon);
    return button;
}

export function ensureAlertCloseButton(alert, { hide = false } = {}) {
    const existing = alert.querySelector('[data-dismiss="alert"], [data-close-alert]');
    if (existing) {
        return existing;
    }
    const button = createAlertCloseButton({ hide });
    alert.prepend(button);
    return button;
}

export function setAlertMessageText(alert, message) {
    let text = alert.querySelector('[data-feedback-text]');
    if (!text) {
        text = document.createElement('span');
        text.className = 'flash-message-text';
        text.setAttribute('data-feedback-text', '');
        alert.append(text);
    }
    text.textContent = message;
    return text;
}

if (!globalThis[LISTENER_FLAG]) {
    globalThis[LISTENER_FLAG] = true;
    document.addEventListener('click', (event) => {
        const target = event.target;
        if (!(target instanceof Element)) {
            return;
        }
        const button = target.closest('[data-dismiss="alert"], [data-close-alert]');
        if (!button) {
            return;
        }
        const alert = button.closest('.alert');
        if (!alert || !alert.querySelector(':scope > .flash-message-text')) {
            return;
        }
        event.preventDefault();
        event.stopPropagation();
        if (button.getAttribute('data-close-alert') === 'hide') {
            alert.hidden = true;
            return;
        }
        alert.remove();
    }, true);
}
