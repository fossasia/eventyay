// Video runs under <prefix>/<organizer>/<event>/video; platform pages live under <prefix>/.

export function platformBaseUrl(basePath = '', location = window.location) {
	const { protocol, host } = location
	const segments = String(basePath || '').split('/').filter(Boolean)
	const videoIndex = segments.lastIndexOf('video')
	if (videoIndex === -1) {
		return `${protocol}//${host}/`
	}
	const prefixSegments = segments.slice(0, Math.max(0, videoIndex - 2))
	const prefix = prefixSegments.length ? `/${prefixSegments.join('/')}/` : '/'
	return `${protocol}//${host}${prefix}`
}

export function platformUrl(path, basePath = '', location = window.location) {
	return platformBaseUrl(basePath, location) + String(path || '').replace(/^\/+/, '')
}

export const ACCOUNT_PUBLIC_PROFILE_PATH = 'common/account/public-profile'
