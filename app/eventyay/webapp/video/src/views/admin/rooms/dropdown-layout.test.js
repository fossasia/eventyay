import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import pug from 'pug'
import stylus from 'stylus'
import { parse } from 'vue/compiler-sfc'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const videoRoot = path.resolve(__dirname, '../../../..')

function compileStylus(source, filename) {
	return stylus(source)
		.set('filename', filename)
		.set('paths', [
			path.join(videoRoot, 'src/styles'),
			path.join(videoRoot, '../schedule/src/styles'),
			path.join(videoRoot, 'node_modules'),
			path.join(videoRoot, 'node_modules/buntpapier')
		])
		.import('buntpapier/buntpapier/index.styl')
		.import(path.join(videoRoot, 'src/styles/variables.styl'))
		.import(path.join(videoRoot, 'src/styles/themed-buntpapier.styl'))
		.render()
}

function readSfc(relPath) {
	const fullPath = path.join(videoRoot, relPath)
	const source = fs.readFileSync(fullPath, 'utf8')
	const { descriptor } = parse(source, { filename: fullPath })
	return { fullPath, source, descriptor }
}

test('AdminRooms renders both Create Room dropdowns with fixed strategy and non-scrolling horizontal clip', () => {
	const { fullPath, descriptor } = readSfc('src/views/admin/rooms/index.vue')
	const html = pug.render(descriptor.template.content)

	assert.match(
		html,
		/<VideoProviderDropdown[^>]*class="[^"]*create-room-mobile[^"]*"[^>]*strategy="fixed"/,
		'mobile Create Room dropdown must use strategy="fixed"'
	)
	assert.match(
		html,
		/<VideoProviderDropdown[^>]*class="[^"]*create-room-desktop[^"]*"[^>]*strategy="fixed"/,
		'desktop Create Room dropdown must use strategy="fixed"'
	)

	const css = compileStylus(descriptor.styles.map(s => s.content).join('\n'), fullPath)
	const roomsRuleMatch = css.match(/\.c-admin-rooms\s*\{([^}]*)\}/)
	assert.ok(roomsRuleMatch, '.c-admin-rooms rule must exist in compiled CSS')

	const roomsRules = roomsRuleMatch[1]
	assert.match(roomsRules, /overflow-x:\s*clip\b/, '.c-admin-rooms must use overflow-x: clip')
	assert.doesNotMatch(roomsRules, /overflow-x:\s*hidden\b/, '.c-admin-rooms must not use overflow-x: hidden')
	assert.doesNotMatch(
		roomsRules,
		/overflow-y:\s*(auto|hidden|scroll)\b/,
		'.c-admin-rooms must not create a vertical scroll/clip boundary'
	)
})

test('VideoProviderDropdown bounds menu height with internal scrolling and forwards strategy to MenuDropdown', () => {
	const { fullPath, descriptor } = readSfc('src/components/VideoProviderDropdown.vue')
	const html = pug.render(descriptor.template.content)

	assert.match(
		html,
		/<menu-dropdown[^>]*:strategy="strategy"/,
		'VideoProviderDropdown must forward strategy prop to menu-dropdown'
	)

	const css = compileStylus(descriptor.styles.map(s => s.content).join('\n'), fullPath)
	const menuRuleMatch = css.match(/\.c-video-provider-dropdown\s+\.provider-menu\s*\{([^}]*)\}/)
	assert.ok(menuRuleMatch, '.provider-menu rule must exist in compiled CSS')

	const menuRules = menuRuleMatch[1]
	assert.match(menuRules, /max-height:\s*50vh\b/, '.provider-menu must bound height on short viewports')
	assert.match(menuRules, /overflow-y:\s*auto\b/, '.provider-menu must scroll internally when bounded')

	const optionRuleMatch = css.match(/\.c-video-provider-dropdown\s+\.provider-option\s*\{([^}]*)\}/)
	assert.ok(optionRuleMatch, '.provider-option rule must exist in compiled CSS')
	assert.match(optionRuleMatch[1], /flex:\s*none\b/, '.provider-option must not shrink when menu scrolls')

	const menuDropdown = readSfc('src/components/MenuDropdown.vue')
	assert.match(
		menuDropdown.descriptor.script.content,
		/strategy:\s*this\.strategy/,
		'MenuDropdown must pass strategy to createPopper'
	)
})
