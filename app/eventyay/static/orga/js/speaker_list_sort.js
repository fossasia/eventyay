const BUTTON_SELECTOR = '.speaker-order-info-btn'
const TOOLTIP_ID = 'speaker-order-tooltip'
const VIEWPORT_MARGIN = 8
const TOOLTIP_GAP = 6
const HOVER_CLOSE_DELAY_MS = 150

let pinnedOpen = false
let hoverOpen = false
let focusOpen = false
let hoverCloseTimer = null

const clearHoverCloseTimer = () => {
  if (hoverCloseTimer !== null) {
    clearTimeout(hoverCloseTimer)
    hoverCloseTimer = null
  }
}

const getControls = () => {
  const button = document.querySelector(BUTTON_SELECTOR)
  if (!button) return null
  const tooltip = document.getElementById(TOOLTIP_ID)
  if (!tooltip) return null
  return { button, tooltip }
}

const positionTooltip = (button, tooltip) => {
  tooltip.style.maxHeight = ''
  const btnRect = button.getBoundingClientRect()
  const viewportWidth = document.documentElement.clientWidth
  const viewportHeight = document.documentElement.clientHeight

  const spaceBelow = Math.max(0, viewportHeight - btnRect.bottom - TOOLTIP_GAP - VIEWPORT_MARGIN)
  const spaceAbove = Math.max(0, btnRect.top - TOOLTIP_GAP - VIEWPORT_MARGIN)
  const fullHeight = Math.max(0, viewportHeight - VIEWPORT_MARGIN * 2)

  const initialTipRect = tooltip.getBoundingClientRect()
  let placeAbove = false
  let maxAvailableHeight = spaceBelow
  if (initialTipRect.height > spaceBelow && spaceAbove > spaceBelow) {
    placeAbove = true
    maxAvailableHeight = spaceAbove
  }

  // Constrain tooltip height so short viewports scroll inside the tooltip instead of clipping.
  const effectiveMaxHeight = Math.min(fullHeight, Math.max(80, maxAvailableHeight))
  tooltip.style.maxHeight = `${Math.floor(effectiveMaxHeight)}px`

  const tipRect = tooltip.getBoundingClientRect()
  let left = btnRect.left
  if (left + tipRect.width > viewportWidth - VIEWPORT_MARGIN) {
    left = viewportWidth - tipRect.width - VIEWPORT_MARGIN
  }
  if (left < VIEWPORT_MARGIN) {
    left = VIEWPORT_MARGIN
  }

  let top = placeAbove ? btnRect.top - tipRect.height - TOOLTIP_GAP : btnRect.bottom + TOOLTIP_GAP
  if (top + tipRect.height > viewportHeight - VIEWPORT_MARGIN) {
    top = viewportHeight - tipRect.height - VIEWPORT_MARGIN
  }
  if (top < VIEWPORT_MARGIN) {
    top = VIEWPORT_MARGIN
  }

  tooltip.style.left = `${Math.round(left)}px`
  tooltip.style.top = `${Math.round(top)}px`
}

const syncVisibility = () => {
  const controls = getControls()
  if (!controls) {
    clearHoverCloseTimer()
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
  } else {
    tooltip.style.maxHeight = ''
  }
}

const closeAll = () => {
  clearHoverCloseTimer()
  pinnedOpen = false
  hoverOpen = false
  focusOpen = false
  syncVisibility()
}

const scheduleHoverClose = () => {
  clearHoverCloseTimer()
  hoverCloseTimer = setTimeout(() => {
    hoverCloseTimer = null
    hoverOpen = false
    syncVisibility()
  }, HOVER_CLOSE_DELAY_MS)
}

document.addEventListener('click', (event) => {
  const target = event.target
  if (!(target instanceof Element)) return

  const button = target.closest(BUTTON_SELECTOR)
  if (button) {
    event.preventDefault()
    clearHoverCloseTimer()
    const tooltip = document.getElementById(TOOLTIP_ID)
    // Derive toggle direction from live DOM so replaced tables never invert the next click.
    const isCurrentlyPinned = pinnedOpen && tooltip && !tooltip.hidden
    pinnedOpen = !isCurrentlyPinned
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
      clearHoverCloseTimer()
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
        clearHoverCloseTimer()
        return
      }
      scheduleHoverClose()
    }
  },
  true,
)

document.addEventListener('focusin', (event) => {
  const target = event.target
  if (!(target instanceof Element)) return
  if (target.closest(BUTTON_SELECTOR)) {
    clearHoverCloseTimer()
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

document.addEventListener('eventyay:ajax-results-replaced', closeAll)

const repositionIfOpen = (event) => {
  if (event?.target instanceof Element && event.target.closest(`#${TOOLTIP_ID}`)) return
  const controls = getControls()
  if (!controls || controls.tooltip.hidden) return
  positionTooltip(controls.button, controls.tooltip)
}

window.addEventListener('resize', repositionIfOpen)
window.addEventListener('scroll', repositionIfOpen, true)
