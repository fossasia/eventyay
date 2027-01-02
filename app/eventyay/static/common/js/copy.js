const COPY_FEEDBACK_DURATION_MS = 1000
const copyResetStates = new WeakMap()
const boundElements = new WeakSet()

const showCopiedFeedback = (element) => {
    let state = copyResetStates.get(element)
    if (!state) {
        state = {
            originalTitle: element.title || '',
            hasOriginalDataTitle: element.hasAttribute('data-original-title'),
            originalDataTitle: element.getAttribute('data-original-title') || '',
            hadTooltip: element.getAttribute('data-toggle') === 'tooltip',
            resetTimer: null,
        }
        copyResetStates.set(element, state)
    } else if (state.resetTimer !== null) {
        clearTimeout(state.resetTimer)
    }

    if (state.hasOriginalDataTitle) {
        element.setAttribute('data-original-title', 'Copied!')
    } else {
        element.title = 'Copied!'
    }
    if (!state.hadTooltip) {
        element.setAttribute('data-toggle', 'tooltip')
    }

    state.resetTimer = setTimeout(() => {
        if (state.hasOriginalDataTitle) {
            element.setAttribute('data-original-title', state.originalDataTitle)
        } else {
            element.title = state.originalTitle
        }
        if (!state.hadTooltip) {
            element.removeAttribute('data-toggle')
        }
        copyResetStates.delete(element)
    }, COPY_FEEDBACK_DURATION_MS)
}

export const performCopy = (element) => {
    const text = element?.dataset?.destination
    if (typeof text !== 'string') {
        return
    }
    if (!navigator.clipboard?.writeText) {
        console.error('Clipboard API is unavailable for copyable element')
        return
    }
    return navigator.clipboard
        .writeText(text)
        .then(() => {
            showCopiedFeedback(element)
        })
        .catch((error) => {
            console.error('Failed to copy text to clipboard:', error)
        })
}

export const initCopyable = (root = document) => {
    root.querySelectorAll('.copyable-text').forEach((el) => {
        if (boundElements.has(el)) {
            return
        }
        boundElements.add(el)
        el.addEventListener('click', () => performCopy(el))
        if (el.tagName.toUpperCase() !== 'BUTTON') {
            el.addEventListener('keydown', (event) => {
                if (
                    !event.altKey &&
                    !event.ctrlKey &&
                    !event.metaKey &&
                    (event.key === 'Enter' || event.key === ' ')
                ) {
                    event.preventDefault()
                    if (!event.repeat) {
                        performCopy(el)
                    }
                }
            })
        }
    })
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => initCopyable())
} else {
    initCopyable()
}
