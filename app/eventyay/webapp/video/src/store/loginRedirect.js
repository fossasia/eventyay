export function sanitizeLoginNextHash(hash) {
	if (!hash) return ''
	const params = new URLSearchParams(hash.startsWith('#') ? hash.slice(1) : hash)
	return (params.has('token') || params.has('invite')) ? '' : hash
}

export function buildLoginRedirectUrl({
	loginUrl,
	initialNextUrl = null,
	pathname = '',
	search = '',
	hash = '',
} = {}) {
	if (!loginUrl) return null
	const liveHash = sanitizeLoginNextHash(hash)
	const nextUrl = initialNextUrl || `${pathname}${search}${liveHash}`
	const separator = loginUrl.includes('?') ? '&' : '?'
	return `${loginUrl}${separator}next=${encodeURIComponent(nextUrl)}`
}

export function shouldRedirectToLogin({
	errorCode,
	isAuthenticated = false,
	inviteToken = null,
	clientId = null,
	loginRedirectUrl = null,
} = {}) {
	if (!loginRedirectUrl || inviteToken || clientId) return false
	if (errorCode === 'auth.missing_id_or_token') return true
	return errorCode === 'auth.missing_token' && !isAuthenticated
}

export function getFatalAuthDisplayCode({ errorCode, isAuthenticated = false } = {}) {
	if (errorCode === 'auth.missing_token' && isAuthenticated) {
		return 'auth.denied'
	}
	return errorCode
}
