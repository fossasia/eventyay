/* global Sortable, gettext, interpolate */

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

function initGroup(lists) {
    // Customer and attendee questions share one endpoint and one order.
    const url = lists[0].dataset.dndUrl
    const savedRows = () => lists.flatMap(rows).filter(row => row.dataset.dndId)
    const savedIds = () => savedRows().map(row => row.dataset.dndId)
    const version = lists[0].closest('[data-formset]')?.querySelector('[data-dnd-version]')
    let previous = savedIds()
    let saving = false
    let needsReload = false
    const form = lists[0].closest('form')
    form?.addEventListener('submit', event => {
        if (saving || needsReload) {
            event.preventDefault()
            return
        }
        for (const list of lists) syncFormOrder(list)
    })
    const status = document.createElement('div')
    status.className = 'sr-only'
    status.setAttribute('role', 'status')
    const container = lists[0].closest('table') || lists[0]
    const failure = document.createElement('div')
    failure.className = 'alert alert-danger'
    failure.setAttribute('role', 'alert')
    failure.hidden = true
    container.before(status, failure)
    const sortables = []

    async function moved(list, row, next) {
        syncFormOrder(list)
        const ids = savedIds()
        const handle = row.querySelector('.dragsort-handle')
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
        try {
            response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': document.querySelector('[name=csrfmiddlewaretoken]')?.value ?? '',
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
            if (version) version.value = previous.join(',')
            status.textContent = position + ' ' + (visible.some(item => !item.dataset.dndId)
                ? gettext('Save the form to keep this order.')
                : gettext('Order saved.'))
        } catch (error) {
            console.error('Could not save the order', url, error)
            list.insertBefore(row, next)
            syncFormOrder(list)
            const uncertain = !response || response.ok || response.status >= 500
            const confirmed = response?.status >= 500 && !form ? await readSavedOrder(list, url) : null
            if (confirmed) {
                previous = confirmed
                failure.textContent = gettext('The save response could not be confirmed. The saved order is shown below.')
            } else if (uncertain) {
                needsReload = true
                failure.textContent = gettext('The save could not be confirmed. Reload the page to check the saved order before making more changes.')
            } else {
                failure.textContent = gettext('Could not save the new order. The previous order has been restored. Reload the page and try again.')
            }
            handle.focus()
            failure.hidden = false
            failure.scrollIntoView({ block: 'center' })
        } finally {
            list.removeAttribute('aria-busy')
            if (!needsReload) {
                for (const sortable of sortables) sortable.option('disabled', false)
            }
            saving = false
        }
    }

    for (const list of lists) {
        let next
        list.addEventListener('focusin', event => {
            if (event.target.matches('.dragsort-handle')) {
                event.target.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown Home End')
            }
        })
        sortables.push(Sortable.create(list, {
            handle: '.dragsort-handle',
            draggable: '[data-dnd-id]',
            ghostClass: 'reorder-placeholder',
            onChoose({ item }) {
                // Let Sortable drag the entire row, including dynamically added forms.
                item.querySelector('.dragsort-handle').draggable = false
                next = item.nextSibling
            },
            onUpdate: ({ item }) => moved(list, item, next),
        }))

        list.addEventListener('keydown', event => {
            const handle = event.target.closest('.dragsort-handle')
            if (!handle || !['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
            event.preventDefault()
            if (saving || needsReload) return
            const row = handle.closest('[data-dnd-id]')
            const active = activeRows(list)
            const index = active.indexOf(row)
            const target = {
                ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: active.length - 1,
            }[event.key]
            if (!active[target] || target === index) return
            const originalNext = row.nextSibling
            active[target].insertAdjacentElement(target < index ? 'beforebegin' : 'afterend', row)
            handle.focus()
            moved(list, row, originalNext)
        })
    }
}

function initDragAndDropLists() {
    const groups = new Map()
    for (const list of document.querySelectorAll('[data-dnd-url]')) {
        const key = list.dataset.dndUrl || list
        if (!groups.has(key)) groups.set(key, [])
        groups.get(key).push(list)
    }
    for (const lists of groups.values()) initGroup(lists)
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}

if (document.documentElement.dataset.eventyayFormsetsReady) {
    restoreBoundFormsets()
} else {
    document.addEventListener('eventyay:formsets-ready', restoreBoundFormsets, { once: true })
}
