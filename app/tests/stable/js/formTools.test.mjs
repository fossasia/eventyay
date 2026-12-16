// Tests for hideSelectedChoicesInSearch() in static/common/js/formTools.js.
// Run: node --test app/tests/stable/js/formTools.test.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'

const formToolsPath = path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    '../../../eventyay/static/common/js/formTools.js',
)
const formToolsSource = fs.readFileSync(formToolsPath, 'utf8')

// Classic script: load in a sandbox with a stub DOM. onReady() comes from base.js.
const documentStub = {
    readyState: 'loading',
    addEventListener () {},
    removeEventListener () {},
    querySelector () { return null },
    querySelectorAll () { return [] },
    getElementById () { return null },
}
const windowStub = {
    addEventListener () {},
    removeEventListener () {},
}
vm.runInContext(
    formToolsSource,
    vm.createContext({ window: windowStub, document: documentStub, onReady () {}, console }),
    { filename: formToolsPath },
)
const hideSelectedChoicesInSearch = windowStub.hideSelectedChoicesInSearch

const createInstance = ({ query = 'ali', results = [] } = {}) => {
    const searchCalls = []
    const searchChoicesCalls = []
    const handlers = {}
    const instance = {
        _searcher: {
            search (...args) {
                searchCalls.push(args)
                return results
            },
        },
        _isSearching: true,
        _currentValue: query,
        _searchChoices (value) {
            searchChoicesCalls.push(value)
        },
        input: { value: query },
        passedElement: {
            element: {
                addEventListener (type, handler) {
                    handlers[type] = handler
                },
            },
        },
    }
    return {
        instance,
        searchCalls,
        searchChoicesCalls,
        removeItem: () => handlers.removeItem(),
    }
}

test('search results drop selected choices and renumber ranks', () => {
    const results = [
        { item: { value: 'a', selected: false }, score: 0.1 },
        { item: { value: 'b', selected: true }, score: 0.2 },
        { item: { value: 'c', selected: false }, score: 0.3 },
    ]
    const { instance } = createInstance({ results })
    hideSelectedChoicesInSearch(instance)

    const output = instance._searcher.search('ali', ['collection'])

    assert.deepEqual(Array.from(output, (result) => result.item.value), ['a', 'c'])
    assert.deepEqual(Array.from(output, (result) => result.rank), [1, 2])
    assert.equal(output[0].score, 0.1)
})

test('search keeps the choices collection as second argument', () => {
    const { instance, searchCalls } = createInstance()
    hideSelectedChoicesInSearch(instance)
    const collection = ['collection']

    instance._searcher.search('ali', collection)

    assert.equal(searchCalls.length, 1)
    assert.equal(searchCalls[0].length, 2)
    assert.equal(searchCalls[0][0], 'ali')
    assert.equal(searchCalls[0][1], collection)
})

test('removing a choice reruns the active search right away', () => {
    const { instance, searchChoicesCalls, removeItem } = createInstance({ query: 'alice' })
    hideSelectedChoicesInSearch(instance)

    removeItem()

    assert.deepEqual(Array.from(searchChoicesCalls), ['alice'])
    assert.equal(instance._currentValue, '')
})

test('removing a choice does nothing without an active search', () => {
    const { instance, searchChoicesCalls, removeItem } = createInstance({ query: 'alice' })
    hideSelectedChoicesInSearch(instance)

    instance._isSearching = false
    removeItem()
    assert.equal(searchChoicesCalls.length, 0)

    instance._isSearching = true
    instance.input.value = ''
    removeItem()
    assert.equal(searchChoicesCalls.length, 0)
})

test('does nothing when the vendored searcher is missing', () => {
    assert.doesNotThrow(() => hideSelectedChoicesInSearch({
        passedElement: {
            element: {
                addEventListener () {
                    throw new Error('must not register a listener')
                },
            },
        },
    }))
})
