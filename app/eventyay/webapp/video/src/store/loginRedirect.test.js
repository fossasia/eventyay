/**
 * Login redirect URL sanitization, decision, and error-display helpers.
 * Run: node --test src/store/loginRedirect.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
	buildLoginRedirectUrl,
	getFatalAuthDisplayCode,
	sanitizeLoginNextHash,
	shouldRedirectToLogin,
} from './loginRedirect.js'

test('sanitizeLoginNextHash removes token and invite fragments but keeps regular hashes', () => {
	assert.equal(sanitizeLoginNextHash('#token=secret-jwt'), '')
	assert.equal(sanitizeLoginNextHash('#invite=invite-code'), '')
	assert.equal(sanitizeLoginNextHash('#foo=1&token=secret-jwt'), '')
	assert.equal(sanitizeLoginNextHash('#room-details'), '#room-details')
	assert.equal(sanitizeLoginNextHash(''), '')
})

test('buildLoginRedirectUrl preserves a room deep link and query string', () => {
	const url = buildLoginRedirectUrl({
		loginUrl: '/login/',
		pathname: '/demo-org/demo-event/video/rooms/42',
		search: '?tab=chat',
		hash: '#section-2',
	})
	assert.equal(
		url,
		'/login/?next=%2Fdemo-org%2Fdemo-event%2Fvideo%2Frooms%2F42%3Ftab%3Dchat%23section-2'
	)
})

test('buildLoginRedirectUrl omits token and invite fragments from next', () => {
	const tokenUrl = buildLoginRedirectUrl({
		loginUrl: '/login/',
		pathname: '/demo-org/demo-event/video/rooms/42',
		search: '?lang=en',
		hash: '#token=super-secret',
	})
	assert.equal(
		tokenUrl,
		'/login/?next=%2Fdemo-org%2Fdemo-event%2Fvideo%2Frooms%2F42%3Flang%3Den'
	)

	const inviteUrl = buildLoginRedirectUrl({
		loginUrl: '/login/?existing=1',
		pathname: '/demo-org/demo-event/video/rooms/42',
		hash: '#invite=one-time-invite',
	})
	assert.equal(
		inviteUrl,
		'/login/?existing=1&next=%2Fdemo-org%2Fdemo-event%2Fvideo%2Frooms%2F42'
	)
})

test('buildLoginRedirectUrl prefers captured initialNextUrl and returns null without loginUrl', () => {
	assert.equal(
		buildLoginRedirectUrl({
			loginUrl: '/login/',
			initialNextUrl: '/demo-org/demo-event/video/rooms/42',
			pathname: '/demo-org/demo-event/video/',
			hash: '#token=ignored',
		}),
		'/login/?next=%2Fdemo-org%2Fdemo-event%2Fvideo%2Frooms%2F42'
	)
	assert.equal(
		buildLoginRedirectUrl({
			loginUrl: null,
			pathname: '/demo-org/demo-event/video/rooms/42',
		}),
		null
	)
})

test('shouldRedirectToLogin redirects eligible logged-out missing-credential errors', () => {
	const loginRedirectUrl = '/login/?next=%2Frooms%2F42'
	assert.equal(
		shouldRedirectToLogin({
			errorCode: 'auth.missing_id_or_token',
			isAuthenticated: false,
			loginRedirectUrl,
		}),
		true
	)
	assert.equal(
		shouldRedirectToLogin({
			errorCode: 'auth.missing_token',
			isAuthenticated: false,
			loginRedirectUrl,
		}),
		true
	)
	assert.equal(
		shouldRedirectToLogin({
			errorCode: 'auth.missing_id_or_token',
			isAuthenticated: false,
			loginRedirectUrl: null,
		}),
		false
	)
})

test('shouldRedirectToLogin keeps anonymous and invite sessions in place', () => {
	const loginRedirectUrl = '/login/?next=%2Frooms%2F42'
	for (const errorCode of ['auth.missing_token', 'auth.missing_id_or_token']) {
		assert.equal(
			shouldRedirectToLogin({ errorCode, inviteToken: 'invite-123', loginRedirectUrl }),
			false
		)
		assert.equal(
			shouldRedirectToLogin({ errorCode, clientId: 'anon-client-1', loginRedirectUrl }),
			false
		)
	}
})

test('authenticated auth.missing_token does not redirect and displays access denied', () => {
	const loginRedirectUrl = '/login/?next=%2Frooms%2F42'
	assert.equal(
		shouldRedirectToLogin({
			errorCode: 'auth.missing_token',
			isAuthenticated: true,
			loginRedirectUrl,
		}),
		false
	)
	assert.equal(
		getFatalAuthDisplayCode({ errorCode: 'auth.missing_token', isAuthenticated: true }),
		'auth.denied'
	)
	assert.equal(
		getFatalAuthDisplayCode({ errorCode: 'auth.missing_token', isAuthenticated: false }),
		'auth.missing_token'
	)
})
