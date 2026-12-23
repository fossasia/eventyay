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
                initDragAndDropLists()
                press(b, 'Home')
                assert.ok(window.EventyayDragAndDrop.getLastSavedAt('/reorder') > 0)
                assert.deepEqual(requests[5].sent, { previous: ['A', 'C', 'B'], ids: ['B', 'A', 'C'] })
                requests[5].resolve({ ok: true, status: 200, json: async () => ({ ids: ['X', 'A', 'C'] }) })
                await tick()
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
