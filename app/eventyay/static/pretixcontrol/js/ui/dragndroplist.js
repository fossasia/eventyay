/* global Sortable, gettext */

const SAVE_TIMEOUT_MS = 30000

const SAVED = 'saved'
const REJECTED = 'rejected'
const UNKNOWN = 'unknown'
const SKIPPED = 'skipped'

function getCsrfToken() {
    return document.querySelector('input[name=csrfmiddlewaretoken]')?.value ?? ''
}

/**
 * A redirect (expired session, re-authentication) or a 4xx means the reorder view stored
 * nothing. Without a response, or with a 5xx (which can follow the commit), the server may
 * have stored the order.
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
    if (response.redirected) {
        // fetch followed it, so the 200 belongs to the login page, not to the reorder view.
        console.error(`Saving the new order to ${url} was redirected to ${response.url}`)
        return REJECTED
    }
    if (response.ok) {
        return SAVED
    }
    console.error(`Saving the new order to ${url} failed with HTTP ${response.status}`)
    return response.status >= 500 ? UNKNOWN : REJECTED
}

/**
 * Shared by every list that posts to the same URL. Their requests run one at a time, in the
 * order of the drops. Once engaged, those lists stop sorting and saving until the page is
 * reloaded.
 */
function createLock() {
    return {
        locked: false,
        lists: [],
        queue: Promise.resolve(),
        run(task) {
            const result = this.queue.then(task)
            // The caller still gets a failure through `result`; later requests must run anyway.
            this.queue = result.catch(() => {})
            return result
        },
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

/** Tracks whether a list is mid-drag: Sortable may have added a ghost copy of a row to it. */
function createDragState() {
    let finish = () => {}
    let idle = Promise.resolve()
    return {
        start() {
            idle = new Promise((resolve) => {
                finish = resolve
            })
        },
        end() {
            finish()
        },
        whenIdle: () => idle,
    }
}

/**
 * Saves the order captured at the latest drop, so an older request can never overwrite a newer
 * one. If the server rejects a save, the rows go back to the last saved order. If the outcome is
 * unknown, the request may still commit on the server after any newer write, so nothing else is
 * sent: the lock stops every list that shares the URL and the user is asked to reload to see the
 * saved order.
 */
function createOrderSaver(url, sortable, lock = createLock(), drag = createDragState()) {
    let savedOrder = sortable.toArray()
    let pendingOrder = null
    let saving = false
    let rollingBack = false

    /** @throws if locking the lists fails; save() logs it. */
    async function send(order) {
        // Another list may have locked while this request was waiting for its turn.
        if (lock.locked) {
            return SKIPPED
        }
        const result = await postOrder(url, order)
        if (result === UNKNOWN) {
            // Lock here, before the next queued request can start.
            lock.engage()
        }
        return result
    }

    /** @throws if Sortable cannot restore the rows; save() logs it. */
    async function rollBack() {
        rollingBack = true
        // Sorting under an active drag would move its ghost instead of the row.
        await drag.whenIdle()
        sortable.sort(savedOrder)
        rollingBack = false
    }

    return async function save() {
        // A drop that ends while a rollback is waiting for it is about to be undone.
        if (lock.locked || rollingBack) {
            return
        }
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
                const result = await lock.run(() => send(order))
                if (result === SAVED) {
                    savedOrder = order
                    continue
                }
                pendingOrder = null
                if (result === REJECTED) {
                    await rollBack()
                    alert(gettext('The new order could not be saved. Please try again.'))
                } else if (result === UNKNOWN) {
                    alert(gettext('The new order could not be confirmed. Reload the page to see the saved order before reordering again.'))
                }
            }
        } catch (error) {
            // Sortable and the key handler do not await save(), so nothing above can handle this.
            console.error(`Handling the new order for ${url} failed`, error)
        } finally {
            pendingOrder = null
            saving = false
            rollingBack = false
        }
    }
}

/** Arrow keys on a focused handle move its row, as orga/js/dragsort.js does. */
function createKeyHandler(save) {
    return (event) => {
        if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') {
            return
        }
        const handle = event.target.closest('.dragsort-handle')
        if (!handle) {
            return
        }
        event.preventDefault()
        const row = handle.closest('[data-dnd-id]')
        const up = event.key === 'ArrowUp'
        const neighbour = up ? row.previousElementSibling : row.nextElementSibling
        if (!neighbour) {
            return
        }
        neighbour.insertAdjacentElement(up ? 'beforebegin' : 'afterend', row)
        // Moving a row drops its focus.
        handle.focus()
        save()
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
        const drag = createDragState()
        const sortable = Sortable.create(container, {
            handle: '.dragsort-handle',
            setData: setRowDragImage,
            dataIdAttr: 'data-dnd-id',
            animation: 150,
            ghostClass: 'dnd-sort-ghost',
            onStart: drag.start,
            onEnd: drag.end,
        })
        lock.lists.push(sortable)
        const save = createOrderSaver(url, sortable, lock, drag)
        sortable.option('onSort', save)
        container.addEventListener('keydown', createKeyHandler(save))
    })
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}

export { createDragState, createKeyHandler, createLock, createOrderSaver }
