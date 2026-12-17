/* global Sortable, gettext */

let pendingSave = Promise.resolve()

function saveOrder(url, lists) {
    // The endpoint replaces the whole order, including the other section of the form.
    const ids = lists.filter(list => list.dataset.dndUrl === url)
        .flatMap(list => [...list.querySelectorAll('[data-dnd-id]')].map(row => row.dataset.dndId))

    pendingSave = pendingSave.then(async () => {
        try {
            const response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': document.querySelector('[name=csrfmiddlewaretoken]').value,
                },
                body: JSON.stringify({ ids }),
                signal: AbortSignal.timeout(30000),
                redirect: 'error',
            })
            if (!response.ok) throw new Error(`HTTP ${response.status}`)
        } catch (error) {
            console.error('Could not confirm the question order', error)
            window.alert(gettext('The new order could not be saved. Reload the page and try again.'))
        }
    })
}

function initDragAndDropLists() {
    // django-compressor strips module deferral in production, so query only after DOM is ready.
    const lists = [...document.querySelectorAll('[data-dnd-url]')]
    for (const list of lists) {
        // Sortable makes the row draggable. Native button dragging would move just the icon.
        for (const handle of list.querySelectorAll('.dragsort-handle')) handle.draggable = false

        Sortable.create(list, {
            handle: '.dragsort-handle',
            onUpdate: () => saveOrder(list.dataset.dndUrl, lists),
        })

        list.addEventListener('keydown', event => {
            if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
            const handle = event.target.closest('.dragsort-handle')
            if (!handle) return
            event.preventDefault()
            const row = handle.closest('[data-dnd-id]')
            const up = event.key === 'ArrowUp'
            const neighbour = up ? row.previousElementSibling : row.nextElementSibling
            if (!neighbour) return
            neighbour.insertAdjacentElement(up ? 'beforebegin' : 'afterend', row)
            handle.focus()
            saveOrder(list.dataset.dndUrl, lists)
        })
    }
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDragAndDropLists)
} else {
    initDragAndDropLists()
}
