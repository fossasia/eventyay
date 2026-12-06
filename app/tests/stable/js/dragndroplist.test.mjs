// Unit tests for the save queue in pretixcontrol/js/ui/dragndroplist.js.
// Run with `node --test tests/stable/js/` from app/; tests/stable/test_dragndroplist_js.py runs them in CI.
import test, { beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const MESSAGE = 'The new order could not be saved. Please try again.'
const UNCONFIRMED = 'The new order could not be confirmed. Reload the page to see the saved order.'
const timeout = () => new DOMException('The operation timed out.', 'TimeoutError')
const URL_ = '/control/event/org/ev/questions/reorder'

const alerts = []
let requests = []

// Browser globals the module touches. No [data-dnd-url] lists exist, so the init is a no-op.
globalThis.document = {
    readyState: 'complete',
    querySelectorAll: () => [],
    querySelector: () => ({ value: 'csrf-token' }),
}
globalThis.gettext = (msgid) => msgid
globalThis.alert = (message) => alerts.push(message)
globalThis.fetch = (url, init) =>
    new Promise((resolve, reject) => {
        requests.push({ url, init, ids: JSON.parse(init.body).ids, resolve, reject })
    })
console.error = () => {}

// The file has no package.json declaring it a module, so load its source as an ES module.
const source = await readFile(new URL('../../../eventyay/static/pretixcontrol/js/ui/dragndroplist.js', import.meta.url), 'utf8')
const { createOrderSaver } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

const settle = () => new Promise((resolve) => setImmediate(resolve))

function fakeSortable(order) {
    return {
        order: [...order],
        sorted: [],
        toArray() {
            return [...this.order]
        },
        sort(newOrder) {
            this.sorted.push([...newOrder])
            this.order = [...newOrder]
        },
    }
}

// Simulates a drop: Sortable has already moved the rows, then calls onSort.
function drop(sortable, save, order) {
    sortable.order = [...order]
    return save()
}

beforeEach(() => {
    requests = []
    alerts.length = 0
})

test('posts the dropped order as JSON with the CSRF token and a timeout signal', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', '1'])
    const save = createOrderSaver(URL_, sortable)

    drop(sortable, save, ['b', 'a', '1'])
    await settle()

    assert.equal(requests.length, 1)
    const [request] = requests
    assert.equal(request.url, URL_)
    assert.equal(request.init.method, 'POST')
    assert.equal(request.init.headers['X-CSRFToken'], 'csrf-token')
    assert.ok(request.init.signal instanceof AbortSignal)
    assert.deepEqual(request.ids, ['b', 'a', '1'])
})

test('keeps one request in flight and then sends only the latest dropped order', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', 'c'])
    const save = createOrderSaver(URL_, sortable)

    const done = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    drop(sortable, save, ['c', 'b', 'a'])
    drop(sortable, save, ['c', 'a', 'b'])
    await settle()
    assert.equal(requests.length, 1, 'later drops wait for the request in flight')

    requests[0].resolve({ ok: true, status: 200 })
    await settle()
    assert.equal(requests.length, 2)
    assert.deepEqual(requests[1].ids, ['c', 'a', 'b'])

    requests[1].resolve({ ok: true, status: 200 })
    await done
    assert.equal(requests.length, 2)
    assert.deepEqual(alerts, [])
})

test('sends the order captured at the drop, not rows of a drag still in progress', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', '1', '2'])
    const save = createOrderSaver(URL_, sortable)

    const done = drop(sortable, save, ['b', 'a', '1', '2'])
    await settle()
    drop(sortable, save, ['b', 'a', '2', '1'])
    // A touch drag starts before the first save returns: Sortable's fallback ghost duplicates a row.
    sortable.order = ['b', 'a', '2', '1', '1']

    requests[0].resolve({ ok: true, status: 200 })
    await settle()
    assert.deepEqual(requests[1].ids, ['b', 'a', '2', '1'])

    requests[1].resolve({ ok: true, status: 200 })
    await done
})

test('a failed save restores the last saved order, alerts, and frees the saver', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', 'c'])
    const save = createOrderSaver(URL_, sortable)

    const first = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    requests[0].resolve({ ok: true, status: 200 })
    await first

    const second = drop(sortable, save, ['c', 'b', 'a'])
    await settle()
    requests[1].resolve({ ok: false, status: 404 })
    await second

    assert.deepEqual(sortable.sorted, [['b', 'a', 'c']], 'rolls back to the last successful save')
    assert.deepEqual(sortable.order, ['b', 'a', 'c'])
    assert.deepEqual(alerts, [MESSAGE])

    const third = drop(sortable, save, ['a', 'b', 'c'])
    await settle()
    assert.equal(requests.length, 3, 'a later drop sends a new request')
    requests[2].resolve({ ok: true, status: 200 })
    await third
})

test('a failure drops orders queued behind it instead of sending them', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', 'c'])
    const save = createOrderSaver(URL_, sortable)

    const done = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    drop(sortable, save, ['c', 'b', 'a'])
    requests[0].resolve({ ok: false, status: 500 })
    await done

    assert.equal(requests.length, 1)
    assert.deepEqual(sortable.order, ['a', 'b', 'c'])
    assert.deepEqual(alerts, [MESSAGE])
})

test('a save the server stored but answered too late for keeps the new order on screen', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b'])
    const save = createOrderSaver(URL_, sortable)
    let serverOrder = ['a', 'b']

    const done = drop(sortable, save, ['b', 'a'])
    await settle()
    // reorder_questions commits, then the response misses the client's deadline.
    serverOrder = requests[0].ids
    requests[0].reject(timeout())
    await done

    assert.deepEqual(sortable.sorted, [], 'no rollback when the outcome is unknown')
    assert.deepEqual(sortable.order, serverOrder)
    assert.deepEqual(alerts, [UNCONFIRMED])

    const retry = drop(sortable, save, ['a', 'b'])
    await settle()
    assert.equal(requests.length, 2, 'the saver is released after a timeout')
    requests[1].resolve({ ok: true, status: 200 })
    await retry
})

test('network errors and gateway errors are unknown outcomes, Django errors are rejections', { timeout: 5000 }, async () => {
    const outcomes = [
        [(request) => request.reject(new TypeError('Failed to fetch')), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: false, status: 504 }), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: false, status: 502 }), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: false, status: 500 }), MESSAGE, true],
        [(request) => request.resolve({ ok: false, status: 403 }), MESSAGE, true],
    ]
    for (const [answer, message, rolledBack] of outcomes) {
        requests = []
        alerts.length = 0
        const sortable = fakeSortable(['a', 'b'])
        const save = createOrderSaver(URL_, sortable)

        const done = drop(sortable, save, ['b', 'a'])
        await settle()
        answer(requests[0])
        await done

        assert.deepEqual(alerts, [message])
        assert.deepEqual(sortable.order, rolledBack ? ['a', 'b'] : ['b', 'a'])
    }
})

test('after an unknown outcome a queued drop is still sent, and the user is still told to check', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', 'c'])
    const save = createOrderSaver(URL_, sortable)

    const done = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    drop(sortable, save, ['c', 'b', 'a'])
    requests[0].reject(timeout())
    await settle()

    assert.equal(requests.length, 2)
    assert.deepEqual(requests[1].ids, ['c', 'b', 'a'], 'the full current order is sent')
    requests[1].resolve({ ok: true, status: 200 })
    await done

    // A late commit of the timed-out request could still overwrite the queued order on the server.
    assert.deepEqual(alerts, [UNCONFIRMED])
    assert.deepEqual(sortable.sorted, [])
})

test('a rejection after an unknown outcome does not roll back to a guessed order', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', 'c'])
    const save = createOrderSaver(URL_, sortable)

    const first = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    requests[0].reject(timeout())
    await first

    const second = drop(sortable, save, ['c', 'b', 'a'])
    await settle()
    requests[1].resolve({ ok: false, status: 404 })
    await second

    assert.deepEqual(sortable.sorted, [])
    assert.deepEqual(sortable.order, ['c', 'b', 'a'])
    assert.deepEqual(alerts, [UNCONFIRMED, UNCONFIRMED])

    // A later confirmed save makes rollbacks possible again.
    const third = drop(sortable, save, ['a', 'b', 'c'])
    await settle()
    requests[2].resolve({ ok: true, status: 200 })
    await third
    const fourth = drop(sortable, save, ['c', 'a', 'b'])
    await settle()
    requests[3].resolve({ ok: false, status: 400 })
    await fourth
    assert.deepEqual(sortable.order, ['a', 'b', 'c'])
    assert.deepEqual(alerts.at(-1), MESSAGE)
})
