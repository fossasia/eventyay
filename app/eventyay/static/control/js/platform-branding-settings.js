const normalizeLocale = (value) => String(value || '').trim().toLowerCase().replaceAll('_', '-')

const LOCALE_ALIASES = {
  ja: 'ja-jp',
  'ja-jp': 'ja',
  fa: 'fa-ir',
  'fa-ir': 'fa',
  ua: 'uk',
  uk: 'ua',
}

const buildLocaleCandidates = (code) => {
  const normalized = normalizeLocale(code)
  if (!normalized) return []
  const candidates = [normalized]
  const alias = LOCALE_ALIASES[normalized]
  if (alias && !candidates.includes(alias)) {
    candidates.push(alias)
  }
  if (normalized.includes('-')) {
    const base = normalized.split('-')[0]
    if (base && !candidates.includes(base)) {
      candidates.push(base)
    }
  }
  return candidates
}

const initPlatformBrandingSettings = () => {
  const panel = document.querySelector('[data-platform-branding-settings]')
  if (!panel) return

  const languageBar = panel.querySelector('[data-platform-language-bar]')
  const pillsContainer = panel.querySelector('[data-platform-language-pills]')
  const addSelect = panel.querySelector('[data-platform-language-add]')
  const previewBarEl = panel.querySelector('.platform-branding-preview-bar')
  const previewNameEl = panel.querySelector('[data-platform-preview-name]')
  const previewIconEl = panel.querySelector('[data-platform-preview-icon]')
  const iconInput = panel.querySelector('input[type="file"][name="platform_icon"]')
  const clearCheckbox = panel.querySelector('input[type="checkbox"][name="platform_icon-clear"]')

  const defaultLocale = normalizeLocale(panel.dataset.defaultLocale || 'en')
  const fallbackName = (panel.dataset.fallbackName || 'eventyay').trim() || 'eventyay'
  const currentIconUrl = panel.dataset.currentIconUrl || ''
  const defaultIconUrl = panel.dataset.defaultIconUrl || currentIconUrl
  const removeLabel = panel.dataset.removeLanguageLabel || 'Remove language'
  const rtlLocales = new Set(
    (panel.dataset.rtlLocales || '')
      .split(',')
      .map(normalizeLocale)
      .filter(Boolean),
  )

  const inputs = Array.from(panel.querySelectorAll('.i18n-form-group input[lang]'))
  const locales = []
  const inputByLocale = new Map()
  for (const input of inputs) {
    const code = normalizeLocale(input.getAttribute('lang'))
    if (!code || inputByLocale.has(code)) continue
    inputByLocale.set(code, input)
    locales.push({
      code,
      label: input.getAttribute('title') || input.getAttribute('lang') || code,
    })
  }

  const effectiveDefault = inputByLocale.has(defaultLocale)
    ? defaultLocale
    : (locales[0]?.code || 'en')

  let activeLocale = effectiveDefault
  let previewLoadToken = 0

  const resolvePreviewEntry = () => {
    const candidateGroups = [
      buildLocaleCandidates(activeLocale),
      buildLocaleCandidates(effectiveDefault),
      ['en'],
    ]
    for (const group of candidateGroups) {
      for (const candidate of group) {
        const val = (inputByLocale.get(candidate)?.value || '').trim()
        if (val) {
          return { text: val, locale: candidate }
        }
      }
    }
    return { text: fallbackName, locale: '' }
  }

  const updatePreviewName = () => {
    if (!previewNameEl) return
    const { text: resolved, locale: resolvedLocale } = resolvePreviewEntry()
    previewNameEl.textContent = resolved
    const isPreviewRtl = Boolean(resolvedLocale && rtlLocales.has(resolvedLocale))
    previewNameEl.setAttribute('dir', isPreviewRtl ? 'rtl' : 'auto')
    if (previewBarEl) {
      previewBarEl.setAttribute('dir', isPreviewRtl ? 'rtl' : 'ltr')
    }
  }

  const updatePreviewIcon = () => {
    if (!previewIconEl) return
    previewLoadToken += 1
    const token = previewLoadToken
    const file = iconInput?.files?.[0]
    if (file) {
      const reader = new FileReader()
      reader.addEventListener('load', () => {
        if (token === previewLoadToken && typeof reader.result === 'string') {
          previewIconEl.src = reader.result
        }
      })
      reader.readAsDataURL(file)
      return
    }
    if (clearCheckbox?.checked) {
      previewIconEl.src = defaultIconUrl
      return
    }
    previewIconEl.src = currentIconUrl || defaultIconUrl
  }

  if (languageBar && pillsContainer && addSelect && locales.length > 0) {
    const activeLocales = new Set([effectiveDefault])
    for (const { code } of locales) {
      const val = (inputByLocale.get(code)?.value || '').trim()
      if (val) activeLocales.add(code)
    }
    const uiLocale = normalizeLocale(document.documentElement.lang)
    if (uiLocale && activeLocales.has(uiLocale)) {
      activeLocale = uiLocale
    }

    const showLocale = (code) => {
      activeLocale = code
      for (const [localeCode, input] of inputByLocale.entries()) {
        const visible = localeCode === code
        input.hidden = !visible
        input.style.display = visible ? '' : 'none'
      }
      pillsContainer.querySelectorAll('.platform-branding-language-pill').forEach((pill) => {
        const isActive = pill.dataset.locale === code
        pill.classList.toggle('active', isActive)
        pill.setAttribute('aria-selected', isActive ? 'true' : 'false')
      })
      updatePreviewName()
    }

    const renderLanguageControls = () => {
      pillsContainer.innerHTML = ''
      const orderedActive = [
        effectiveDefault,
        ...locales
          .map((item) => item.code)
          .filter((code) => code !== effectiveDefault && activeLocales.has(code)),
      ]

      for (const code of orderedActive) {
        const meta = locales.find((item) => item.code === code)
        if (!meta) continue

        const itemWrap = document.createElement('div')
        itemWrap.className = 'btn-group platform-branding-language-item'

        const pill = document.createElement('button')
        pill.type = 'button'
        pill.className = 'btn btn-default btn-sm platform-branding-language-pill'
        pill.dataset.locale = code
        pill.setAttribute('role', 'tab')
        pill.setAttribute('aria-selected', code === activeLocale ? 'true' : 'false')
        pill.textContent = meta.label
        pill.addEventListener('click', () => {
          showLocale(code)
          inputByLocale.get(code)?.focus()
        })
        itemWrap.appendChild(pill)

        if (code !== effectiveDefault) {
          const removeBtn = document.createElement('button')
          removeBtn.type = 'button'
          removeBtn.className = 'btn btn-default btn-sm platform-branding-language-pill-remove'
          removeBtn.setAttribute('aria-label', `${removeLabel}: ${meta.label}`)
          removeBtn.title = removeLabel
          removeBtn.textContent = '\u00d7'
          removeBtn.addEventListener('click', () => {
            const input = inputByLocale.get(code)
            if (input) input.value = ''
            activeLocales.delete(code)
            if (activeLocale === code) activeLocale = effectiveDefault
            renderLanguageControls()
            showLocale(activeLocale)
          })
          itemWrap.appendChild(removeBtn)
        }

        pillsContainer.appendChild(itemWrap)
      }

      const placeholderOption = addSelect.querySelector('option[value=""]')
      addSelect.innerHTML = ''
      if (placeholderOption) addSelect.appendChild(placeholderOption)
      let remainingCount = 0
      for (const meta of locales) {
        if (activeLocales.has(meta.code)) continue
        const option = document.createElement('option')
        option.value = meta.code
        option.textContent = meta.label
        addSelect.appendChild(option)
        remainingCount += 1
      }
      addSelect.hidden = remainingCount === 0
      addSelect.value = ''
    }

    addSelect.addEventListener('change', () => {
      const selected = normalizeLocale(addSelect.value)
      if (!selected || !inputByLocale.has(selected)) return
      activeLocales.add(selected)
      renderLanguageControls()
      showLocale(selected)
      inputByLocale.get(selected)?.focus()
    })

    for (const input of inputs) {
      input.addEventListener('input', updatePreviewName)
    }

    renderLanguageControls()
    showLocale(activeLocale)
    languageBar.hidden = false
  }

  if (iconInput) {
    iconInput.addEventListener('change', () => {
      if (clearCheckbox && iconInput.files?.length) {
        clearCheckbox.checked = false
      }
      updatePreviewIcon()
    })
  }
  if (clearCheckbox) {
    clearCheckbox.addEventListener('change', () => {
      if (clearCheckbox.checked && iconInput) {
        iconInput.value = ''
      }
      updatePreviewIcon()
    })
  }

  updatePreviewName()
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initPlatformBrandingSettings)
} else {
  initPlatformBrandingSettings()
}
