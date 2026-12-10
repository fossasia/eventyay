import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createStore } from 'vuex'
import OrganiserSidebar from './OrganiserSidebar.vue'

vi.mock('components/CreateDmPrompt', () => ({ default: { template: '<div />' } }))
vi.mock('lib/api', () => ({ default: { call: vi.fn().mockResolvedValue({ results: [] }) } }))
vi.mock('lib/timetravelMoment', () => ({ default: () => ({ isSame: () => true, format: () => '' }) }))
vi.mock('lib/room-types', () => ({ inferRoomType: () => null, isChatManagedRoom: () => false }))
vi.mock('lib/video-providers', () => ({ isRoomVisibleToAttendee: () => true }))
vi.mock('theme', () => ({ default: {} }))

function createTestStore() {
	return createStore({
		state: { connected: false, world: null, rooms: [] },
		getters: {
			hasPermission: () => () => true,
			isAdminMode: () => false,
			isInterpretationEnabled: () => false
		},
		modules: {
			chat: {
				namespaced: true,
				getters: {
					directMessageChannels: () => [],
					directMessageChannelName: () => () => '',
					notificationCount: () => () => 0
				}
			}
		}
	})
}

function mountSidebar(props = {}, below = false) {
	return mount(OrganiserSidebar, {
		props,
		global: {
			plugins: [createTestStore()],
			mocks: {
				$t: (s) => s,
				$emojify: (s) => s,
				$localize: (s) => s,
				$route: { name: 'organizer', params: {} },
				$mq: { above: { m: !below }, below: { m: below } }
			},
			stubs: { 'bunt-icon-button': true, RouterLink: { template: '<a><slot /></a>' }, transition: false, teleport: true }
		}
	})
}

describe('OrganiserSidebar collapse state', () => {
	let rafCallbacks

	beforeEach(() => {
		rafCallbacks = []
		vi.stubGlobal('requestAnimationFrame', (cb) => { rafCallbacks.push(cb); return rafCallbacks.length })
	})
	afterEach(() => vi.unstubAllGlobals())

	const flushFrame = () => {
		const cbs = rafCallbacks.splice(0)
		cbs.forEach(cb => cb())
	}

	it('reflects the collapsed prop as a class', async () => {
		const wrapper = mountSidebar({ collapsed: false })
		expect(wrapper.classes()).not.toContain('sidebar-collapsed')
		await wrapper.setProps({ collapsed: true })
		expect(wrapper.classes()).toContain('sidebar-collapsed')
	})

	it('suppresses the width animation while the toggle is applied, then re-enables it for the peek', async () => {
		const wrapper = mountSidebar({ collapsed: false })
		expect(wrapper.classes()).not.toContain('sidebar-no-anim')

		await wrapper.setProps({ collapsed: true })
		expect(wrapper.classes()).toContain('sidebar-no-anim')

		flushFrame() // first frame schedules the second
		flushFrame()
		await nextTick()
		expect(wrapper.classes()).not.toContain('sidebar-no-anim')
	})

	it('also snaps when expanding', async () => {
		const wrapper = mountSidebar({ collapsed: true })
		await wrapper.setProps({ collapsed: false })
		expect(wrapper.classes()).toContain('sidebar-no-anim')
	})

	it('does not toggle the snap flag on initial mount', () => {
		const wrapper = mountSidebar({ collapsed: true })
		expect(wrapper.classes()).not.toContain('sidebar-no-anim')
	})

	it('keeps the off-canvas drawer class on phones', async () => {
		const wrapper = mountSidebar({ collapsed: false, showMobile: true }, true)
		expect(wrapper.classes()).toContain('sidebar-mobile-open')
	})

	it('keeps open folds rendered without an inline display, so the collapsed-rail stylesheet can hide them', async () => {
		const wrapper = mountSidebar({ collapsed: true })
		wrapper.vm.openFolds.rooms = true
		await nextTick()
		const fold = wrapper.findAll('.nav-sub-list')[0]
		// v-show restores the original (empty) display for open groups; only closed groups get inline "none"
		expect(fold.element.style.display).toBe('')
	})

	it('keeps closed folds closed (inline display: none) regardless of collapse or peek', async () => {
		const wrapper = mountSidebar({ collapsed: false })
		wrapper.vm.openFolds.rooms = false
		await nextTick()
		const fold = wrapper.findAll('.nav-sub-list')[0]
		expect(fold.element.style.display).toBe('none')
		await wrapper.setProps({ collapsed: true })
		expect(fold.element.style.display).toBe('none')
	})
})
