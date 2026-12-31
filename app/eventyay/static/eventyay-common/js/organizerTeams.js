import { initEventTrackSelectors } from '../../common/js/eventTrackSelector.js';
import { cleanupTrackLimits, initAllTrackLimits } from '../../common/js/teamTrackLimits.js';

const PANEL_HEADER = 'X-Team-Panel-Update';
const DYNAMIC_SECTION_SELECTORS = ['.team-members-form', '.team-token-form'];
const TEAM_META_SELECTOR = '[data-team-meta]';
const teamPendingQueues = new Map();
const panelCollapseObservers = new WeakMap();
const tokenCreateInFlight = new Set();
const tokenDialogQueue = [];
let activeTokenDialog = false;
let tokenDialogSession = 0;

function getTeamPanelRoot(teamId) {
    return document.getElementById(`team-accordion-${teamId}`);
}

function getGenericErrorText() {
    return (
        document.getElementById('organizer-team-panels')?.dataset.genericError ||
        'Something went wrong. Please try again.'
    );
}

function updateSectionToggleStyles(root) {
    if (!root) {
        return;
    }
    const permissions = root.querySelector('[data-target^="#team-permissions-"]');
    const members = root.querySelector('[data-target^="#team-members-"]');
    const permissionsPanel = root.querySelector('[id^="team-permissions-"]');
    const membersPanel = root.querySelector('[id^="team-members-"]');
    const permissionsOpen = permissionsPanel?.classList.contains('in');
    const membersOpen = membersPanel?.classList.contains('in');

    for (const btn of [permissions, members]) {
        if (!btn) {
            continue;
        }
        const isActive =
            (btn === permissions && permissionsOpen) || (btn === members && membersOpen);
        btn.classList.toggle('btn-primary', isActive);
        btn.classList.toggle('btn-default', !isActive);
    }
}

function bindPanelCollapseHandlers(root) {
    if (!root || root.dataset.collapseBound === '1') {
        return;
    }
    root.dataset.collapseBound = '1';
    root.addEventListener('click', (event) => {
        const button = event.target.closest('.team-section-toggle');
        if (!button || !root.contains(button)) {
            return;
        }
        if (root.querySelector('.panel-collapse.collapsing')) {
            return;
        }
        const opening = button.getAttribute('aria-expanded') !== 'true';
        for (const toggle of root.querySelectorAll('.team-section-toggle')) {
            const active = opening && toggle === button;
            toggle.classList.toggle('btn-primary', active);
            toggle.classList.toggle('btn-default', !active);
        }
    });
    if (typeof MutationObserver === 'function') {
        const observer = new MutationObserver(() => {
            if (!root.querySelector('.panel-collapse.collapsing')) {
                updateSectionToggleStyles(root);
            }
        });
        for (const collapse of root.querySelectorAll('.panel-collapse')) {
            observer.observe(collapse, { attributes: true, attributeFilter: ['class'] });
        }
        panelCollapseObservers.set(root, observer);
    }
    updateSectionToggleStyles(root);
}

function cleanupPanelObservers(root) {
    if (!root) {
        return;
    }
    const observer = panelCollapseObservers.get(root);
    if (observer) {
        observer.disconnect();
        panelCollapseObservers.delete(root);
    }
}

function showPanelMessage(root, message) {
    const flash = root?.querySelector('[data-team-panel-flash]');
    if (!flash) {
        return;
    }
    if (!message?.text) {
        flash.hidden = true;
        return;
    }
    const level = message.level === 'error' ? 'danger' : message.level || 'success';
    flash.className = `alert alert-${level} team-panel-flash`;
    flash.textContent = message.text;
    flash.hidden = false;
}

function reinitPanelWidgets(root) {
    if (!root) {
        return;
    }
    bindPanelCollapseHandlers(root);
    bindDynamicForms(root);
    if (typeof window.initTeamPanelWidgets === 'function') {
        window.initTeamPanelWidgets(root);
    }
    if (typeof window.initTeamshiftsRoleToggles === 'function') {
        window.initTeamshiftsRoleToggles(root);
    }
    initAllTrackLimits(root);
    initEventTrackSelectors(root);
}

export function dynamicSectionSelector(form) {
    return DYNAMIC_SECTION_SELECTORS.find((selector) => form?.matches?.(selector)) || null;
}

export function applyTeamSectionUpdate(root, fresh, sectionSelector) {
    if (!root || !fresh || !sectionSelector) {
        return false;
    }
    const pairs = [TEAM_META_SELECTOR, sectionSelector].map((selector) => [
        root.querySelector(selector),
        fresh.querySelector(selector),
    ]);
    if (pairs.some(([current, next]) => !current || !next)) {
        return false;
    }
    for (const [current, next] of pairs) {
        current.replaceWith(next);
    }
    return true;
}

function parseTeamPanel(html) {
    const template = document.createElement('template');
    template.innerHTML = html;
    return template.content.querySelector('[data-team-panel-root]');
}

function syncUnsavedTeamForms(root, sectionSelector, succeeded) {
    const guard = window.eventyayUnsavedChanges;
    if (!root || !guard) {
        return;
    }
    if (!succeeded) {
        if (typeof guard.rebind === 'function') {
            guard.rebind();
        }
        return;
    }
    if (typeof guard.markClean !== 'function') {
        return;
    }
    const forms = sectionSelector ? root.querySelectorAll(sectionSelector) : root.querySelectorAll('form');
    forms.forEach((form) => guard.markClean(form));
}

function updateTeamPanel(root, html, sectionSelector, teamId, succeeded) {
    if (applyTeamSectionUpdate(root, parseTeamPanel(html), sectionSelector)) {
        bindDynamicForms(root);
        syncUnsavedTeamForms(root, sectionSelector, succeeded);
        return root;
    }
    cleanupPanelObservers(root);
    cleanupTrackLimits(root);
    root.outerHTML = html;
    const refreshed = getTeamPanelRoot(teamId);
    reinitPanelWidgets(refreshed);
    syncUnsavedTeamForms(refreshed, null, succeeded);
    return refreshed;
}

async function confirmDestructiveAction(button) {
    const message = button.dataset.confirmMessage;
    if (!message || typeof window.showConfirmDialog !== 'function') {
        return window.confirm(message || '');
    }
    const pending = window.showConfirmDialog({
        title: button.dataset.confirmTitle || '',
        message,
        confirmLabel: button.dataset.confirmLabel || '',
        cancelLabel: button.dataset.cancelLabel || '',
        confirmClass: button.dataset.confirmClass || 'btn-danger',
    });
    document.getElementById('pretix-confirm-dialog-cancel')?.focus();
    return pending;
}

function enqueueTeamSubmission(teamId, task) {
    const previous = teamPendingQueues.get(teamId) || Promise.resolve();
    const run = previous.catch(() => {}).then(task);
    teamPendingQueues.set(teamId, run);
    return run.finally(() => {
        if (teamPendingQueues.get(teamId) === run) {
            teamPendingQueues.delete(teamId);
        }
    });
}

async function submitPanelForm(form, submitter) {
    const teamId = form.querySelector('[name="team_id"]')?.value || '';
    const isCreateToken =
        form.classList.contains('team-token-form') &&
        (!submitter || submitter.matches('[data-team-create-token]'));
    const createTokenBtn = isCreateToken ? form.querySelector('[data-team-create-token]') : null;
    if (isCreateToken && tokenCreateInFlight.has(teamId)) {
        return;
    }
    if (isCreateToken) {
        tokenCreateInFlight.add(teamId);
        if (createTokenBtn) {
            createTokenBtn.disabled = true;
        }
    }

    const actionUrl = form.action || window.location.href;
    const formData = new FormData(form);
    if (submitter?.name) {
        formData.append(submitter.name, submitter.value);
    }

    try {
        await enqueueTeamSubmission(teamId, async () => {
            const response = await fetch(actionUrl, {
                method: 'POST',
                headers: {
                    [PANEL_HEADER]: '1',
                    Accept: 'application/json',
                },
                body: formData,
                credentials: 'same-origin',
            });

            if (!response.ok) {
                throw new Error(`Team panel update failed (${response.status})`);
            }

            const data = await response.json();
            const targetTeamId = String(data.team_id || teamId);
            const root = getTeamPanelRoot(targetTeamId);
            if (root && data.html) {
                const scrollY = window.scrollY;
                const succeeded = data.message?.level !== 'error';
                const refreshed = updateTeamPanel(root, data.html, dynamicSectionSelector(form), targetTeamId, succeeded);
                const refreshedBtn = refreshed?.querySelector('[data-team-create-token]');
                if (refreshedBtn) {
                    refreshedBtn.disabled = tokenCreateInFlight.has(targetTeamId);
                }
                showPanelMessage(refreshed, data.message);
                window.scrollTo({ top: scrollY });
            } else if (data.message?.level === 'error') {
                showPanelMessage(root, data.message);
            }
            if (data.created_token) {
                enqueueTokenDialog(data.created_token);
            }
        });
    } finally {
        if (isCreateToken) {
            tokenCreateInFlight.delete(teamId);
            const currentBtn = getTeamPanelRoot(teamId)?.querySelector('[data-team-create-token]');
            if (currentBtn) {
                currentBtn.disabled = false;
            }
        }
    }
}

function enqueueTokenDialog(token) {
    tokenDialogQueue.push(token);
    if (!activeTokenDialog) {
        showNextTokenDialog();
    }
}

function showNextTokenDialog() {
    if (activeTokenDialog || tokenDialogQueue.length === 0) {
        return;
    }
    const dialog = document.getElementById('team-token-created-dialog');
    const nameEl = dialog?.querySelector('[data-team-token-name]');
    const secretEl = dialog?.querySelector('[data-team-token-secret]');
    if (!dialog || !nameEl || !secretEl) {
        tokenDialogQueue.length = 0;
        return;
    }
    if (dialog.open) {
        return;
    }

    const token = tokenDialogQueue.shift();
    activeTokenDialog = true;
    tokenDialogSession += 1;
    nameEl.textContent = token.name || '';
    secretEl.textContent = token.secret || '';
    dialog.dataset.tokenSecret = token.secret || '';
    const statusEl = dialog.querySelector('[data-team-token-copy-status]');
    if (statusEl) {
        statusEl.hidden = true;
        statusEl.textContent = '';
    }

    const onBackdrop = (event) => {
        if (event.target === dialog) {
            event.preventDefault();
            event.stopPropagation();
        }
    };

    const onCancel = (event) => {
        event.preventDefault();
    };
    dialog.addEventListener('click', onBackdrop);
    dialog.addEventListener('cancel', onCancel);
    dialog.showModal();

    const closeDialog = () => {
        dialog.removeEventListener('click', onBackdrop);
        dialog.removeEventListener('cancel', onCancel);
        secretEl.textContent = '';
        delete dialog.dataset.tokenSecret;
        dialog.close();
        tokenDialogSession += 1;
        activeTokenDialog = false;
        if (tokenDialogQueue.length > 0) {
            showNextTokenDialog();
        }
    };

    dialog.querySelector('[data-team-token-close]')?.addEventListener(
        'click',
        closeDialog,
        { once: true },
    );

    const copyBtn = dialog.querySelector('[data-team-token-copy]');
    if (copyBtn && copyBtn.dataset.copyBound !== '1') {
        copyBtn.dataset.copyBound = '1';
        copyBtn.addEventListener('click', async () => {
            const secret = dialog.dataset.tokenSecret;
            const status = dialog.querySelector('[data-team-token-copy-status]');
            const session = tokenDialogSession;
            const showStatus = (copied) => {
                if (!status || session !== tokenDialogSession) {
                    return;
                }
                status.hidden = false;
                status.textContent = copied ? status.dataset.copySuccess : status.dataset.copyError;
            };
            if (!secret || !navigator.clipboard) {
                showStatus(false);
                return;
            }
            try {
                await navigator.clipboard.writeText(secret);
                showStatus(true);
            } catch (error) {
                console.error('Could not copy the API token', error);
                showStatus(false);
            }
        });
    }
}

function bindDynamicForms(scope) {
    const container = scope || document;
    for (const form of container.querySelectorAll('.team-panel-dynamic-form')) {
        if (form.dataset.ajaxBound === '1') {
            continue;
        }
        form.dataset.ajaxBound = '1';
        form.addEventListener('submit', async (event) => {
            event.preventDefault();
            const submitter = event.submitter;
            if (
                submitter &&
                (submitter.name === 'remove-member' ||
                    submitter.name === 'remove-invite' ||
                    submitter.name === 'remove-token')
            ) {
                const ok = await confirmDestructiveAction(submitter);
                if (!ok) {
                    return;
                }
            }
            try {
                await submitPanelForm(form, submitter);
            } catch (error) {
                const teamId = form.querySelector('[name="team_id"]')?.value;
                console.error('Team panel update failed', {
                    teamId,
                    action: submitter?.name || 'update',
                    error,
                });
                const root = getTeamPanelRoot(teamId);
                showPanelMessage(root, {
                    level: 'error',
                    text: getGenericErrorText(),
                });
            }
        });
    }
}

if (typeof document !== 'undefined') {
    document.querySelectorAll('[data-team-panel-root]').forEach(bindPanelCollapseHandlers);
    bindDynamicForms(document);
}
