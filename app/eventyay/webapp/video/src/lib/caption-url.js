/**
 * Add a VoxBento listener token to a caption WebSocket URL.
 * Returns the URL unchanged when there is no token or the URL cannot be parsed.
 */
export function captionWsUrlWithToken(wsUrl, token, baseUrl) {
	if (!token) return wsUrl
	try {
		const url = new URL(wsUrl, baseUrl)
		url.searchParams.set('token', token)
		return url.toString()
	} catch (e) {
		console.warn('Failed to parse caption WebSocket URL:', wsUrl, e)
		return wsUrl
	}
}

export const CAPTION_AUTH_FAILED = 4001

/**
 * Decide what LiveCaptions does when the caption socket closes.
 * VoxBento accepts the socket and then closes it with 4001 for a missing or rejected
 * listener token, so onopen resets the backoff and a plain retry would loop every second.
 * @returns {'none'|'refresh-token'|'stop'|'reconnect'}
 */
export function captionCloseAction(code, { hasUrl, authRefreshRequested }) {
	if (!hasUrl) return 'none'
	if (code !== CAPTION_AUTH_FAILED) return 'reconnect'
	return authRefreshRequested ? 'stop' : 'refresh-token'
}
