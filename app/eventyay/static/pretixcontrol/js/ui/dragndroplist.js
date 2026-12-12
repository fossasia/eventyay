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
 * Shared by every list that posts to the same URL. Once engaged, those lists stop sorting and
 * saving until the page is reloaded.
 */
function createLock() {
    return {
        locked: false,
        lists: [],
        engage() {
            this.locked = true
            for (const sortable of this.lists) {
                sortable.option('disabled', true)
                // The shared handle styles a disabled button as unavailable.
                for (const handle of sortable.el.querySelectorAll('.dragsort-handle')) {
                    handle.disabled = true
                    handle.draggable = false
                }
            }
        },
    }
}

/**
 * Saves one request at a time, sending the order captured at the latest drop, so an older
 * request can never overwrite a newer one. If the server rejects a save, the rows go back to
 * the last saved order. If the outcome is unknown, the request may still commit on the server
 * after any newer write, so nothing else is sent: the lock stops every list that shares the URL
 * and the user is asked to reload to see the saved order.
 */
function createOrderSaver(url, sortable, lock = createLock()) {
    let savedOrder = sortable.toArray()
    let pendingOrder = null
    let saving = false

    return async function save() {
        if (lock.locked) {
            return
        }
        // Snapshot now: the DOM read after an await may include a drag that is still in progress.
        pendingOrder = sortable.toArray()
        if (saving) {
            return
        }
        saving = true
        try {
            while (pendingOrder && !lock.locked) {
                const order = pendingOrder
                pendingOrder = null
                const result = await postOrder(url, order)
                if (result === SAVED) {
                    savedOrder = order
                } else if (result === REJECTED) {
                    pendingOrder = null
                    sortable.sort(savedOrder)
                    alert(gettext('The new order could not be saved. Please try again.'))
                } else {
                    pendingOrder = null
                    lock.engage()
                    alert(gettext('The new order could not be confirmed. Reload the page to see the saved order before reordering again.'))
                }
            }
        } finally {
            pendingOrder = null
            saving = false
        }
    }
}

/**
 * The shared handle is a draggable button, so by default only the button would follow the
 * pointer. Show the whole row instead.
 */
function setRowDragImage(dataTransfer, row) {
    dataTransfer.setData('Text', row.textContent)
    const rowBox = row.getBoundingClientRect()
    const handleBox = row.querySelector('.dragsort-handle').getBoundingClientRect()
    dataTransfer.setDragImage(
        row,
        handleBox.left - rowBox.left + handleBox.width / 2,
        handleBox.top - rowBox.top + handleBox.height / 2,
    )
}

function initDragAndDropLists() {
    const locks = new Map()
    document.querySelectorAll('[data-dnd-url]').forEach((container) => {
        const url = container.dataset.dndUrl
        if (!locks.has(url)) {
            locks.set(url, createLock())
        }
        const lock = locks.get(url)
        const sortable = Sortable.create(container, {
            handle: '.dragsort-handle',
            setData: setRowDragImage,
            dataIdAttr: 'data-dnd-id',
            animation: 150,
            ghostClass: 'dnd-sort-ghost',
        })
        lock.lists.push(sortable)
        sortable.option('onSort', createOrderSaver(url, sortable, lock))
    })
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}

export { createLock, createOrderSaver }
