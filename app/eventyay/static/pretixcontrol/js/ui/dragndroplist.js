/* global Sortable, gettext */

const SAVE_TIMEOUT_MS = 30000

function getCsrfToken() {
    return document.querySelector('input[name=csrfmiddlewaretoken]')?.value ?? ''
}

/**
 * @returns {Promise<boolean>} whether the server accepted the order
 */
async function postOrder(url, ids) {
    try {
        const response = await fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken(),
            },
            body: JSON.stringify({ ids }),
            signal: AbortSignal.timeout(SAVE_TIMEOUT_MS),
        })
        if (!response.ok) {
            console.error(`Saving the new order to ${url} failed with HTTP ${response.status}`)
        }
        return response.ok
    } catch (error) {
        console.error(`Saving the new order to ${url} failed`, error)
        return false
    }
}

/**
 * Saves one request at a time, sending the order captured at the latest drop, so an older
 * request can never overwrite a newer one. If a save fails, the rows go back to the last
 * saved order.
 */
function createOrderSaver(url, sortable) {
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
                if (await postOrder(url, order)) {
                    savedOrder = order
                } else {
                    pendingOrder = null
                    sortable.sort(savedOrder)
                    alert(gettext('The new order could not be saved. Please try again.'))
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
