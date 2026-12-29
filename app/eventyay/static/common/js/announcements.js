// Same limit and localStorage keys as webapp/video/src/store/announcement.js in the video area.
const MAX_VISIBLE = 3
const POLL_INTERVAL = 60000

// Ids in localStorage. Also kept in memory, so this page still works when the browser blocks localStorage.
class IdList {
    ids = new Set()

    constructor(key) {
        this.key = key
    }

    load() {
        try {
            for (const id of JSON.parse(localStorage.getItem(this.key)) ?? []) this.ids.add(id)
        } catch (error) {
            console.warn('Could not read', this.key, error)
        }
    }

    has(id) {
        return this.ids.has(id)
    }

    add(...ids) {
        this.load()
        for (const id of ids) this.ids.add(id)
        try {
            localStorage.setItem(this.key, JSON.stringify([...this.ids]))
        } catch (error) {
            console.warn('Could not save', this.key, error)
        }
    }
}

const dismissed = new IdList('dismissedAnnouncements')
// Shown on a page or in a notification before, in any tab.
const known = new IdList('knownAnnouncements')

function canNotify() {
    if (!('Notification' in window) || Notification.permission !== 'granted') return false
    try {
        // The account setting is checked on the server. This is the choice made in this browser before accounts had one.
        return JSON.parse(localStorage.getItem('notificationSettings'))?.notify !== false
    } catch (error) {
        console.warn('Could not read the notification settings', error)
        return true
    }
}

function showNotification(title, { id, text }, onClick) {
    try {
        // Two tabs can get here at the same time. With the same tag the browser shows only one.
        const notification = new Notification(title, { body: text, tag: `announcement-${id}` })
        notification.addEventListener('click', () => {
            window.focus()
            onClick()
            notification.close()
        })
    } catch (error) {
        // Chrome on Android has the Notification API but does not let pages use it.
        console.warn('Could not show the notification', error)
    }
}

// A custom element, because asynctask.js replaces the page body without running this module again.
class EventAnnouncements extends HTMLElement {
    connectedCallback() {
        for (const button of this.querySelectorAll('button')) button.addEventListener('click', this)
        // Another tab closed one, or the browser restored this page from its back/forward cache.
        window.addEventListener('storage', this)
        window.addEventListener('pageshow', this)
        this.render()
        // Schedule pages of an event with its own domain are on the main domain and cannot reach the URL.
        const { pollUrl } = this.dataset
        if (pollUrl && new URL(pollUrl, location.href).origin === location.origin) {
            known.add(...[...this.querySelectorAll('[data-announcement-id]')].map(item => item.dataset.announcementId))
            window.addEventListener('focus', this)
            this.poll = setInterval(() => {
                if (!document.hasFocus() && canNotify()) this.checkForNew()
            }, POLL_INTERVAL)
        }
    }

    disconnectedCallback() {
        window.removeEventListener('storage', this)
        window.removeEventListener('pageshow', this)
        window.removeEventListener('focus', this)
        clearInterval(this.poll)
    }

    handleEvent(event) {
        if (event.type === 'focus') {
            // Another tab may have shown the notification. Do not wait for the next check of this one.
            this.checkForNew()
            return
        }
        if (event.type !== 'click') {
            this.render()
            return
        }
        dismissed.add(event.currentTarget.parentElement.dataset.announcementId)
        this.render()
        // Keep keyboard users in the list instead of losing the focus with the closed item.
        this.querySelector('[data-announcement-id]:not([hidden]) button')?.focus()
    }

    render() {
        dismissed.load()
        let visible = 0
        for (const item of this.querySelectorAll('[data-announcement-id]')) {
            item.hidden = dismissed.has(item.dataset.announcementId) || visible >= MAX_VISIBLE
            if (!item.hidden) visible += 1
        }
        this.hidden = !visible
    }

    async checkForNew() {
        let announcements
        try {
            const response = await fetch(this.dataset.pollUrl)
            if (!response.ok) throw new Error(`HTTP ${response.status}`)
            announcements = (await response.json()).announcements
        } catch (error) {
            console.warn('Could not check for new announcements', error)
            return
        }
        // The user logged out or has no valid ticket anymore. That says nothing about what is on the page.
        if (!announcements) return
        // Archived or expired since the last check.
        const ids = new Set(announcements.map(announcement => announcement.id))
        for (const item of this.querySelectorAll('[data-announcement-id]')) {
            if (!ids.has(item.dataset.announcementId)) item.remove()
        }
        known.load()
        dismissed.load()
        // Oldest first, so the newest one ends up on top.
        for (const announcement of announcements.reverse()) {
            if (!this.querySelector(`[data-announcement-id="${announcement.id}"]`)) this.addItem(announcement)
            if (known.has(announcement.id) || dismissed.has(announcement.id)) continue
            known.add(announcement.id)
            // In focus, the attendee sees it on the page.
            if (document.hasFocus() || !canNotify()) continue
            showNotification(this.dataset.eventName, announcement, () => this.showFirst(announcement.id))
        }
        this.render()
    }

    // So that the text is on the page when the attendee clicks the notification.
    addItem({ id, text }) {
        const item = this.querySelector('template').content.firstElementChild.cloneNode(true)
        item.dataset.announcementId = id
        item.querySelector('.flash-message-text').textContent = text
        item.querySelector('button').addEventListener('click', this)
        this.prepend(item)
    }

    // The limit may hide the announcement that the attendee clicked.
    showFirst(id) {
        const item = this.querySelector(`[data-announcement-id="${id}"]`)
        if (item) this.prepend(item)
        this.render()
    }
}

customElements.define('event-announcements', EventAnnouncements)
