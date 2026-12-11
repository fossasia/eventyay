import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import test from 'node:test'
import {runInNewContext} from 'node:vm'

const source = await readFile(new URL('../../../static/common/js/event-announcements.js', import.meta.url), 'utf8')

class Element extends EventTarget {
    constructor(dataset) {
        super()
        this.dataset = dataset
    }

    replaceChildren(...children) {
        this.children = children
    }

    append(...children) {
        this.replaceChildren(...children)
    }

    setAttribute() {}
    remove() {}
    querySelector() { return null }
}

function openTab(storage, results = [], {setItem = (key, value) => storage.set(key, value), logger = console} = {}) {
    const sockets = []
    const timers = []
    const browser = new EventTarget()
    const document = new EventTarget()
    document.querySelector = selector => selector === '[data-announcement-viewer]'
        ? new Element({announcementViewer: 'demo-account'}) : null
    document.querySelectorAll = () => results
    document.createElement = () => new Element()
    class Socket extends EventTarget {
        static OPEN = 1
        messages = []
        readyState = Socket.OPEN
        constructor() {
            super()
            sockets.push(this)
        }
        send(data) { this.messages.push(JSON.parse(data)) }
        close() {
            this.readyState = 3
            this.dispatchEvent(new Event('close'))
        }
        message(data) {
            this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify(data)}))
        }
        snapshot(event, id = 'notice') {
            this.message({type: 'snapshot', event, items: [{id, text: 'Venue update'}]})
        }
    }
    runInNewContext(source.replace(/^import .*/, ''), {
        document, window: browser, WebSocket: Socket, console: logger,
        location: {protocol: 'https:', host: 'event.example'},
        localStorage: {
            get length() { return storage.size },
            key: index => [...storage.keys()][index],
            getItem: key => storage.get(key) ?? null,
            setItem,
            removeItem: key => storage.delete(key),
        },
        setTimeout: fn => timers.push(fn), clearTimeout: () => {}, canNotify: () => false,
    })
    return {document, sockets, timers}
}

function mount(id) {
    return new Element({eventAnnouncements: id, subscription: id, subscriptionLimit: '2'})
}

test('filter replacement subscribes to new events in batches and replays offline dismissals', () => {
    const results = []
    const {document, sockets, timers} = openTab(new Map(), results)
    assert.equal(sockets.length, 0)

    // The filter returns events absent from the initial list, including one with a visible announcement.
    results.push(...['one', 'two', 'three'].map(mount))
    document.dispatchEvent(new Event('eventyay:ajax-results-replaced'))
    assert.equal(sockets.length, 2)
    for (const socket of sockets) socket.dispatchEvent(new Event('open'))
    assert.deepEqual(sockets.map(socket => socket.messages.map(message => message.token)), [['one', 'two'], ['three']])

    sockets[1].snapshot('three')
    assert.equal(results[2].children[0].children[1].textContent, 'Venue update')
    const dismissButton = results[2].children[0].children[2]
    sockets[1].close()
    dismissButton.dispatchEvent(new Event('click'))
    assert.equal(results[2].children.length, 0)
    timers.shift()()
    sockets[2].dispatchEvent(new Event('open'))
    assert.deepEqual(sockets[2].messages, [
        {type: 'subscribe', token: 'three'},
        {type: 'dismiss', event: 'three', id: 'notice'},
    ])
})

test('legacy dismissals replay even when migration writes fail', () => {
    const key = 'pendingAnnouncementDismissals:demo-account'
    const legacy = JSON.stringify({first: 'one', second: 'one'})
    const storage = new Map([[key, legacy], [key + ':third', 'one']])
    const {sockets} = openTab(storage, [mount('one')], {
        setItem: () => { throw new Error('Storage is full') },
        logger: {debug() {}, error: console.error},
    })
    sockets[0].dispatchEvent(new Event('open'))
    assert.deepEqual(sockets[0].messages.slice(1).map(message => message.id), ['first', 'second', 'third'])
    assert.equal(storage.get(key), legacy)

    const reloaded = openTab(storage, [mount('one')]).sockets[0]
    reloaded.dispatchEvent(new Event('open'))
    assert.deepEqual(reloaded.messages.slice(1).map(message => message.id), ['first', 'second', 'third'])
    assert.equal(storage.has(key), false)
})


test('two offline tabs retain both dismissals after reload and acknowledge them independently', () => {
    const storage = new Map()
    const left = mount('one')
    const right = mount('one')
    const first = openTab(storage, [left]).sockets[0]
    const second = openTab(storage, [right]).sockets[0]
    first.snapshot('one', 'first')
    second.snapshot('one', 'second')
    first.close()
    second.close()
    left.children[0].children[2].dispatchEvent(new Event('click'))
    right.children[0].children[2].dispatchEvent(new Event('click'))

    const reloaded = openTab(storage, [mount('one')]).sockets[0]
    reloaded.dispatchEvent(new Event('open'))
    assert.deepEqual(reloaded.messages.slice(1), [
        {type: 'dismiss', event: 'one', id: 'first'},
        {type: 'dismiss', event: 'one', id: 'second'},
    ])
    reloaded.message({type: 'dismissed', event: 'one', id: 'first'})
    const remaining = openTab(storage, [mount('one')]).sockets[0]
    remaining.dispatchEvent(new Event('open'))
    assert.deepEqual(remaining.messages.slice(1), [{type: 'dismiss', event: 'one', id: 'second'}])
})
