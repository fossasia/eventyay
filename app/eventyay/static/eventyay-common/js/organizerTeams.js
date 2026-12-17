const PANEL_HEADER = 'X-Team-Panel-Update';

function getTeamPanelRoot(teamId) {
    return document.getElementById(`team-accordion-${teamId}`);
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
    const teamId = form.querySelector('[name="team_id"]')?.value;
    const createTokenBtn = form.querySelector('[data-team-create-token]');
    if (createTokenBtn?.disabled) {
        return;
    }
    if (createTokenBtn) {
        createTokenBtn.disabled = true;
    }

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
        const root = getTeamPanelRoot(data.team_id || teamId);
        if (root && data.html) {
            const scrollY = window.scrollY;
            root.outerHTML = data.html;
            const refreshed = getTeamPanelRoot(data.team_id || teamId);
            bindPanelCollapseHandlers(refreshed);
            bindDynamicForms(refreshed);
            if (typeof window.initTeamPanelWidgets === 'function') {
                window.initTeamPanelWidgets(refreshed);
            }
            if (typeof window.initTeamshiftsRoleToggles === 'function') {
                window.initTeamshiftsRoleToggles(refreshed);
            }
            showPanelMessage(refreshed, data.message);
            window.scrollTo({ top: scrollY });
            if (data.created_token) {
                openTokenDialog(data.created_token);
            }
        }
    } finally {
        if (createTokenBtn?.isConnected) {
            createTokenBtn.disabled = false;
        }
    }
}

function openTokenDialog(token) {
  const dialog = document.getElementById('team-token-created-dialog');
  const nameEl = dialog?.querySelector('[data-team-token-name]');
  const secretEl = dialog?.querySelector('[data-team-token-secret]');
  if (!dialog || !nameEl || !secretEl) {
    return;
  }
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
      const showStatus = (copied) => {
        if (!status) {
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
          text: 'Something went wrong. Please try again.',
        });
      }
    });
  }
}

document.querySelectorAll('[data-team-panel-root]').forEach(bindPanelCollapseHandlers);
bindDynamicForms(document);