// The shared startpage search renders the suggestions and handles requests.
const input = document.getElementById('startpage-search-input')
const results = document.getElementById('startpage-search-results')
let active = -1
let dismissed = false

function updateSuggestions() {
  active = -1
  input.removeAttribute('aria-activedescendant')
  const open = results.classList.contains('is-open') && document.activeElement === input && !dismissed
  input.setAttribute('aria-expanded', String(open))
  if (!open) {
    if (results.classList.contains('is-open')) results.classList.remove('is-open')
    return
  }
  for (const [index, item] of Array.from(results.children).entries()) {
    if (item.matches('[role=option]')) {
      item.id = `suggestion-${index}`
      item.tabIndex = -1
    } else {
      item.setAttribute('role', 'option')
      item.setAttribute('aria-disabled', 'true')
    }
  }
}

new MutationObserver(updateSuggestions).observe(results, {
  childList: true, attributes: true, attributeFilter: ['class'],
})

input.addEventListener('input', () => {
  dismissed = false
  results.classList.remove('is-open')
})
input.form.addEventListener('focusout', event => {
  if (!input.form.contains(event.relatedTarget)) results.classList.remove('is-open')
})
input.addEventListener('keydown', event => {
  if (event.isComposing) return
  if (event.key === 'Escape') {
    event.stopPropagation()
    dismissed = true
    if (results.classList.contains('is-open')) results.classList.remove('is-open')
    event.preventDefault()
    return
  }
  const options = results.querySelectorAll('[role=option]:not([aria-disabled=true])')
  if (!results.classList.contains('is-open') || !options.length) return
  if (event.key === 'Enter' && active >= 0) {
    event.preventDefault()
    options[active].click()
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  options[active]?.setAttribute('aria-selected', 'false')
  active = event.key === 'ArrowDown' ? (active + 1) % options.length : (active <= 0 ? options.length : active) - 1
  input.setAttribute('aria-activedescendant', options[active].id)
  options[active].setAttribute('aria-selected', 'true')
  const item = options[active]
  if (item.offsetTop < results.scrollTop) {
    results.scrollTop = item.offsetTop
  } else if (item.offsetTop + item.offsetHeight > results.scrollTop + results.clientHeight) {
    results.scrollTop = item.offsetTop + item.offsetHeight - results.clientHeight
  }
})

document.addEventListener('focusin', event => {
  for (const dropdown of document.querySelectorAll('.discovery-nav details[open]')) {
    if (!dropdown.contains(event.target)) dropdown.open = false
  }
})
