/* global Sortable, gettext */

let pendingSave = Promise.resolve()
const confirmedOrders = new WeakMap()

function gettextSafe(msgid) {
    if (typeof gettext === 'function') {
        return gettext(msgid)
    }
    return msgid
}

function getCsrfToken() {
    const input = document.querySelector('[name=csrfmiddlewaretoken]')
    if (input && input.value) {
        return input.value
    }
    for (const name of ['eventyay_csrftoken', 'csrftoken', 'pretix_csrftoken']) {
        const value = `; ${document.cookie}`
        const parts = value.split(`; ${name}=`)
        if (parts.length === 2) {
            return decodeURIComponent(parts.pop().split(';').shift())
        }
    }
    return ''
}

function getTargetLists(activeList, allLists) {
    if (activeList.dataset.dndCategory !== undefined || activeList.dataset.dndScope === 'list') {
        return [activeList]
    }
    return allLists.filter(list => list.dataset.dndUrl === activeList.dataset.dndUrl)
}

function getAlertAnchor(list) {
    return list.closest('.table-responsive') || list.closest('table') || list
}

function clearOrderError(list) {
    const anchor = getAlertAnchor(list)
    const prev = anchor.previousElementSibling
    if (prev && prev.classList.contains('dragsort-error')) {
        prev.remove()
    }
}

function showOrderError(list, message) {
    const anchor = getAlertAnchor(list)
    let banner = anchor.previousElementSibling
    if (!banner || !banner.classList.contains('dragsort-error')) {
        banner = document.createElement('div')
        banner.className = 'alert alert-danger dragsort-error'
        banner.setAttribute('role', 'alert')
        anchor.insertAdjacentElement('beforebegin', banner)
    }
    banner.textContent = message
}

function restoreOrder(targetLists) {
    for (const list of targetLists) {
        const previousRows = confirmedOrders.get(list)
        if (!previousRows) continue
        for (const row of previousRows) {
            if (row.parentElement === list) {
                list.appendChild(row)
            }
        }
    }
}

function saveOrder(activeList, allLists) {
    const url = activeList.dataset.dndUrl
    const targetLists = getTargetLists(activeList, allLists)
    const snapshots = targetLists.map(list => ({
        list,
        rows: [...list.querySelectorAll(':scope > [data-dnd-id]')],
    }))
    const ids = snapshots.flatMap(({ rows }) => rows.map(row => row.dataset.dndId))
    const payload = { ids }
    if (activeList.dataset.dndCategory !== undefined) {
        payload.category = activeList.dataset.dndCategory === '' ? null : activeList.dataset.dndCategory
    }

    clearOrderError(activeList)

    pendingSave = pendingSave.then(async () => {
        try {
            const response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify(payload),
                signal: AbortSignal.timeout(30000),
                redirect: 'error',
            })
            if (!response.ok) {
                let serverMessage = ''
                try {
                    const data = await response.json()
                    if (data && typeof data.error === 'string') {
                        serverMessage = data.error
                    }
                } catch {
                    serverMessage = ''
                }
                const err = new Error(serverMessage || `HTTP ${response.status}`)
                err.userMessage = serverMessage
                throw err
            }
            for (const { list, rows } of snapshots) {
                confirmedOrders.set(list, rows)
            }
            clearOrderError(activeList)
        } catch (error) {
            console.error('Could not save the new item order', { url, error })
            restoreOrder(targetLists)
            const fallback = gettextSafe('The new order could not be saved. Your previous order has been restored.')
            showOrderError(activeList, error.userMessage || fallback)
        }
    })
}

function disableNativeHandleDrag(container) {
    for (const handle of container.querySelectorAll('.dragsort-handle')) {
        handle.draggable = false
    }
}

function findAdjacentItem(row, selector, up) {
    let sibling = up ? row.previousElementSibling : row.nextElementSibling
    while (sibling) {
        if (sibling.matches(selector)) {
            return sibling
        }
        sibling = up ? sibling.previousElementSibling : sibling.nextElementSibling
    }
    return null
}

function initAjaxSortableLists() {
    const lists = [...document.querySelectorAll('[data-dnd-url]')]
    for (const list of lists) {
        // Sortable makes the row draggable. Native button dragging would move just the icon.
        disableNativeHandleDrag(list)
        confirmedOrders.set(list, [...list.querySelectorAll(':scope > [data-dnd-id]')])

        Sortable.create(list, {
            handle: '.dragsort-handle:not(.disabled)',
            draggable: '[data-dnd-id]',
            animation: 150,
            ghostClass: 'dragsort-ghost',
            chosenClass: 'dragsort-chosen',
            dragClass: 'dragsort-dragging',
            onUpdate: () => saveOrder(list, lists),
        })

        list.addEventListener('keydown', event => {
            if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
            const handle = event.target.closest('.dragsort-handle')
            if (!handle || handle.disabled || handle.classList.contains('disabled')) return
            const row = handle.closest('[data-dnd-id]')
            if (!row || row.parentElement !== list) return
            event.preventDefault()
            const up = event.key === 'ArrowUp'
            const neighbour = findAdjacentItem(row, '[data-dnd-id]', up)
            if (!neighbour) return
            neighbour.insertAdjacentElement(up ? 'beforebegin' : 'afterend', row)
            handle.focus()
            saveOrder(list, lists)
        })
    }
}

function syncFormsetOrder(body) {
    const activeForms = [...body.querySelectorAll(':scope > [data-formset-form]:not([data-formset-form-deleted])')]
    activeForms.forEach((formRow, index) => {
        const orderInput = formRow.querySelector('input[name$="-ORDER"]')
        if (orderInput) {
            orderInput.value = String(index + 1)
        }
    })
}

function initSortableFormsets() {
    const bodies = [...document.querySelectorAll('[data-formset-body][data-formset-sortable]')]
    for (const body of bodies) {
        disableNativeHandleDrag(body)
        syncFormsetOrder(body)

        Sortable.create(body, {
            handle: '.dragsort-handle:not(.disabled)',
            draggable: '[data-formset-form]:not([data-formset-form-deleted])',
            animation: 150,
            ghostClass: 'dragsort-ghost',
            chosenClass: 'dragsort-chosen',
            dragClass: 'dragsort-dragging',
            onUpdate: () => syncFormsetOrder(body),
        })

        body.addEventListener('keydown', event => {
            if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
            const handle = event.target.closest('.dragsort-handle')
            if (!handle || handle.disabled || handle.classList.contains('disabled')) return
            const row = handle.closest('[data-formset-form]')
            if (!row || row.parentElement !== body) return
            event.preventDefault()
            const up = event.key === 'ArrowUp'
            const neighbour = findAdjacentItem(row, '[data-formset-form]:not([data-formset-form-deleted])', up)
            if (!neighbour) return
            neighbour.insertAdjacentElement(up ? 'beforebegin' : 'afterend', row)
            handle.focus()
            syncFormsetOrder(body)
        })

        const observer = new MutationObserver(() => {
            disableNativeHandleDrag(body)
            syncFormsetOrder(body)
        })
        observer.observe(body, { childList: true })

        const parentForm = body.closest('form')
        if (parentForm) {
            parentForm.addEventListener('submit', () => syncFormsetOrder(body))
        }
    }
}

function initDragAndDropLists() {
    // django-compressor strips module deferral in production, so query only after DOM is ready.
    initAjaxSortableLists()
    initSortableFormsets()
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}
