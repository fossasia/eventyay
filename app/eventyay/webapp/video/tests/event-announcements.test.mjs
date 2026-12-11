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

test('filter replacement subscribes to new events in batches and replays offline dismissals', () => {
    const sockets = []
    const timers = []
    const storage = new Map()
    const browser = new EventTarget()
    const document = new EventTarget()
    let results = []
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
        snapshot(event) {
            const data = JSON.stringify({type: 'snapshot', event, items: [{id: 'notice', text: 'Venue update'}]})
            this.dispatchEvent(new MessageEvent('message', {data}))
        }
    }
    runInNewContext(source.replace(/^import .*/, ''), {
        document, window: browser, WebSocket: Socket, console,
        location: {protocol: 'https:', host: 'event.example'},
        localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
        setTimeout: fn => timers.push(fn), clearTimeout: () => {}, canNotify: () => false,
    })
    assert.equal(sockets.length, 0)

    // The filter returns events absent from the initial list, including one with a visible announcement.
    results = ['one', 'two', 'three'].map(id => new Element({
        eventAnnouncements: id, subscription: id, subscriptionLimit: '2',
    }))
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
