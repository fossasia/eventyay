/**
 * Race-condition tests for UpcomingStreamCountdown across room changes and unmounts.
 * Run: node --test src/components/UpcomingStreamCountdown.test.js
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { registerHooks } from 'node:module'
import { createRenderer, defineComponent, h, nextTick, reactive } from 'vue'
import { parse, compileScript } from '@vue/compiler-sfc'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '..')
const componentPath = path.resolve(__dirname, 'UpcomingStreamCountdown.vue')

let currentNowMs = Date.parse('2026-10-21T12:00:00Z')

const momentModuleUrl = new URL('data:text/javascript,' + encodeURIComponent(`
const moment = (input) => ({
	tz() {
		return {
			format() { return String(input || '') }
		}
	}
})
moment.now = () => globalThis.__TEST_MOMENT_NOW__()
export default moment
`)).href

const apiModuleUrl = new URL('data:text/javascript,' + encodeURIComponent(`
export default { _config: { token: 'test-token', clientId: null } }
`)).href

globalThis.__TEST_MOMENT_NOW__ = () => currentNowMs

registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier === 'lib/timetravelMoment') {
			return { shortCircuit: true, url: momentModuleUrl }
		}
		if (specifier === 'lib/api') {
			return { shortCircuit: true, url: apiModuleUrl }
		}
		if (specifier === 'store/streamPolling') {
			return { shortCircuit: true, url: pathToFileURL(path.join(srcDir, 'store/streamPolling.js')).href }
		}
		return nextResolve(specifier, context)
	},
	load(url, context, nextLoad) {
		if (url.endsWith('.vue')) {
			const filePath = fileURLToPath(url)
			const source = fs.readFileSync(filePath, 'utf8')
			const { descriptor } = parse(source, { filename: filePath })
			const compiled = compileScript(descriptor, { id: 'upcoming-stream-countdown-test' })
			const code = `${compiled.content}\n__sfc_main__.render = () => null\n`.replace(
				'export default ',
				'const __sfc_main__ = '
			) + '\nexport default __sfc_main__\n'
			return { shortCircuit: true, format: 'module', source: code }
		}
		return nextLoad(url, context)
	}
})

const { default: UpcomingStreamCountdown } = await import(pathToFileURL(componentPath).href)

const { createApp } = createRenderer({
	createElement: (type) => ({ type, children: [] }),
	createText: (text) => ({ text }),
	createComment: (text) => ({ comment: text }),
	setText: () => {},
	setElementText: () => {},
	insert: (child, parent) => {
		if (parent && Array.isArray(parent.children)) {
			parent.children.push(child)
		}
	},
	remove: () => {},
	parentNode: () => null,
	nextSibling: () => null,
	patchProp: () => {},
})

function deferred() {
	let resolve
	let reject
	const promise = new Promise((res, rej) => {
		resolve = res
		reject = rej
	})
	return { promise, resolve, reject }
}

function flushPromises() {
	return new Promise((resolve) => setTimeout(resolve, 0))
}

function createFakeTimers() {
	let nextId = 1
	const activeIntervals = new Map()
	const origSetInterval = globalThis.setInterval
	const origClearInterval = globalThis.clearInterval

	globalThis.setInterval = (fn, ms) => {
		const id = nextId++
		activeIntervals.set(id, { fn, ms })
		return id
	}
	globalThis.clearInterval = (id) => {
		activeIntervals.delete(id)
	}

	return {
		activeIntervals,
		restore() {
			globalThis.setInterval = origSetInterval
			globalThis.clearInterval = origClearInterval
		}
	}
}

function createMockStore(rooms, onFetchCurrentStream) {
	const commits = []
	const dispatches = []
	const store = {
		state: reactive({
			world: { timezone: 'UTC' },
			rooms,
		}),
		getters: {
			eventRouting: { organizer: 'org', event: 'evt' },
		},
		commit(type, payload) {
			commits.push({ type, payload })
			const room = store.state.rooms.find(r => r.id === payload?.roomId)
			if (!room) return
			if (type === 'setRoomUpcomingStream') {
				room.upcomingStream = payload.stream
				room.upcomingStreamStartsAt = payload.startsAt
			} else if (type === 'setRoomCurrentStream') {
				room.currentStream = payload.stream
			}
		},
		dispatch(type, payload) {
			dispatches.push({ type, payload })
			if (type === 'fetchCurrentStream' && onFetchCurrentStream) {
				return onFetchCurrentStream(payload)
			}
			return Promise.resolve()
		}
	}
	return { store, commits, dispatches }
}

function mountCountdown({ initialRoom, rooms, onFetchCurrentStream }) {
	const { store, commits, dispatches } = createMockStore(rooms, onFetchCurrentStream)
	const parentState = reactive({ room: initialRoom })
	let countdownVm = null

	const Root = defineComponent({
		setup() {
			return () => h(UpcomingStreamCountdown, {
				room: parentState.room,
				ref: (el) => {
					if (el) countdownVm = el
				}
			})
		}
	})

	const app = createApp(Root)
	app.config.globalProperties.$store = store
	app.config.globalProperties.$t = (key) => key
	app.mount({ type: 'root', children: [] })

	return {
		get vm() {
			return countdownVm
		},
		setRoom(nextRoom) {
			parentState.room = nextRoom
		},
		unmount() {
			app.unmount()
		},
		store,
		commits,
		dispatches,
	}
}

test('ignores late /streams/next resolution after switching rooms and preserves new room loading state', async () => {
	const timers = createFakeTimers()
	const origFetch = globalThis.fetch
	const pendingFetches = []
	globalThis.fetch = (url) => {
		const d = deferred()
		pendingFetches.push({ url, ...d })
		return d.promise
	}

	try {
		currentNowMs = Date.parse('2026-10-21T12:00:00Z')
		const roomA = reactive({ id: 'room-a' })
		const roomB = reactive({ id: 'room-b' })
		const mounted = mountCountdown({ initialRoom: roomA, rooms: [roomA, roomB] })

		assert.equal(pendingFetches.length, 1)
		assert.match(pendingFetches[0].url, /\/rooms\/room-a\/streams\/next$/)
		assert.equal(mounted.vm.fetching, true)

		mounted.setRoom(roomB)
		await nextTick()

		assert.equal(pendingFetches.length, 2)
		assert.match(pendingFetches[1].url, /\/rooms\/room-b\/streams\/next$/)
		assert.equal(mounted.vm.fetching, true)
		assert.equal(mounted.vm.fetchingRoomId, 'room-b')

		// Late response for Room A arrives while Room B is still loading.
		pendingFetches[0].resolve({
			ok: true,
			async json() {
				return {
					id: 'stream-a',
					title: 'Room A Stream',
					start_time: '2026-10-21T12:05:00Z',
				}
			}
		})
		await flushPromises()

		assert.equal(mounted.vm.upcomingStream, null)
		assert.equal(mounted.vm.fetching, true)
		assert.equal(roomB.upcomingStream, undefined)
		assert.equal(mounted.commits.length, 0)

		// Room B response arrives.
		const streamB = {
			id: 'stream-b',
			title: 'Room B Stream',
			start_time: '2026-10-21T12:10:00Z',
		}
		pendingFetches[1].resolve({
			ok: true,
			async json() {
				return streamB
			}
		})
		await flushPromises()

		assert.equal(mounted.vm.upcomingStream?.id, 'stream-b')
		assert.equal(mounted.vm.fetching, false)
		assert.equal(roomB.upcomingStream?.id, 'stream-b')

		mounted.unmount()
		assert.equal(timers.activeIntervals.size, 0)
	} finally {
		globalThis.fetch = origFetch
		timers.restore()
	}
})

test('ignores late /streams/next rejection after switching rooms', async () => {
	const timers = createFakeTimers()
	const origFetch = globalThis.fetch
	const pendingFetches = []
	globalThis.fetch = (url) => {
		const d = deferred()
		pendingFetches.push({ url, ...d })
		return d.promise
	}

	try {
		currentNowMs = Date.parse('2026-10-21T12:00:00Z')
		const roomA = reactive({ id: 'room-a' })
		const roomB = reactive({ id: 'room-b' })
		const mounted = mountCountdown({ initialRoom: roomA, rooms: [roomA, roomB] })

		mounted.setRoom(roomB)
		await nextTick()

		const streamB = {
			id: 'stream-b',
			title: 'Room B Stream',
			start_time: '2026-10-21T12:10:00Z',
		}
		pendingFetches[1].resolve({
			ok: true,
			async json() {
				return streamB
			}
		})
		await flushPromises()
		assert.equal(mounted.vm.upcomingStream?.id, 'stream-b')

		// Stale Room A request fails later.
		pendingFetches[0].reject(new Error('network timeout'))
		await flushPromises()

		assert.equal(mounted.vm.upcomingStream?.id, 'stream-b')
		assert.equal(roomB.upcomingStream?.id, 'stream-b')
		assert.ok(mounted.vm.timeUntilStart > 0)

		mounted.unmount()
		assert.equal(timers.activeIntervals.size, 0)
	} finally {
		globalThis.fetch = origFetch
		timers.restore()
	}
})

test('ignores stale /streams/next response across rapid A -> B -> A room bounce', async () => {
	const timers = createFakeTimers()
	const origFetch = globalThis.fetch
	const pendingFetches = []
	globalThis.fetch = (url) => {
		const d = deferred()
		pendingFetches.push({ url, ...d })
		return d.promise
	}

	try {
		currentNowMs = Date.parse('2026-10-21T12:00:00Z')
		const roomA = reactive({ id: 'room-a' })
		const roomB = reactive({ id: 'room-b' })
		const mounted = mountCountdown({ initialRoom: roomA, rooms: [roomA, roomB] })

		mounted.setRoom(roomB)
		await nextTick()
		mounted.setRoom(roomA)
		await nextTick()

		assert.equal(pendingFetches.length, 3)

		// First Room A request resolves late with stale data.
		pendingFetches[0].resolve({
			ok: true,
			async json() {
				return {
					id: 'stale-stream-a',
					title: 'Stale Stream A',
					start_time: '2026-10-21T12:03:00Z',
				}
			}
		})
		await flushPromises()

		assert.equal(mounted.vm.upcomingStream, null)
		assert.equal(mounted.vm.fetching, true)

		// Latest Room A request resolves.
		pendingFetches[2].resolve({
			ok: true,
			async json() {
				return {
					id: 'fresh-stream-a',
					title: 'Fresh Stream A',
					start_time: '2026-10-21T12:08:00Z',
				}
			}
		})
		await flushPromises()

		assert.equal(mounted.vm.upcomingStream?.id, 'fresh-stream-a')
		assert.equal(mounted.vm.fetching, false)

		mounted.unmount()
		assert.equal(timers.activeIntervals.size, 0)
	} finally {
		globalThis.fetch = origFetch
		timers.restore()
	}
})

test('ignores /streams/next resolution after unmount and does not leak intervals', async () => {
	const timers = createFakeTimers()
	const origFetch = globalThis.fetch
	const pendingFetches = []
	globalThis.fetch = (url) => {
		const d = deferred()
		pendingFetches.push({ url, ...d })
		return d.promise
	}

	try {
		currentNowMs = Date.parse('2026-10-21T12:00:00Z')
		const roomA = reactive({ id: 'room-a' })
		const mounted = mountCountdown({ initialRoom: roomA, rooms: [roomA] })
		assert.equal(timers.activeIntervals.size, 1)

		mounted.unmount()
		assert.equal(timers.activeIntervals.size, 0)

		pendingFetches[0].resolve({
			ok: true,
			async json() {
				return {
					id: 'stream-a',
					title: 'Late Stream',
					start_time: '2026-10-21T12:05:00Z',
				}
			}
		})
		await flushPromises()

		assert.equal(mounted.commits.length, 0)
		assert.equal(timers.activeIntervals.size, 0)
	} finally {
		globalThis.fetch = origFetch
		timers.restore()
	}
})

test('updateCountdown ignores fetchCurrentStream completion after switching rooms', async () => {
	const timers = createFakeTimers()
	const origFetch = globalThis.fetch
	const pendingCurrent = []
	const pendingNext = []
	globalThis.fetch = (url) => {
		const d = deferred()
		pendingNext.push({ url, ...d })
		return d.promise
	}

	try {
		currentNowMs = Date.parse('2026-10-21T12:00:00Z')
		const streamA = {
			id: 'stream-a',
			title: 'Stream A',
			url: 'https://example.com/a.m3u8',
			start_time: '2026-10-21T12:00:10Z',
			end_time: '2026-10-21T12:30:00Z',
		}
		const streamB = {
			id: 'stream-b',
			title: 'Stream B',
			url: 'https://example.com/b.m3u8',
			start_time: '2026-10-21T12:05:00Z',
			end_time: '2026-10-21T12:35:00Z',
		}
		const roomA = reactive({ id: 'room-a', upcomingStream: streamA })
		const roomB = reactive({ id: 'room-b', upcomingStream: streamB })

		const mounted = mountCountdown({
			initialRoom: roomA,
			rooms: [roomA, roomB],
			onFetchCurrentStream(roomId) {
				const d = deferred()
				pendingCurrent.push({ roomId, ...d })
				return d.promise
			}
		})

		assert.equal(mounted.vm.upcomingStream?.id, 'stream-a')
		assert.equal(mounted.vm.timeUntilStart, 10)

		// Advance clock to stream A start so updateCountdown awaits fetchCurrentStream('room-a').
		currentNowMs = Date.parse('2026-10-21T12:00:10Z')
		const countdownPromise = mounted.vm.updateCountdown()
		assert.equal(pendingCurrent.length, 1)
		assert.equal(pendingCurrent[0].roomId, 'room-a')

		// Switch to Room B while fetchCurrentStream('room-a') is still pending.
		mounted.setRoom(roomB)
		await nextTick()
		assert.equal(mounted.vm.upcomingStream?.id, 'stream-b')
		assert.equal(mounted.vm.timeUntilStart, 290)

		// Resolve Room A's fetchCurrentStream.
		pendingCurrent[0].resolve()
		await countdownPromise
		await flushPromises()

		// Room B's upcoming stream must remain intact and no extra Room B clear/fetch happened.
		assert.equal(mounted.vm.upcomingStream?.id, 'stream-b')
		assert.equal(roomB.upcomingStream?.id, 'stream-b')
		assert.equal(mounted.vm.timeUntilStart, 290)
		assert.equal(mounted.commits.some(c => c.payload?.roomId === 'room-b' && c.payload?.stream === null), false)
		assert.equal(mounted.commits.some(c => c.type === 'setRoomCurrentStream'), false)
		assert.equal(pendingNext.filter(p => p.url.includes('/rooms/room-b/')).length, 1)

		mounted.unmount()
		assert.equal(timers.activeIntervals.size, 0)
	} finally {
		globalThis.fetch = origFetch
		timers.restore()
	}
})

test('updateCountdown does not clear store or restart timers if unmounted while fetchCurrentStream is pending', async () => {
	const timers = createFakeTimers()
	const origFetch = globalThis.fetch
	const pendingCurrent = []
	const pendingNext = []
	globalThis.fetch = (url) => {
		const d = deferred()
		pendingNext.push({ url, ...d })
		return d.promise
	}

	try {
		currentNowMs = Date.parse('2026-10-21T12:00:00Z')
		const streamA = {
			id: 'stream-a',
			title: 'Stream A',
			url: 'https://example.com/a.m3u8',
			start_time: '2026-10-21T12:00:10Z',
			end_time: '2026-10-21T12:30:00Z',
		}
		const roomA = reactive({ id: 'room-a', upcomingStream: streamA })

		const mounted = mountCountdown({
			initialRoom: roomA,
			rooms: [roomA],
			onFetchCurrentStream(roomId) {
				const d = deferred()
				pendingCurrent.push({ roomId, ...d })
				return d.promise
			}
		})

		currentNowMs = Date.parse('2026-10-21T12:00:10Z')
		const countdownPromise = mounted.vm.updateCountdown()
		assert.equal(pendingCurrent.length, 1)
		assert.equal(pendingNext.length, 1)

		mounted.unmount()
		assert.equal(timers.activeIntervals.size, 0)

		pendingCurrent[0].resolve()
		await countdownPromise
		await flushPromises()

		assert.equal(mounted.commits.length, 0)
		assert.equal(pendingNext.length, 1)
		assert.equal(timers.activeIntervals.size, 0)
	} finally {
		globalThis.fetch = origFetch
		timers.restore()
	}
})
