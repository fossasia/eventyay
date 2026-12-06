/* global Sortable, gettext */

const SAVE_TIMEOUT_MS = 30000

const SAVED = 'saved'
const REJECTED = 'rejected'
const UNKNOWN = 'unknown'

function getCsrfToken() {
    return document.querySelector('input[name=csrfmiddlewaretoken]')?.value ?? ''
}

/**
 * The reorder views run in a transaction, so an error response from Django means nothing was
 * stored. Without a response (timeout, network error) or with a gateway error, the server may
 * still have stored the order.
 *
 * @returns {Promise<SAVED | REJECTED | UNKNOWN>}
 */
async function postOrder(url, ids) {
    let response
    try {
        response = await fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken(),
            },
            body: JSON.stringify({ ids }),
            signal: AbortSignal.timeout(SAVE_TIMEOUT_MS),
        })
    } catch (error) {
        console.error(`Saving the new order to ${url} got no response`, error)
        return UNKNOWN
    }
    if (response.ok) {
        return SAVED
    }
    console.error(`Saving the new order to ${url} failed with HTTP ${response.status}`)
    return [502, 503, 504].includes(response.status) ? UNKNOWN : REJECTED
}

/**
 * Saves one request at a time, sending the order captured at the latest drop, so an older
 * request can never overwrite a newer one. If the server rejects a save, the rows go back to
 * the last saved order. If the outcome is unknown, the rows stay as they are and the user is
 * asked to reload to check the saved order. A queued drop is still sent: every request carries
 * the full order. That usually brings the server back in line, but a late commit of the timed-out
 * request could still overwrite it, so the user is told either way.
 */
function createOrderSaver(url, sortable) {
    // null while the server's order is unknown, so there is nothing safe to roll back to.
    let savedOrder = sortable.toArray()
    let pendingOrder = null
    let saving = false

    return async function save() {
        // Snapshot now: the DOM read after an await may include a drag that is still in progress.
        pendingOrder = sortable.toArray()
        if (saving) {
            return
        }
        saving = true
        try {
            while (pendingOrder) {
                const order = pendingOrder
                pendingOrder = null
                const result = await postOrder(url, order)
                if (result === SAVED) {
                    savedOrder = order
                } else if (result === REJECTED && savedOrder) {
                    pendingOrder = null
                    sortable.sort(savedOrder)
                    alert(gettext('The new order could not be saved. Please try again.'))
                } else {
                    savedOrder = null
                    alert(gettext('The new order could not be confirmed. Reload the page to see the saved order.'))
                }
            }
        } finally {
            saving = false
        }
    }
}

function initDragAndDropLists() {
    document.querySelectorAll('[data-dnd-url]').forEach((container) => {
        const sortable = Sortable.create(container, {
            handle: '.dnd-sort-handle',
            dataIdAttr: 'data-dnd-id',
            animation: 150,
            ghostClass: 'dnd-sort-ghost',
        })
        sortable.option('onSort', createOrderSaver(container.dataset.dndUrl, sortable))
    })
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}

export { createOrderSaver }
