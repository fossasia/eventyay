/**
 * Sessions list: page checkboxes, select-all matching the current filter, and the action bar.
 */

function ngettext(singular, plural, count) {
  if (typeof window.ngettext === 'function') {
    return window.ngettext(singular, plural, count)
  }
  return count === 1 ? singular : plural
}

function withCount(template, count) {
  return template.replace('%(count)s', String(count))
}

function selectedLabel(count) {
  return withCount(
    ngettext('%(count)s session selected', '%(count)s sessions selected', count),
    count,
  )
}

function matchLabel(count) {
  return withCount(
    ngettext(
      'Select all %(count)s session matching this filter',
      'Select all %(count)s sessions matching this filter',
      count,
    ),
    count,
  )
}

function rowBoxes(form) {
  return Array.from(form.querySelectorAll('input.submission-bulk-checkbox'))
}

function bindBulkForm(form) {
  if (!(form instanceof HTMLFormElement) || form.dataset.bulkBound === '1') {
    return
  }
  const pageBox = form.querySelector('[data-bulk-page]')
  const bar = form.querySelector('[data-bulk-bar]')
  const countEl = form.querySelector('[data-bulk-count]')
  const target = form.querySelector('[data-bulk-target]')
  const changeButton = form.querySelector('[data-bulk-change]')
  const clearButton = form.querySelector('[data-bulk-clear]')
  const matchButton = form.querySelector('[data-bulk-match]')
  const selectAll = form.querySelector('[data-bulk-select-all]')
  if (!pageBox || !bar || !countEl || !target || !changeButton || !clearButton || !matchButton || !selectAll) {
    console.error('Session bulk selection is missing a control', form)
    return
  }
  form.dataset.bulkBound = '1'

  const total = Number.parseInt(form.dataset.total || '0', 10) || 0
  const pages = Number.parseInt(form.dataset.pages || '1', 10) || 1
  let matchAll = false

  const refresh = () => {
    const boxes = rowBoxes(form)
    const checked = boxes.filter((box) => box.checked)
    const pageFull = boxes.length > 0 && checked.length === boxes.length
    pageBox.checked = pageFull
    pageBox.indeterminate = checked.length > 0 && !pageFull
    if (!pageFull) {
      matchAll = false
      selectAll.value = ''
    }
    const selected = matchAll ? total : checked.length
    countEl.textContent = selectedLabel(selected)
    bar.hidden = selected === 0
    const showMatch = pageFull && pages > 1 && !matchAll
    matchButton.hidden = !showMatch
    if (showMatch) {
      matchButton.textContent = matchLabel(total)
    }
    changeButton.disabled = target.value === ''
  }

  pageBox.addEventListener('change', () => {
    matchAll = false
    selectAll.value = ''
    rowBoxes(form).forEach((box) => {
      box.checked = pageBox.checked
    })
    refresh()
  })

  form.addEventListener('change', (event) => {
    const box = event.target
    if (!(box instanceof HTMLInputElement) || !box.classList.contains('submission-bulk-checkbox')) {
      return
    }
    if (!box.checked) {
      matchAll = false
      selectAll.value = ''
    }
    refresh()
  })

  target.addEventListener('change', refresh)

  matchButton.addEventListener('click', () => {
    matchAll = true
    selectAll.value = '1'
    refresh()
  })

  clearButton.addEventListener('click', () => {
    matchAll = false
    selectAll.value = ''
    pageBox.checked = false
    pageBox.indeterminate = false
    rowBoxes(form).forEach((box) => {
      box.checked = false
    })
    refresh()
  })

  form.addEventListener('submit', (event) => {
    const submitter = event.submitter
    if (submitter instanceof HTMLButtonElement && submitter.disabled) {
      event.preventDefault()
    }
  })

  refresh()
}

function bindWithin(root) {
  const scope = root && typeof root.querySelectorAll === 'function' ? root : document
  scope.querySelectorAll('[data-submission-bulk]').forEach((form) => {
    if (form instanceof HTMLFormElement) {
      bindBulkForm(form)
    }
  })
}

bindWithin(document)

document.addEventListener('eventyay:ajax-results-replaced', (event) => {
  bindWithin(event.detail?.container ?? document)
})
