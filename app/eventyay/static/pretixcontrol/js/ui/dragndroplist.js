/* global Sortable, gettext */

const confirmedOrders = new WeakMap()
const scopeStates = new WeakMap()

function gettextSafe(msgid) {
    return typeof gettext === 'function' ? gettext(msgid) : msgid
}

function getCsrfToken() {
    const input = document.querySelector('[name=csrfmiddlewaretoken]')
    if (input && input.value) {
        return input.value
    }
    for (const name of ['eventyay_csrftoken', 'csrftoken', 'pretix_csrftoken']) {
        const parts = `; ${document.cookie}`.split(`; ${name}=`)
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

function getScopeState(scopeKey) {
    let state = scopeStates.get(scopeKey)
    if (!state) {
        state = { busy: false, sortables: [], errorBanner: null }
        scopeStates.set(scopeKey, state)
    }
    return state
}

function setScopeBusy(state, busy) {
    state.busy = busy
    for (const sortable of state.sortables) {
        sortable.option('disabled', busy)
    }
}

function getAlertAnchor(list) {
    return list.closest('.table-responsive') || list.closest('table') || list
}

function clearOrderError(state) {
    if (state.errorBanner) {
        state.errorBanner.remove()
        state.errorBanner = null
    }
}

function showOrderError(state, list, message) {
    const anchor = getAlertAnchor(list)
    if (!state.errorBanner || !state.errorBanner.isConnected) {
        const banner = document.createElement('div')
        banner.className = 'alert alert-danger dragsort-error'
        banner.setAttribute('role', 'alert')
        anchor.insertAdjacentElement('beforebegin', banner)
        state.errorBanner = banner
    }
    state.errorBanner.textContent = message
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

async function saveOrder(activeList, allLists) {
    const url = activeList.dataset.dndUrl
    const targetLists = getTargetLists(activeList, allLists)
    const state = getScopeState(targetLists[0])
    if (state.busy) {
        restoreOrder(targetLists)
        return
    }

    const snapshots = targetLists.map(list => ({
        list,
        rows: [...list.querySelectorAll(':scope > [data-dnd-id]')],
    }))
    const payload = {
        ids: snapshots.flatMap(({ rows }) => rows.map(row => row.dataset.dndId)),
        expected_ids: targetLists.flatMap(list =>
            (confirmedOrders.get(list) || []).map(row => row.dataset.dndId)
        ),
    }
    if (activeList.dataset.dndCategory !== undefined) {
        payload.category = activeList.dataset.dndCategory === '' ? null : activeList.dataset.dndCategory
    }

    clearOrderError(state)
    setScopeBusy(state, true)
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
            restoreOrder(targetLists)
            const fallback = gettextSafe(
                'The new order could not be saved. Your previous order has been restored.'
            )
            showOrderError(state, activeList, serverMessage || fallback)
            return
        }
        for (const { list, rows } of snapshots) {
            confirmedOrders.set(list, rows)
        }
        clearOrderError(state)
    } catch (error) {
        console.error('Could not confirm the new item order', { url, error })
        restoreOrder(targetLists)
        showOrderError(
            state,
            activeList,
            gettextSafe(
                'The connection was interrupted while saving. Your previous order has been restored. Please reload the page to confirm the current order.'
            )
        )
    } finally {
        setScopeBusy(state, false)
    }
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
        disableNativeHandleDrag(list)
        confirmedOrders.set(list, [...list.querySelectorAll(':scope > [data-dnd-id]')])

        const state = getScopeState(getTargetLists(list, lists)[0])
        const sortable = Sortable.create(list, {
            handle: '.dragsort-handle:not(.disabled)',
            draggable: '[data-dnd-id]',
            animation: 150,
            ghostClass: 'dragsort-ghost',
            chosenClass: 'dragsort-chosen',
            dragClass: 'dragsort-dragging',
            onUpdate: () => saveOrder(list, lists),
        })
        state.sortables.push(sortable)

        list.addEventListener('keydown', event => {
            if (state.busy || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return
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

function isUntouchedRuntimeRow(row) {
    if (!row.hasAttribute('data-formset-created-at-runtime')) {
        return false
    }
    for (const el of row.querySelectorAll('input, select, textarea')) {
        const type = (el.type || '').toLowerCase()
        const name = el.name || ''
        if (
            el.disabled ||
            type === 'hidden' ||
            type === 'submit' ||
            type === 'button' ||
            type === 'reset' ||
            name.endsWith('-id') ||
            name.endsWith('-ORDER') ||
            name.endsWith('-DELETE')
        ) {
            continue
        }
        if (type === 'checkbox' || type === 'radio') {
            if (el.checked !== el.defaultChecked) return false
        } else if (el.tagName === 'SELECT') {
            if (el.value !== '' && [...el.options].some(opt => opt.selected !== opt.defaultSelected)) {
                return false
            }
            if (el.value !== '' && [...el.options].every(opt => !opt.defaultSelected || opt.value === '')) {
                return false
            }
        } else if (el.value !== el.defaultValue) {
            return false
        }
    }
    return true
}

function restoreBoundFormsetOrder(body) {
    const activeForms = [...body.querySelectorAll(':scope > [data-formset-form]:not([data-formset-form-deleted])')]
    for (const row of activeForms) {
        const orderInput = row.querySelector('input[name$="-ORDER"]')
        if (orderInput && orderInput.defaultValue.trim() !== '') {
            orderInput.value = orderInput.defaultValue
        }
    }
    const entries = activeForms.map((row, index) => {
        const orderInput = row.querySelector('input[name$="-ORDER"]')
        const raw = orderInput ? orderInput.defaultValue.trim() : ''
        const order = /^\d+$/.test(raw) ? Number.parseInt(raw, 10) : Number.POSITIVE_INFINITY
        return { row, index, order }
    })
    if (entries.every(entry => entry.order === Number.POSITIVE_INFINITY)) {
        return
    }
    const sorted = [...entries].sort((a, b) => (a.order !== b.order ? a.order - b.order : a.index - b.index))
    if (sorted.some((entry, idx) => entry.row !== activeForms[idx])) {
        for (const entry of sorted) {
            body.appendChild(entry.row)
        }
    }
}

function syncFormsetOrder(body) {
    const activeForms = [...body.querySelectorAll(':scope > [data-formset-form]:not([data-formset-form-deleted])')]
    let pos = 1
    for (const row of activeForms) {
        const orderInput = row.querySelector('input[name$="-ORDER"]')
        if (!orderInput) continue
        if (isUntouchedRuntimeRow(row)) {
            orderInput.value = ''
        } else {
            orderInput.value = String(pos)
            pos += 1
        }
    }
}

let formsetsSortableInitialized = false

function initSortableFormsets() {
    if (formsetsSortableInitialized) return
    formsetsSortableInitialized = true

    for (const body of document.querySelectorAll('[data-formset-body][data-formset-sortable]')) {
        disableNativeHandleDrag(body)
        restoreBoundFormsetOrder(body)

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
            for (const row of body.querySelectorAll(':scope > [data-formset-form][data-formset-created-at-runtime]')) {
                const orderInput = row.querySelector('input[name$="-ORDER"]')
                if (orderInput && isUntouchedRuntimeRow(row)) {
                    orderInput.value = ''
                }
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
    initAjaxSortableLists()
    if (document.documentElement.dataset.formsetsInitialized === 'true') {
        initSortableFormsets()
    } else if (typeof window.jQuery === 'function' && window.jQuery.fn && window.jQuery.fn.formset) {
        document.addEventListener('eventyay:formsets-initialized', initSortableFormsets, { once: true })
    } else {
        initSortableFormsets()
    }
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}
