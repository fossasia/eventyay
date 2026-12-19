/* global Sortable, gettext */

const confirmedOrders = new WeakMap()
const scopeQueues = new WeakMap()
const extraRowSnapshots = new WeakMap()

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

function getScopeQueue(scopeKey) {
    let queue = scopeQueues.get(scopeKey)
    if (!queue) {
        queue = { pending: Promise.resolve(), epoch: 0 }
        scopeQueues.set(scopeKey, queue)
    }
    return queue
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

function findMatchingServerList(doc, liveList, liveIndex) {
    const candidates = [...doc.querySelectorAll('[data-dnd-url]')].filter(
        el =>
            el.dataset.dndUrl === liveList.dataset.dndUrl &&
            el.dataset.dndCategory === liveList.dataset.dndCategory
    )
    if (candidates.length === 1) {
        return candidates[0]
    }
    return candidates[liveIndex] || null
}

async function syncOrderFromServer(targetLists) {
    try {
        const response = await fetch(window.location.href, {
            method: 'GET',
            credentials: 'same-origin',
            headers: { Accept: 'text/html' },
            signal: AbortSignal.timeout(10000),
            redirect: 'error',
        })
        if (!response.ok) {
            return false
        }
        const html = await response.text()
        const doc = new DOMParser().parseFromString(html, 'text/html')

        for (let idx = 0; idx < targetLists.length; idx += 1) {
            const list = targetLists[idx]
            const serverList = findMatchingServerList(doc, list, idx)
            if (!serverList) {
                return false
            }
            const serverIds = [...serverList.querySelectorAll(':scope > [data-dnd-id]')].map(
                row => row.dataset.dndId
            )
            const liveRowsById = new Map(
                [...list.querySelectorAll(':scope > [data-dnd-id]')].map(row => [row.dataset.dndId, row])
            )
            const orderedRows = []
            for (const id of serverIds) {
                const row = liveRowsById.get(id)
                if (row) {
                    list.appendChild(row)
                    orderedRows.push(row)
                    liveRowsById.delete(id)
                }
            }
            for (const remainingRow of liveRowsById.values()) {
                list.appendChild(remainingRow)
                orderedRows.push(remainingRow)
            }
            confirmedOrders.set(list, orderedRows)
        }
        return true
    } catch {
        return false
    }
}

async function extractServerError(response) {
    try {
        const data = await response.json()
        if (data && typeof data.error === 'string') {
            return data.error
        }
    } catch {
        // Response body is not JSON; use fallback message.
    }
    return ''
}

function saveOrder(activeList, allLists) {
    const url = activeList.dataset.dndUrl
    const targetLists = getTargetLists(activeList, allLists)
    const queue = getScopeQueue(targetLists[0])
    const myEpoch = queue.epoch
    const snapshots = targetLists.map(list => ({
        list,
        rows: [...list.querySelectorAll(':scope > [data-dnd-id]')],
    }))
    const ids = snapshots.flatMap(({ rows }) => rows.map(row => row.dataset.dndId))

    clearOrderError(activeList)

    queue.pending = queue.pending.then(async () => {
        if (myEpoch !== queue.epoch) {
            return
        }

        const expectedIds = targetLists.flatMap(list =>
            (confirmedOrders.get(list) || []).map(row => row.dataset.dndId)
        )
        const payload = { ids, expected_ids: expectedIds }
        if (activeList.dataset.dndCategory !== undefined) {
            payload.category = activeList.dataset.dndCategory === '' ? null : activeList.dataset.dndCategory
        }

        let response
        try {
            response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify(payload),
                signal: AbortSignal.timeout(30000),
                redirect: 'error',
            })
        } catch (error) {
            // Transport/timeout failure: commit state on the server is ambiguous, so invalidate
            // queued moves and refresh the authoritative order from the server.
            console.error('Could not confirm the new item order due to a network error', { url, error })
            queue.epoch += 1
            const synced = await syncOrderFromServer(targetLists)
            if (synced) {
                showOrderError(
                    activeList,
                    gettextSafe(
                        'The connection was interrupted while saving. The displayed order has been refreshed from the server.'
                    )
                )
            } else {
                restoreOrder(targetLists)
                showOrderError(
                    activeList,
                    gettextSafe(
                        'The new order could not be confirmed due to a network error. Please reload the page to verify the current order.'
                    )
                )
            }
            return
        }

        if (!response.ok) {
            const serverMessage = await extractServerError(response)
            console.error('Could not save the new item order', {
                url,
                status: response.status,
                serverMessage,
            })
            queue.epoch += 1
            if (response.status === 409) {
                const synced = await syncOrderFromServer(targetLists)
                if (!synced) {
                    restoreOrder(targetLists)
                }
                const conflictFallback = gettextSafe(
                    'The order has changed since this page was loaded. Please reload and try again.'
                )
                showOrderError(activeList, serverMessage || conflictFallback)
            } else {
                restoreOrder(targetLists)
                const fallback = gettextSafe(
                    'The new order could not be saved. Your previous order has been restored.'
                )
                showOrderError(activeList, serverMessage || fallback)
            }
            return
        }

        for (const { list, rows } of snapshots) {
            confirmedOrders.set(list, rows)
        }
        clearOrderError(activeList)
    })
}

function moveAcrossPage(activeList, allLists, moveId, direction) {
    const url = activeList.dataset.dndUrl
    const targetLists = getTargetLists(activeList, allLists)
    const queue = getScopeQueue(targetLists[0])
    const myEpoch = queue.epoch

    clearOrderError(activeList)

    queue.pending = queue.pending.then(async () => {
        if (myEpoch !== queue.epoch) {
            return
        }

        const expectedIds = targetLists.flatMap(list =>
            (confirmedOrders.get(list) || []).map(row => row.dataset.dndId)
        )
        const payload = { move_id: moveId, direction, expected_ids: expectedIds }
        if (activeList.dataset.dndCategory !== undefined) {
            payload.category = activeList.dataset.dndCategory === '' ? null : activeList.dataset.dndCategory
        }

        let response
        try {
            response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify(payload),
                signal: AbortSignal.timeout(30000),
                redirect: 'error',
            })
        } catch (error) {
            console.error('Could not move item across pages due to a network error', { url, error })
            queue.epoch += 1
            showOrderError(
                activeList,
                gettextSafe(
                    'The new order could not be confirmed due to a network error. Please reload the page to verify the current order.'
                )
            )
            return
        }

        if (!response.ok) {
            const serverMessage = await extractServerError(response)
            queue.epoch += 1
            const fallback = gettextSafe('The new order could not be saved. Please reload and try again.')
            showOrderError(activeList, serverMessage || fallback)
            return
        }

        window.location.reload()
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
            if (neighbour) {
                neighbour.insertAdjacentElement(up ? 'beforebegin' : 'afterend', row)
                handle.focus()
                saveOrder(list, lists)
                return
            }
            if (up && list.dataset.dndHasPrev === 'true') {
                moveAcrossPage(list, lists, row.dataset.dndId, 'prev')
            } else if (!up && list.dataset.dndHasNext === 'true') {
                moveAcrossPage(list, lists, row.dataset.dndId, 'next')
            }
        })
    }
}

function getInitialFormsCount(body) {
    const container = body.closest('[data-formset]')
    if (!container) return 0
    const input = container.querySelector('input[name$="-INITIAL_FORMS"]')
    const parsed = input ? Number.parseInt(input.value, 10) : 0
    return Number.isNaN(parsed) ? 0 : parsed
}

function getFormIndex(orderInput) {
    if (!orderInput || !orderInput.name) return null
    const match = orderInput.name.match(/-(\d+)-ORDER$/)
    return match ? Number.parseInt(match[1], 10) : null
}

function getEditableControls(formRow) {
    return [...formRow.querySelectorAll('input, select, textarea')].filter(el => {
        if (el.disabled) return false
        const type = (el.type || '').toLowerCase()
        if (type === 'hidden' || type === 'submit' || type === 'button' || type === 'reset') {
            return false
        }
        const name = el.name || ''
        if (name.endsWith('-id') || name.endsWith('-ORDER') || name.endsWith('-DELETE')) {
            return false
        }
        return true
    })
}

function getControlValue(el) {
    const type = (el.type || '').toLowerCase()
    if (type === 'checkbox' || type === 'radio') {
        return el.checked
    }
    if (el.tagName === 'SELECT') {
        if (el.multiple) {
            return [...el.selectedOptions].map(opt => opt.value).join('\u0000')
        }
        return el.value
    }
    return el.value
}

function isInitialFormRow(formRow, initialFormsCount) {
    const idInput = formRow.querySelector('input[name$="-id"]')
    if (idInput && idInput.value.trim() !== '') {
        return true
    }
    const orderInput = formRow.querySelector('input[name$="-ORDER"]')
    const formIndex = getFormIndex(orderInput)
    if (formIndex !== null && formIndex < initialFormsCount) {
        return true
    }
    return Boolean(orderInput && orderInput.defaultValue.trim() !== '')
}

function snapshotExtraRow(formRow, initialFormsCount) {
    if (extraRowSnapshots.has(formRow) || isInitialFormRow(formRow, initialFormsCount)) {
        return
    }
    const snapshot = new Map()
    for (const control of getEditableControls(formRow)) {
        snapshot.set(control, getControlValue(control))
    }
    extraRowSnapshots.set(formRow, snapshot)
}

function shouldAssignOrder(formRow, initialFormsCount) {
    if (isInitialFormRow(formRow, initialFormsCount)) {
        return true
    }
    const snapshot = extraRowSnapshots.get(formRow)
    for (const control of getEditableControls(formRow)) {
        if (snapshot && snapshot.has(control)) {
            if (getControlValue(control) !== snapshot.get(control)) {
                return true
            }
            continue
        }
        const type = (control.type || '').toLowerCase()
        if (type === 'checkbox' || type === 'radio') {
            if (control.checked !== control.defaultChecked) return true
        } else if (control.tagName === 'SELECT') {
            if ([...control.options].some(opt => opt.selected !== opt.defaultSelected)) return true
        } else if (control.value !== control.defaultValue) {
            return true
        }
    }
    return false
}

function restoreFormsetDomOrder(body) {
    const activeForms = [...body.querySelectorAll(':scope > [data-formset-form]:not([data-formset-form-deleted])')]
    const entries = activeForms.map((row, index) => {
        const orderInput = row.querySelector('input[name$="-ORDER"]')
        const raw = orderInput ? orderInput.value.trim() : ''
        const order = /^\d+$/.test(raw) ? Number.parseInt(raw, 10) : Number.POSITIVE_INFINITY
        return { row, index, order }
    })
    if (entries.every(entry => entry.order === Number.POSITIVE_INFINITY)) {
        return
    }
    const sorted = [...entries].sort((a, b) => (a.order !== b.order ? a.order - b.order : a.index - b.index))
    const changed = sorted.some((entry, idx) => entry.row !== activeForms[idx])
    if (changed) {
        for (const entry of sorted) {
            body.appendChild(entry.row)
        }
    }
}

function syncFormsetOrder(body) {
    const initialFormsCount = getInitialFormsCount(body)
    const activeForms = [...body.querySelectorAll(':scope > [data-formset-form]:not([data-formset-form-deleted])')]
    let orderPosition = 1
    for (const formRow of activeForms) {
        const orderInput = formRow.querySelector('input[name$="-ORDER"]')
        if (!orderInput) continue
        if (shouldAssignOrder(formRow, initialFormsCount)) {
            orderInput.value = String(orderPosition)
            orderPosition += 1
        } else {
            orderInput.value = ''
        }
    }
}

function initSortableFormsets() {
    const bodies = [...document.querySelectorAll('[data-formset-body][data-formset-sortable]')]
    for (const body of bodies) {
        const initialFormsCount = getInitialFormsCount(body)
        disableNativeHandleDrag(body)
        restoreFormsetDomOrder(body)
        for (const row of body.querySelectorAll(':scope > [data-formset-form]')) {
            snapshotExtraRow(row, initialFormsCount)
        }

        Sortable.create(body, {
            handle: '.dragsort-handle:not(.disabled)',
            draggable: '[data-formset-form]:not([data-formset-form-deleted])',
            animation: 150,
            ghostClass: 'dragsort-ghost',
            chosenClass: 'dragsort-chosen',
            dragClass: 'dragsort-dragging',
            onUpdate: () => {
                body.dataset.formsetReordered = 'true'
                syncFormsetOrder(body)
            },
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
            body.dataset.formsetReordered = 'true'
            syncFormsetOrder(body)
        })

        const observer = new MutationObserver(() => {
            disableNativeHandleDrag(body)
            const currentInitialCount = getInitialFormsCount(body)
            for (const row of body.querySelectorAll(':scope > [data-formset-form]')) {
                snapshotExtraRow(row, currentInitialCount)
            }
        })
        observer.observe(body, { childList: true })

        const parentForm = body.closest('form')
        if (parentForm) {
            parentForm.addEventListener('submit', () => {
                if (body.dataset.formsetReordered === 'true') {
                    syncFormsetOrder(body)
                }
            })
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
