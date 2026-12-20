import { expect, it } from 'vitest'

import { Redactor } from '../src/redaction.ts'

const redact = (text, patterns) => new Redactor(patterns).apply({ t: text }, null).data.t

// The pattern this replaced. It took quadratic time on long text without "@",
// so matches are compared against it rather than trusted to be the same.
const OLD_EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g

it('email matches are unchanged', () => {
  const alphabet = 'ab1@@..- _%é'
  let seed = 1
  const next = (n) => {
    seed = (seed * 48271) % 2147483647
    return seed % n
  }
  for (let i = 0; i < 20000; i++) {
    let text = ''
    for (let j = next(23); j > 0; j--) text += alphabet[next(alphabet.length)]
    expect(redact(text, ['email'])).toBe(text.replace(OLD_EMAIL, '[REDACTED:email]'))
  }
})

it.each([
  ['no @', 'y'.repeat(1_000_000)],
  ['one @', 'x@' + 'y'.repeat(1_000_000)],
  ['dots', 'a.'.repeat(500_000)],
])('email pattern is fast on long text: %s', (_name, text) => {
  const start = performance.now()
  expect(redact(text, ['email']) === text).toBe(true)
  expect(performance.now() - start).toBeLessThan(2000) // quadratic time would need minutes
})

it.each([[['phone', 'card']], [['card', 'phone']]])('labels a card as card: %s', (patterns) => {
  expect(redact('card 4111 1111 1111 1111, call +44 20 7946 0958', patterns)).toBe(
    'card [REDACTED:card], call [REDACTED:phone]',
  )
})

it('UUIDs are not phone or card numbers', () => {
  const text = 'run 01234567-0123-7123-8123-012345678901, call +44 20 7946 0958'
  expect(redact(text, ['phone', 'card'])).toBe(
    'run 01234567-0123-7123-8123-012345678901, call [REDACTED:phone]',
  )
})
