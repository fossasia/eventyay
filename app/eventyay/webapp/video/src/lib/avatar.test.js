import test from 'node:test'
import assert from 'node:assert/strict'
import { getUploadedAvatarUrl } from './avatar.js'

test('uploaded avatar URL is used', () => {
	assert.equal(
		getUploadedAvatarUrl({ avatar: { url: '/media/avatar.png' } }),
		'/media/avatar.png'
	)
})

test('missing uploaded avatar has no image URL, even with a legacy Gravatar hash', () => {
	assert.equal(getUploadedAvatarUrl({ gravatar_hash: 'legacy-hash' }), undefined)
})

test('missing profile has no image URL', () => {
	assert.equal(getUploadedAvatarUrl(undefined), undefined)
})
