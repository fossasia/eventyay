import { initEventTrackSelectors } from '../../common/js/eventTrackSelector.js';
import { cleanupTrackLimits, initAllTrackLimits } from '../../common/js/teamTrackLimits.js';

const PANEL_HEADER = 'X-Team-Panel-Update';
const teamRequestSeq = new Map();
const teamAppliedSeq = new Map();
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
        const opening = button.getAttribute('aria-expanded') !== 'true';
        for (const toggle of root.querySelectorAll('.team-section-toggle')) {
            const active = opening && toggle === button;
            toggle.classList.toggle('btn-primary', active);
            toggle.classList.toggle('btn-default', !active);
        }
    });
    updateSectionToggleStyles(root);
}

function showPanelMessage(root, message) {
    const flash = root?.querySelector('[data-team-panel-flash]');
    if (!flash || !message?.text) {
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

    const seq = (teamRequestSeq.get(teamId) || 0) + 1;
    teamRequestSeq.set(teamId, seq);

    try {
        const formData = new FormData(form);
        if (submitter?.name) {
            formData.append(submitter.name, submitter.value);
        }

        const response = await fetch(form.action || window.location.href, {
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
        const applied = teamAppliedSeq.get(targetTeamId) || 0;
        if (seq > applied) {
            const root = getTeamPanelRoot(targetTeamId);
            if (root && data.html) {
                teamAppliedSeq.set(targetTeamId, seq);
                const scrollY = window.scrollY;
                cleanupTrackLimits(root);
                root.outerHTML = data.html;
                const refreshed = getTeamPanelRoot(targetTeamId);
                reinitPanelWidgets(refreshed);
                const refreshedBtn = refreshed?.querySelector('[data-team-create-token]');
                if (refreshedBtn) {
                    refreshedBtn.disabled = tokenCreateInFlight.has(targetTeamId);
                }
                showPanelMessage(refreshed, data.message);
                window.scrollTo({ top: scrollY });
            } else if (data.message?.level === 'error') {
                showPanelMessage(root, data.message);
            }
        } else if (data.message?.level === 'error') {
            showPanelMessage(getTeamPanelRoot(targetTeamId), data.message);
        }
        if (data.created_token) {
            enqueueTokenDialog(data.created_token);
        }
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

document.querySelectorAll('[data-team-panel-root]').forEach(bindPanelCollapseHandlers);
bindDynamicForms(document);
