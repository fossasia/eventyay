import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../../../static/common/js/desktop-notifications.js', import.meta.url))

test('desktop notification requires permission, opt-in and an unfocused tab', async () => {
    let focused = false
    let preference = {notify: true, playSounds: false}
    let focusedWindow = false
    let clicked = false
    class BrowserNotification {
        static permission = 'default'
        constructor(title, options) {
            this.title = title
            this.options = options
        }
    }
    globalThis.Notification = BrowserNotification
    globalThis.document = {hasFocus: () => focused}
    globalThis.window = {focus: () => { focusedWindow = true }}
    Object.defineProperty(globalThis, 'localStorage', {
        configurable: true,
        value: {getItem: () => JSON.stringify(preference)},
    })
    const {createDesktopNotification} = await import('data:text/javascript;base64,' + source.toString('base64'))
    const message = {
        title: 'Eventyay',
        body: 'Venue change',
        tag: 'event-announcement-1',
        onClick: () => { clicked = true },
    }
    assert.equal(createDesktopNotification(message), undefined)
    BrowserNotification.permission = 'granted'
    preference.notify = false
    assert.equal(createDesktopNotification(message), undefined)
    preference.notify = true
    focused = true
    assert.equal(createDesktopNotification(message), undefined)
    focused = false
    const notification = createDesktopNotification(message)
    assert.equal(notification.title, message.title)
    assert.equal(notification.options.body, message.body)
    assert.equal(notification.options.tag, message.tag)
    notification.onclick()
    assert.ok(clicked)
    assert.ok(focusedWindow)
})
