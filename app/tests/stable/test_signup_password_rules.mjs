import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const moduleUrl = new URL('../../eventyay/static/common/js/password_rules.js', import.meta.url)
const moduleSource = readFileSync(moduleUrl, 'utf8')
const {
  initPasswordRules,
  isNotEntirelyNumeric,
  isNotTooSimilarToAttributes,
  meetsMinLength,
} = await import(`data:text/javascript;base64,${Buffer.from(moduleSource, 'utf8').toString('base64')}`)

class MockClassList {
  constructor() {
    this.classes = new Set()
  }

  toggle(name, force) {
    if (force === undefined) {
      if (this.classes.has(name)) {
        this.classes.delete(name)
        return false
      }
      this.classes.add(name)
      return true
    }
    if (force) {
      this.classes.add(name)
      return true
    }
    this.classes.delete(name)
    return false
  }

  contains(name) {
    return this.classes.has(name)
  }
}

class MockElement {
  constructor({ id = '', name = '', value = '', dataset = {} } = {}) {
    this.id = id
    this.name = name
    this.value = value
    this.dataset = { ...dataset }
    this.classList = new MockClassList()
    this.listeners = new Map()
  }

  addEventListener(event, handler) {
    const handlers = this.listeners.get(event) || []
    handlers.push(handler)
    this.listeners.set(event, handlers)
  }

  dispatchEvent(event) {
    const handlers = this.listeners.get(event) || []
    for (const handler of handlers) {
      handler({ type: event, target: this })
    }
  }
}

function createMockSignupRoot({
  email = '',
  password = '',
  extraInputs = [],
  rules = [],
} = {}) {
  const emailInput = new MockElement({ id: 'id_email', name: 'email', value: email })
  const passwordInput = new MockElement({ id: 'id_password1', name: 'password1', value: password })
  const allInputs = [emailInput, passwordInput, ...extraInputs]
  const ruleItems = rules.map((dataset) => new MockElement({ dataset }))
  const form = {
    querySelectorAll(selector) {
      if (selector === 'input, textarea, select') return allInputs
      return []
    },
  }
  passwordInput.form = form
  const root = {
    querySelector(selector) {
      if (selector === '#id_password1') return passwordInput
      return null
    },
    querySelectorAll(selector) {
      if (selector === '.password-rules-list li[data-password-rule]') {
        return ruleItems.filter((item) => Boolean(item.dataset.passwordRule))
      }
      if (selector === 'input, textarea, select') return allInputs
      return []
    },
  }
  return { root, emailInput, passwordInput, ruleItems }
}

test('meetsMinLength counts Unicode code points rather than UTF-16 code units', () => {
  assert.equal(meetsMinLength('', 8), false)
  assert.equal(meetsMinLength('', 0), false)
  assert.equal(meetsMinLength('1234567', 8), false)
  assert.equal(meetsMinLength('12345678', 8), true)
  assert.equal(meetsMinLength('123456789', 10), false)
  assert.equal(meetsMinLength('1234567890', 10), true)
  assert.equal(meetsMinLength('😀😀😀😀', 8), false)
  assert.equal(meetsMinLength('😀😀😀😀', 4), true)
  assert.equal(meetsMinLength('😀😀😀😀😀😀😀😀', 8), true)
})

test('isNotEntirelyNumeric matches Python str.isdigit semantics', () => {
  assert.equal(isNotEntirelyNumeric(''), false)
  assert.equal(isNotEntirelyNumeric('12345678'), false)
  assert.equal(isNotEntirelyNumeric('١٢٣٤٥٦٧٨'), false)
  assert.equal(isNotEntirelyNumeric('۱۲۳۴۵۶۷۸'), false)
  assert.equal(isNotEntirelyNumeric('²³¹⁴⁵⁶⁷⁸'), false)
  assert.equal(isNotEntirelyNumeric('₀₁₂₃₄₅₆₇'), false)
  assert.equal(isNotEntirelyNumeric('12٣⁴'), false)
  assert.equal(isNotEntirelyNumeric('½'), true)
  assert.equal(isNotEntirelyNumeric('1234567a'), true)
  assert.equal(isNotEntirelyNumeric('١٢٣٤٥٦٧a'), true)
  assert.equal(isNotEntirelyNumeric('1234 5678'), true)
})

test('isNotTooSimilarToAttributes matches Django UserAttributeSimilarityValidator quick_ratio', () => {
  assert.equal(isNotTooSimilarToAttributes('', []), false)
  assert.equal(isNotTooSimilarToAttributes('', ['alice@example.com']), false)
  assert.equal(isNotTooSimilarToAttributes('T7!kQ9#vL2', ['']), true)
  assert.equal(isNotTooSimilarToAttributes('T7!kQ9#vL2', []), true)

  assert.equal(isNotTooSimilarToAttributes('Alice', ['alice@example.com']), false)
  // 2 * 7 / (13 + 7) = 0.7 >= 0.7 -> too similar
  assert.equal(isNotTooSimilarToAttributes('abcdefg123456', ['abcdefg@example.com']), false)
  // 2 * 7 / (14 + 7) = 0.6667 < 0.7 -> allowed
  assert.equal(isNotTooSimilarToAttributes('abcdefg1234567', ['abcdefg@example.com']), true)
  // Custom threshold 0.8 allows 0.7 similarity
  assert.equal(isNotTooSimilarToAttributes('abcdefg123456', ['abcdefg@example.com'], 0.8), true)

  assert.equal(isNotTooSimilarToAttributes('müller', ['müller@example.com']), false)
  assert.equal(isNotTooSimilarToAttributes('x' + '12345678901234567890', ['x@example.com']), true)
  assert.equal(isNotTooSimilarToAttributes('johndoe1', ['other@example.com', 'johndoe']), false)
  // Python 3.12 treats non-underscore Pc punctuation (e.g. U+203F) as \W, but keeps '_'.
  assert.equal(isNotTooSimilarToAttributes('foo1', ['foo\u203fbar@example.com']), false)
  assert.equal(isNotTooSimilarToAttributes('foo1', ['foo_bar@example.com']), true)
})

test('initPasswordRules leaves blank passwords unchecked and server-only rules neutral', () => {
  const { root, passwordInput, emailInput, ruleItems } = createMockSignupRoot({
    email: 'alice.smith@example.com',
    password: '',
    rules: [
      { passwordRule: 'similarity', maxSimilarity: '0.7', userAttributes: 'username,first_name,last_name,email' },
      { passwordRule: 'min_length', minLength: '8' },
      {},
      { passwordRule: 'numeric' },
    ],
  })

  initPasswordRules(root)
  const [similarityItem, minLengthItem, commonItem, numericItem] = ruleItems

  assert.equal(similarityItem.classList.contains('is-satisfied'), false)
  assert.equal(minLengthItem.classList.contains('is-satisfied'), false)
  assert.equal(commonItem.classList.contains('is-satisfied'), false)
  assert.equal(numericItem.classList.contains('is-satisfied'), false)

  passwordInput.value = 'alice123'
  passwordInput.dispatchEvent('input')
  assert.equal(similarityItem.classList.contains('is-satisfied'), false)
  assert.equal(minLengthItem.classList.contains('is-satisfied'), true)
  assert.equal(commonItem.classList.contains('is-satisfied'), false)
  assert.equal(numericItem.classList.contains('is-satisfied'), true)

  emailInput.value = 'different.person@example.org'
  emailInput.dispatchEvent('input')
  assert.equal(similarityItem.classList.contains('is-satisfied'), true)
  assert.equal(commonItem.classList.contains('is-satisfied'), false)

  passwordInput.value = ''
  passwordInput.dispatchEvent('change')
  assert.equal(similarityItem.classList.contains('is-satisfied'), false)
  assert.equal(minLengthItem.classList.contains('is-satisfied'), false)
  assert.equal(commonItem.classList.contains('is-satisfied'), false)
  assert.equal(numericItem.classList.contains('is-satisfied'), false)
})

test('initPasswordRules handles prefilled values, reordered rules, custom thresholds, and extra attribute inputs', () => {
  const fullnameInput = new MockElement({ id: 'id_fullname', name: 'fullname', value: 'Zaphod Beeblebrox' })
  const { root, ruleItems } = createMockSignupRoot({
    email: 'other@example.com',
    password: 'abcdefg123456',
    extraInputs: [fullnameInput],
    rules: [
      { passwordRule: 'numeric' },
      { passwordRule: 'min_length', minLength: '10' },
      { passwordRule: 'similarity', maxSimilarity: '0.8', userAttributes: 'email,fullname' },
    ],
  })

  initPasswordRules(root)
  const [numericItem, minLengthItem, similarityItem] = ruleItems

  assert.equal(numericItem.classList.contains('is-satisfied'), true)
  assert.equal(minLengthItem.classList.contains('is-satisfied'), true)
  assert.equal(similarityItem.classList.contains('is-satisfied'), true)

  fullnameInput.value = 'abcdefg'
  fullnameInput.dispatchEvent('input')
  // With maxSimilarity=0.8 and similarity=0.7, still satisfied.
  assert.equal(similarityItem.classList.contains('is-satisfied'), true)

  fullnameInput.value = 'abcdefg123456'
  fullnameInput.dispatchEvent('input')
  assert.equal(similarityItem.classList.contains('is-satisfied'), false)
})

test('initPasswordRules treats empty data-user-attributes as no attributes instead of falling back to defaults', () => {
  const { root, ruleItems } = createMockSignupRoot({
    email: 'alice@example.com',
    password: 'alice123',
    rules: [{ passwordRule: 'similarity', maxSimilarity: '0.7', userAttributes: '' }],
  })

  initPasswordRules(root)
  const [similarityItem] = ruleItems

  assert.equal(similarityItem.classList.contains('is-satisfied'), true)
})
