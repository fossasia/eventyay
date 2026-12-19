import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import stylus from 'stylus'
import { parse } from 'vue/compiler-sfc'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const videoRoot = path.resolve(__dirname, '../..')

function compileOrganiserSidebarCss() {
	const fullPath = path.join(videoRoot, 'src/components/OrganiserSidebar.vue')
	const source = fs.readFileSync(fullPath, 'utf8')
	const { descriptor } = parse(source, { filename: fullPath })
	return stylus(descriptor.styles.map(s => s.content).join('\n'))
		.set('filename', fullPath)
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

test('OrganiserSidebar event entry updates background, icon badge, and event name cohesively on hover/focus', () => {
	const css = compileOrganiserSidebarCss()

	const hoverBlockMatch = css.match(
		/\.c-organiser-sidebar\s+\.startpage-sidebar-context\s+\.dropdown-toggle:hover,\s*\.c-organiser-sidebar\s+\.startpage-sidebar-context\s+\.dropdown-toggle:focus\s*\{([^}]*)\}/
	)
	assert.ok(hoverBlockMatch, 'hover/focus rule for .dropdown-toggle must exist')
	assert.match(hoverBlockMatch[1], /(?:^|;)\s*background-color:\s*var\(--color-grey-pale,\s*(?:#eeeeee|#eee)\)/m)
	assert.match(hoverBlockMatch[1], /(?:^|;)\s*color:\s*var\(--color-primary-text-dark,\s*#145a8c\)/m)

	const badgeHoverMatch = css.match(
		/\.c-organiser-sidebar\s+\.startpage-sidebar-context\s+\.dropdown-toggle:hover\s+\.context-icon-badge,\s*\.c-organiser-sidebar\s+\.startpage-sidebar-context\s+\.dropdown-toggle:focus\s+\.context-icon-badge\s*\{([^}]*)\}/
	)
	assert.ok(badgeHoverMatch, 'hover/focus rule for .context-icon-badge must exist')
	assert.match(badgeHoverMatch[1], /background-color:\s*var\(--color-primary-text-dark,\s*#145a8c\)/)

	const nameMatch = css.match(
		/\.c-organiser-sidebar\s+\.startpage-sidebar-context\s+\.context-name\s*\{([^}]*)\}/
	)
	assert.ok(nameMatch, '.context-name rule must exist')
	assert.match(nameMatch[1], /(?:^|;)\s*color:\s*inherit\b/m, '.context-name must inherit color so it responds to .dropdown-toggle hover/focus')

	const metaMatch = css.match(
		/\.c-organiser-sidebar\s+\.startpage-sidebar-context\s+\.context-meta\s*\{([^}]*)\}/
	)
	assert.ok(metaMatch, '.context-meta rule must exist')
	assert.match(metaMatch[1], /(?:^|;)\s*color:\s*var\(--color-text-lighter,\s*(?:#777777|#777)\)/m)

	for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
		if (!selector.includes('.context-meta')) continue
		if (!/(?::hover|:focus)/.test(selector)) continue
		if (/(?:^|;)\s*color\s*:/m.test(body)) {
			assert.match(
				body,
				/(?:^|;)\s*color:\s*var\(--color-text-lighter,\s*(?:#777777|#777)\)/m,
				'.context-meta must remain legible on hover/focus'
			)
		}
	}
})
