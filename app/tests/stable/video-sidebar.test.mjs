import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../../eventyay/webapp/video/', import.meta.url))
const videoRequire = createRequire(`${root}package.json`)
const { createSSRApp, h } = videoRequire('vue')
const { renderToString } = videoRequire('vue/server-renderer')
const { createMemoryHistory, createRouter } = videoRequire('vue-router')
const { createStore } = videoRequire('vuex')
const { createServer } = await import(videoRequire.resolve('vite'))
const { default: vue } = await import(videoRequire.resolve('@vitejs/plugin-vue'))
const originalWindow = globalThis.window
let server
let RoomsSidebar

before(async () => {
	globalThis.window = { eventyay: {} }
	server = await createServer({
		configFile: false,
		root,
		server: { middlewareMode: true, hmr: false, ws: false, watch: null },
		resolve: { alias: { lib: `${root}src/lib` } },
		plugins: [vue(), {
			name: 'sidebar-test-stubs',
			enforce: 'pre',
			transform(source, id) {
				// Exercise the real script and template without loading sidebar styles.
				if (id.endsWith('/RoomsSidebar.vue')) return source.replace(/<style\b[^>]*>[\s\S]*?<\/style>/g, '')
			},
			resolveId(id) {
				if (id === `${root}src/lib/timetravelMoment`) return '\0sidebar-test:lib/timetravelMoment'
				if (id === 'theme' || id === 'features' || id === 'lib/timetravelMoment' || id.startsWith('components/')) {
					return `\0sidebar-test:${id}`
				}
			},
			load(id) {
				if (id === '\0sidebar-test:features') return 'export default {enabled: () => false}'
				if (id === '\0sidebar-test:lib/timetravelMoment') return 'export {default} from "moment"'
				if (id.startsWith('\0sidebar-test:')) return 'export default {}'
			},
		}],
	})
	RoomsSidebar = (await server.ssrLoadModule('/src/components/RoomsSidebar.vue')).default
})

after(async () => {
	await server?.close()
	if (originalWindow === undefined) delete globalThis.window
	else globalThis.window = originalWindow
})

async function renderSidebar(base, eventUrl, route) {
	const router = createRouter({
		history: createMemoryHistory(base),
		routes: [
			{ name: 'about', path: '/about', component: {} },
			{ name: 'schedule', path: '/schedule', component: {} },
			{ name: 'schedule:speakers', path: '/schedule/speakers', component: {} },
			{ name: 'room', path: '/rooms/:roomId', component: {} },
		],
	})
	await router.push(route)
	const store = createStore({
		state: { world: { title: 'Demo event' }, rooms: [] },
		getters: { hasPermission: () => () => false },
		modules: {
			chat: { namespaced: true, state: { joinedChannels: [] }, getters: { notificationCount: () => () => 0 } },
			schedule: { namespaced: true, getters: { currentSessionPerRoom: () => ({}) } },
		},
	})
	const app = createSSRApp({ render: () => h(RoomsSidebar) })
	app.use(router)
	app.use(store)
	app.component('bunt-icon-button', { render: () => null })
	app.provide('eventUrl', eventUrl)
	Object.assign(app.config.globalProperties, {
		$t: value => value,
		$emojify: value => value,
		$mq: { above: { m: true }, below: { m: false } },
	})
	const html = await renderToString(app)
	const links = [...html.matchAll(/<a\b([^>]*)>(.*?)<\/a>/gs)]
	return {
		event: links.find(([, attrs]) => /class="[^"]*\bdropdown-toggle\b/.test(attrs))?.[0],
		overview: links.find(([, , content]) => content.includes('Overview'))?.[0],
	}
}

const cases = [
	{ base: '/org/event/video', eventUrl: '/org/event/', expected: '/org/event/' },
	{ base: '/org/event/video', eventUrl: 'https://events.example.org/custom/', expected: 'https://events.example.org/custom/' },
	{ base: '/org/event/video', eventUrl: '', expected: '/org/event/' },
	{ base: '/org/second/video/', eventUrl: undefined, expected: '/org/second/' },
	{ base: '/prefix/org/event/video', eventUrl: '', expected: '/prefix/org/event/' },
	{ base: '/video', eventUrl: undefined, expected: '/' },
	{ base: '/video/video/video', eventUrl: '', expected: '/video/video/' },
]

for (const { base, eventUrl, expected } of cases) {
	for (const route of ['/about', '/schedule', '/schedule/speakers', '/rooms/1']) {
		test(`sidebar destinations on ${base}${route} with eventUrl=${JSON.stringify(eventUrl)}`, async () => {
			const links = await renderSidebar(base, eventUrl, route)
			assert.ok(links.event?.includes(`href="${expected}"`), `event link: ${links.event}`)
			assert.ok(links.overview?.includes(`href="${base.replace(/\/$/, '')}/about"`), `Overview link: ${links.overview}`)
		})
	}
}
