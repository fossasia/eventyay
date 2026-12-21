import assert from 'node:assert/strict'
import test from 'node:test'
import { ScheduleApiError } from '../src/scheduleApiError.ts'

test('shift validation errors expose the detail and preserve the existing HTTP message', () => {
  const body = { detail: 'You cannot remove this role.' }
  const error = new ScheduleApiError(400, body)
  assert.equal(error.detail, body.detail)
  assert.equal(error.message, `HTTP error 400: ${JSON.stringify(body)}`)
})

test('invalid details and server errors leave the editor fallback in place', () => {
  for (const body of [null, 'bad request', {}, { detail: ['error'] }, { detail: '  ' }]) {
    assert.equal(new ScheduleApiError(400, body).detail, undefined)
  }
  assert.equal(new ScheduleApiError(500, { detail: 'internal error' }).detail, undefined)
})
