import test from 'node:test'
import assert from 'node:assert/strict'
import { captionWsUrlWithToken } from './caption-url.js'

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

test('resolves a relative URL against the base', () => {
	assert.equal(
		captionWsUrlWithToken('/ws/captions/1/', 't', BASE),
		'https://eventyay.example/ws/captions/1/?token=t'
	)
})

test('returns an unparseable URL unchanged', () => {
	assert.equal(captionWsUrlWithToken('http://[bad', 't', BASE), 'http://[bad')
})
