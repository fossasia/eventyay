// Live preview of how other participants see the account public profile.

function setupPreview(form) {
  const preview = form.querySelector('[data-public-profile-preview]')
  if (!preview) return

  const nameInput = form.querySelector('input[name="display_name"]')
  const avatarInput = form.querySelector('input[name="avatar"]')
  const defaultAvatarInput = form.querySelector('input[name="use_default_avatar"]')
  const avatar = preview.querySelector('[data-preview-avatar]')
  const placeholder = preview.querySelector('[data-preview-placeholder]')
  const name = preview.querySelector('[data-preview-name]')
  const note = preview.querySelector('[data-preview-note]')
  const { anonymousValue, anonymousName } = preview.dataset
  const notes = {
    public: preview.dataset.notePublic,
    anonymous: preview.dataset.noteAnonymous,
    private: preview.dataset.notePrivate,
  }
  const ALLOWED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
  let avatarUrl = preview.dataset.avatarUrl || ''
  let readToken = 0

  function selectedVisibility() {
    const checked = form.querySelector('input[name="visibility"]:checked')
    return checked ? checked.value : ''
  }

  function setHidden(element, hidden) {
    element.hidden = hidden
    element.classList.toggle('hidden', hidden)
  }

  function render() {
    const visibility = selectedVisibility()
    const anonymous = visibility === anonymousValue
    const usesDefault = Boolean(defaultAvatarInput?.checked)
    const url = usesDefault ? '' : avatarUrl
    const showAvatar = Boolean(url) && !anonymous

    name.textContent = anonymous ? anonymousName : (nameInput?.value || '').trim()
    note.textContent = notes[visibility] || ''
    if (showAvatar) {
      avatar.src = url
    } else {
      avatar.removeAttribute('src')
    }
    setHidden(avatar, !showAvatar)
    setHidden(placeholder, showAvatar)
  }

  avatarInput?.addEventListener('change', () => {
    const token = ++readToken
    const file = avatarInput.files?.[0]
    if (!file) {
      avatarUrl = preview.dataset.avatarUrl || ''
      render()
      return
    }
    if (defaultAvatarInput) defaultAvatarInput.checked = false
    if (!ALLOWED_TYPES.has(file.type)) {
      avatarUrl = ''
      render()
      return
    }
    // Use data: URLs so live previews comply with img-src CSP without enabling blob:.
    const reader = new FileReader()
    reader.addEventListener('load', () => {
      if (token !== readToken) return
      avatarUrl = typeof reader.result === 'string' ? reader.result : ''
      render()
    })
    reader.addEventListener('error', () => {
      if (token !== readToken) return
      avatarUrl = preview.dataset.avatarUrl || ''
      render()
    })
    reader.readAsDataURL(file)
  })
  defaultAvatarInput?.addEventListener('change', () => {
    if (defaultAvatarInput.checked) {
      readToken += 1
      if (avatarInput) {
        avatarInput.value = ''
        avatarInput.dispatchEvent(new Event('change', { bubbles: true }))
      }
      avatarUrl = preview.dataset.avatarUrl || ''
    }
    render()
  })
  nameInput?.addEventListener('input', render)
  form.querySelectorAll('input[name="visibility"]').forEach((input) => {
    input.addEventListener('change', render)
  })
}

document.querySelectorAll('[data-public-profile-form]').forEach(setupPreview)
