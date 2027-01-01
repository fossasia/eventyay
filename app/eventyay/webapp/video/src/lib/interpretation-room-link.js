// Open the plugin directly. The Video Services iframe hides the Rooms tab.
export function interpretationRoomLink(dashboard, roomId, origin) {
	if (!dashboard || dashboard === '/missing-url-registration/' || !/^[1-9]\d*$/.test(String(roomId))) return null
	let url
	try {
		url = new URL(dashboard, origin)
	} catch {
		return null
	}
	if (url.origin !== origin) return null
	url.searchParams.delete('panel')
	url.searchParams.set('room', roomId)
	url.hash = ''
	return url.href
}
