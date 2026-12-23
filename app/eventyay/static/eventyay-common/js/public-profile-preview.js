// Live preview of how other participants see the account public profile.

function setupPreview(form) {
  const preview = form.querySelector('[data-public-profile-preview]')
  if (!preview) return

  const nameInput = form.querySelector('input[name="display_name"]')
  const avatarInput = form.querySelector('input[name="avatar"]')
  const generatedInput = form.querySelector('input[name="use_generated_avatar"]')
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
  let avatarUrl = preview.dataset.avatarUrl || ''
  let objectUrl = null

  function selectedVisibility() {
    const checked = form.querySelector('input[name="visibility"]:checked')
    return checked ? checked.value : ''
  }

  function render() {
    const visibility = selectedVisibility()
    const anonymous = visibility === anonymousValue
    const usesGenerated = Boolean(generatedInput?.checked)
    const url = usesGenerated ? '' : avatarUrl
    const showAvatar = Boolean(url) && !anonymous

    name.textContent = anonymous ? anonymousName : (nameInput?.value || '').trim()
    note.textContent = notes[visibility] || ''
    if (showAvatar) avatar.src = url
    avatar.hidden = !showAvatar
    placeholder.hidden = showAvatar
  }

  avatarInput?.addEventListener('change', () => {
    if (objectUrl) URL.revokeObjectURL(objectUrl)
    objectUrl = null
    const file = avatarInput.files?.[0]
    if (file) {
      objectUrl = URL.createObjectURL(file)
      avatarUrl = objectUrl
      if (generatedInput) generatedInput.checked = false
    } else {
      avatarUrl = preview.dataset.avatarUrl || ''
    }
    render()
  })
  generatedInput?.addEventListener('change', render)
  nameInput?.addEventListener('input', render)
  form.querySelectorAll('input[name="visibility"]').forEach((input) => {
    input.addEventListener('change', render)
  })
}

document.querySelectorAll('[data-public-profile-form]').forEach(setupPreview)
