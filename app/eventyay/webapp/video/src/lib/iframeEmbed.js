/**
 * Detect same-origin iframe embed failures (e.g. connection refused) that still fire `load`.
 */
export function isIframeShowingBrowserError(iframeEl) {
	if (!iframeEl?.contentWindow) return false
	try {
		const href = iframeEl.contentWindow.location.href
		if (!href || href === 'about:blank') {
			return false
		}
		if (href.startsWith('chrome-error://') || href.startsWith('edge-error://')) {
			return true
		}
		const doc = iframeEl.contentDocument
		if (!doc) return false
		const text = doc.body?.innerText || ''
		if (/refused to connect|can't reach this page|unable to connect|err_connection_refused/i.test(text)) {
			return true
		}
		const title = doc.title || ''
		if (/refused|can't reach|error/i.test(title)) {
			return true
		}
	} catch {
		return false
	}
	return false
}

export function canInspectIframeDocument(iframeEl) {
	if (!iframeEl?.contentWindow) return false
	try {
		return Boolean(iframeEl.contentDocument)
	} catch {
		return false
	}
}

/**
 * Cheap reachability check before pointing an iframe at a third-party origin.
 * Uses no-cors so a TCP response (even 4xx) counts as reachable.
 */
export async function probeEmbedOriginReachable(url, timeoutMs = 8000) {
	let origin
	try {
		origin = new URL(url, typeof window !== 'undefined' ? window.location.href : undefined).origin
	} catch {
		return false
	}
	const controller = new AbortController()
	const timer = setTimeout(() => controller.abort(), timeoutMs)
	try {
		await fetch(`${origin}/`, {
			method: 'GET',
			mode: 'no-cors',
			signal: controller.signal,
			cache: 'no-store',
		})
		return true
	} catch {
		return false
	} finally {
		clearTimeout(timer)
	}
}