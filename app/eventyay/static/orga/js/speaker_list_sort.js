const BUTTON_SELECTOR = '.speaker-order-info-btn'
const TOOLTIP_ID = 'speaker-order-tooltip'
const VIEWPORT_MARGIN = 8
const TOOLTIP_GAP = 8

let pinnedOpen = false
let hoverOpen = false
let focusOpen = false

const getControls = () => {
  const button = document.querySelector(BUTTON_SELECTOR)
  if (!button) return null
  const tooltip = document.getElementById(TOOLTIP_ID)
  if (!tooltip) return null
  return { button, tooltip }
}

const positionTooltip = (button, tooltip) => {
  const btnRect = button.getBoundingClientRect()
  const tipRect = tooltip.getBoundingClientRect()
  const viewportWidth = document.documentElement.clientWidth
  const viewportHeight = document.documentElement.clientHeight

  let left = btnRect.left
  if (left + tipRect.width > viewportWidth - VIEWPORT_MARGIN) {
    left = viewportWidth - tipRect.width - VIEWPORT_MARGIN
  }
  if (left < VIEWPORT_MARGIN) {
    left = VIEWPORT_MARGIN
  }

  let top = btnRect.bottom + TOOLTIP_GAP
  if (top + tipRect.height > viewportHeight - VIEWPORT_MARGIN) {
    const aboveTop = btnRect.top - tipRect.height - TOOLTIP_GAP
    if (aboveTop >= VIEWPORT_MARGIN) {
      top = aboveTop
    } else {
      top = Math.max(VIEWPORT_MARGIN, viewportHeight - tipRect.height - VIEWPORT_MARGIN)
    }
  }

  tooltip.style.left = `${Math.round(left)}px`
  tooltip.style.top = `${Math.round(top)}px`
}

const syncVisibility = () => {
  const controls = getControls()
  if (!controls) {
    pinnedOpen = false
    hoverOpen = false
    focusOpen = false
    return
  }
  const { button, tooltip } = controls
  const shouldShow = pinnedOpen || hoverOpen || focusOpen
  button.setAttribute('aria-expanded', shouldShow ? 'true' : 'false')
  tooltip.hidden = !shouldShow
  if (shouldShow) {
    positionTooltip(button, tooltip)
  }
}

const closeAll = () => {
  pinnedOpen = false
  hoverOpen = false
  focusOpen = false
  syncVisibility()
}

document.addEventListener('click', (event) => {
  const target = event.target
  if (!(target instanceof Element)) return

  const button = target.closest(BUTTON_SELECTOR)
  if (button) {
    event.preventDefault()
    pinnedOpen = !pinnedOpen
    if (!pinnedOpen) {
      hoverOpen = false
      focusOpen = false
    }
    syncVisibility()
    return
  }

  if (target.closest(`#${TOOLTIP_ID}`)) {
    return
  }

  if (pinnedOpen || hoverOpen || focusOpen) {
    closeAll()
  }
})

document.addEventListener(
  'pointerenter',
  (event) => {
    if (event.pointerType !== 'mouse') return
    const target = event.target
    if (!(target instanceof Element)) return
    if (target.closest(BUTTON_SELECTOR) || target.closest(`#${TOOLTIP_ID}`)) {
      hoverOpen = true
      syncVisibility()
    }
  },
  true,
)

document.addEventListener(
  'pointerleave',
  (event) => {
    if (event.pointerType !== 'mouse') return
    const target = event.target
    if (!(target instanceof Element)) return
    if (target.closest(BUTTON_SELECTOR) || target.closest(`#${TOOLTIP_ID}`)) {
      const related = event.relatedTarget
      if (related instanceof Element && (related.closest(BUTTON_SELECTOR) || related.closest(`#${TOOLTIP_ID}`))) {
        return
      }
      hoverOpen = false
      syncVisibility()
    }
  },
  true,
)

document.addEventListener('focusin', (event) => {
  const target = event.target
  if (!(target instanceof Element)) return
  if (target.closest(BUTTON_SELECTOR)) {
    focusOpen = true
    syncVisibility()
  }
})

document.addEventListener('focusout', (event) => {
  const target = event.target
  if (!(target instanceof Element)) return
  if (target.closest(BUTTON_SELECTOR)) {
    const related = event.relatedTarget
    if (related instanceof Element && related.closest(`#${TOOLTIP_ID}`)) {
      return
    }
    focusOpen = false
    syncVisibility()
  }
})

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && (pinnedOpen || hoverOpen || focusOpen)) {
    closeAll()
  }
})

const repositionIfOpen = () => {
  const controls = getControls()
  if (!controls || controls.tooltip.hidden) return
  positionTooltip(controls.button, controls.tooltip)
}

window.addEventListener('resize', repositionIfOpen)
window.addEventListener('scroll', repositionIfOpen, true)
