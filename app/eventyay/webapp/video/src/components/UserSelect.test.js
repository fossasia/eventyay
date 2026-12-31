import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { compileFunction } from 'node:vm'

const source = readFileSync(new URL('./UserSelect.vue', import.meta.url), 'utf8')
const script = source.match(/<script>([\s\S]*?)<\/script>/)[1]
	.replace(/^import .*$/gm, '')
	.replace('export default', 'return')
const createOptions = compileFunction(script, ['api', 'Avatar', 'InfiniteScroll'])

function createPicker(call) {
	const component = createOptions({ call }, {}, {})
	return Object.assign(component.data(), component.methods, { exclude: [] })
}

test('a failed first page waits for an explicit retry', async () => {
	const calls = []
	const picker = createPicker(async (_, { page }) => {
		calls.push(page)
		if (calls.length === 1) throw new Error('Search failed')
		return { results: [{ id: 1 }], isLastPage: true }
	})
	await picker.reloadResults()
	assert.equal(picker.failed, true)
	assert.equal(picker.loading, false)
	await picker.loadPage()
	await picker.loadPage()
	assert.deepEqual(calls, [1])
	await picker.retryPage()
	assert.deepEqual(calls, [1, 1])
	assert.deepEqual(picker.results, [{ id: 1 }])
	assert.equal(picker.failed, false)
})

test('a failed later page keeps earlier results and waits for user action', async () => {
	const calls = []
	const picker = createPicker(async (_, { page }) => {
		calls.push(page)
		if (page === 2 && calls.length === 2) throw new Error('Page failed')
		return { results: [{ id: page }], isLastPage: page === 2 }
	})
	await picker.reloadResults()
	await picker.loadPage()
	assert.equal(picker.failed, true)
	assert.deepEqual(picker.results, [{ id: 1 }])
	await picker.loadPage()
	assert.deepEqual(calls, [1, 2])
	await picker.retryPage()
	assert.deepEqual(calls, [1, 2, 2])
	assert.deepEqual(picker.results, [{ id: 1 }, { id: 2 }])
})

test('a new search clears the failure', async () => {
	const calls = []
	const picker = createPicker(async (_, { search_term }) => {
		calls.push(search_term)
		if (!search_term) throw new Error('Search failed')
		return { results: [{ id: 3 }], isLastPage: true }
	})
	await picker.reloadResults()
	picker.search = 'Ada'
	await picker.reloadResults()
	assert.deepEqual(calls, ['', 'Ada'])
	assert.equal(picker.failed, false)
	assert.deepEqual(picker.results, [{ id: 3 }])
})
