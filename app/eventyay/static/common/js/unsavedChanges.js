/**
 * Consolidated in-app navigation guard for edited forms and custom dirty sources.
 *
 * Baselines are captured from live field values after DOMContentLoaded and widget
 * initialisation, then refreshed for unedited forms so date pickers, dropdowns, and
 * toggles do not create false positives. Dynamically added forms still capture a
 * baseline lazily on first interaction. Values are compared on navigation checks so
 * edit-then-restore returns clean.
 *
 * This guard covers in-app navigation (links, guarded form submits, scripted
 * location changes). It cannot intercept browser tab close, refresh, or Back.
 * Those browser-level exits are an intentional limitation of removing the native
 * "Leave site" warning; existing autosave and draft recovery remain in place.
 */

const gettext = (msgid) => {
    if (typeof window !== 'undefined' && typeof window.gettext === 'function') {
        return window.gettext(msgid)
    }
    if (typeof globalThis !== 'undefined' && typeof globalThis.gettext === 'function') {
        return globalThis.gettext(msgid)
    }
    return msgid
}

const QUEUE_KEY = '__eventyayUnsavedChangesQueue'
const DIALOG_ID = 'unsaved-changes-dialog'
const IGNORED_FIELD_TAGS = new Set(['BUTTON', 'FIELDSET', 'OBJECT', 'OUTPUT'])
const IGNORED_INPUT_TYPES = new Set(['submit', 'button', 'reset', 'image'])
const IGNORED_LINK_TOGGLES = new Set(['modal', 'tab', 'pill', 'dropdown', 'collapse', 'offcanvas'])

const baselines = new WeakMap()
const userEditedForms = new WeakSet()
const pendingPreviewForms = new Map()
const boundPreviewIframes = new WeakSet()
const bypassedSubmitForms = new WeakSet()
const customSources = new Map()
let fallbackSourceSeq = 0
let initialized = false
let baselinesSettled = false
let activeDialogPromise = null
let pendingGuardAction = null

// Literal gettext() calls so makemessages -d djangojs can extract the new UI strings.
const unsavedChangesTitle = () => gettext('Unsaved changes')
const unsavedChangesMessage = () => gettext('You have unsaved changes!')
const unsavedChangesLeaveLabel = () => gettext('Leave page')
const unsavedChangesStayLabel = () => gettext('Stay on page')

const isFormElement = (node) => Boolean(node && node.tagName && node.tagName.toUpperCase() === 'FORM')

const isTrackableForm = (form) => {
    if (!isFormElement(form)) {
        return false
    }
    if (
        form.hasAttribute('data-unsaved-ignore') ||
        form.hasAttribute('data-asynctask-download') ||
        form.hasAttribute('data-asynctask-print') ||
        form.hasAttribute('data-import-task') ||
        form.hasAttribute('data-confirm')
    ) {
        return false
    }
    if ((form.getAttribute('role') || '').toLowerCase() === 'search') {
        return false
    }
    if (form.hasAttribute('data-unsaved-track')) {
        return true
    }
    const method = (form.getAttribute('method') || form.method || 'get').toLowerCase()
    return method === 'post'
}

const resolveFormFromTarget = (target) => {
    if (!target || typeof target !== 'object') {
        return null
    }
    if (isFormElement(target)) {
        return target
    }
    if ('form' in target && isFormElement(target.form)) {
        return target.form
    }
    if (typeof target.closest === 'function') {
        const directForm = target.closest('form')
        if (directForm) {
            return directForm
        }
        const label = target.closest('label[for]')
        if (label && label.htmlFor) {
            const control = document.getElementById(label.htmlFor)
            if (control && isFormElement(control.form)) {
                return control.form
            }
        }
    }
    return null
}

const shouldSkipField = (field) => {
    if (!field || !field.tagName) {
        return true
    }
    if (!field.name) {
        return true
    }
    const tagName = field.tagName.toUpperCase()
    if (IGNORED_FIELD_TAGS.has(tagName)) {
        return true
    }
    if (tagName === 'INPUT') {
        const type = (field.type || 'text').toLowerCase()
        if (IGNORED_INPUT_TYPES.has(type)) {
            return true
        }
    }
    if (field.hasAttribute?.('data-unsaved-ignore')) {
        return true
    }
    if (typeof field.closest === 'function' && field.closest('[data-unsaved-ignore]')) {
        return true
    }
    return false
}

const serializeFieldValue = (field, useDefaults = false) => {
    const tagName = field.tagName.toUpperCase()
    const type = (field.type || '').toLowerCase()
    if (tagName === 'INPUT' && (type === 'checkbox' || type === 'radio')) {
        const isChecked = useDefaults && 'defaultChecked' in field ? field.defaultChecked : field.checked
        return isChecked ? `1:${String(field.value ?? 'on')}` : '0'
    }
    if (tagName === 'SELECT') {
        const options = field.options || []
        if (field.multiple) {
            const selected = []
            for (let i = 0; i < options.length; i += 1) {
                const isSelected =
                    useDefaults && 'defaultSelected' in options[i] ? options[i].defaultSelected : options[i].selected
                if (isSelected) {
                    selected.push(String(options[i].value ?? ''))
                }
            }
            return selected.join('\u0000')
        }
        if (useDefaults && options.length > 0 && 'defaultSelected' in options[0]) {
            let fallbackOption = null
            for (let i = 0; i < options.length; i += 1) {
                if (options[i].defaultSelected) {
                    return String(options[i].value ?? '')
                }
                if (!fallbackOption && !options[i].disabled) {
                    fallbackOption = options[i]
                }
            }
            return fallbackOption ? String(fallbackOption.value ?? '') : ''
        }
    }
    if (tagName === 'INPUT' && type === 'file') {
        if (useDefaults) {
            return ''
        }
        const files = field.files || []
        const tokens = []
        for (let i = 0; i < files.length; i += 1) {
            const file = files[i]
            tokens.push(`${file.name}:${file.size}:${file.lastModified}`)
        }
        return tokens.join('\u0000')
    }
    if (useDefaults && 'defaultValue' in field) {
        return String(field.defaultValue ?? '')
    }
    return String(field.value ?? '')
}

const snapshotForm = (form, useDefaults = false) => {
    const entries = []
    const elements = form.elements || []
    for (let i = 0; i < elements.length; i += 1) {
        const field = elements[i]
        if (shouldSkipField(field)) {
            continue
        }
        const key = `${entries.length}:${field.name}`
        entries.push([key, serializeFieldValue(field, useDefaults)])
    }
    return entries
}

const snapshotsEqual = (a, b) => {
    if (!a || !b || a.length !== b.length) {
        return false
    }
    for (let i = 0; i < a.length; i += 1) {
        if (a[i][0] !== b[i][0] || a[i][1] !== b[i][1]) {
            return false
        }
    }
    return true
}

const ensureBaseline = (form, useDefaults = false) => {
    if (!isTrackableForm(form) || baselines.has(form)) {
        return
    }
    baselines.set(form, snapshotForm(form, useDefaults))
}

const refreshUneditedBaselines = () => {
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') {
        return
    }
    document.querySelectorAll('form').forEach((form) => {
        if (!isTrackableForm(form) || userEditedForms.has(form)) {
            return
        }
        baselines.set(form, snapshotForm(form, false))
    })
}

const captureAllBaselines = () => {
    refreshUneditedBaselines()
}

const scheduleBaselineRefresh = () => {
    if (typeof document === 'undefined') {
        return
    }
    const refresh = (settle = false) => {
        refreshUneditedBaselines()
        if (settle) {
            baselinesSettled = true
        }
    }
    if (document.readyState === 'loading') {
        document.addEventListener(
            'DOMContentLoaded',
            () => {
                refresh()
                if (typeof setTimeout === 'function') {
                    setTimeout(() => refresh(true), 0)
                } else {
                    refresh(true)
                }
            },
            { once: true },
        )
    } else {
        refresh()
        if (typeof setTimeout === 'function') {
            setTimeout(() => refresh(true), 0)
        } else {
            refresh(true)
        }
    }
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('load', () => refresh(true), { once: true })
    }
}

const evaluateForm = (form) => {
    if (!isTrackableForm(form)) {
        return false
    }
    const baseline = baselines.get(form)
    if (!baseline) {
        return false
    }
    return !snapshotsEqual(baseline, snapshotForm(form))
}

const markClean = (target) => {
    if (typeof target === 'string') {
        const source = customSources.get(target)
        if (source && typeof source.markClean === 'function') {
            source.markClean()
        }
        return
    }
    if (isFormElement(target)) {
        if (isTrackableForm(target)) {
            resetBaseline(target)
        } else {
            baselines.delete(target)
        }
        return
    }
    if (target && typeof target.markClean === 'function') {
        target.markClean()
        return
    }
    if (!target && typeof document !== 'undefined') {
        document.querySelectorAll('form').forEach((form) => {
            if (isTrackableForm(form)) {
                resetBaseline(form)
            } else {
                baselines.delete(form)
            }
        })
        customSources.forEach((source) => {
            if (typeof source.markClean === 'function') {
                source.markClean()
            }
        })
    }
}

const resetBaseline = (form, nextBaseline = null) => {
    if (!isFormElement(form)) {
        return
    }
    if (!isTrackableForm(form)) {
        baselines.delete(form)
        return
    }
    baselines.set(form, Array.isArray(nextBaseline) ? nextBaseline : snapshotForm(form))
    if (evaluateForm(form)) {
        userEditedForms.add(form)
    } else {
        userEditedForms.delete(form)
    }
}

const getBaseline = (form) => {
    if (!isFormElement(form)) {
        return null
    }
    const baseline = baselines.get(form)
    return Array.isArray(baseline) ? baseline.map((entry) => entry.slice()) : null
}

const snapshot = (form) => {
    if (!isFormElement(form)) {
        return null
    }
    return snapshotForm(form, false)
}

const register = (source) => {
    if (!source) {
        return null
    }
    if (isFormElement(source)) {
        if (!isTrackableForm(source) && !source.hasAttribute('data-unsaved-ignore')) {
            source.setAttribute('data-unsaved-track', 'true')
        }
        ensureBaseline(source)
        return source
    }
    if (typeof source.isDirty === 'function') {
        const key = source.id || `__source_${++fallbackSourceSeq}`
        customSources.set(key, source)
        return key
    }
    return null
}

const unregister = (targetOrId) => {
    if (!targetOrId) {
        return
    }
    if (typeof targetOrId === 'string') {
        customSources.delete(targetOrId)
        return
    }
    if (isFormElement(targetOrId)) {
        baselines.delete(targetOrId)
        userEditedForms.delete(targetOrId)
        return
    }
    for (const [key, value] of customSources.entries()) {
        if (value === targetOrId) {
            customSources.delete(key)
        }
    }
}

const isDirty = (target) => {
    if (typeof target === 'string') {
        const source = customSources.get(target)
        return Boolean(source && typeof source.isDirty === 'function' && source.isDirty())
    }
    if (isFormElement(target)) {
        return evaluateForm(target)
    }
    if (target && typeof target.isDirty === 'function') {
        return Boolean(target.isDirty())
    }
    return isAnyDirty()
}

const hasOtherDirty = (excludedTarget = null) => {
    if (typeof document !== 'undefined') {
        const forms = document.querySelectorAll('form')
        for (let i = 0; i < forms.length; i += 1) {
            if (forms[i] === excludedTarget) {
                continue
            }
            if (baselines.has(forms[i]) && evaluateForm(forms[i])) {
                return true
            }
        }
    }
    for (const [key, source] of customSources.entries()) {
        if (source === excludedTarget || key === excludedTarget) {
            continue
        }
        if (typeof source.isDirty === 'function' && source.isDirty()) {
            return true
        }
    }
    return false
}

const isAnyDirty = () => hasOtherDirty(null)

const shouldIgnoreLink = (link) => {
    if (link.hasAttribute('download') || link.hasAttribute('data-unsaved-allow')) {
        return true
    }
    const toggle = (link.getAttribute('data-toggle') || '').trim().toLowerCase()
    const bsToggle = (link.getAttribute('data-bs-toggle') || '').trim().toLowerCase()
    if (
        IGNORED_LINK_TOGGLES.has(toggle) ||
        IGNORED_LINK_TOGGLES.has(bsToggle) ||
        link.hasAttribute('data-dismiss') ||
        link.hasAttribute('data-bs-dismiss') ||
        link.hasAttribute('data-dialog-target') ||
        link.hasAttribute('data-lightbox')
    ) {
        return true
    }
    const target = (link.getAttribute('target') || '').toLowerCase()
    if (target && target !== '_self') {
        return true
    }
    const rawHref = (link.getAttribute('href') || '').trim()
    if (rawHref.startsWith('#') || rawHref.toLowerCase().startsWith('javascript:')) {
        return true
    }
    try {
        const baseHref = typeof window !== 'undefined' && window.location ? window.location.href : 'http://localhost/'
        const dest = new URL(link.href || rawHref || baseHref, baseHref)
        if (dest.protocol !== 'http:' && dest.protocol !== 'https:') {
            return true
        }
    } catch (error) {
        return false
    }
    return false
}

const showFallbackConfirmDialog = (options) => {
    let dialog = document.getElementById(DIALOG_ID)
    if (!dialog && document.body && typeof document.createElement === 'function') {
        dialog = document.createElement('dialog')
        dialog.id = DIALOG_ID
        dialog.className = 'pretix-confirm-dialog orga-confirm-dialog'
        dialog.setAttribute('aria-labelledby', `${DIALOG_ID}-title`)
        dialog.setAttribute('aria-describedby', `${DIALOG_ID}-message`)

        const content = document.createElement('div')
        content.className = 'pretix-confirm-dialog__content'

        const titleEl = document.createElement('h4')
        titleEl.id = `${DIALOG_ID}-title`
        titleEl.className = 'pretix-confirm-dialog__title orga-confirm-dialog-title'

        const messageEl = document.createElement('p')
        messageEl.id = `${DIALOG_ID}-message`
        messageEl.className = 'pretix-confirm-dialog__message orga-confirm-dialog-message'

        const actionsEl = document.createElement('div')
        actionsEl.className = 'pretix-confirm-dialog__actions text-right orga-confirm-dialog-actions'

        const cancelBtn = document.createElement('button')
        cancelBtn.type = 'button'
        cancelBtn.id = `${DIALOG_ID}-cancel`
        cancelBtn.className = 'btn btn-default'

        const confirmBtn = document.createElement('button')
        confirmBtn.type = 'button'
        confirmBtn.id = `${DIALOG_ID}-confirm`
        confirmBtn.className = 'btn btn-danger'

        actionsEl.append(cancelBtn, confirmBtn)
        content.append(titleEl, messageEl, actionsEl)
        dialog.append(content)
        document.body.append(dialog)
    }

    if (!dialog || typeof dialog.showModal !== 'function') {
        return Promise.resolve(window.confirm(options.message))
    }

    const titleEl = document.getElementById(`${DIALOG_ID}-title`)
    const messageEl = document.getElementById(`${DIALOG_ID}-message`)
    const confirmBtn = document.getElementById(`${DIALOG_ID}-confirm`)
    const cancelBtn = document.getElementById(`${DIALOG_ID}-cancel`)

    if (!titleEl || !messageEl || !confirmBtn || !cancelBtn) {
        return Promise.resolve(window.confirm(options.message))
    }

    titleEl.textContent = options.title
    messageEl.textContent = options.message
    confirmBtn.textContent = options.confirmLabel
    cancelBtn.textContent = options.cancelLabel

    return new Promise((resolve) => {
        const finish = (confirmed) => {
            confirmBtn.removeEventListener('click', onConfirm)
            cancelBtn.removeEventListener('click', onCancel)
            dialog.removeEventListener('cancel', onCancel)
            dialog.removeEventListener('click', onBackdropClick)
            if (dialog.open) {
                dialog.close()
            }
            resolve(confirmed)
        }
        const onConfirm = () => finish(true)
        const onCancel = () => finish(false)
        const onBackdropClick = (event) => {
            if (event.target === dialog) {
                finish(false)
            }
        }
        confirmBtn.addEventListener('click', onConfirm)
        cancelBtn.addEventListener('click', onCancel)
        dialog.addEventListener('cancel', onCancel)
        dialog.addEventListener('click', onBackdropClick)
        dialog.showModal()
        cancelBtn.focus()
    })
}

const confirmLeave = () => {
    if (activeDialogPromise) {
        return activeDialogPromise
    }
    const options = {
        title: unsavedChangesTitle(),
        message: unsavedChangesMessage(),
        confirmLabel: unsavedChangesLeaveLabel(),
        cancelLabel: unsavedChangesStayLabel(),
        confirmClass: 'btn-danger',
    }
    let promptPromise
    if (typeof window !== 'undefined' && typeof window.showConfirmDialog === 'function') {
        promptPromise = window.showConfirmDialog(options)
    } else if (typeof window !== 'undefined' && typeof window.showOrgaConfirmDialog === 'function') {
        promptPromise = window.showOrgaConfirmDialog(options.message)
    } else {
        promptPromise = showFallbackConfirmDialog(options)
    }

    activeDialogPromise = Promise.resolve(promptPromise).finally(() => {
        activeDialogPromise = null
    })
    return activeDialogPromise
}

const notifyStay = (form) => {
    if (!form || typeof form.dispatchEvent !== 'function' || typeof CustomEvent !== 'function') {
        return
    }
    form.dispatchEvent(new CustomEvent('unsavedchanges:stay'))
}

const runGuardedAction = (action) => {
    if (pendingGuardAction) {
        return pendingGuardAction
    }
    pendingGuardAction = confirmLeave()
        .then((leave) => {
            if (leave) {
                action()
            }
            return leave
        })
        .finally(() => {
            pendingGuardAction = null
        })
    return pendingGuardAction
}

const navigate = (url) => {
    if (!url || typeof window === 'undefined' || !window.location) {
        return Promise.resolve(false)
    }
    if (!isAnyDirty()) {
        window.location.href = url
        return Promise.resolve(true)
    }
    return runGuardedAction(() => {
        window.location.href = url
    })
}

const redirectIfAllowed = (url, submittedForm = null) => {
    if (!url || typeof window === 'undefined' || !window.location) {
        return Promise.resolve(false)
    }
    const submittedDirty = isFormElement(submittedForm) && evaluateForm(submittedForm)
    if (!submittedDirty && !hasOtherDirty(submittedForm)) {
        window.location.href = url
        return Promise.resolve(true)
    }
    return runGuardedAction(() => {
        window.location.href = url
    })
}

const markUserEdit = (form, event) => {
    if (!form) {
        return
    }
    if (!baselinesSettled && event && event.isTrusted === false) {
        return
    }
    userEditedForms.add(form)
}

const onInteractionStart = (event) => {
    const form = resolveFormFromTarget(event.target)
    if (form) {
        ensureBaseline(form, false)
    }
}

const onFormMutation = (event) => {
    const form = resolveFormFromTarget(event.target)
    if (!form) {
        return
    }
    if (!baselines.has(form)) {
        // A mutation can arrive before any focus event; compare against HTML defaults
        // so the edit is not lost, then later refreshes keep unedited widget values.
        ensureBaseline(form, true)
    }
    markUserEdit(form, event)
    evaluateForm(form)
}

const getSubmitTarget = (form, submitter) => {
    const submitterTarget =
        submitter && typeof submitter.getAttribute === 'function' ? submitter.getAttribute('formtarget') : ''
    const formTarget = form && typeof form.getAttribute === 'function' ? form.getAttribute('target') : ''
    return (submitterTarget || formTarget || '').trim()
}

const findTargetIframe = (target) => {
    if (!target || typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') {
        return null
    }
    const iframes = document.querySelectorAll('iframe[name]')
    for (let i = 0; i < iframes.length; i += 1) {
        if (iframes[i].getAttribute('name') === target) {
            return iframes[i]
        }
    }
    return null
}

const isPreviewResponseSuccess = (iframe) => {
    try {
        const doc = iframe.contentDocument
        if (!doc) {
            return false
        }
        const contentType = String(doc.contentType || '').toLowerCase()
        if (contentType && !contentType.includes('html')) {
            return true
        }
        if (doc.querySelector?.('embed[type="application/pdf"], object[type="application/pdf"]')) {
            return true
        }
        return Boolean(doc.querySelector?.('[data-unsaved-preview-success]'))
    } catch (error) {
        return false
    }
}

const bindPreviewIframeLoad = (iframe) => {
    if (!iframe || boundPreviewIframes.has(iframe) || typeof iframe.addEventListener !== 'function') {
        return
    }
    boundPreviewIframes.add(iframe)
    iframe.addEventListener('load', () => {
        const name = iframe.getAttribute('name')
        const queue = name ? pendingPreviewForms.get(name) : null
        if (!queue || queue.length === 0) {
            return
        }
        const pending = queue.shift()
        if (queue.length === 0) {
            pendingPreviewForms.delete(name)
        }
        if (pending && isPreviewResponseSuccess(iframe)) {
            resetBaseline(pending.form, pending.baseline)
        }
    })
}

const isNavigationFormSubmit = (form, submitter) => {
    if (!isFormElement(form)) {
        return false
    }
    if (
        form.hasAttribute('data-unsaved-allow') ||
        form.hasAttribute('data-asynctask') ||
        form.hasAttribute('data-asynctask-download') ||
        form.hasAttribute('data-asynctask-print') ||
        form.hasAttribute('data-import-task')
    ) {
        return false
    }
    const target = getSubmitTarget(form, submitter).toLowerCase()
    return !target || target === '_self'
}

const confirmDialogPending = (form) => {
    if (!form.hasAttribute('data-confirm')) {
        return false
    }
    if (typeof window === 'undefined' || typeof window.showConfirmDialog !== 'function') {
        return false
    }
    return form.dataset?.confirmBypass !== '1'
}

const resubmitForm = (form, submitter) => {
    bypassedSubmitForms.add(form)
    if (form.hasAttribute('data-confirm') && form.dataset) {
        form.dataset.confirmBypass = '1'
    }
    try {
        if (typeof form.requestSubmit === 'function') {
            if (submitter && submitter.form === form) {
                form.requestSubmit(submitter)
            } else {
                form.requestSubmit()
            }
        } else if (typeof form.submit === 'function') {
            markClean(form)
            form.submit()
        }
    } finally {
        bypassedSubmitForms.delete(form)
    }
}

const onFormSubmitGuard = (event) => {
    if (event.defaultPrevented || !isFormElement(event.target)) {
        return
    }
    const form = event.target
    if (bypassedSubmitForms.has(form)) {
        return
    }
    if (confirmDialogPending(form)) {
        return
    }
    const submitter = event.submitter || null
    if (!isNavigationFormSubmit(form, submitter) || !hasOtherDirty(form)) {
        return
    }
    event.preventDefault()
    runGuardedAction(() => {
        resubmitForm(form, submitter)
    }).then((leave) => {
        if (!leave) {
            notifyStay(form)
        }
    })
}

const onFormSubmit = (event) => {
    if (event.defaultPrevented || !isFormElement(event.target)) {
        return
    }
    const form = event.target
    const target = getSubmitTarget(form, event.submitter)
    if (target && target.toLowerCase() !== '_self') {
        const iframe = findTargetIframe(target)
        if (iframe) {
            ensureBaseline(form)
            const queue = pendingPreviewForms.get(target) || []
            queue.push({
                form,
                baseline: snapshotForm(form),
            })
            pendingPreviewForms.set(target, queue)
            bindPreviewIframeLoad(iframe)
        }
        return
    }
    markClean(form)
}

const onDocumentClick = (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return
    }
    const target = event.target
    const link = target && typeof target.closest === 'function' ? target.closest('a[href]') : null
    if (!link || shouldIgnoreLink(link)) {
        return
    }
    if (!isAnyDirty()) {
        return
    }
    event.preventDefault()
    const destination = link.href || (typeof window !== 'undefined' && window.location ? window.location.href : '')
    runGuardedAction(() => {
        if (typeof window !== 'undefined' && window.location) {
            window.location.assign(destination)
        }
    })
}

const drainQueue = () => {
    if (typeof window === 'undefined') {
        return
    }
    const queue = window[QUEUE_KEY]
    if (!Array.isArray(queue) || queue.length === 0) {
        return
    }
    const items = queue.splice(0, queue.length)
    items.forEach((item) => {
        if (!item) {
            return
        }
        if (item.type === 'register') {
            register(item.target)
        } else if (item.type === 'markClean') {
            markClean(item.target)
        } else if (item.type === 'unregister') {
            unregister(item.target)
        } else {
            register(item)
        }
    })
}

const api = {
    register,
    unregister,
    markClean,
    resetBaseline,
    getBaseline,
    snapshot,
    isDirty,
    hasOtherDirty,
    isAnyDirty,
    confirmLeave,
    navigate,
    redirectIfAllowed,
}

const initUnsavedChanges = () => {
    if (typeof window !== 'undefined') {
        window.eventyayUnsavedChanges = api
        drainQueue()
    }
    if (initialized || typeof document === 'undefined') {
        return
    }
    initialized = true
    captureAllBaselines()
    scheduleBaselineRefresh()
    // Capture-phase interaction listeners record baselines for dynamically added forms
    // before any widget or click handler mutates field values.
    document.addEventListener('pointerdown', onInteractionStart, true)
    document.addEventListener('keydown', onInteractionStart, true)
    document.addEventListener('focusin', onInteractionStart, true)
    document.addEventListener('input', onFormMutation, true)
    document.addEventListener('change', onFormMutation, true)
    document.addEventListener('submit', onFormSubmitGuard, true)
    document.addEventListener('submit', onFormSubmit)
    document.addEventListener('click', onDocumentClick)
}

initUnsavedChanges()

export {
    confirmLeave,
    getBaseline,
    hasOtherDirty,
    initUnsavedChanges,
    isAnyDirty,
    isDirty,
    markClean,
    navigate,
    redirectIfAllowed,
    register,
    resetBaseline,
    snapshot,
    unregister,
}
export default api
