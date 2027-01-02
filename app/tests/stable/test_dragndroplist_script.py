import shutil
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'eventyay/static/pretixcontrol/js/ui/dragndroplist.js'


def test_pending_move_uses_submitted_order_and_failed_move_rolls_back():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required for the drag-and-drop script test')

    subprocess.run(
        [
            node,
            '-e',
            """
            const assert = require('node:assert/strict')
            const { readFileSync } = require('node:fs')
            const { runInThisContext } = require('node:vm')

            const feedback = []
            const events = {}
            const items = []
            function render(id, order) {
                const input = { value: 99, defaultValue: order }
                const row = {
                    dataset: { dndId: id },
                    hasAttribute() { return false },
                    querySelector(selector) { return selector.startsWith('input') ? input : this.handle },
                    insertAdjacentElement(where, item) {
                        items.splice(items.indexOf(item), 1)
                        items.splice(items.indexOf(this) + (where === 'afterend' ? 1 : 0), 0, item)
                    },
                    get nextSibling() { return items[items.indexOf(this) + 1] || null },
                }
                row.handle = {
                    closest(selector) { return selector === '[data-dnd-id]' ? row : this },
                    focus() {},
                }
                items.push(row)
                return row
            }
            const a = render('A', '2')
            const b = render('B', '1')
            render('C', '3')
            let version
            const list = {
                dataset: {},
                querySelectorAll() { return items.slice() },
                closest(selector) {
                    return selector === '[data-formset]' && version ? { querySelector: () => version } : null
                },
                before(...messages) { feedback.push(...messages) },
                addEventListener(type, fn) { events[type] = fn },
                removeEventListener(type, fn) { if (events[type] === fn) delete events[type] },
                hasAttribute(name) { return name === 'data-formset-body' },
                setAttribute() {},
                removeAttribute() {},
                append(...rows) { items.splice(0, items.length, ...rows) },
                insertBefore(row, next) {
                    items.splice(items.indexOf(row), 1)
                    items.splice(next ? items.indexOf(next) : items.length, 0, row)
                },
            }
            globalThis.document = {
                documentElement: { dataset: { eventyayFormsetsReady: 'true' } },
                readyState: 'loading',
                addEventListener() {},
                querySelectorAll() { return [list] },
                querySelector() { return { value: 'csrf' } },
                createElement() { return { setAttribute() {}, scrollIntoView() {}, remove() {} } },
            }
            globalThis.gettext = text => text
            globalThis.interpolate = text => text
            let disabled = false
            let sortables = 0
            globalThis.Sortable = { create: () => {
                sortables++
                return {
                    option(name, value) { assert.equal(name, 'disabled'); disabled = value },
                    destroy() { sortables-- },
                }
            } }
            globalThis.window = { location: { href: '/products' } }
            globalThis.DOMParser = class {
                parseFromString(order) {
                    const remote = order.split('').map(dndId => ({ dataset: { dndId } }))
                    return { querySelectorAll: () => [{
                        dataset: { dndUrl: '/reorder' },
                        querySelectorAll: () => remote,
                    }] }
                }
            }
            const requests = []
            globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
                requests.push({ url, sent: options.body && JSON.parse(options.body), resolve, reject })
            })
            const order = () => items.map(row => row.dataset.dndId).join('')
            const press = (row, key) => events.keydown({ key, target: row.handle, preventDefault() {} })
            const tick = () => new Promise(resolve => setImmediate(resolve))

            async function test() {
                runInThisContext(readFileSync(process.argv[1], 'utf8'))
                assert.equal(order(), 'BAC')
                assert.deepEqual(items.map(row => row.querySelector('input').value), [1, 2, 3])

                list.dataset.dndUrl = '/reorder'
                initDragAndDropLists()
                window.EventyayDragAndDrop.initDragAndDropLists()
                assert.equal(sortables, 1)
                press(a, 'Home')
                assert.equal(disabled, true)
                press(b, 'End')
                assert.equal(order(), 'ABC')
                assert.equal(requests.length, 1)
                assert.deepEqual(requests[0].sent, { previous: ['B', 'A', 'C'], ids: ['A', 'B', 'C'] })
                requests[0].resolve({ ok: true, status: 204 })
                await tick()

                press(b, 'End')
                assert.deepEqual(requests[1].sent, { previous: ['A', 'B', 'C'], ids: ['A', 'C', 'B'] })
                requests[1].resolve({ ok: false, status: 409 })
                await tick()
                assert.equal(order(), 'ABC')
                assert.equal(disabled, false)
                assert.equal(feedback[1].hidden, false)
                assert.match(feedback[1].textContent, /previous order has been restored/)

                press(b, 'End')
                requests[2].resolve({ ok: false, status: 500 })
                await tick()
                assert.equal(requests[3].url, '/products')
                assert.equal(disabled, true)
                requests[3].resolve({ ok: true, text: async () => 'ACB' })
                await tick()
                assert.equal(order(), 'ACB')
                assert.equal(disabled, false)
                assert.match(feedback[1].textContent, /saved order is shown/)

                press(b, 'Home')
                requests[4].reject(new Error('Response lost'))
                await tick()
                assert.equal(requests.length, 5)
                assert.equal(order(), 'ACB')
                assert.equal(disabled, true)
                assert.match(feedback[1].textContent, /Reload the page/)

                version = { value: 'A,C,B' }
                window.EventyayDragAndDrop.destroyDragAndDropLists()
                assert.equal(sortables, 0)
                assert.equal(events.keydown, undefined)
                assert.ok(window.EventyayDragAndDrop.getLastSavedAt('/reorder') > 0)
                // '/reorder' stays locked until reload, so continue on another URL.
                list.dataset.dndUrl = '/reorder-versioned'
                initDragAndDropLists()
                const savedAt = window.EventyayDragAndDrop.getLastSavedAt('/reorder-versioned')
                assert.equal(savedAt, 0)
                press(b, 'Home')
                assert.deepEqual(requests[5].sent, { previous: ['A', 'C', 'B'], ids: ['B', 'A', 'C'] })
                assert.equal(window.EventyayDragAndDrop.getLastSavedAt('/reorder-versioned'), savedAt)
                requests[5].resolve({ ok: true, status: 200, json: async () => ({ ids: ['X', 'A', 'C'] }) })
                await tick()
                assert.ok(window.EventyayDragAndDrop.getLastSavedAt('/reorder-versioned') > savedAt)
                assert.equal(order(), 'XAC')
                assert.equal(version.value, 'X,A,C')

                press(b, 'End')
                requests[6].resolve({ ok: true, status: 200, json: async () => { throw new Error('Body lost') } })
                await tick()
                assert.equal(order(), 'XAC')
                assert.equal(version.value, 'X,A,C')
                assert.equal(disabled, true)
                assert.equal(requests.length, 7)
                assert.match(feedback.at(-1).textContent, /Reload the page/)
            }
            test().catch(error => { console.error(error); process.exitCode = 1 })
            """,
            str(SCRIPT),
        ],
        check=True,
        timeout=10,
    )


def test_reinitialized_group_waits_for_predecessor_save():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required for the drag-and-drop script test')

    subprocess.run(
        [
            node,
            '-e',
            """
            const assert = require('node:assert/strict')
            const { readFileSync } = require('node:fs')
            const { runInThisContext } = require('node:vm')

            const alerts = []
            function makeList(ids) {
                const items = []
                const events = {}
                const list = {
                    dataset: { dndUrl: '/reorder' },
                    isConnected: true,
                    items,
                    events,
                    querySelectorAll(selector) { return selector === '[data-dnd-url]' ? [] : items.slice() },
                    matches(selector) { return selector === '[data-dnd-url]' },
                    closest(selector) { return selector === 'form' ? form : null },
                    before(...nodes) { alerts.push(nodes[1]) },
                    addEventListener(type, fn) { events[type] = fn },
                    removeEventListener(type, fn) { if (events[type] === fn) delete events[type] },
                    hasAttribute() { return false },
                    setAttribute() {},
                    removeAttribute() {},
                    insertBefore(row, next) {
                        items.splice(items.indexOf(row), 1)
                        items.splice(next ? items.indexOf(next) : items.length, 0, row)
                    },
                }
                for (const id of ids) {
                    const row = {
                        dataset: { dndId: id },
                        hasAttribute() { return false },
                        querySelector() { return row.handle },
                        insertAdjacentElement(where, item) {
                            items.splice(items.indexOf(item), 1)
                            items.splice(items.indexOf(this) + (where === 'afterend' ? 1 : 0), 0, item)
                        },
                        get nextSibling() { return items[items.indexOf(this) + 1] || null },
                    }
                    row.handle = { closest: selector => selector === '[data-dnd-id]' ? row : row.handle, focus() {} }
                    items.push(row)
                }
                return list
            }
            const formEvents = {}
            const form = {
                addEventListener(type, fn) { formEvents[type] = fn },
                removeEventListener(type, fn) { if (formEvents[type] === fn) delete formEvents[type] },
            }
            let lists = [makeList(['A', 'B']), makeList(['C', 'D'])]
            globalThis.document = {
                documentElement: { dataset: {} },
                readyState: 'loading',
                cookie: '',
                addEventListener() {},
                querySelectorAll(selector) { return selector === '[data-dnd-url]' ? lists : [] },
                querySelector() { return null },
                createElement() { return { setAttribute() {}, scrollIntoView() {}, remove() { this.removed = true } } },
            }
            globalThis.gettext = text => text
            globalThis.interpolate = text => text
            let sortables = 0
            let created = 0
            let animation
            globalThis.Sortable = { create: (list, options) => {
                sortables++
                created++
                animation = options.animation
                return { option() {}, destroy() { sortables-- } }
            } }
            globalThis.window = { location: { href: '/questions' } }
            const requests = []
            globalThis.fetch = (url, options) => new Promise(resolve => {
                requests.push({ sent: JSON.parse(options.body), resolve })
            })
            const ids = list => list.items.map(row => row.dataset.dndId).join('')
            const press = (list, index, key) => list.events.keydown({
                key, target: list.items[index].handle, preventDefault() {},
            })
            const submit = () => {
                let prevented = false
                formEvents.submit({ preventDefault() { prevented = true } })
                return prevented
            }
            const tick = () => new Promise(resolve => setImmediate(resolve))

            async function test() {
                runInThisContext(readFileSync(process.argv[1], 'utf8'))
                const api = window.EventyayDragAndDrop

                // Initializing one list sets up every list that shares its URL.
                api.initDragAndDropLists(lists[0])
                assert.equal(sortables, 2)
                assert.ok(lists[1].events.keydown)
                api.initDragAndDropLists(lists[1])
                assert.equal(sortables, 2)

                // New options rebuild an initialized group; the same options again are a no-op.
                api.initDragAndDropLists(lists[0], { animation: 150 })
                assert.equal(sortables, 2)
                assert.equal(created, 4)
                assert.equal(animation, 150)
                api.initDragAndDropLists(lists[1], { animation: 150 })
                assert.equal(created, 4)

                press(lists[1], 1, 'ArrowUp')
                assert.deepEqual(requests[0].sent, { previous: ['A', 'B', 'C', 'D'], ids: ['A', 'B', 'D', 'C'] })
                assert.equal(submit(), true)

                // The second list is replaced from markup rendered before the save finished.
                api.destroyDragAndDropLists(lists[0])
                assert.equal(sortables, 0)
                assert.equal(lists[1].events.keydown, undefined)
                lists = [lists[0], makeList(['C', 'D'])]
                api.initDragAndDropLists(lists[1])
                assert.equal(sortables, 2)
                assert.equal(submit(), true)

                press(lists[0], 1, 'ArrowUp')
                await tick()
                assert.equal(requests.length, 1)
                requests[0].resolve({ ok: true, status: 204 })
                await tick()
                await tick()
                assert.equal(requests.length, 2)
                // Keeps the DOM's own `previous` so the server rejects stale markup instead of reverting D-before-C.
                assert.deepEqual(requests[1].sent, { previous: ['A', 'B', 'C', 'D'], ids: ['B', 'A', 'C', 'D'] })

                requests[1].resolve({ ok: false, status: 409 })
                await tick()
                await tick()
                assert.equal(ids(lists[0]), 'AB')
                const live = alerts.filter(alert => !alert.removed)
                assert.equal(live.length, 1)
                assert.equal(live[0].hidden, false)
                assert.match(live[0].textContent, /previous order has been restored/)
                assert.equal(submit(), false)

                // A later confirmed save hides the live alert.
                press(lists[0], 1, 'ArrowUp')
                await tick()
                requests[2].resolve({ ok: true, status: 204 })
                await tick()
                assert.equal(live[0].hidden, true)

                // Detached root initializes every same-URL list within it, and connecting it later regroups them.
                const d1 = makeList(['X', 'Y'])
                const d2 = makeList(['Z', 'W'])
                d1.isConnected = false
                d2.isConnected = false
                const detachedRoot = { querySelectorAll: () => [d1, d2] }
                api.initDragAndDropLists(detachedRoot)
                assert.equal(sortables, 4)
                assert.ok(d1.events.keydown && d2.events.keydown)
                d1.isConnected = true
                d2.isConnected = true
                lists = [...lists, d1, d2]
                api.initDragAndDropLists(document)
                assert.equal(sortables, 4)
                press(d1, 1, 'ArrowUp')
                await tick()
                assert.deepEqual(requests[3].sent.ids, ['B', 'A', 'C', 'D', 'Y', 'X', 'Z', 'W'])
                requests[3].resolve({ ok: true, status: 204 })
                await tick()
                api.destroyDragAndDropLists(document)
                assert.equal(sortables, 0)
            }
            test().catch(error => { console.error(error); process.exitCode = 1 })
            """,
            str(SCRIPT),
        ],
        check=True,
        timeout=10,
    )


def test_reinitialized_group_reconciles_rollback_and_reload_lock():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required for the drag-and-drop script test')

    subprocess.run(
        [
            node,
            '-e',
            """
            const assert = require('node:assert/strict')
            const { readFileSync } = require('node:fs')
            const { runInThisContext } = require('node:vm')

            const alerts = []
            function makeList(ids) {
                const items = []
                const events = {}
                const list = {
                    dataset: { dndUrl: '/reorder' },
                    isConnected: true,
                    items,
                    events,
                    querySelectorAll(selector) { return selector === '[data-dnd-url]' ? [] : items.slice() },
                    matches(selector) { return selector === '[data-dnd-url]' },
                    closest(selector) { return selector === 'form' ? form : null },
                    before(...nodes) { alerts.push(nodes[1]) },
                    addEventListener(type, fn) { events[type] = fn },
                    removeEventListener(type, fn) { if (events[type] === fn) delete events[type] },
                    hasAttribute() { return false },
                    setAttribute() {},
                    removeAttribute() {},
                    insertBefore(row, next) {
                        items.splice(items.indexOf(row), 1)
                        items.splice(next ? items.indexOf(next) : items.length, 0, row)
                    },
                }
                for (const id of ids) {
                    const row = {
                        dataset: { dndId: id },
                        hasAttribute() { return false },
                        querySelector() { return row.handle },
                        insertAdjacentElement(where, item) {
                            items.splice(items.indexOf(item), 1)
                            items.splice(items.indexOf(this) + (where === 'afterend' ? 1 : 0), 0, item)
                        },
                        get nextSibling() { return items[items.indexOf(this) + 1] || null },
                    }
                    row.handle = { closest: selector => selector === '[data-dnd-id]' ? row : row.handle, focus() {} }
                    items.push(row)
                }
                return list
            }
            const formEvents = {}
            const form = {
                addEventListener(type, fn) { formEvents[type] = fn },
                removeEventListener(type, fn) { if (formEvents[type] === fn) delete formEvents[type] },
            }
            let lists = [makeList(['A', 'B']), makeList(['C', 'D'])]
            globalThis.document = {
                documentElement: { dataset: {} },
                readyState: 'loading',
                cookie: '',
                addEventListener() {},
                querySelectorAll(selector) { return selector === '[data-dnd-url]' ? lists : [] },
                querySelector() { return null },
                createElement() { return { setAttribute() {}, scrollIntoView() {}, remove() { this.removed = true } } },
            }
            globalThis.gettext = text => text
            globalThis.interpolate = text => text
            const sortableStates = []
            globalThis.Sortable = { create: () => {
                const state = { disabled: false, destroyed: false }
                sortableStates.push(state)
                return {
                    option(name, value) { assert.equal(name, 'disabled'); state.disabled = value },
                    destroy() { state.destroyed = true },
                }
            } }
            globalThis.window = { location: { href: '/questions' } }
            const requests = []
            globalThis.fetch = (url, options) => new Promise(resolve => {
                requests.push({ sent: JSON.parse(options.body), resolve })
            })
            const ids = list => list.items.map(row => row.dataset.dndId).join('')
            const press = (list, index, key) => list.events.keydown({
                key, target: list.items[index].handle, preventDefault() {},
            })
            const submit = () => {
                let prevented = false
                formEvents.submit({ preventDefault() { prevented = true } })
                return prevented
            }
            const tick = () => new Promise(resolve => setImmediate(resolve))

            async function test() {
                runInThisContext(readFileSync(process.argv[1], 'utf8'))
                const api = window.EventyayDragAndDrop

                // Case 1: retained list 409 rollback after sibling replacement allows retry.
                api.initDragAndDropLists(lists[0])
                press(lists[0], 1, 'ArrowUp')
                assert.equal(ids(lists[0]), 'BA')
                assert.deepEqual(requests[0].sent, { previous: ['A', 'B', 'C', 'D'], ids: ['B', 'A', 'C', 'D'] })

                api.destroyDragAndDropLists(lists[1])
                lists = [lists[0], makeList(['C', 'D'])]
                api.initDragAndDropLists(lists[1])
                assert.equal(ids(lists[0]), 'BA')

                requests[0].resolve({ ok: false, status: 409 })
                await tick()
                await tick()
                assert.equal(ids(lists[0]), 'AB')

                press(lists[0], 1, 'ArrowUp')
                await tick()
                assert.equal(ids(lists[0]), 'BA')
                assert.equal(requests.length, 2)
                assert.deepEqual(requests[1].sent, { previous: ['A', 'B', 'C', 'D'], ids: ['B', 'A', 'C', 'D'] })

                // Case 2: unconfirmed 500 failure on predecessor locks the replacement group.
                api.destroyDragAndDropLists(lists[1])
                lists = [lists[0], makeList(['C', 'D'])]
                api.initDragAndDropLists(lists[1])
                const activeSortables = sortableStates.filter(state => !state.destroyed)
                assert.equal(activeSortables.length, 2)
                assert.equal(submit(), true)

                requests[1].resolve({ ok: false, status: 500 })
                await tick()
                await tick()

                const live = alerts.filter(alert => !alert.removed)
                assert.equal(live.length, 1)
                assert.match(live[0].textContent, /Reload the page/)
                assert.equal(submit(), true)
                assert.ok(activeSortables.every(state => state.disabled))

                press(lists[0], 1, 'ArrowUp')
                await tick()
                assert.equal(requests.length, 2)

                // Case 3: the lock survives reinitialization after the failed save has settled.
                api.destroyDragAndDropLists(document)
                api.initDragAndDropLists(document)
                const rebuilt = alerts.filter(alert => !alert.removed)
                assert.equal(rebuilt.length, 1)
                assert.equal(rebuilt[0].hidden, false)
                assert.match(rebuilt[0].textContent, /Reload the page/)
                assert.equal(submit(), true)
                const rebuiltSortables = sortableStates.filter(state => !state.destroyed)
                assert.equal(rebuiltSortables.length, 2)
                assert.ok(rebuiltSortables.every(state => state.disabled))

                press(lists[0], 1, 'ArrowUp')
                await tick()
                assert.equal(ids(lists[0]), 'AB')
                assert.equal(requests.length, 2)
            }
            test().catch(error => { console.error(error); process.exitCode = 1 })
            """,
            str(SCRIPT),
        ],
        check=True,
        timeout=10,
    )


def test_queued_move_stops_when_predecessor_requires_reload():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required for the drag-and-drop script test')

    subprocess.run(
        [
            node,
            '-e',
            """
            const assert = require('node:assert/strict')
            const { readFileSync } = require('node:fs')
            const { runInThisContext } = require('node:vm')

            const alerts = []
            function makeList(ids) {
                const items = []
                const events = {}
                const list = {
                    dataset: { dndUrl: '/reorder' },
                    isConnected: true,
                    items,
                    events,
                    querySelectorAll(selector) { return selector === '[data-dnd-url]' ? [] : items.slice() },
                    matches(selector) { return selector === '[data-dnd-url]' },
                    closest(selector) { return selector === 'form' ? form : null },
                    before(...nodes) { alerts.push(nodes[1]) },
                    addEventListener(type, fn) { events[type] = fn },
                    removeEventListener(type, fn) { if (events[type] === fn) delete events[type] },
                    hasAttribute() { return false },
                    setAttribute() {},
                    removeAttribute() {},
                    insertBefore(row, next) {
                        items.splice(items.indexOf(row), 1)
                        items.splice(next ? items.indexOf(next) : items.length, 0, row)
                    },
                }
                for (const id of ids) {
                    const row = {
                        dataset: { dndId: id },
                        hasAttribute() { return false },
                        querySelector() { return row.handle },
                        insertAdjacentElement(where, item) {
                            items.splice(items.indexOf(item), 1)
                            items.splice(items.indexOf(this) + (where === 'afterend' ? 1 : 0), 0, item)
                        },
                        get nextSibling() { return items[items.indexOf(this) + 1] || null },
                    }
                    row.handle = { closest: selector => selector === '[data-dnd-id]' ? row : row.handle, focus() {} }
                    items.push(row)
                }
                return list
            }
            const formEvents = {}
            const form = {
                addEventListener(type, fn) { formEvents[type] = fn },
                removeEventListener(type, fn) { if (formEvents[type] === fn) delete formEvents[type] },
            }
            let lists = [makeList(['A', 'B']), makeList(['C', 'D'])]
            globalThis.document = {
                documentElement: { dataset: {} },
                readyState: 'loading',
                cookie: '',
                addEventListener() {},
                querySelectorAll(selector) { return selector === '[data-dnd-url]' ? lists : [] },
                querySelector() { return null },
                createElement() { return { setAttribute() {}, scrollIntoView() {}, remove() { this.removed = true } } },
            }
            globalThis.gettext = text => text
            globalThis.interpolate = text => text
            const sortableStates = []
            globalThis.Sortable = { create: () => {
                const state = { disabled: false, destroyed: false }
                sortableStates.push(state)
                return {
                    option(name, value) { assert.equal(name, 'disabled'); state.disabled = value },
                    destroy() { state.destroyed = true },
                }
            } }
            globalThis.window = { location: { href: '/questions' } }
            const requests = []
            globalThis.fetch = (url, options) => new Promise(resolve => {
                requests.push({ sent: JSON.parse(options.body), resolve })
            })
            const ids = list => list.items.map(row => row.dataset.dndId).join('')
            const press = (list, index, key) => list.events.keydown({
                key, target: list.items[index].handle, preventDefault() {},
            })
            const tick = () => new Promise(resolve => setImmediate(resolve))

            async function test() {
                runInThisContext(readFileSync(process.argv[1], 'utf8'))
                const api = window.EventyayDragAndDrop

                api.initDragAndDropLists(lists[0])
                press(lists[0], 1, 'ArrowUp')
                assert.equal(requests.length, 1)

                // Replace the sibling list and queue a second move before the first request settles.
                api.destroyDragAndDropLists(lists[1])
                lists = [lists[0], makeList(['C', 'D'])]
                api.initDragAndDropLists(lists[1])
                press(lists[1], 1, 'ArrowUp')
                assert.equal(ids(lists[1]), 'DC')
                await tick()
                assert.equal(requests.length, 1)

                // First request fails with 500 -> reload required; queued move must NOT post or hide alert.
                requests[0].resolve({ ok: false, status: 500 })
                await tick()
                await tick()
                await tick()

                assert.equal(requests.length, 1)
                assert.equal(ids(lists[0]), 'AB')
                assert.equal(ids(lists[1]), 'CD')
                const live = alerts.filter(alert => !alert.removed)
                assert.equal(live.length, 1)
                assert.equal(live[0].hidden, false)
                assert.match(live[0].textContent, /Reload the page/)
                const activeSortables = sortableStates.filter(state => !state.destroyed)
                assert.ok(activeSortables.every(state => state.disabled))
            }
            test().catch(error => { console.error(error); process.exitCode = 1 })
            """,
            str(SCRIPT),
        ],
        check=True,
        timeout=10,
    )
