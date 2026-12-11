import { describe, it, expect } from 'vitest'
import { citedView, findQuote } from './quote.js'

const cut = (text, quote) => { const range = findQuote(text, quote); return range && text.slice(...range) }
describe('finding a cited quote in a displayed text', () => {
  it('finds it exactly, as JSON escapes it, or with other whitespace', () => {
    expect(cut('restored for 14 days', '14 days')).toBe('14 days')
    expect(cut(JSON.stringify({ text: 'say "hi"' }, null, 2), 'say "hi"')).toBe('say \\"hi\\"')
    expect(cut(JSON.stringify({ a: { quantity: 0, sku: 'x' } }, null, 2), '{"quantity":0,"sku":"x"}')).toBe('{\n    "quantity": 0,\n    "sku": "x"\n  }')
  })
  it('never guesses', () => {
    expect([findQuote('30 days', '14 days'), findQuote('text', ''), findQuote('text', undefined), findQuote(undefined, 'x'), findQuote('text', '  ')]).toEqual([null, null, null, null, null])
  })
})
describe('the inspector view of a cited field', () => {
  const ui = { formats: { input: 'Readable', output: 'Readable' } }
  it.each([
    ['input_payload', 'q', 'OK', { tab: 'Content', formats: { input: 'JSON', output: 'Readable' } }],
    ['output_payload', undefined, 'OK', { tab: 'Content' }],
    ['error_payload', 'q', 'ERROR', { tab: 'Errors', formats: { input: 'Readable', output: 'Readable', error: 'JSON' } }],
    ['status_code', undefined, 'ERROR', { tab: 'Errors' }],
    ['status_code', undefined, 'OK', { tab: 'Attributes' }],
    ['event', undefined, 'ERROR', { tab: 'Events' }],
    ['span_name', 'q', 'OK', { tab: 'Attributes' }],
  ])('%s', (field, quote, status, view) => expect(citedView({ field, quote }, { status }, ui)).toEqual(view))
  it('filters Metadata to a cited attribute', () => expect(citedView({ field: 'attribute', key: 'debugger.step' }, {}, ui)).toEqual({ tab: 'Attributes', rawAttributes: true, attributeSearch: 'debugger.step' }))
})
