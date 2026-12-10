// Quick buttons for the announcement "Show Until" field: forever, +10min, +30min, +1h, +24h.
// Holding Shift subtracts instead of adding, like the former video admin page.
// Values are event-local "YYYY-MM-DDTHH:MM" strings; the arithmetic runs on UTC fields
// so the browser timezone never shifts them.

const pad = (value) => String(value).padStart(2, '0')

function parseLocal(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || '')
    if (!match) return null
    const [, year, month, day, hour, minute] = match.map(Number)
    return new Date(Date.UTC(year, month - 1, day, hour, minute))
}

function formatLocal(date) {
    return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}` +
        `T${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`
}

function setup(form) {
    const input = form.querySelector('input[type="datetime-local"]')
    if (!input) return
    const clearButton = form.querySelector('[data-show-until-clear]')
    const operators = form.querySelectorAll('[data-show-until-operator]')
    const renderedAt = Date.now()
    const serverNow = parseLocal(form.dataset.now)
    let subtract = false

    const currentNow = () => {
        const base = serverNow || new Date()
        const elapsedMinutes = Math.floor((Date.now() - renderedAt) / 60000)
        return new Date(base.getTime() + elapsedMinutes * 60000)
    }
    const refreshSelected = () => clearButton?.classList.toggle('selected', !input.value)
    const setSubtract = (value) => {
        subtract = value
        operators.forEach((el) => { el.textContent = value ? '–' : '+' })
    }

    clearButton?.addEventListener('click', () => {
        input.value = ''
        refreshSelected()
    })
    form.querySelectorAll('[data-show-until-minutes]').forEach((button) => {
        button.addEventListener('click', () => {
            const minutes = Number(button.dataset.showUntilMinutes) * (subtract ? -1 : 1)
            const base = parseLocal(input.value) || currentNow()
            input.value = formatLocal(new Date(base.getTime() + minutes * 60000))
            refreshSelected()
        })
    })
    input.addEventListener('input', refreshSelected)
    document.addEventListener('keydown', (event) => { if (event.key === 'Shift') setSubtract(true) })
    document.addEventListener('keyup', (event) => { if (event.key === 'Shift') setSubtract(false) })
    window.addEventListener('blur', () => setSubtract(false))
    refreshSelected()
}

document.querySelectorAll('[data-announcement-show-until]').forEach(setup)
