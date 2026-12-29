// Same limit and localStorage key as webapp/video/src/store/announcement.js in the video area.
const MAX_VISIBLE = 3
const STORAGE_KEY = 'dismissedAnnouncements'

// Also kept in memory, so closing works on this page when the browser blocks localStorage.
const dismissed = new Set()

function loadDismissed() {
    try {
        for (const id of JSON.parse(localStorage.getItem(STORAGE_KEY)) ?? []) dismissed.add(id)
    } catch (error) {
        console.warn('Could not read the dismissed announcements', error)
    }
}

function saveDismissed() {
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify([...dismissed]))
    } catch (error) {
        console.warn('Could not save the dismissed announcements', error)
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
    }

    disconnectedCallback() {
        window.removeEventListener('storage', this)
        window.removeEventListener('pageshow', this)
    }

    handleEvent(event) {
        if (event.type !== 'click') {
            this.render()
            return
        }
        loadDismissed()
        dismissed.add(event.currentTarget.parentElement.dataset.announcementId)
        saveDismissed()
        this.render()
        // Keep keyboard users in the list instead of losing the focus with the closed item.
        this.querySelector('[data-announcement-id]:not([hidden]) button')?.focus()
    }

    render() {
        loadDismissed()
        let visible = 0
        for (const item of this.querySelectorAll('[data-announcement-id]')) {
            item.hidden = dismissed.has(item.dataset.announcementId) || visible >= MAX_VISIBLE
            if (!item.hidden) visible += 1
        }
        this.hidden = !visible
    }
}

customElements.define('event-announcements', EventAnnouncements)
