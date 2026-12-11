// Executes the unsaved-changes detector from formTools.js against a tiny fake
// DOM, so the save and failure handling runs for real instead of being grepped.
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const source = fs.readFileSync(
    path.join(here, '../../app/eventyay/static/common/js/formTools.js'),
    'utf8',
)
const start = source.indexOf('/* Unsaved-changes detection')
const end = source.indexOf('// Scripts can replace a form')
assert.ok(start >= 0 && end > start, 'detector block not found in formTools.js')
const detector = source.slice(start, end)

const tick = () => new Promise((resolve) => setTimeout(resolve, 5))

class FakeField {
    constructor(name, value) {
        Object.assign(this, { name, value, type: 'text', disabled: false, tagName: 'INPUT' })
    }
    matches(selector) {
        return selector === ':disabled' ? this.disabled : false
    }
}

class FakeForm {
    constructor(fields, { async = true } = {}) {
        this.elements = fields
        this.action = '/settings/'
        this.isConnected = true
        this.async = async
        this.listeners = {}
    }
    matches(selector) {
        return this.async && selector.includes('[data-asynctask]')
    }
    addEventListener(type, fn) {
        ;(this.listeners[type] ||= []).push(fn)
    }
    fire(type, extra = {}) {
        const event = { type, currentTarget: this, isTrusted: true, defaultPrevented: false, ...extra }
        ;(this.listeners[type] || []).forEach((fn) => fn(event))
    }
    edit(field, value) {
        field.value = value
        this.fire('input')
    }
}

const load = () => {
    const sandbox = {
        window: { setTimeout, addEventListener() {} },
        document: { readyState: 'complete' },
        setTimeout,
        JSON,
        Set,
        WeakMap,
        WeakSet,
        Object,
        Array,
    }
    vm.createContext(sandbox)
    vm.runInContext(
        `${detector}\nglobalThis.api = { initFormChanges, isDirty, handleUnload }`,
        sandbox,
    )
    return sandbox.api
}

const openForm = async (api) => {
    const field = new FakeField('title', 'saved')
    const form = new FakeForm([field])
    api.initFormChanges(form)
    await tick()
    return { form, field }
}

const startAsyncSave = async (form, field, value) => {
    form.edit(field, value)
    form.fire('submit', { defaultPrevented: true })
    await tick()
}

test('untouched form is clean and a real edit is dirty', async () => {
    const api = load()
    const { form, field } = await openForm(api)
    assert.equal(api.isDirty(form), false)
    form.edit(field, 'changed')
    assert.equal(api.isDirty(form), true)
    form.edit(field, 'saved')
    assert.equal(api.isDirty(form), false)
})

test('failed async save warns again for the attempted value', async () => {
    const api = load()
    const { form, field } = await openForm(api)
    await startAsyncSave(form, field, 'attempt')
    assert.equal(api.isDirty(form), false, 'submitted values count as saved while in flight')
    form.fire('eventyay:asynctask-failed')
    assert.equal(api.isDirty(form), true)
    let prevented = false
    api.handleUnload({ preventDefault: () => (prevented = true) })
    assert.equal(prevented, true)
})

test('editing during a pending save keeps the rollback baseline', async () => {
    const api = load()
    const { form, field } = await openForm(api)
    await startAsyncSave(form, field, 'attempt')
    form.edit(field, 'other')
    form.edit(field, 'attempt') // back to the attempted, never saved value
    assert.equal(api.isDirty(form), false)
    form.fire('eventyay:asynctask-failed')
    assert.equal(api.isDirty(form), true, 'attempted value was never saved')
})

test('later edits survive a failed save and restoring the saved value clears the warning', async () => {
    const api = load()
    const { form, field } = await openForm(api)
    await startAsyncSave(form, field, 'attempt')
    form.edit(field, 'newer')
    form.fire('eventyay:asynctask-failed')
    assert.equal(field.value, 'newer', 'the failure handler must not rewrite fields')
    assert.equal(api.isDirty(form), true)
    form.edit(field, 'saved')
    assert.equal(api.isDirty(form), false)
})

test('a successful save drops the rollback baseline', async () => {
    const api = load()
    const { form, field } = await openForm(api)
    await startAsyncSave(form, field, 'attempt')
    form.fire('eventyay:asynctask-succeeded')
    form.fire('eventyay:asynctask-failed') // stale event must not resurrect old values
    assert.equal(api.isDirty(form), false)
    form.edit(field, 'after')
    assert.equal(api.isDirty(form), true)
})

test('a canceled plain submit keeps the old saved values', async () => {
    const api = load()
    const field = new FakeField('title', 'saved')
    const form = new FakeForm([field], { async: false })
    api.initFormChanges(form)
    await tick()
    await startAsyncSave(form, field, 'attempt')
    assert.equal(api.isDirty(form), true)
})
