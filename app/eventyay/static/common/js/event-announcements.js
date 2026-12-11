import {canNotify, createDesktopNotification} from './desktop-notifications.js'

const account = document.querySelector('[data-announcement-account]')?.dataset.announcementAccount
    ?? document.querySelector('[data-announcement-viewer]')?.dataset.announcementViewer
const storageKey = account ? `dismissedAnnouncements:${account}` : 'dismissedAnnouncements'
const mounts = new Map()
const connections = new Set()
const pendingKey = account ? `pendingAnnouncementDismissals:${account}` : 'pendingAnnouncementDismissals'
const dismissalPrefix = storageKey + ':'
const pendingPrefix = pendingKey + ':'
const pending = new Map()

function readRecords(prefix) {
    const records = new Map()
    for (let index = 0; index < localStorage.length; index++) {
        const key = localStorage.key(index)
        if (key?.startsWith(prefix)) records.set(key.slice(prefix.length), localStorage.getItem(key))
    }
    return records
}

function loadDismissals() {
    try {
        const legacy = JSON.parse(localStorage.getItem(storageKey)) || []
        return new Set([...legacy, ...readRecords(dismissalPrefix).keys()])
    } catch (error) {
        console.debug('Could not load announcement dismissals', error)
        return new Set()
    }
}

function readPending() {
    let legacy
    try {
        legacy = Object.entries(JSON.parse(localStorage.getItem(pendingKey)) || {})
        for (const [id, eventId] of legacy) pending.set(id, eventId)
        for (const [id, eventId] of readRecords(pendingPrefix)) pending.set(id, eventId)
    } catch (error) {
        console.debug('Could not load pending announcement dismissals', error)
        return
    }
    if (legacy.length) {
        try {
            for (const [id] of legacy) localStorage.setItem(pendingPrefix + id, pending.get(id))
            localStorage.removeItem(pendingKey)
        } catch (error) {
            console.debug('Could not migrate pending announcement dismissals', error)
        }
    }
}

const dismissals = loadDismissals()
if (account) readPending()

function send(socket, message) {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message))
}

function active(announcement) {
    return !announcement.show_until || Date.parse(announcement.show_until) > Date.now()
}

function render(eventId) {
    const event = mounts.get(eventId)
    clearTimeout(event.timer)
    const items = event.items.filter(item => !dismissals.has(item.id) && active(item))
    for (const element of event.elements) {
        element.replaceChildren(...items.map(item => {
            const banner = document.createElement('article')
            banner.className = 'event-announcement'
            const title = document.createElement('strong')
            title.textContent = element.dataset.heading
            const text = document.createElement('p')
            text.textContent = item.text
            const close = document.createElement('button')
            close.type = 'button'
            close.className = 'event-announcement-dismiss'
            close.setAttribute('aria-label', element.dataset.dismiss)
            close.textContent = '×'
            close.addEventListener('click', () => {
                dismissals.add(item.id)
                if (account) pending.set(item.id, eventId)
                try {
                    localStorage.setItem(dismissalPrefix + item.id, '1')
                    if (account) localStorage.setItem(pendingPrefix + item.id, eventId)
                } catch (error) {
                    console.debug('Could not store announcement dismissal', error)
                }
                if (account) send(event.connection.socket, {type: 'dismiss', event: eventId, id: item.id})
                banner.remove()
                render(eventId)
                element.querySelector('button')?.focus()
            })
            banner.append(title, text, close)
            return banner
        }))
    }
    const nextExpiry = Math.min(...items.filter(item => item.show_until).map(item => Date.parse(item.show_until)))
    if (Number.isFinite(nextExpiry)) {
        event.timer = setTimeout(() => render(eventId), Math.min(2147483647, Math.max(0, nextExpiry - Date.now())))
    }
}

window.addEventListener('storage', event => {
    if (event.key === storageKey) {
        for (const id of loadDismissals()) dismissals.add(id)
    } else if (event.key?.startsWith(dismissalPrefix) && event.newValue !== null) {
        dismissals.add(event.key.slice(dismissalPrefix.length))
    } else if (event.key?.startsWith(pendingPrefix)) {
        const id = event.key.slice(pendingPrefix.length)
        if (event.newValue === null) pending.delete(id)
        else pending.set(id, event.newValue)
        return
    } else {
        return
    }
    for (const id of mounts.keys()) render(id)
})

function connect(connection) {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const socket = connection.socket = new WebSocket(`${scheme}//${location.host}/ws/announcements/`)
    socket.addEventListener('open', () => {
        connection.retry = 1000
        for (const eventId of connection.events) {
            send(socket, {type: 'subscribe', token: mounts.get(eventId).subscription})
        }
        if (account) readPending()
        for (const [id, eventId] of pending) {
            if (connection.events.has(eventId)) send(socket, {type: 'dismiss', event: eventId, id})
        }
    })
    socket.addEventListener('message', ({data}) => {
        try {
            const message = JSON.parse(data)
            const event = mounts.get(message.event)
            if (event?.connection !== connection || connection.socket !== socket) return
            if (message.type === 'snapshot') {
                event.items = message.items
                render(message.event)
                if (message.activation && canNotify() && !dismissals.has(message.activation)) {
                    send(socket, {type: 'claim', event: message.event, id: message.activation})
                }
            } else if (message.type === 'dismissed') {
                pending.delete(message.id)
                localStorage.removeItem(pendingPrefix + message.id)
            } else if (message.type === 'notify') {
                const item = event.items.find(item => item.id === message.id)
                if (!item || !active(item) || dismissals.has(item.id)) return
                const {eventName, eventUrl} = event.elements[0].dataset
                createDesktopNotification({
                    title: eventName,
                    body: item.text,
                    tag: `event-announcement-${item.id}`,
                    onClick: () => location.assign(eventUrl),
                })
            }
        } catch (error) {
            console.error('Could not process event announcement', error)
        }
    })
    socket.addEventListener('close', () => {
        if (!connections.has(connection) || connection.socket !== socket) return
        connection.timer = setTimeout(() => connect(connection), connection.retry + Math.random() * 500)
        connection.retry = Math.min(30000, connection.retry * 2)
    })
}

function disconnect() {
    for (const connection of connections) {
        clearTimeout(connection.timer)
        connection.socket?.close()
    }
    connections.clear()
}

function reconcile() {
    disconnect()
    for (const event of mounts.values()) clearTimeout(event.timer)
    const previous = new Map(mounts)
    mounts.clear()
    const elements = document.querySelectorAll('[data-event-announcements]')
    for (const element of elements) {
        const {eventAnnouncements: id, subscription} = element.dataset
        if (!mounts.has(id)) mounts.set(id, {subscription, elements: [], items: previous.get(id)?.items || []})
        mounts.get(id).elements.push(element)
    }
    let connection
    const limit = Number(elements[0]?.dataset.subscriptionLimit)
    for (const [id, event] of mounts) {
        if (!connection || connection.events.size >= limit) {
            connection = {events: new Set(), retry: 1000}
            connections.add(connection)
        }
        connection.events.add(id)
        event.connection = connection
        render(id)
    }
    for (const batch of connections) connect(batch)
}

document.addEventListener('eventyay:ajax-results-replaced', reconcile)
window.addEventListener('pagehide', disconnect)
window.addEventListener('pageshow', event => {
    if (event.persisted) reconcile()
})
reconcile()
