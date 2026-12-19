/*
 * Tooltips of the custom speaker order controls on the organizer speaker list:
 * the info button and the icon-only "Clear sorting" link.
 * They show on hover and keyboard focus. A click or tap pins the info tooltip
 * open, so it also works on touch devices.
 * Escape, moving the pointer away, a click elsewhere or leaving with the
 * keyboard hide them, even while hovered or focused. A tooltip shows again
 * only when the user comes back to it by hovering, focusing or clicking.
 *
 * The controls in the small-screen bar use the shared CSS tooltip. The controls
 * in the table header sit inside the scrolling table, which would clip a CSS
 * tooltip, so theirs is drawn in #speaker-order-floating-tooltip with fixed
 * coordinates instead (in the top layer where popovers are supported).
 * Listeners are delegated because the AJAX filters replace the table.
 */
const CSS_TOOLTIP_SELECTOR = '.speaker-order-button[data-toggle="tooltip"]'
const FLOATING_SELECTOR = '.speaker-order-button[data-floating-tooltip]'
const TOOLTIP_SELECTOR = `${CSS_TOOLTIP_SELECTOR}, ${FLOATING_SELECTOR}`
const HELP_SELECTOR = '.speaker-order-help'
const FLOATING_ID = 'speaker-order-floating-tooltip'
const GAP = 8
const EDGE = 8

const closestTo = (target, selector) => (target instanceof Element ? target.closest(selector) : null)

const allTooltips = () => document.querySelectorAll(TOOLTIP_SELECTOR)

// The control under the pointer and the control with focus, for the floating tooltip.
let hovered = null
let focused = null

// Pinned open, whatever the hover and focus state.
const show = (button) => {
    button.removeAttribute('data-dismissed')
    button.setAttribute('data-visibility', 'always')
}

// Hidden, overriding the hover and focus styles until the user comes back.
const hide = (button) => {
    button.removeAttribute('data-visibility')
    button.setAttribute('data-dismissed', '')
}

// Hover and focus may show the tooltip again.
const allowAgain = (button) => {
    if (!button.hasAttribute('data-visibility')) button.removeAttribute('data-dismissed')
}

// The control the pointer entered or left, ignoring moves inside it.
const crossedButton = (event) => {
    const button = closestTo(event.target, TOOLTIP_SELECTOR)
    return button && !button.contains(event.relatedTarget) ? button : null
}

const isVisible = (button) =>
    button.isConnected &&
    button.getClientRects().length > 0 &&
    !button.hasAttribute('data-dismissed') &&
    (button.getAttribute('data-visibility') === 'always' || button === hovered || button === focused)

const closeFloating = (tip) => {
    tip.classList.remove('is-open')
    if (typeof tip.hidePopover === 'function' && tip.matches(':popover-open')) tip.hidePopover()
}

// Below the control, or above it when there is no room below; kept inside the viewport.
const placeFloating = (tip, button) => {
    const anchor = button.getBoundingClientRect()
    const width = tip.offsetWidth
    const height = tip.offsetHeight
    const viewportWidth = document.documentElement.clientWidth
    const viewportHeight = document.documentElement.clientHeight
    const left = Math.max(EDGE, Math.min(anchor.left - GAP, viewportWidth - width - EDGE))
    const below = anchor.bottom + GAP
    const fitsBelow = below + height <= viewportHeight - EDGE || anchor.top - GAP - height < EDGE
    tip.dataset.side = fitsBelow ? 'bottom' : 'top'
    tip.style.left = `${left}px`
    tip.style.top = `${fitsBelow ? below : anchor.top - GAP - height}px`
    tip.style.setProperty('--speaker-order-arrow-left', `${anchor.left + anchor.width / 2 - left}px`)
}

// Shows the floating tooltip for the header control that should show one, or hides it.
const syncFloating = () => {
    const tip = document.getElementById(FLOATING_ID)
    if (!tip) return
    const owner = [...document.querySelectorAll(FLOATING_SELECTOR)].find(isVisible)
    if (!owner) {
        closeFloating(tip)
        return
    }
    tip.textContent = owner.getAttribute('data-floating-tooltip')
    tip.classList.add('is-open')
    if (typeof tip.showPopover === 'function' && !tip.matches(':popover-open')) tip.showPopover()
    placeFloating(tip, owner)
}

document.addEventListener('click', (event) => {
    const button = closestTo(event.target, HELP_SELECTOR)
    allTooltips().forEach((other) => {
        if (other !== button) hide(other)
    })
    if (button) {
        event.preventDefault()
        if (button.getAttribute('data-visibility') === 'always') {
            hide(button)
        } else {
            show(button)
        }
    }
    syncFloating()
})

document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return
    allTooltips().forEach(hide)
    syncFloating()
})

document.addEventListener('pointerover', (event) => {
    const button = crossedButton(event)
    if (!button) return
    hovered = button
    allowAgain(button)
    syncFloating()
})

document.addEventListener('pointerout', (event) => {
    // A touch pointer leaves right after the tap that opened the tooltip.
    if (event.pointerType === 'touch') return
    const button = crossedButton(event)
    if (!button) return
    if (hovered === button) hovered = null
    hide(button)
    syncFloating()
})

document.addEventListener('focusin', (event) => {
    const button = closestTo(event.target, TOOLTIP_SELECTOR)
    if (!button) return
    focused = button
    allowAgain(button)
    syncFloating()
})

document.addEventListener('focusout', (event) => {
    const button = closestTo(event.target, TOOLTIP_SELECTOR)
    if (!button) return
    if (focused === button) focused = null
    hide(button)
    syncFloating()
})

// Keep the floating tooltip next to its control while the page or the table scrolls.
const followOwner = () => {
    const tip = document.getElementById(FLOATING_ID)
    if (tip && tip.classList.contains('is-open')) syncFloating()
}
window.addEventListener('scroll', followOwner, { capture: true, passive: true })
window.addEventListener('resize', followOwner, { passive: true })

// The AJAX filters replaced the table, and the control with it.
document.addEventListener('eventyay:ajax-results-replaced', () => {
    hovered = null
    focused = null
    syncFloating()
})
