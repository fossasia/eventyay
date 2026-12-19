/*
 * Tooltips of the custom speaker order controls on the organizer speaker list:
 * the info button and the icon-only "Clear sorting" link.
 * They show on hover and keyboard focus through CSS. A click or tap pins the
 * info tooltip open, so it also works on touch devices.
 * Escape, moving the pointer away, a click elsewhere or leaving with the
 * keyboard hide them, even while hovered or focused. A tooltip shows again
 * only when the user comes back to it by hovering, focusing or clicking.
 * Listeners are delegated because the AJAX filters replace the table.
 */
const TOOLTIP_SELECTOR = '.speaker-order-button[data-toggle="tooltip"]'
const HELP_SELECTOR = '.speaker-order-help'

const closestTo = (target, selector) => (target instanceof Element ? target.closest(selector) : null)

const allTooltips = () => document.querySelectorAll(TOOLTIP_SELECTOR)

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

document.addEventListener('click', (event) => {
    const button = closestTo(event.target, HELP_SELECTOR)
    allTooltips().forEach((other) => {
        if (other !== button) hide(other)
    })
    if (!button) return
    event.preventDefault()
    if (button.getAttribute('data-visibility') === 'always') {
        hide(button)
    } else {
        show(button)
    }
})

document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') allTooltips().forEach(hide)
})

document.addEventListener('pointerover', (event) => {
    const button = crossedButton(event)
    if (button) allowAgain(button)
})

document.addEventListener('pointerout', (event) => {
    // A touch pointer leaves right after the tap that opened the tooltip.
    if (event.pointerType === 'touch') return
    const button = crossedButton(event)
    if (button) hide(button)
})

document.addEventListener('focusin', (event) => {
    const button = closestTo(event.target, TOOLTIP_SELECTOR)
    if (button) allowAgain(button)
})

document.addEventListener('focusout', (event) => {
    const button = closestTo(event.target, TOOLTIP_SELECTOR)
    if (button) hide(button)
})
