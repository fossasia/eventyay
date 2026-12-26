const DEFAULT_MIN_LENGTH = 8
const DEFAULT_MAX_SIMILARITY = 0.7
const DEFAULT_USER_ATTRIBUTES = ['username', 'first_name', 'last_name', 'email']

// Matches Python 3 Unicode-aware re.split(r'\W+', ...): letters, numbers, and ASCII '_'.
const NON_WORD_RE = /[^\p{L}\p{N}_]+/u

// Matches Python 3.12 str.isdigit(): all \p{Nd} decimal digits plus all
// 128 code points with Numeric_Type=Digit in Unicode category No.
const PYTHON_ISDIGIT_RE =
  /^[\p{Nd}\u00b2\u00b3\u00b9\u1369-\u1371\u19da\u2070\u2074-\u2079\u2080-\u2089\u2460-\u2468\u2474-\u247c\u2488-\u2490\u24ea\u24f5-\u24fd\u24ff\u2776-\u277e\u2780-\u2788\u278a-\u2792\u{10a40}-\u{10a43}\u{10e60}-\u{10e68}\u{11052}-\u{1105a}\u{1f100}-\u{1f10a}]+$/u

/**
 * Return true when password is non-empty and meets minLength in Unicode code points.
 */
export function meetsMinLength(password, minLength = DEFAULT_MIN_LENGTH) {
  if (typeof password !== 'string' || password.length === 0) return false
  return Array.from(password).length >= minLength
}

/**
 * Return true when password is non-empty and not entirely numeric per Python str.isdigit().
 */
export function isNotEntirelyNumeric(password) {
  if (typeof password !== 'string' || password.length === 0) return false
  return !PYTHON_ISDIGIT_RE.test(password)
}

function exceedsMaximumLengthRatio(pwdLen, maxSimilarity, valueLen) {
  const lengthBoundSimilarity = (maxSimilarity / 2) * pwdLen
  return pwdLen >= 10 * valueLen && valueLen < lengthBoundSimilarity
}

function sequenceQuickRatio(aChars, bChars) {
  const totalLen = aChars.length + bChars.length
  if (totalLen === 0) return 1.0

  const fullBCount = new Map()
  for (const elt of bChars) {
    fullBCount.set(elt, (fullBCount.get(elt) || 0) + 1)
  }

  const avail = new Map()
  let matches = 0
  for (const elt of aChars) {
    const numb = avail.has(elt) ? avail.get(elt) : (fullBCount.get(elt) || 0)
    avail.set(elt, numb - 1)
    if (numb > 0) matches += 1
  }

  return (2.0 * matches) / totalLen
}

/**
 * Return true when password is non-empty and not too similar to attributeValues,
 * matching Django's UserAttributeSimilarityValidator.validate().
 */
export function isNotTooSimilarToAttributes(
  password,
  attributeValues,
  maxSimilarity = DEFAULT_MAX_SIMILARITY,
) {
  if (typeof password !== 'string' || password.length === 0) return false
  const passwordChars = Array.from(password.toLowerCase())

  for (const value of attributeValues || []) {
    if (typeof value !== 'string' || value.length === 0) continue
    const valueLower = value.toLowerCase()
    const valueParts = [...valueLower.split(NON_WORD_RE), valueLower]
    for (const valuePart of valueParts) {
      const valuePartChars = Array.from(valuePart)
      if (exceedsMaximumLengthRatio(passwordChars.length, maxSimilarity, valuePartChars.length)) {
        continue
      }
      if (sequenceQuickRatio(passwordChars, valuePartChars) >= maxSimilarity) {
        return false
      }
    }
  }

  return true
}

function parseNumberAttribute(rawValue, fallback) {
  if (rawValue === undefined || rawValue === '') return fallback
  const parsed = Number(rawValue)
  return Number.isFinite(parsed) ? parsed : fallback
}

function parseAttributeNames(rawValue) {
  if (rawValue === undefined) return DEFAULT_USER_ATTRIBUTES
  if (rawValue === '') return []
  return rawValue
    .split(',')
    .map((name) => name.trim())
    .filter(Boolean)
}

function resolveAttributeInputs(formScope, attributeNames) {
  const fields = Array.from(formScope.querySelectorAll('input, textarea, select'))
  const matched = []
  const seen = new Set()

  for (const attrName of attributeNames) {
    const targetId = `id_${attrName}`
    for (const field of fields) {
      if ((field.name === attrName || field.id === targetId) && !seen.has(field)) {
        seen.add(field)
        matched.push(field)
      }
    }
  }

  return matched
}

export function initPasswordRules(root = document) {
  const passwordInput = root.querySelector('#id_password1')
  const ruleItems = Array.from(root.querySelectorAll('.password-rules-list li[data-password-rule]'))
  if (!passwordInput || ruleItems.length === 0) return
  if (passwordInput.dataset.passwordRulesBound === 'true') return
  passwordInput.dataset.passwordRulesBound = 'true'

  const formScope = passwordInput.form || root
  const watchedInputs = new Set()
  const rules = ruleItems.map((item) => {
    const rule = item.dataset.passwordRule
    const minLength = parseNumberAttribute(item.dataset.minLength, DEFAULT_MIN_LENGTH)
    const maxSimilarity = parseNumberAttribute(item.dataset.maxSimilarity, DEFAULT_MAX_SIMILARITY)
    const attributeInputs =
      rule === 'similarity'
        ? resolveAttributeInputs(formScope, parseAttributeNames(item.dataset.userAttributes))
        : []

    for (const input of attributeInputs) {
      watchedInputs.add(input)
    }

    return { item, rule, minLength, maxSimilarity, attributeInputs }
  })

  function updateRules() {
    const password = passwordInput.value || ''
    for (const entry of rules) {
      let satisfied = false
      if (password) {
        if (entry.rule === 'min_length') {
          satisfied = meetsMinLength(password, entry.minLength)
        } else if (entry.rule === 'numeric') {
          satisfied = isNotEntirelyNumeric(password)
        } else if (entry.rule === 'similarity') {
          const attributeValues = entry.attributeInputs.map((input) => input.value || '')
          satisfied = isNotTooSimilarToAttributes(password, attributeValues, entry.maxSimilarity)
        }
      }
      entry.item.classList.toggle('is-satisfied', satisfied)
    }
  }

  passwordInput.addEventListener('input', updateRules)
  passwordInput.addEventListener('change', updateRules)
  for (const input of watchedInputs) {
    if (input === passwordInput) continue
    input.addEventListener('input', updateRules)
    input.addEventListener('change', updateRules)
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('pageshow', updateRules)
  }

  updateRules()
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => initPasswordRules(), { once: true })
  } else {
    initPasswordRules()
  }
}
