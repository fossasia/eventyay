/* global Sortable, gettext, interpolate */

const LIST_SELECTOR = '[data-dnd-url]'
const DEFAULT_HANDLE_SELECTOR = '.dragsort-handle'

const instances = new WeakMap()
// Keyed by reorder URL so they survive lists being replaced and initialized again.
const pendingSaves = new Map()
const failureRegions = new Map()
const activeGroups = new Map()
const lastSavedAt = new Map()
const reloadRequired = new Set()

function csrfToken() {
    const input = document.querySelector('[name=csrfmiddlewaretoken]')
    if (input?.value) return input.value
    const cookie = document.cookie.split('; ').find(part => part.startsWith('eventyay_csrftoken='))
    return cookie ? decodeURIComponent(cookie.slice('eventyay_csrftoken='.length)) : ''
}

function collectLists(root) {
    if (typeof root?.querySelectorAll !== 'function') return []
    const lists = [...root.querySelectorAll(LIST_SELECTOR)]
    if (root.matches?.(LIST_SELECTOR)) lists.unshift(root)
    return lists
}

function rows(list) {
    return [...list.querySelectorAll(':scope > [data-dnd-id]')]
}

function activeRows(list) {
    return rows(list).filter(row => !row.hasAttribute('data-formset-form-deleted'))
}

function syncFormOrder(list) {
    if (!list.hasAttribute('data-formset-body')) return
    // Keep Django's form prefixes and unsaved field values attached to their rows.
    rows(list).forEach((row, index) => {
        row.querySelector('input[name$="-ORDER"]').value = index + 1
    })
}

function restoreBoundFormsets() {
    for (const list of document.querySelectorAll('[data-dnd-bound]')) {
        // The formset plugin binds controls by form index and prefills ORDER on startup.
        // Move the original nodes only after it has finished binding.
        const ranked = rows(list).map(row => {
            const order = row.querySelector('input[name$="-ORDER"]').defaultValue
            return { row, position: order === '' || !Number.isFinite(Number(order)) ? Infinity : Number(order) }
        })
        ranked.sort((a, b) => a.position - b.position)
        list.append(...ranked.map(({ row }) => row))
        syncFormOrder(list)
    }
}

async function readSavedOrder(list, url) {
    try {
        const response = await fetch(window.location.href, {
            cache: 'no-store',
            redirect: 'error',
            signal: AbortSignal.timeout(5000),
        })
        if (!response.ok) return null
        const page = new DOMParser().parseFromString(await response.text(), 'text/html')
        const saved = [...page.querySelectorAll('[data-dnd-url]')].find(group => group.dataset.dndUrl === url)
        if (!saved) return null
        const local = new Map(rows(list).map(row => [row.dataset.dndId, row]))
        const ids = rows(saved).map(row => row.dataset.dndId)
        if (ids.length !== local.size || ids.some(id => !local.has(id))) return null
        list.append(...ids.map(id => local.get(id)))
        return ids
    } catch (error) {
        console.error('Could not check the saved order', url, error)
        return null
    }
}

function initGroup(lists, options) {
    // Customer and attendee questions share one endpoint and one order.
    const url = lists[0].dataset.dndUrl
    const handleSelector = options.handleSelector || DEFAULT_HANDLE_SELECTOR
    const savedRows = () => lists.flatMap(rows).filter(row => row.dataset.dndId)
    const savedIds = () => savedRows().map(row => row.dataset.dndId)
    const version = lists[0].closest('[data-formset]')?.querySelector('[data-dnd-version]')
    let previous = savedIds()
    let saving = false
    let needsReload = false
    const form = lists[0].closest('form')
    const onSubmit = event => {
        if (saving || needsReload || pendingSaves.has(url)) {
            event.preventDefault()
            return
        }
        for (const list of lists) syncFormOrder(list)
    }
    form?.addEventListener('submit', onSubmit)
    const status = document.createElement('div')
    status.className = 'sr-only'
    status.setAttribute('role', 'status')
    const container = lists[0].closest('table') || lists[0]
    const failure = document.createElement('div')
    failure.className = 'alert alert-danger'
    failure.setAttribute('role', 'alert')
    failure.hidden = true
    container.before(status, failure)
    if (url) failureRegions.set(url, failure)
    const sortables = []

    async function moved(list, row, next) {
        syncFormOrder(list)
        const ids = savedIds()
        const previousIds = previous
        const handle = row.querySelector(handleSelector)
        const visible = activeRows(list)
        const position = interpolate(gettext('Position %s of %s.'), [visible.indexOf(row) + 1, visible.length])
        // A new form has no database identity until the parent form is submitted.
        if (!url || ids.every((id, index) => id === previous[index])) {
            status.textContent = position + ' ' + gettext('Save the form to keep this order.')
            return
        }

        failure.hidden = true
        saving = true
        for (const sortable of sortables) sortable.option('disabled', true)
        list.setAttribute('aria-busy', 'true')
        let response
        let settle
        let outcome = { uncertain: false }
        const pending = pendingSaves.get(url)
        const completion = new Promise(resolve => { settle = resolve })
        pendingSaves.set(url, completion)
        try {
            // Serialize saves per URL across DOM replacements without forging `previous` for stale markup.
            if (pending) {
                const prior = await pending
                if (needsReload || prior?.uncertain) {
                    needsReload = true
                    outcome = { uncertain: Boolean(prior?.uncertain) }
                    list.insertBefore(row, next)
                    syncFormOrder(list)
                    return
                }
            }
            response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken(),
                },
                body: JSON.stringify({ ids, previous }),
                signal: AbortSignal.timeout(30000),
                redirect: 'error',
            })
            if (!response.ok) throw new Error(`HTTP ${response.status}`)
            let confirmedIds = ids
            if (version && response.status === 200) {
                const { ids: canonical } = await response.json()
                if (!Array.isArray(canonical) || canonical.length !== ids.length
                    || canonical.some(id => typeof id !== 'string' || !id)
                    || new Set(canonical).size !== canonical.length) {
                    throw new Error('Invalid canonical order in reorder response')
                }
                confirmedIds = canonical
                savedRows().forEach((item, index) => { item.dataset.dndId = canonical[index] })
            }
            previous = confirmedIds
            lastSavedAt.set(url, performance.now())
            ;(failureRegions.get(url) ?? failure).hidden = true
            if (version) version.value = previous.join(',')
            status.textContent = position + ' ' + (visible.some(item => !item.dataset.dndId)
                ? gettext('Save the form to keep this order.')
                : gettext('Order saved.'))
            try {
                options.onSaveSuccess?.({ list, url, ids: confirmedIds, response })
            } catch (callbackError) {
                console.error('Drag-and-drop onSaveSuccess callback failed', url, callbackError)
            }
        } catch (error) {
            console.error('Could not save the order', url, error)
            list.insertBefore(row, next)
            syncFormOrder(list)
            const uncertain = !response || response.ok || response.status >= 500
            const confirmed = response?.status >= 500 && !form ? await readSavedOrder(list, url) : null
            // After a destroy and re-init, report through the alert that is still on the page.
            const alert = failureRegions.get(url) ?? failure
            const active = url ? activeGroups.get(url) : null
            if (confirmed) {
                previous = confirmed
                if (active && active !== group && active.lists.includes(list)) {
                    active.syncPrevious(confirmed)
                }
                alert.textContent = gettext('The save response could not be confirmed. The saved order is shown below.')
            } else if (uncertain) {
                needsReload = true
                reloadRequired.add(url)
                outcome = { uncertain: true }
                if (active && active !== group) active.requireReload()
                alert.textContent = gettext('The save could not be confirmed. Reload the page to check the saved order before making more changes.')
            } else {
                if (active && active !== group && active.lists.includes(list)) {
                    active.syncPrevious(previous)
                }
                alert.textContent = gettext('Could not save the new order. The previous order has been restored. Reload the page and try again.')
            }
            handle.focus()
            alert.hidden = false
            alert.scrollIntoView({ block: 'center' })
            try {
                options.onSaveError?.({ list, url, ids, previousIds, error })
            } catch (callbackError) {
                console.error('Drag-and-drop onSaveError callback failed', url, callbackError)
            }
        } finally {
            if (pendingSaves.get(url) === completion) pendingSaves.delete(url)
            settle(outcome)
            list.removeAttribute('aria-busy')
            if (!needsReload) {
                for (const sortable of sortables) sortable.option('disabled', false)
            }
            saving = false
        }
    }

    const listeners = []
    for (const list of lists) {
        let next
        const onFocusIn = event => {
            if (event.target.matches(handleSelector)) {
                event.target.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown Home End')
            }
        }
        sortables.push(Sortable.create(list, {
            handle: handleSelector,
            draggable: '[data-dnd-id]',
            ghostClass: 'reorder-placeholder',
            animation: options.animation ?? 0,
            onChoose({ item }) {
                // Let Sortable drag the entire row, including dynamically added forms.
                item.querySelector(handleSelector).draggable = false
                next = item.nextSibling
            },
            onUpdate: ({ item }) => moved(list, item, next),
        }))

        const onKeyDown = event => {
            const handle = event.target.closest(handleSelector)
            if (!handle || !['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
            const row = handle.closest('[data-dnd-id]')
            const active = activeRows(list)
            const index = active.indexOf(row)
            if (index === -1) return
            event.preventDefault()
            if (saving || needsReload) return
            const target = {
                ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: active.length - 1,
            }[event.key]
            if (!active[target] || target === index) return
            const originalNext = row.nextSibling
            active[target].insertAdjacentElement(target < index ? 'beforebegin' : 'afterend', row)
            handle.focus()
            moved(list, row, originalNext)
        }
        list.addEventListener('focusin', onFocusIn)
        list.addEventListener('keydown', onKeyDown)
        listeners.push([list, onFocusIn, onKeyDown])
    }

    const group = {
        lists,
        options,
        syncPrevious(nextPrevious) {
            const current = savedIds()
            const expected = new Set(nextPrevious)
            if (current.length === expected.size && current.every(id => expected.has(id))) {
                previous = nextPrevious.slice()
            }
        },
        requireReload() {
            needsReload = true
            for (const sortable of sortables) sortable.option('disabled', true)
        },
        destroy() {
            for (const [list, onFocusIn, onKeyDown] of listeners) {
                list.removeEventListener('focusin', onFocusIn)
                list.removeEventListener('keydown', onKeyDown)
                instances.delete(list)
            }
            for (const sortable of sortables) sortable.destroy()
            form?.removeEventListener('submit', onSubmit)
            if (failureRegions.get(url) === failure) failureRegions.delete(url)
            if (activeGroups.get(url) === group) activeGroups.delete(url)
            status.remove()
            failure.remove()
        },
    }
    if (url && lists.some(list => list.isConnected !== false)) activeGroups.set(url, group)
    for (const list of lists) instances.set(list, group)
    if (reloadRequired.has(url)) {
        group.requireReload()
        failure.textContent = gettext('The save could not be confirmed. Reload the page to check the saved order before making more changes.')
        failure.hidden = false
    }
}

const OPTION_KEYS = ['handleSelector', 'animation', 'onSaveSuccess', 'onSaveError']

function sameOptions(a, b) {
    return OPTION_KEYS.every(key => a[key] === b[key])
}

function initDragAndDropLists(root = document, options = {}) {
    const groups = new Map()
    const rootLists = collectLists(root)
    for (const list of rootLists) {
        const url = list.dataset.dndUrl
        const key = url || list
        if (groups.has(key)) continue
        // Lists sharing a URL share one saved order, so they are set up and torn down together,
        // even when only some of them are inside `root`.
        const candidates = list.isConnected ? [...document.querySelectorAll(LIST_SELECTOR)] : rootLists
        groups.set(key, url ? candidates.filter(other => other.dataset.dndUrl === url) : [list])
    }
    for (const lists of groups.values()) {
        const group = instances.get(lists[0])
        if (group && group.lists.length === lists.length && lists.every(list => instances.get(list) === group)
            && sameOptions(group.options, options)) continue
        for (const list of lists) instances.get(list)?.destroy()
        initGroup(lists, options)
    }
}

// Destroys every group with a list inside `root`, including its members outside `root`.
function destroyDragAndDropLists(root = document) {
    for (const list of collectLists(root)) instances.get(list)?.destroy()
}

function getLastSavedAt(url) {
    return lastSavedAt.get(url) ?? 0
}

window.EventyayDragAndDrop = { initDragAndDropLists, destroyDragAndDropLists, getLastSavedAt }

// django-compressor can drop module deferral in production, so wait for the DOM when needed.
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => initDragAndDropLists())
} else {
    initDragAndDropLists()
}

if (document.documentElement.dataset.eventyayFormsetsReady) {
    restoreBoundFormsets()
} else {
    document.addEventListener('eventyay:formsets-ready', restoreBoundFormsets, { once: true })
}
