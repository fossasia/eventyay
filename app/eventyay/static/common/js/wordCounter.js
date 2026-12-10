/**
 * Live character and word counter for CfP fields that have a length limit.
 *
 * common/forms/mixins.py marks those fields with data-word-counter-*
 * attributes. Characters and words are counted like count_chars() and
 * count_words() there, so the number shown here is the number the server
 * validates.
 */

const SELECTOR = '[data-word-counter-text]'
const NEAR_LIMIT_RATIO = 0.9

// Same tag sets as BLOCK_BREAK_TAGS / WORD_BREAK_TAGS in common/forms/mixins.py.
const BLOCK_BREAK_TAGS = new Set([
  'blockquote', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr',
  'li', 'ol', 'p', 'pre', 'table', 'td', 'th', 'title', 'tr', 'ul',
])
const WORD_BREAK_TAGS = new Set([...BLOCK_BREAK_TAGS, 'br'])

// The characters Python's str.split() and str.strip() treat as whitespace,
// which differ slightly from JS \s and String.prototype.trim() (e.g. U+0085, U+FEFF).
const WHITESPACE_RE = /[\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/
const WHITESPACE_CHAR_RE = new RegExp(`^${WHITESPACE_RE.source.slice(0, -1)}$`)

function stripPythonWhitespace(text) {
  let start = 0
  let end = text.length
  while (start < end && WHITESPACE_CHAR_RE.test(text[start])) start += 1
  while (end > start && WHITESPACE_CHAR_RE.test(text[end - 1])) end -= 1
  return text.slice(start, end)
}

function visibleText(html, preserveBreaks = false) {
  // DOMParser builds an inert document: no scripts run and nothing is fetched.
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const parts = []
  let needsBreak = false
  const blockHasContent = []
  const flushBreak = () => {
    if (needsBreak && parts.length > 0) {
      parts.push('\n')
      needsBreak = false
    }
  }
  const markBreak = () => {
    if (parts.length > 0 && !parts[parts.length - 1].endsWith('\n')) {
      needsBreak = true
    }
  }
  const walk = (node) => {
    for (const child of node.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) {
        if (preserveBreaks) {
          if (child.data && blockHasContent.length > 0) {
            blockHasContent[blockHasContent.length - 1] = true
          }
          flushBreak()
          parts.push(child.data.replace(/\r\n/g, '\n'))
        } else {
          parts.push(child.data)
        }
      } else if (child.nodeType === Node.ELEMENT_NODE) {
        const tag = child.localName
        if (preserveBreaks) {
          if (tag === 'br') {
            if (blockHasContent.length > 0) {
              blockHasContent[blockHasContent.length - 1] = true
            }
            flushBreak()
            parts.push('\n')
          } else {
            const isBlock = BLOCK_BREAK_TAGS.has(tag)
            if (isBlock) {
              if (blockHasContent.length > 0) {
                blockHasContent[blockHasContent.length - 1] = true
              }
              blockHasContent.push(false)
              markBreak()
            }
            walk(child)
            if (isBlock) {
              const hasContent = blockHasContent.pop()
              if (!hasContent) {
                if (parts.length > 0) {
                  if (needsBreak) parts.push('\n')
                  needsBreak = true
                }
              } else {
                markBreak()
              }
            }
          }
        } else {
          const breaksWords = WORD_BREAK_TAGS.has(tag)
          if (breaksWords) parts.push(' ')
          walk(child)
          if (breaksWords) parts.push(' ')
        }
      }
    }
  }
  // Walk <head> too: the parser moves elements such as <title> there, and the
  // server counts their text where it was typed.
  walk(doc.documentElement)
  return parts.join('')
}

function countChars(value, isHtml) {
  if (!value) return 0
  const normalized = stripPythonWhitespace(value)
  if (isHtml) {
    const text = visibleText(normalized, true)
    return stripPythonWhitespace(text) ? Array.from(text).length : 0
  }
  return Array.from(normalized.replace(/\r\n/g, '\n')).length
}

function countWords(value, isHtml) {
  const text = isHtml ? visibleText(value || '') : value || ''
  return text.split(WHITESPACE_RE).filter(Boolean).length
}

function render(field, counter) {
  const isHtml = 'tiptapProfile' in field.dataset
  const unit = field.dataset.wordCounterUnit || 'words'
  const count = unit === 'chars' ? countChars(field.value, isHtml) : countWords(field.value, isHtml)
  const max = Number(field.dataset.wordCounterMax) || 0
  const min = Number(field.dataset.wordCounterMin) || 0
  counter.textContent = field.dataset.wordCounterText.replace('{count}', count)
  counter.classList.toggle('word-counter--over', max > 0 && count > max)
  // An untouched field is left alone: the help text states the range, and the
  // empty value is rejected by the field being required, not by the minimum.
  counter.classList.toggle('word-counter--under', min > 0 && count > 0 && count < min)
  counter.classList.toggle(
    'word-counter--near',
    max > 0 && count <= max && count >= max * NEAR_LIMIT_RATIO && !(min > 0 && count < min),
  )
}

function bindEditor(field, update) {
  const bind = () => {
    const editor = field.__eventyayTiptapEditor
    if (!editor) return
    editor.on('update', update)
    update()
  }
  if (field.__eventyayTiptapEditor) {
    bind()
    return
  }
  // The editor bundle is lazy-loaded. mountEditor() sets data-tiptap-mounted and
  // creates the editor in the same task, so the editor exists when this fires.
  const observer = new MutationObserver(() => {
    observer.disconnect()
    bind()
  })
  observer.observe(field, { attributes: true, attributeFilter: ['data-tiptap-mounted'] })
}

function attach(field) {
  if (field.dataset.wordCounterAttached) return
  field.dataset.wordCounterAttached = 'true'

  const counter = document.createElement('small')
  counter.className = 'form-text word-counter'
  counter.dataset.wordCounter = 'true'
  if (field.id) counter.id = `${field.id}_wordcounter`
  const wrapper = field.closest('[data-tiptap-wrapper]')
  ;(wrapper || field).after(counter)

  const update = () => render(field, counter)
  // On the wrapper, input also bubbles up from the toolbar's HTML source textarea,
  // whose own handler has already copied its value into the field by then.
  ;(wrapper || field).addEventListener('input', update)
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
