export function normalizeLocale(language) {
	return String(language || '').toLowerCase().replace(/_/g, '-')
}

export function headerDateLocale(requestedLanguage, lines) {
	const available = lines || {}
	const ui = normalizeLocale(requestedLanguage)
	if (ui && available[ui]) return ui
	const base = ui.split('-')[0]
	if (base && available[base]) return base
	return ''
}

export function titleLocale({requestedLanguage, eventLanguage, eventLocale, linked, eventLocales}) {
	const ui = normalizeLocale(requestedLanguage)
	const locales = (eventLocales || []).map(normalizeLocale)
	const content = normalizeLocale(eventLanguage)
	const fallback = normalizeLocale(eventLocale)
	if (linked && ui && locales.includes(ui)) return ui
	if (!linked) return content || ui
	return fallback || content || ui
}

export function directionLanguage(active, requested) {
	const requestedCode = normalizeLocale(requested)
	const activeCode = normalizeLocale(active)
	if (activeCode === 'en' && (requestedCode === 'en' || requestedCode.startsWith('en-'))) {
		return requestedCode || activeCode
	}
	return activeCode || requestedCode
}

export function pickEventTitle(names, locale) {
	const code = normalizeLocale(locale)
	if (!code || !names) return ''
	return names[code] || names[code.split('-')[0]] || ''
}

export function namesWithLiveTitle(names, {liveTitle, loadedTitle, language}) {
	const copy = {...(names || {})}
	const code = normalizeLocale(language)
	if (!liveTitle || !loadedTitle || liveTitle === loadedTitle || !code) return copy
	copy[code] = liveTitle
	return copy
}

export function textDirectionState(language, rtlLocales) {
	const code = normalizeLocale(language)
	const rtl = new Set((rtlLocales || []).map(normalizeLocale))
	const base = code.split('-')[0]
	const isRtl = Boolean(code) && (rtl.has(code) || rtl.has(base))
	return {
		dir: isRtl ? 'rtl' : 'ltr',
		lang: code || 'en',
		rtlClass: isRtl,
	}
}

export function applyTextDirection(language, rtlLocales, root) {
	const target = root || (typeof document !== 'undefined' ? document.documentElement : null)
	if (!target) return null
	const state = textDirectionState(language, rtlLocales)
	target.dir = state.dir
	target.lang = state.lang
	if (target.classList) target.classList.toggle('rtl', state.rtlClass)
	return state
}
