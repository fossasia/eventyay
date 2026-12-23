import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chunkIntoRows } from './speakerCards.js'

const dirname = path.dirname(fileURLToPath(import.meta.url))
const speakersListSource = fs.readFileSync(path.join(dirname, 'components/SpeakersList.vue'), 'utf8')
const appSource = fs.readFileSync(path.join(dirname, 'App.vue'), 'utf8')
const scheduleViewSource = fs.readFileSync(path.join(dirname, 'components/ScheduleView.vue'), 'utf8')

test('chunkIntoRows preserves speaker order across supported column counts', () => {
	const speakers = ['A', 'B', 'C', 'D', 'E', 'F'].map((code) => ({ code }))

	assert.deepEqual(
		chunkIntoRows(speakers, 1).map((row) => row.map((s) => s.code)),
		[['A'], ['B'], ['C'], ['D'], ['E'], ['F']],
	)
	assert.deepEqual(
		chunkIntoRows(speakers, 2).map((row) => row.map((s) => s.code)),
		[['A', 'B'], ['C', 'D'], ['E', 'F']],
	)
	assert.deepEqual(
		chunkIntoRows(speakers, 3).map((row) => row.map((s) => s.code)),
		[['A', 'B', 'C'], ['D', 'E', 'F']],
	)
	assert.deepEqual(
		chunkIntoRows(speakers, 4).map((row) => row.map((s) => s.code)),
		[['A', 'B', 'C', 'D'], ['E', 'F']],
	)
})

test('chunkIntoRows handles empty lists and invalid column counts', () => {
	assert.deepEqual(chunkIntoRows([], 4), [])
	assert.deepEqual(chunkIntoRows([{ code: 'A' }, { code: 'B' }], 0), [[{ code: 'A' }], [{ code: 'B' }]])
	assert.deepEqual(chunkIntoRows([{ code: 'A' }, { code: 'B' }], Number.NaN), [[{ code: 'A' }], [{ code: 'B' }]])
})

test('SpeakersList uses row-aligned grid layout and omits empty role caption', () => {
	assert.match(speakersListSource, /import\s*\{\s*chunkIntoRows\s*\}\s*from\s*'\.\.\/speakerCards\.js'/)
	assert.match(speakersListSource, /featuredRows\(\)\s*\{\s*return chunkIntoRows\(this\.filteredSpeakers, this\.featuredColumnCapacity\)/)
	assert.match(speakersListSource, /p\.speaker-role-caption\(v-if="speaker\.speaker_role"\)/)
	assert.match(speakersListSource, /\.featured-speaker-row\s+display: grid\s+grid-template-columns: repeat\(var\(--speaker-columns, 4\), minmax\(0, 1fr\)\)\s+gap: 18px\s+align-items: stretch/)
	assert.match(speakersListSource, /&:has\(details\.featured-speaker-card\[open\]\)\s+align-items: start/)
})

test('SpeakersList wraps speaker text without truncation and tightens caption spacing', () => {
	assert.match(speakersListSource, /\.caption\s+padding: 6px 8px 12px\s+h4\.speaker-name-caption\s+margin: 0/)
	assert.match(speakersListSource, /\.speaker-clamp\s+display: block\s+white-space: normal\s+overflow: visible\s+overflow-wrap: anywhere/)
	assert.doesNotMatch(speakersListSource, /line-clamp:\s*1/)
	assert.doesNotMatch(speakersListSource, /^\s*height:\s*calc\(20px \* 1\.3\)/m)
	assert.doesNotMatch(speakersListSource, /^\s*height:\s*calc\(14px \* 1\.3\)/m)
})

test('speaker cards and schedule views pair foreground and background colors for light and dark hosts', () => {
	assert.match(appSource, /\.pretalx-schedule, dialog\.pretalx-modal\s+color: var\(--color-text, inherit\)/)
	assert.match(appSource, /:host\(:fullscreen\)\s+background: var\(--color-bg, #fff\)\s+color: var\(--color-text, rgb\(13, 15, 16\)\)/)
	assert.match(appSource, /fullscreen-root\(\)\s+background: var\(--color-bg, #fff\)\s+color: var\(--color-text, rgb\(13, 15, 16\)\)/)

	assert.match(scheduleViewSource, /\.c-schedule-view[\s\S]*?color: var\(--color-text, inherit\)\s+--pretalx-clr-text: var\(--color-text, rgb\(13, 15, 16\)\)/)
	assert.match(scheduleViewSource, /&\.is-printing-fullscreen\s+background: var\(--color-bg, #fff\)\s+color: var\(--color-text, rgb\(13, 15, 16\)\)/)

	assert.match(speakersListSource, /\.featured-speaker-card[\s\S]*?background: var\(--color-bg, \$clr-white\)\s+color: var\(--color-text, rgb\(13, 15, 16\)\)/)
	assert.match(speakersListSource, /\.speaker-card[\s\S]*?background: var\(--color-bg, \$clr-white\)\s+color: var\(--color-text, rgb\(13, 15, 16\)\)/)
})
