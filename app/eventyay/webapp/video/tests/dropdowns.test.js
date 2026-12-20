import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { promisify } from 'node:util'
import { createServer } from 'vite'

test('video menus keep keyboard and pointer options reachable', async t => {
	const profile = await mkdtemp(join(tmpdir(), 'video-dropdown-'))
	t.after(() => rm(profile, { recursive: true, force: true }))
	const server = await createServer({
		root: join(import.meta.dirname, '..'),
		mode: 'test',
		server: { host: '127.0.0.1', port: 0, hmr: false },
		optimizeDeps: { entries: ['tests/dropdowns.html'] }
	})
	t.after(() => server.close())
	await server.listen()
	const { stdout } = await promisify(execFile)(process.env.CHROME_BIN || 'google-chrome', [
		'--headless', '--window-size=480,400', '--virtual-time-budget=3000',
		'--user-data-dir=' + profile, '--dump-dom', server.resolvedUrls.local[0] + 'tests/dropdowns.html'
	], { timeout: 30000 })
	assert.match(stdout, /<body>Video dropdowns passed<\/body>/)
})
