/* global Sortable */

function getCsrfToken() {
    return document.querySelector('input[name=csrfmiddlewaretoken]')?.value ?? ''
}

async function saveOrder(container) {
    const url = container.dataset.dndUrl
    const ids = Array.from(container.querySelectorAll('[data-dnd-id]'), (row) => row.dataset.dndId)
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
    } catch (error) {
        console.error(`Saving the new order to ${url} failed`, error)
    }
}

document.querySelectorAll('[data-dnd-url]').forEach((container) => {
    Sortable.create(container, {
        handle: '.dnd-sort-handle',
        animation: 150,
        ghostClass: 'dnd-sort-ghost',
        onSort: () => saveOrder(container),
    })
})
