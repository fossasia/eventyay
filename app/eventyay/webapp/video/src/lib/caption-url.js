/**
 * Add a VoxBento listener token to a caption WebSocket URL.
 * Returns the URL unchanged when there is no token or it is not a WebSocket URL,
 * so the token is never sent over another scheme.
 */
export function captionWsUrlWithToken(wsUrl, token, baseUrl) {
	if (!token) return wsUrl
	const url = parseCaptionWsUrl(wsUrl, baseUrl)
	if (!url) return wsUrl
	url.searchParams.set('token', token)
	return url.toString()
}

/**
 * The caption endpoint a URL connects to, without its token.
 * A token refresh changes the URL but not the endpoint.
 */
export function captionEndpoint(wsUrl, baseUrl) {
	if (!wsUrl) return null
	const url = parseCaptionWsUrl(wsUrl, baseUrl)
	if (!url) return wsUrl
	url.searchParams.delete('token')
	return url.toString()
}

function parseCaptionWsUrl(wsUrl, baseUrl) {
	let url
	try {
		url = new URL(wsUrl, baseUrl)
	} catch (e) {
		console.warn('Failed to parse caption WebSocket URL:', wsUrl, e)
		return null
	}
	// A relative URL resolves against the page URL, which is http(s).
	if (url.protocol === 'https:') url.protocol = 'wss:'
	else if (url.protocol === 'http:') url.protocol = 'ws:'
	if (url.protocol !== 'wss:' && url.protocol !== 'ws:') {
		console.warn('Caption URL is not a WebSocket URL:', wsUrl)
		return null
	}
	return url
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
