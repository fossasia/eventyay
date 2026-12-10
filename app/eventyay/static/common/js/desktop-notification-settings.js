import {loadSettings, notificationsSupported} from './desktop-notifications.js'

const toggle = document.querySelector('[data-desktop-notifications]')
if (toggle) {
    toggle.checked = loadSettings().notify && notificationsSupported && Notification.permission === 'granted'
    toggle.disabled = !notificationsSupported
    toggle.addEventListener('change', async () => {
        try {
            const notify = toggle.checked && await Notification.requestPermission() === 'granted'
            localStorage.setItem('notificationSettings', JSON.stringify({...loadSettings(), notify}))
            toggle.checked = notify
        } catch (error) {
            toggle.checked = false
            console.error('Could not update desktop notification preferences', error)
        }
    })
}
