import test from 'node:test'
import assert from 'node:assert/strict'
import { captionCloseAction, captionEndpoint, captionWsUrlWithToken } from './caption-url.js'

const BASE = 'https://eventyay.example/video/event/org/ev/rooms/1'

test('returns the URL unchanged without a token', () => {
	const url = 'wss://vox.example/ws/captions/ev/1/?lang=de'
	assert.equal(captionWsUrlWithToken(url, null, BASE), url)
	assert.equal(captionWsUrlWithToken(url, '', BASE), url)
})

test('keeps the existing query and encodes the token', () => {
	assert.equal(
		captionWsUrlWithToken('wss://vox.example/ws/captions/ev/1/?lang=de', 'a b&c', BASE),
		'wss://vox.example/ws/captions/ev/1/?lang=de&token=a+b%26c'
	)
})

test('replaces an existing token', () => {
	assert.equal(
		captionWsUrlWithToken('wss://vox.example/ws?token=old', 'new', BASE),
		'wss://vox.example/ws?token=new'
	)
})

test('resolves a relative URL against the base as a WebSocket URL', () => {
	assert.equal(
		captionWsUrlWithToken('/ws/captions/1/', 't', BASE),
		'wss://eventyay.example/ws/captions/1/?token=t'
	)
	assert.equal(
		captionWsUrlWithToken('/ws/captions/1/', 't', 'http://localhost:8000/video/'),
		'ws://localhost:8000/ws/captions/1/?token=t'
	)
})

test('does not send the token over a non-WebSocket scheme', () => {
	assert.equal(captionWsUrlWithToken('ftp://vox.example/ws', 't', BASE), 'ftp://vox.example/ws')
	assert.equal(captionWsUrlWithToken('javascript:alert(1)', 't', BASE), 'javascript:alert(1)')
})

test('a token refresh keeps the caption endpoint', () => {
	const before = captionWsUrlWithToken('wss://vox.example/ws/captions/ev/1/?lang=de', 'old', BASE)
	const after = captionWsUrlWithToken('wss://vox.example/ws/captions/ev/1/?lang=de', 'new', BASE)
	assert.notEqual(before, after)
	assert.equal(captionEndpoint(before, BASE), captionEndpoint(after, BASE))
	assert.equal(captionEndpoint(after, BASE), captionEndpoint('wss://vox.example/ws/captions/ev/1/?lang=de', BASE))
})

test('another room or language is another caption endpoint', () => {
	assert.notEqual(
		captionEndpoint('wss://vox.example/ws/captions/ev/1/?token=t', BASE),
		captionEndpoint('wss://vox.example/ws/captions/ev/2/?token=t', BASE)
	)
	assert.notEqual(
		captionEndpoint('wss://vox.example/ws/captions/ev/1/?lang=de', BASE),
		captionEndpoint('wss://vox.example/ws/captions/ev/1/?lang=fr', BASE)
	)
	assert.notEqual(captionEndpoint(null, BASE), captionEndpoint('wss://vox.example/ws', BASE))
})

test('returns an unparseable URL unchanged', () => {
	assert.equal(captionWsUrlWithToken('http://[bad', 't', BASE), 'http://[bad')
})

test('first 4001 for a URL asks for a new token', () => {
	assert.equal(captionCloseAction(4001, { hasUrl: true, authRefreshRequested: false }), 'refresh-token')
})

test('4001 after a token refresh stops instead of looping', () => {
	assert.equal(captionCloseAction(4001, { hasUrl: true, authRefreshRequested: true }), 'stop')
})

test('other close codes keep the normal reconnect backoff', () => {
	for (const code of [1006, 1011, 1008, 1000]) {
		assert.equal(captionCloseAction(code, { hasUrl: true, authRefreshRequested: false }), 'reconnect')
		assert.equal(captionCloseAction(code, { hasUrl: true, authRefreshRequested: true }), 'reconnect')
	}
})

test('no reconnect after teardown or language switch', () => {
	assert.equal(captionCloseAction(4001, { hasUrl: false, authRefreshRequested: false }), 'none')
	assert.equal(captionCloseAction(1006, { hasUrl: false, authRefreshRequested: true }), 'none')
})
