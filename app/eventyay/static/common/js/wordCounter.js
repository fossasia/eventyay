/**
 * Live word counter for CfP fields that have a word limit.
 *
 * RequestRequire (common/forms/mixins.py) marks those fields with
 * data-word-counter-* attributes. The count follows the same rule as
 * RequestRequire.count_words, so the number shown here is the number the
 * server validates.
 */

const SELECTOR = '[data-word-counter-text]'
const NEAR_LIMIT_RATIO = 0.9

const entityDecoder = document.createElement('textarea')

/**
 * @param {string} value
 * @param {boolean} isHtml whether value is Tiptap HTML rather than plain text
 * @returns {number}
 */
function countWords(value, isHtml) {
  let text = value || ''
  if (isHtml) {
    entityDecoder.innerHTML = text.replace(/<[^>]*>/g, ' ')
    text = entityDecoder.value
  }
  return text.split(/\s+/).filter(Boolean).length
}

function render(field, counter) {
  const count = countWords(field.value, 'tiptapProfile' in field.dataset)
  const max = Number(field.dataset.wordCounterMax) || 0
  counter.textContent = field.dataset.wordCounterText.replace('{count}', count)
  counter.classList.toggle('word-counter--over', max > 0 && count > max)
  counter.classList.toggle('word-counter--near', max > 0 && count <= max && count >= max * NEAR_LIMIT_RATIO)
}

function bindEditor(field, update) {
  const editor = field.__eventyayTiptapEditor
  if (editor) {
    editor.on('update', update)
    return
  }
  // The editor bundle is lazy-loaded and may mount after this module runs.
  window.addEventListener('eventyay:tiptap-ready', () => bindEditor(field, update), { once: true })
}

function attach(field) {
  if (field.dataset.wordCounterAttached) return
  field.dataset.wordCounterAttached = 'true'

  const counter = document.createElement('small')
  counter.className = 'form-text word-counter'
  counter.dataset.wordCounter = 'true'
  if (field.id) counter.id = `${field.id}_wordcounter`
  ;(field.closest('[data-tiptap-wrapper]') || field).after(counter)

  const update = () => render(field, counter)
  field.addEventListener('input', update)
  if ('tiptapProfile' in field.dataset) bindEditor(field, update)
  update()
}

function init() {
  document.querySelectorAll(SELECTOR).forEach(attach)
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init, { once: true })
} else {
  init()
}
