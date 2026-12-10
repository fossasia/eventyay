import {canNotify, createDesktopNotification} from './desktop-notifications.js'

const storageKey = 'dismissedAnnouncements'
const mounts = new Map()
let socket
let retry = 1000
let reconnectTimer

function readDismissals() {
    try {
        const data = JSON.parse(localStorage.getItem(storageKey))
        return new Set(Array.isArray(data) ? data : [])
    } catch {
        return new Set()
    }
}

const dismissals = readDismissals()

function send(message) {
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
                try {
                    localStorage.setItem(storageKey, JSON.stringify([...readDismissals(), ...dismissals]))
                } catch (error) {
                    console.debug('Could not store announcement dismissal', error)
                }
                send({type: 'dismiss', event: eventId, id: item.id})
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

for (const element of document.querySelectorAll('[data-event-announcements]')) {
    const {eventAnnouncements: id, subscription} = element.dataset
    if (!mounts.has(id)) mounts.set(id, {subscription, elements: [], items: []})
    mounts.get(id).elements.push(element)
}

window.addEventListener('storage', event => {
    if (event.key !== storageKey) return
    for (const id of readDismissals()) dismissals.add(id)
    for (const id of mounts.keys()) render(id)
})

function connect() {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:'
    socket = new WebSocket(`${scheme}//${location.host}/ws/announcements/`)
    socket.addEventListener('open', () => {
        retry = 1000
        for (const {subscription} of mounts.values()) send({type: 'subscribe', token: subscription})
    })
    socket.addEventListener('message', ({data}) => {
        try {
            const message = JSON.parse(data)
            const event = mounts.get(message.event)
            if (!event) return
            if (message.type === 'snapshot') {
                event.items = message.items
                render(message.event)
                if (message.activation && canNotify() && !dismissals.has(message.activation)) {
                    send({type: 'claim', event: message.event, id: message.activation})
                }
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
    const connection = socket
    connection.addEventListener('close', () => {
        if (socket !== connection) return
        reconnectTimer = setTimeout(connect, retry + Math.random() * 500)
        retry = Math.min(30000, retry * 2)
    })
}

if (mounts.size) {
    window.addEventListener('pagehide', () => {
        clearTimeout(reconnectTimer)
        socket?.close()
        socket = null
    })
    window.addEventListener('pageshow', event => {
        if (event.persisted && !socket) connect()
    })
    connect()
}
