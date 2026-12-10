export const notificationsSupported = typeof Notification !== 'undefined'

export function loadSettings() {
    try {
        return JSON.parse(localStorage.getItem('notificationSettings')) || {notify: true, playSounds: false}
    } catch {
        return {notify: true, playSounds: false}
    }
}

export function canNotify() {
    return notificationsSupported && Notification.permission === 'granted' && loadSettings().notify && !document.hasFocus()
}

export function createDesktopNotification({title, body, tag, icon, onClick}) {
    if (!canNotify()) return
    const notification = new Notification(title ?? '', {body, icon, tag})
    if (loadSettings().playSounds) {
        new Audio('/notify.wav').play().catch(error => console.debug('Could not play notification sound', error))
    }
    notification.onclick = () => {
        window.focus()
        onClick?.(notification)
    }
    return notification
}
