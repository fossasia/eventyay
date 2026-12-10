// Quick buttons for the announcement "Show Until" field: forever, +10min, +30min, +1h, +24h.
// Holding Shift subtracts instead of adding, like the former video admin page.
// The field holds event-local "YYYY-MM-DDTHH:MM" text. The buttons add real elapsed time, so
// the value is turned into an instant in the event timezone first, then back into local text.
// That keeps "+24h" at 24 hours across a daylight saving change, as the old page did.

const pad = (value) => String(value).padStart(2, '0')
const MINUTE = 60000

// Wall-clock fields of a "YYYY-MM-DDTHH:MM" string, as milliseconds in a UTC calendar.
function parseWall(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || '')
    if (!match) return null
    const [, year, month, day, hour, minute] = match.map(Number)
    return Date.UTC(year, month - 1, day, hour, minute)
}

function formatWall(wall) {
    const date = new Date(wall)
    return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}` +
        `T${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`
}

// Offset of the time zone from UTC at the given instant, in milliseconds.
function offsetAt(timeZone, instant) {
    const parts = new Intl.DateTimeFormat('en-US', {
        timeZone,
        hourCycle: 'h23',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
    }).formatToParts(new Date(instant))
    const get = (type) => Number(parts.find((part) => part.type === type).value)
    const wall = Date.UTC(get('year'), get('month') - 1, get('day'), get('hour'), get('minute'))
    return wall - Math.floor(instant / MINUTE) * MINUTE
}

function wallToInstant(timeZone, wall) {
    // Two passes settle the offset next to a daylight saving change.
    const guess = wall - offsetAt(timeZone, wall)
    return wall - offsetAt(timeZone, guess)
}

function instantToWall(timeZone, instant) {
    return instant + offsetAt(timeZone, instant)
}

function setup(form) {
    const input = form.querySelector('input[type="datetime-local"]')
    if (!input) return
    const clearButton = form.querySelector('[data-show-until-clear]')
    const operators = form.querySelectorAll('[data-show-until-operator]')
    const timeZone = form.dataset.timezone || 'UTC'
    let subtract = false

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
            const wall = parseWall(input.value)
            const start = wall === null ? Math.floor(Date.now() / MINUTE) * MINUTE : wallToInstant(timeZone, wall)
            input.value = formatWall(instantToWall(timeZone, start + minutes * MINUTE))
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
