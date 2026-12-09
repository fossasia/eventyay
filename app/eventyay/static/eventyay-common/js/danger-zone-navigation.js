const clearDirtyForms = () => {
    document.querySelectorAll('form').forEach((form) => {
        // formTools keeps the unsaved state, so ask it to accept the current values.
        window.eventyayFormChanges?.markClean(form)
        form.classList.remove('dirty')
    })
}

const initDangerZoneNavigation = () => {
    const dangerZone = document.getElementById('danger-zone-tab')
    if (!dangerZone) {
        return
    }
    dangerZone.addEventListener('click', (event) => {
        const link = event.target instanceof Element ? event.target.closest('a[href]') : null
        if (!link || link.classList.contains('disabled')) {
            return
        }
        clearDirtyForms()
    })
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDangerZoneNavigation, { once: true })
} else {
    initDangerZoneNavigation()
}
