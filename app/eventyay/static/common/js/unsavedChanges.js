/**
 * Centralized application-level unsaved-changes protection for Eventyay.
 *
 * Design notes:
 * - Native `beforeunload` / `onbeforeunload` confirmation prompts ("Leave site?")
 *   are intentionally omitted across Eventyay because they interrupt normal
 *   workflows such as saving forms, saving team permissions, and triggering
 *   in-page async downloads/exports (for example, anonymization ZIP exports).
 * - Removing browser-level `beforeunload` dialogs means accidental tab closure
 *   or browser refresh is not blocked by a native prompt. Substantial multi-step
 *   user-input workflows rely on autosave / draft recovery (such as
 *   `cfp/js/formAutoSave.js` and `common/js/slides_input.js`) and server-side
 *   validation re-rendering, while in-page link navigation away from dirty
 *   persistent forms or editors is guarded by this application-level `<dialog>`.
 * - Search/filter forms, export/download forms, async task forms, bulk row
 *   selection forms, and non-user setup changes are excluded from dirty checks.
 */

if (typeof document !== 'undefined' && typeof window !== 'undefined' && !window.eventyayUnsavedChanges) {

    const EXCLUDED_FORM_SELECTOR = [
        '[data-asynctask]',
        '[data-asynctask-download]',
        '[data-asynctask-print]',
        '[data-import-task]',
        '[data-no-unsaved-warning]',
        '[data-confirm]',
        '.filter-form',
        '.advanced-filter-search-form',
        '.advanced-filter-post-form',
        '.feedback-bulk-form',
        '#auth-form',
    ].join(',');

    const EXCLUDED_FIELD_TYPES = new Set([
        'hidden',
        'submit',
        'button',
        'reset',
        'image',
        'search',
    ]);

    const NON_EDIT_KEYS = new Set([
        'Tab',
        'Shift',
        'Control',
        'Alt',
        'Meta',
        'Escape',
        'CapsLock',
        'ArrowUp',
        'ArrowDown',
        'ArrowLeft',
        'ArrowRight',
        'Home',
        'End',
        'PageUp',
        'PageDown',
    ]);

    const baselines = new WeakMap();
    const userInteractedForms = new WeakSet();
    const suppressedForms = new WeakSet();
    const customProviders = new Map();
    let activeConfirmPromise = null;

    const translate = (msgid) => {
        if (typeof window.gettext === 'function') {
            return window.gettext(msgid);
        }
        if (window.django && typeof window.django.gettext === 'function') {
            return window.django.gettext(msgid);
        }
        return msgid;
    };

    const isTrackableField = (field) => {
        if (!field || !field.tagName) {
            return false;
        }
        const tag = field.tagName.toLowerCase();
        if (tag !== 'input' && tag !== 'select' && tag !== 'textarea') {
            return false;
        }
        const name = field.getAttribute('name');
        if (!name) {
            return false;
        }
        const type = (field.getAttribute('type') || '').toLowerCase();
        if (tag === 'input' && EXCLUDED_FIELD_TYPES.has(type)) {
            return false;
        }
        if (
            field.classList?.contains('ays-ignore') ||
            field.classList?.contains('aysIgnore') ||
            field.hasAttribute('data-ays-ignore') ||
            field.hasAttribute('data-unsaved-ignore') ||
            field.hasAttribute('data-select-all') ||
            field.hasAttribute('data-toggle-table') ||
            field.getAttribute('role') === 'tab'
        ) {
            return false;
        }
        return true;
    };

    const getTrackableFields = (form) => {
        if (!form || !form.querySelectorAll) {
            return [];
        }
        return Array.from(form.querySelectorAll('input, select, textarea')).filter(isTrackableField);
    };

    const isExportOrSelectionForm = (form) => {
        if (form.closest?.('[data-export-panel], #unified-export')) {
            return true;
        }
        if (form.querySelector?.('input[type="hidden"][name="action"][value="export"]')) {
            return true;
        }
        if (
            form.querySelector?.(
                '.batch-select-actions, .batch-select-actions-feedback, [data-toggle-table]'
            )
        ) {
            return true;
        }
        return false;
    };

    const hasSubmitControl = (form) => {
        if (!form || !form.querySelector) {
            return false;
        }
        return Boolean(
            form.querySelector('button:not([type="button"]):not([type="reset"]), input[type="submit"]')
        );
    };

    const isTrackableForm = (form) => {
        if (!form || form.tagName !== 'FORM') {
            return false;
        }
        const method = (form.getAttribute('method') || 'get').trim().toLowerCase();
        if (method !== 'post') {
            return false;
        }
        if (form.matches?.(EXCLUDED_FORM_SELECTOR)) {
            return false;
        }
        if (isExportOrSelectionForm(form)) {
            return false;
        }
        if (!hasSubmitControl(form)) {
            return false;
        }
        return getTrackableFields(form).length > 0;
    };

    const getFieldValue = (field) => {
        // Post-interaction disabling/enabling changes what gets submitted.
        // Setup-time disabling before user interaction is absorbed into the baseline.
        if (field.disabled) {
            return '__disabled__';
        }
        const tag = field.tagName.toLowerCase();
        const type = (field.getAttribute('type') || '').toLowerCase();
        if (tag === 'input' && (type === 'checkbox' || type === 'radio')) {
            return field.checked ? '1' : '0';
        }
        if (tag === 'select' && field.multiple) {
            return JSON.stringify(
                Array.from(field.options || [])
                    .filter((opt) => opt.selected)
                    .map((opt) => opt.value)
            );
        }
        if (tag === 'input' && type === 'file') {
            if (field.files && field.files.length > 0) {
                return Array.from(field.files)
                    .map((file) => `${file.name}:${file.size}:${file.lastModified}`)
                    .join('|');
            }
            return field.value || '';
        }
        return String(field.value ?? '');
    };

    const snapshotForm = (form) =>
        getTrackableFields(form).map((field) => ({
            element: field,
            value: getFieldValue(field),
        }));

    const captureBaseline = (form) => {
        if (!isTrackableForm(form)) {
            return;
        }
        baselines.set(form, snapshotForm(form));
    };

    const captureAllBaselines = (root = document) => {
        if (!root || !root.querySelectorAll) {
            return;
        }
        root.querySelectorAll('form').forEach((form) => {
            if (!userInteractedForms.has(form)) {
                captureBaseline(form);
            }
        });
    };

    const isFormDirty = (form) => {
        if (!form || suppressedForms.has(form) || !userInteractedForms.has(form)) {
            return false;
        }
        if (!isTrackableForm(form)) {
            return false;
        }
        const baseline = baselines.get(form);
        if (!baseline) {
            return false;
        }
        const currentFields = getTrackableFields(form);
        if (currentFields.length !== baseline.length) {
            return true;
        }
        for (let i = 0; i < currentFields.length; i++) {
            if (
                currentFields[i] !== baseline[i].element ||
                getFieldValue(currentFields[i]) !== baseline[i].value
            ) {
                return true;
            }
        }
        return false;
    };

    const resolveTargetForm = (target) => {
        if (!target || typeof target.closest !== 'function') {
            return null;
        }
        if (target.form && target.form.tagName === 'FORM') {
            return target.form;
        }
        const label = target.closest('label[for]');
        if (label) {
            const controlId = label.getAttribute('for');
            const control = controlId ? document.getElementById(controlId) : null;
            if (control && control.form && control.form.tagName === 'FORM') {
                return control.form;
            }
        }
        return target.closest('form');
    };

    const isUiToggleOnly = (target) => {
        if (!target || typeof target.closest !== 'function') {
            return false;
        }
        if (
            target.closest(
                '[data-toggle="collapse"], [data-toggle="tab"], [data-bs-toggle], [role="tab"], [data-dialog-target]'
            )
        ) {
            return true;
        }
        const button = target.closest('button, input[type="submit"], input[type="reset"]');
        if (button) {
            const type = (button.getAttribute('type') || '').toLowerCase();
            if (type === 'submit' || type === 'reset' || (button.tagName === 'BUTTON' && !type)) {
                return true;
            }
        }
        return false;
    };

    const ensureBaselineAndTrack = (form) => {
        if (!form || !isTrackableForm(form)) {
            return;
        }
        if (!userInteractedForms.has(form)) {
            captureBaseline(form);
            userInteractedForms.add(form);
        }
        suppressedForms.delete(form);
    };

    const getUnsavedWarning = () => {
        for (const provider of customProviders.values()) {
            try {
                if (provider.isDirty()) {
                    return (
                        provider.message ||
                        translate('You have unsaved changes that will be lost if you leave this page.')
                    );
                }
            } catch (err) {
                console.warn('eventyayUnsavedChanges: dirty-state provider failed', err);
            }
        }

        const forms = document.querySelectorAll('form');
        for (let i = 0; i < forms.length; i++) {
            if (isFormDirty(forms[i])) {
                return translate('You have unsaved changes that will be lost if you leave this page.');
            }
        }
        return null;
    };

    const clearForm = (form) => {
        if (!form) {
            return;
        }
        suppressedForms.add(form);
        userInteractedForms.delete(form);
        captureBaseline(form);
    };

    const clearAll = () => {
        document.querySelectorAll('form').forEach((form) => {
            suppressedForms.add(form);
            userInteractedForms.delete(form);
        });
        for (const provider of customProviders.values()) {
            if (typeof provider.onClear === 'function') {
                try {
                    provider.onClear();
                } catch (err) {
                    console.warn('eventyayUnsavedChanges: failed to clear provider state', err);
                }
            }
        }
    };

    const ensureFallbackDialog = () => {
        const DIALOG_ID = 'eventyay-unsaved-confirm-dialog';
        let dialog = document.getElementById(DIALOG_ID);
        if (dialog) {
            return dialog;
        }

        if (!document.getElementById('eventyay-unsaved-confirm-styles') && document.head) {
            const style = document.createElement('style');
            style.id = 'eventyay-unsaved-confirm-styles';
            style.textContent = [
                `#${DIALOG_ID} {`,
                '  border: none;',
                '  border-radius: 8px;',
                '  box-shadow: 0 20px 40px rgba(0, 0, 0, 0.22);',
                '  padding: 22px 24px 20px;',
                '  width: 440px;',
                '  max-width: 92vw;',
                '  background: #fff;',
                '  color: #212529;',
                '}',
                `#${DIALOG_ID}::backdrop { background: rgba(0, 0, 0, 0.45); }`,
                `#${DIALOG_ID} .eventyay-unsaved-title { margin: 0 0 12px; font-size: 18px; font-weight: 700; }`,
                `#${DIALOG_ID} .eventyay-unsaved-message { margin: 0 0 20px; font-size: 14px; line-height: 1.5; }`,
                `#${DIALOG_ID} .eventyay-unsaved-actions { display: flex; justify-content: flex-end; gap: 8px; }`,
            ].join('\n');
            document.head.appendChild(style);
        }

        dialog = document.createElement('dialog');
        dialog.id = DIALOG_ID;
        dialog.className = 'pretix-confirm-dialog orga-confirm-dialog';
        dialog.setAttribute('aria-labelledby', `${DIALOG_ID}-title`);
        dialog.setAttribute('aria-describedby', `${DIALOG_ID}-message`);

        const content = document.createElement('div');
        content.className = 'pretix-confirm-dialog__content';

        const title = document.createElement('h4');
        title.id = `${DIALOG_ID}-title`;
        title.className = 'pretix-confirm-dialog__title orga-confirm-dialog-title eventyay-unsaved-title';

        const msg = document.createElement('p');
        msg.id = `${DIALOG_ID}-message`;
        msg.className = 'pretix-confirm-dialog__message orga-confirm-dialog-message eventyay-unsaved-message';

        const actions = document.createElement('div');
        actions.className = 'pretix-confirm-dialog__actions orga-confirm-dialog-actions eventyay-unsaved-actions';

        const cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.id = `${DIALOG_ID}-cancel`;
        cancelBtn.className = 'btn btn-default btn-secondary';

        const confirmBtn = document.createElement('button');
        confirmBtn.type = 'button';
        confirmBtn.id = `${DIALOG_ID}-confirm`;
        confirmBtn.className = 'btn btn-danger';

        actions.appendChild(cancelBtn);
        actions.appendChild(confirmBtn);
        content.appendChild(title);
        content.appendChild(msg);
        content.appendChild(actions);
        dialog.appendChild(content);

        (document.body || document.documentElement).appendChild(dialog);
        return dialog;
    };

    const showFallbackDialog = (options) => {
        const dialog = ensureFallbackDialog();
        if (!dialog || typeof dialog.showModal !== 'function') {
            return Promise.resolve(window.confirm(options.message));
        }

        const DIALOG_ID = dialog.id;
        const titleEl = document.getElementById(`${DIALOG_ID}-title`);
        const msgEl = document.getElementById(`${DIALOG_ID}-message`);
        const confirmBtn = document.getElementById(`${DIALOG_ID}-confirm`);
        const cancelBtn = document.getElementById(`${DIALOG_ID}-cancel`);

        titleEl.textContent = options.title;
        msgEl.textContent = options.message;
        cancelBtn.textContent = options.cancelLabel;
        confirmBtn.textContent = options.confirmLabel;
        confirmBtn.className = `btn ${options.confirmClass || 'btn-danger'}`;

        return new Promise((resolve) => {
            const finish = (confirmed) => {
                confirmBtn.removeEventListener('click', onConfirm);
                cancelBtn.removeEventListener('click', onCancel);
                dialog.removeEventListener('cancel', onCancel);
                dialog.removeEventListener('click', onBackdropClick);
                if (dialog.open) {
                    dialog.close();
                }
                resolve(confirmed);
            };
            const onConfirm = () => finish(true);
            const onCancel = () => finish(false);
            const onBackdropClick = (event) => {
                if (event.target === dialog) {
                    finish(false);
                }
            };

            confirmBtn.addEventListener('click', onConfirm);
            cancelBtn.addEventListener('click', onCancel);
            dialog.addEventListener('cancel', onCancel);
            dialog.addEventListener('click', onBackdropClick);
            dialog.showModal();
            cancelBtn.focus();
        });
    };

    const confirmLeave = (message) => {
        if (activeConfirmPromise) {
            return activeConfirmPromise;
        }
        const options = {
            title: translate('Unsaved changes'),
            message,
            confirmLabel: translate('Leave page'),
            cancelLabel: translate('Stay on page'),
            confirmClass: 'btn-danger',
        };

        let promise;
        if (typeof window.showConfirmDialog === 'function' && document.getElementById('pretix-confirm-dialog')) {
            promise = window.showConfirmDialog(options);
        } else if (
            typeof window.showOrgaConfirmDialog === 'function' &&
            document.getElementById('orga-confirm-dialog')
        ) {
            promise = window.showOrgaConfirmDialog(options);
        } else {
            promise = showFallbackDialog(options);
        }

        activeConfirmPromise = Promise.resolve(promise).finally(() => {
            activeConfirmPromise = null;
        });
        return activeConfirmPromise;
    };

    const isNavigableLink = (link, event) => {
        if (!link || event.defaultPrevented) {
            return false;
        }
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
            return false;
        }
        if (
            link.classList.contains('disabled') ||
            link.hasAttribute('download') ||
            link.hasAttribute('data-no-unsaved-warning') ||
            link.closest('[data-no-unsaved-warning]') ||
            link.closest('#danger-zone-tab') ||
            link.hasAttribute('data-toggle') ||
            link.hasAttribute('data-bs-toggle') ||
            link.hasAttribute('data-dialog-target') ||
            link.getAttribute('role') === 'tab' ||
            link.getAttribute('role') === 'button'
        ) {
            return false;
        }
        const target = (link.getAttribute('target') || '').trim().toLowerCase();
        if (target && target !== '_self') {
            return false;
        }
        const rawHref = (link.getAttribute('href') || '').trim();
        if (!rawHref || rawHref.startsWith('#') || /^(javascript|mailto|tel|blob|data):/i.test(rawHref)) {
            return false;
        }
        try {
            const targetUrl = new URL(link.href, window.location.href);
            const currentUrl = new URL(window.location.href);
            if (
                targetUrl.origin === currentUrl.origin &&
                targetUrl.pathname === currentUrl.pathname &&
                targetUrl.search === currentUrl.search
            ) {
                return false;
            }
        } catch (err) {
            console.debug('eventyayUnsavedChanges: ignoring unparseable link href', rawHref, err);
            return false;
        }
        return true;
    };

    const handleLinkClick = (event) => {
        if (!event.target || typeof event.target.closest !== 'function') {
            return;
        }
        const link = event.target.closest('a[href]');
        if (!isNavigableLink(link, event)) {
            return;
        }
        const warningMessage = getUnsavedWarning();
        if (!warningMessage) {
            return;
        }
        event.preventDefault();
        const destination = link.href;
        confirmLeave(warningMessage).then((confirmed) => {
            if (!confirmed) {
                return;
            }
            clearAll();
            window.location.assign(destination);
        });
    };

    const init = () => {
        captureAllBaselines(document);

        document.addEventListener('focusin', (event) => {
            if (!event.isTrusted) {
                return;
            }
            const form = resolveTargetForm(event.target);
            if (form && isTrackableForm(form) && !userInteractedForms.has(form)) {
                captureBaseline(form);
            }
        });

        document.addEventListener('pointerdown', (event) => {
            if (!event.isTrusted || isUiToggleOnly(event.target)) {
                return;
            }
            const form = resolveTargetForm(event.target);
            ensureBaselineAndTrack(form);
        });

        document.addEventListener('keydown', (event) => {
            if (!event.isTrusted || NON_EDIT_KEYS.has(event.key) || isUiToggleOnly(event.target)) {
                return;
            }
            const form = resolveTargetForm(event.target);
            ensureBaselineAndTrack(form);
        });

        const handleValueEvent = (event) => {
            if (!event.isTrusted) {
                return;
            }
            const form = resolveTargetForm(event.target);
            if (!form || !isTrackableForm(form)) {
                return;
            }
            if (!userInteractedForms.has(form)) {
                if (!baselines.has(form)) {
                    captureBaseline(form);
                }
                userInteractedForms.add(form);
            }
            suppressedForms.delete(form);
        };

        document.addEventListener('input', handleValueEvent);
        document.addEventListener('change', handleValueEvent);

        document.addEventListener('reset', (event) => {
            const form = event.target;
            if (!form || form.tagName !== 'FORM') {
                return;
            }
            queueMicrotask(() => {
                clearForm(form);
            });
        });

        document.addEventListener('click', handleLinkClick);

        window.addEventListener('eventyay:toastui-ready', () => {
            captureAllBaselines(document);
        });
    };

    window.eventyayUnsavedChanges = {
        register(id, isDirtyFn, message, onClear) {
            if (!id || typeof isDirtyFn !== 'function') {
                return;
            }
            customProviders.set(id, { isDirty: isDirtyFn, message, onClear });
        },
        unregister(id) {
            customProviders.delete(id);
        },
        reinitialize(root) {
            captureAllBaselines(root || document);
        },
        isFormDirty,
        hasUnsavedChanges() {
            return Boolean(getUnsavedWarning());
        },
        clearForm,
        clearAll,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init, { once: true });
    } else {
        init();
    }
}
