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
