// Unit tests for the save queue in pretixcontrol/js/ui/dragndroplist.js.
// Run with `node --test tests/stable/js/` from app/; tests/stable/test_dragndroplist_js.py runs them in CI.
import test, { beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const MESSAGE = 'The new order could not be saved. Please try again.'
const UNCONFIRMED = 'The new order could not be confirmed. Reload the page to see the saved order before reordering again.'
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
const { createDragState, createKeyHandler, createLock, createOrderSaver } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

const settle = () => new Promise((resolve) => setImmediate(resolve))

function fakeSortable(order) {
    const handles = order.map(() => ({ disabled: false, draggable: true }))
    return {
        order: [...order],
        sorted: [],
        options: {},
        handles,
        el: { querySelectorAll: () => handles },
        option(name, value) {
            this.options[name] = value
        },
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
    requests[0].resolve({ ok: false, status: 404 })
    await done

    assert.equal(requests.length, 1)
    assert.deepEqual(sortable.order, ['a', 'b', 'c'])
    assert.deepEqual(alerts, [MESSAGE])
})

function lockedList(order) {
    const lock = createLock()
    const sortable = fakeSortable(order)
    lock.lists.push(sortable)
    return { lock, sortable, save: createOrderSaver(URL_, sortable, lock) }
}

test('a save the server stored but answered too late for keeps the new order and locks the list', { timeout: 5000 }, async () => {
    const { lock, sortable, save } = lockedList(['a', 'b'])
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
    assert.equal(lock.locked, true)
    assert.equal(sortable.options.disabled, true)
    assert.ok(sortable.handles.every((handle) => handle.disabled && !handle.draggable))

    // A drag that was already under way when the list locked finishes, but nothing is sent.
    await drop(sortable, save, ['a', 'b'])
    await settle()
    assert.equal(requests.length, 1)
})

test('no response and 5xx are unknown outcomes; 4xx and redirects are rejections', { timeout: 5000 }, async () => {
    const outcomes = [
        [(request) => request.reject(new TypeError('Failed to fetch')), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: false, status: 504 }), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: false, status: 502 }), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: false, status: 500 }), UNCONFIRMED, false],
        [(request) => request.resolve({ ok: true, status: 200, redirected: true }), MESSAGE, true],
        [(request) => request.resolve({ ok: false, status: 404 }), MESSAGE, true],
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

test('a late first commit cannot overwrite a newer order, and a reload reconciles the page', { timeout: 5000 }, async () => {
    const { sortable, save } = lockedList(['a', 'b', 'c'])
    // The server applies each write when it commits, in commit order.
    let serverOrder = ['a', 'b', 'c']
    const commit = (request) => {
        serverOrder = request.ids
    }

    const done = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    drop(sortable, save, ['c', 'b', 'a'])
    requests[0].reject(timeout())
    await done

    assert.equal(requests.length, 1, 'the queued order is not sent while the first write may still land')
    assert.deepEqual(alerts, [UNCONFIRMED])

    // The timed-out request is still running on the server and commits now.
    commit(requests[0])
    assert.deepEqual(serverOrder, ['b', 'a', 'c'])

    // Reloading renders the server's order; sorting and saving work normally again.
    requests = []
    alerts.length = 0
    const reloaded = lockedList(serverOrder)
    assert.deepEqual(reloaded.sortable.toArray(), serverOrder)
    const next = drop(reloaded.sortable, reloaded.save, ['c', 'b', 'a'])
    await settle()
    commit(requests[0])
    requests[0].resolve({ ok: true, status: 200 })
    await next
    assert.deepEqual(serverOrder, ['c', 'b', 'a'])
    assert.deepEqual(alerts, [])
})

function twoLists() {
    const lock = createLock()
    const customer = fakeSortable(['order_email', 'order_phone'])
    const attendee = fakeSortable(['company', '1', '2'])
    lock.lists.push(customer, attendee)
    return {
        customer,
        attendee,
        saveCustomer: createOrderSaver(URL_, customer, lock),
        saveAttendee: createOrderSaver(URL_, attendee, lock),
    }
}

test('lists that share a URL send one request at a time, in the order of the drops', { timeout: 5000 }, async () => {
    const { customer, attendee, saveCustomer, saveAttendee } = twoLists()

    const attendeeDone = drop(attendee, saveAttendee, ['1', 'company', '2'])
    const customerDone = drop(customer, saveCustomer, ['order_phone', 'order_email'])
    await settle()
    assert.equal(requests.length, 1, 'the second list waits for the first')

    requests[0].resolve({ ok: true, status: 200 })
    await settle()
    assert.equal(requests.length, 2)
    assert.deepEqual(requests[1].ids, ['order_phone', 'order_email'])
    requests[1].resolve({ ok: true, status: 200 })
    await Promise.all([attendeeDone, customerDone])
})

test('an unknown outcome locks every list that posts to the same URL', { timeout: 5000 }, async () => {
    const { customer, attendee, saveCustomer, saveAttendee } = twoLists()

    const attendeeDone = drop(attendee, saveAttendee, ['1', 'company', '2'])
    const customerDone = drop(customer, saveCustomer, ['order_phone', 'order_email'])
    await settle()
    requests[0].reject(timeout())
    await Promise.all([attendeeDone, customerDone])

    for (const sortable of [customer, attendee]) {
        assert.equal(sortable.options.disabled, true)
        assert.ok(sortable.handles.every((handle) => handle.disabled && !handle.draggable))
    }
    await drop(attendee, saveAttendee, ['company', '1', '2'])
    await settle()
    assert.equal(requests.length, 1, 'neither the queued request nor a later drop is sent')
    assert.deepEqual(alerts, [UNCONFIRMED])
})

test('a rollback waits for a drag in progress, and that drop is not saved', { timeout: 5000 }, async () => {
    const sortable = fakeSortable(['a', 'b', 'c'])
    const drag = createDragState()
    const save = createOrderSaver(URL_, sortable, createLock(), drag)

    const done = drop(sortable, save, ['b', 'c', 'a'])
    await settle()
    // The user starts dragging another row, which puts Sortable's ghost in the list.
    drag.start()
    sortable.order = ['b', 'c', 'a', 'c']
    requests[0].resolve({ ok: false, status: 403 })
    await settle()
    assert.deepEqual(sortable.sorted, [], 'rows are not re-sorted under the drag')

    // Sortable removes the ghost, fires onSort, then onEnd.
    drop(sortable, save, ['c', 'b', 'a'])
    drag.end()
    await done

    assert.deepEqual(sortable.order, ['a', 'b', 'c'])
    assert.equal(requests.length, 1, 'the drop made during the rollback is not sent')
    assert.deepEqual(alerts, [MESSAGE])
})

test('an unexpected error is logged with the URL and does not block later saves', { timeout: 5000 }, async (t) => {
    const log = t.mock.method(console, 'error')
    const sortable = fakeSortable(['a', 'b'])
    sortable.sort = () => {
        throw new Error('sort failed')
    }
    const save = createOrderSaver(URL_, sortable)

    const failed = drop(sortable, save, ['b', 'a'])
    await settle()
    requests[0].resolve({ ok: false, status: 404 })
    await failed

    const [message, error] = log.mock.calls.at(-1).arguments
    assert.ok(message.includes(URL_))
    assert.equal(error.message, 'sort failed')

    const next = drop(sortable, save, ['a', 'b'])
    await settle()
    assert.equal(requests.length, 2)
    requests[1].resolve({ ok: true, status: 200 })
    await next
})

function fakeRows(names) {
    const order = [...names]
    const row = (name) => ({
        name,
        get previousElementSibling() {
            const index = order.indexOf(name)
            return index > 0 ? row(order[index - 1]) : null
        },
        get nextElementSibling() {
            const index = order.indexOf(name)
            return index < order.length - 1 ? row(order[index + 1]) : null
        },
        insertAdjacentElement(position, moved) {
            order.splice(order.indexOf(moved.name), 1)
            order.splice(order.indexOf(name) + (position === 'afterend' ? 1 : 0), 0, moved.name)
        },
    })
    return { order, row }
}

test('arrow keys on a handle move the row, keep focus and save', { timeout: 5000 }, () => {
    const { order, row } = fakeRows(['a', 'b', 'c'])
    let saves = 0
    let focused = 0
    let prevented = 0
    const onKey = createKeyHandler(() => saves++)
    const press = (key, name) => {
        const handle = { closest: () => row(name), focus: () => focused++ }
        onKey({ key, target: { closest: () => handle }, preventDefault: () => prevented++ })
    }

    press('ArrowUp', 'c')
    assert.deepEqual(order, ['a', 'c', 'b'])
    press('ArrowDown', 'a')
    assert.deepEqual(order, ['c', 'a', 'b'])
    assert.deepEqual([saves, focused, prevented], [2, 2, 2])

    press('ArrowUp', 'c')
    press('ArrowDown', 'b')
    press('Enter', 'a')
    assert.deepEqual(order, ['c', 'a', 'b'])
    assert.deepEqual([saves, focused, prevented], [2, 2, 4], 'the page does not scroll at either end')
})

test('rejections roll back and keep the list usable; only unknown outcomes lock it', { timeout: 5000 }, async () => {
    const { lock, sortable, save } = lockedList(['a', 'b', 'c'])

    const rejected = drop(sortable, save, ['c', 'b', 'a'])
    await settle()
    requests[0].resolve({ ok: false, status: 404 })
    await rejected
    assert.deepEqual(sortable.order, ['a', 'b', 'c'])
    assert.equal(lock.locked, false)
    assert.equal(sortable.options.disabled, undefined)

    const saved = drop(sortable, save, ['b', 'a', 'c'])
    await settle()
    assert.equal(requests.length, 2)
    requests[1].resolve({ ok: true, status: 200 })
    await saved
    assert.deepEqual(alerts, [MESSAGE])
})
