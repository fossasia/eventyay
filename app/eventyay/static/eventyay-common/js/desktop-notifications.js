const form = document.getElementById('desktop-notifications-form');
const notify = document.getElementById('notifications-notify');
const sounds = document.getElementById('notifications-sounds');
const permissionButton = document.getElementById('notifications-permission');
const saveButton = document.getElementById('notifications-save');
const saved = document.getElementById('notifications-saved');
const errorMessage = document.getElementById('notifications-error');
const supported = typeof Notification !== 'undefined' && window.isSecureContext;

function loadSettings() {
  let settings;
  try {
    settings = JSON.parse(localStorage.getItem('notificationSettings'));
  } catch (error) {
    console.error('Could not load desktop notification settings.', error);
  }
  notify.checked = typeof settings?.notify === 'boolean' ? settings.notify : true;
  sounds.checked = typeof settings?.playSounds === 'boolean' ? settings.playSounds : false;
}

function updatePermission() {
  const permission = supported ? Notification.permission : null;
  document.getElementById('notifications-unsupported').hidden = supported;
  document.getElementById('notifications-denied').hidden = permission !== 'denied';
  document.getElementById('notifications-permission-prompt').hidden = permission !== 'default';
  notify.disabled = permission !== 'granted';
  sounds.disabled = permission !== 'granted' || !notify.checked;
  saveButton.disabled = permission !== 'granted';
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
  if (saveButton.disabled) return;
  try {
    // Keep the existing browser-wide key so Video retains users' preferences.
    localStorage.setItem('notificationSettings', JSON.stringify({
      notify: notify.checked,
      playSounds: sounds.checked,
    }));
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
