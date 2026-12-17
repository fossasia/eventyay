const form = document.getElementById('desktop-notifications-form');
const notify = document.getElementById('notifications-notify');
const sounds = document.getElementById('notifications-sounds');
const permissionButton = document.getElementById('notifications-permission');
const saved = document.getElementById('notifications-saved');
const errorMessage = document.getElementById('notifications-error');
const supported = typeof Notification !== 'undefined' && window.isSecureContext;
let baseline = {notify: true, playSounds: false};

function readStoredSettings() {
  try {
    const raw = localStorage.getItem('notificationSettings');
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

function showSettings(settings) {
  const next = settings || {notify: true, playSounds: false};
  baseline = {notify: next.notify, playSounds: next.playSounds};
  notify.checked = next.notify;
  sounds.checked = next.playSounds;
}

function loadSettings() {
  showSettings(readStoredSettings());
}

function updatePermission() {
  const permission = supported ? Notification.permission : null;
  document.getElementById('notifications-unsupported').hidden = supported;
  document.getElementById('notifications-denied').hidden = permission !== 'denied';
  document.getElementById('notifications-permission-prompt').hidden = permission !== 'default';
  // Permission only gates the browser prompt. The preference itself can be saved
  // before the user grants or after the browser blocks notifications.
  sounds.disabled = !notify.checked;
}

permissionButton.addEventListener('click', async () => {
  permissionButton.disabled = true;
  errorMessage.hidden = true;
  try {
    // Support both the callback API and the promise API without requesting twice.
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
  event.preventDefault();
  saved.hidden = true;
  errorMessage.hidden = true;
  updatePermission();
  try {
    // Merge with the latest stored object so another tab's edit of the other
    // checkbox is kept. This tab only replaces values the user changed here.
    const stored = readStoredSettings() || {notify: true, playSounds: false};
    const next = {
      notify: notify.checked === baseline.notify ? stored.notify : notify.checked,
      playSounds: sounds.checked === baseline.playSounds ? stored.playSounds : sounds.checked,
    };
    localStorage.setItem('notificationSettings', JSON.stringify(next));
    showSettings(next);
    saved.hidden = false;
  } catch (error) {
    console.error('Could not save desktop notification settings.', error);
    errorMessage.hidden = false;
  }
});

window.addEventListener('focus', updatePermission);
window.addEventListener('storage', (event) => {
  if (event.key === 'notificationSettings' || event.key === null) {
    loadSettings();
    updatePermission();
    saved.hidden = true;
  }
});

loadSettings();
updatePermission();
