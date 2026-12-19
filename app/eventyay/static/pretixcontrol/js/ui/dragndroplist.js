/* global Sortable, gettext */

/*
 * Drag-and-drop reordering for lists marked with data-dnd-url; rows carry data-dnd-id.
 * Rows move by their .dragsort-handle with the mouse or by touch (Sortable), or with
 * the arrow keys while the handle has focus. Each list only reorders its own rows.
 * The new order is saved right away. If saving fails, the rows return to the last
 * order the server confirmed and an error is shown.
 */

let pendingSave = Promise.resolve()

const rowsOf = list => [...list.querySelectorAll(':scope > [data-dnd-id]')]

const csrfToken = () => {
    const input = document.querySelector('[name=csrfmiddlewaretoken]')
    if (input) return input.value
    const cookie = document.cookie.split('; ').find(part => /^(eventyay_|pretix_)?csrftoken=/.test(part))
    return cookie ? decodeURIComponent(cookie.split('=')[1]) : ''
}

// The last order the server confirmed, per list: restored when a save fails.
const confirmedOrder = new Map()

const rememberOrder = lists => lists.forEach(list => confirmedOrder.set(list, rowsOf(list)))

const restoreOrder = lists => {
    for (const list of lists) {
        for (const row of confirmedOrder.get(list) || []) list.appendChild(row)
    }
}

function saveOrder(url, lists) {
    // Every list with this URL is sent together: some endpoints replace the whole order.
    const sameUrl = lists.filter(list => list.dataset.dndUrl === url)

    pendingSave = pendingSave.then(async () => {
        // Read the rows only now, so a queued save sends the latest order.
        const ids = sameUrl.flatMap(list => rowsOf(list).map(row => row.dataset.dndId))
        try {
            const response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken(),
                    'X-Requested-With': 'XMLHttpRequest',
                },
                body: JSON.stringify({ ids }),
                signal: AbortSignal.timeout(30000),
                redirect: 'error',
            })
            if (!response.ok) throw new Error(`HTTP ${response.status}`)
            rememberOrder(sameUrl)
        } catch (error) {
            console.error('Could not save the new order', { url, ids, error })
            restoreOrder(sameUrl)
            window.alert(gettext('The new order could not be saved. The previous order has been restored.'))
        }
    })
}

function initDragAndDropLists() {
    // django-compressor strips module deferral in production, so query only after DOM is ready.
    const lists = [...document.querySelectorAll('[data-dnd-url]')]
    rememberOrder(lists)
    for (const list of lists) {
        // Sortable makes the row draggable. Native button dragging would move just the icon.
        for (const handle of list.querySelectorAll('.dragsort-handle')) handle.draggable = false

        Sortable.create(list, {
            handle: '.dragsort-handle',
            draggable: '[data-dnd-id]',
            animation: 150,
            onUpdate: () => saveOrder(list.dataset.dndUrl, lists),
        })

        list.addEventListener('keydown', event => {
            if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
            const handle = event.target.closest('.dragsort-handle')
            if (!handle) return
            event.preventDefault()
            const row = handle.closest('[data-dnd-id]')
            const up = event.key === 'ArrowUp'
            const neighbour = up ? row.previousElementSibling : row.nextElementSibling
            if (!neighbour || !neighbour.matches('[data-dnd-id]')) return
            neighbour.insertAdjacentElement(up ? 'beforebegin' : 'afterend', row)
            handle.focus()
            saveOrder(list.dataset.dndUrl, lists)
        })
    }
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}
