/* global Sortable */

function gettextSafe(msgid) {
    return typeof gettext === 'function' ? gettext(msgid) : msgid
}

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
 * Saves one request at a time, always sending the list's current order, so an older request
 * can never overwrite a newer one. If a save fails, the rows go back to the last saved order.
 */
function createOrderSaver(url, sortable) {
    let savedOrder = sortable.toArray()
    let saving = false
    let dirty = false

    return async function save() {
        dirty = true
        if (saving) {
            return
        }
        saving = true
        while (dirty) {
            dirty = false
            const order = sortable.toArray()
            if (await postOrder(url, order)) {
                savedOrder = order
            } else {
                dirty = false
                sortable.sort(savedOrder)
                alert(gettextSafe('The new order could not be saved. Please try again.'))
            }
        }
        saving = false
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
