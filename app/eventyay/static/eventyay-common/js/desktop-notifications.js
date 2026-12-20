const form = document.getElementById('desktop-notifications-form');
const notify = document.getElementById('notifications-notify');
const sounds = document.getElementById('notifications-sounds');
const permissionButton = document.getElementById('notifications-permission');
const saved = document.getElementById('notifications-saved');
const errorMessage = document.getElementById('notifications-error');
const supported = typeof Notification !== 'undefined' && window.isSecureContext;
const STORAGE_KEY = 'notificationSettings';

function readStoredSettings() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    return {
      notify: typeof parsed.notify === 'boolean' ? parsed.notify : true,
      playSounds: typeof parsed.playSounds === 'boolean' ? parsed.playSounds : false,
    };
  } catch (error) {
    console.error('Could not load desktop notification settings.', error);
    return null;
  }
}

function writeStoredSettings(settings) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify({
    notify: !!settings.notify,
    playSounds: !!settings.playSounds,
  }));
}

function showSettings(settings) {
  notify.checked = !!settings.notify;
  sounds.checked = !!settings.playSounds;
}

function currentSettings() {
  return {notify: notify.checked, playSounds: sounds.checked};
}

function updatePermission() {
  const permission = supported ? Notification.permission : null;
  document.getElementById('notifications-unsupported').hidden = supported;
  document.getElementById('notifications-denied').hidden = permission !== 'denied';
  document.getElementById('notifications-permission-prompt').hidden = permission !== 'default';
}

if (form.dataset.saved !== 'true') {
  const stored = readStoredSettings();
  if (stored) showSettings(stored);
} else {
  try {
    writeStoredSettings(currentSettings());
  } catch (error) {
    console.error('Could not sync desktop notification settings.', error);
  }
}

permissionButton.addEventListener('click', async () => {
  permissionButton.disabled = true;
  errorMessage.hidden = true;
  try {
    await new Promise((resolve, reject) => {
      const result = Notification.requestPermission(resolve);
      if (result?.then) result.then(resolve, reject);
    });
  } catch (error) {
    console.error('Could not request desktop notification permission.', error);
    errorMessage.hidden = false;
  } finally {
    permissionButton.disabled = false;
    updatePermission();
  }
});

form.addEventListener('change', () => {
  saved.hidden = true;
  updatePermission();
});

form.addEventListener('submit', (event) => {
  saved.hidden = true;
  errorMessage.hidden = true;
  updatePermission();
  try {
    writeStoredSettings(currentSettings());
  } catch (error) {
    event.preventDefault();
    console.error('Could not save desktop notification settings.', error);
    errorMessage.hidden = false;
  }
});

window.addEventListener('focus', updatePermission);
window.addEventListener('storage', (event) => {
  if (event.key === STORAGE_KEY || event.key === null) {
    const stored = readStoredSettings();
    if (stored) showSettings(stored);
    updatePermission();
    saved.hidden = true;
  }
});

updatePermission();
