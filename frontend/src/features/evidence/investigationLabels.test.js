import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'
import { describe, it, expect } from 'vitest'
import { ADJUSTMENT_LABELS, CLAIM_LABELS, FIELD_LABELS, FORCED_LABELS, PRIORITIES, REJECTION_LABELS, STEP_TOOLS, adjustmentLabel, claimLabel, fieldLabel, rejectionLabel, stepLabel } from './investigationLabels.js'

// The codes come from the backend source, so a new one there fails here until it has words.
const source = file => readFileSync(resolve(process.cwd(), '../backend/src/agent_debugger_api/investigator', file), 'utf8')
const literal = (file, name) => [...new RegExp(`^${name} = Literal\\[([\\s\\S]*?)\\]$|^${name} = Literal\\[(.*)\\]`, 'm').exec(source(file))[0].replace(/#.*$/gm, '').matchAll(/"([a-z_A-Z]+)"/g)].map(match => match[1])
const sorted = list => [...list].sort()
const GROUNDING_CODES = [...literal('grounding.py', 'RejectionCode'), ...literal('grounding.py', 'AdjustmentCode')]

describe('plain words for every backend code', () => {
  it('reads real code lists', () => {
    expect(GROUNDING_CODES.length).toBeGreaterThan(10)
    expect(GROUNDING_CODES).toContain('unseen_span')
    expect(GROUNDING_CODES).toContain('clamped_claim_priority')
  })
  it('has a sentence for every grounding code, and none that the backend does not send', () => {
    // "duplicate" is an adjustment in the backend, but it drops the claim, so it reads as a rejection.
    expect(sorted([...Object.keys(REJECTION_LABELS), ...Object.keys(ADJUSTMENT_LABELS)])).toEqual(sorted(GROUNDING_CODES))
    expect(Object.keys(REJECTION_LABELS)).toEqual(expect.arrayContaining([...literal('grounding.py', 'RejectionCode'), 'duplicate']))
    for (const text of [...Object.values(REJECTION_LABELS), ...Object.values(ADJUSTMENT_LABELS)]) expect(text).not.toMatch(/_/)
    expect([rejectionLabel('unseen_span'), rejectionLabel('quote_mismatch'), adjustmentLabel('relation_dropped')]).toEqual(['cited a span it never read', 'quote not found in what it read', 'an unsupported link was removed'])
  })
  it('has words for every claim type, evidence field, priority and forced-submit reason', () => {
    expect(sorted(Object.keys(CLAIM_LABELS))).toEqual(sorted(literal('schema.py', 'ClaimType')))
    expect(sorted(Object.keys(FIELD_LABELS))).toEqual(sorted(literal('schema.py', 'EvidenceField')))
    expect(PRIORITIES).toEqual(literal('schema.py', 'Priority'))
    expect(sorted(Object.keys(FORCED_LABELS))).toEqual(sorted(literal('loop.py', 'ForcedReason')))
    expect(Object.values(CLAIM_LABELS)).toEqual(['Observed failure', 'Recovered retry', 'Inconsistency', 'Possible origin', 'Coverage note', 'Reported an error'])
  })
  it('has a sentence for every tool', () => {
    const tools = [...source('tools.py').matchAll(/ToolDef\(\s*name="([a-z_]+)"/g)].map(match => match[1])
    expect(tools.length).toBeGreaterThan(4)
    expect(sorted(STEP_TOOLS)).toEqual(sorted([...tools, 'submit_findings']))
  })
  it('still reads as words for a code from a newer server', () => {
    expect([rejectionLabel('new_code'), adjustmentLabel('new_code'), claimLabel('new_claim'), fieldLabel('new_field')]).toEqual(['did not pass verification', 'adjusted by verification', 'New claim', 'New field'])
  })
})

describe('investigation steps in plain words', () => {
  const name = id => ({ a: 'Pay · attempt 2' })[id] || `span ${id}`
  it.each([
    ['list_spans', { operation_type: null, status: 'ERROR', name_contains: null, cursor: null }, 'Listed failing spans'],
    ['list_spans', { operation_type: 'tool', status: null, name_contains: 'pay', cursor: 'x' }, "Listed tool spans named like 'pay' (next page)"],
    ['list_spans', null, 'Listed spans'],
    ['get_span', { fields: ['status', 'output'], span_id: 'a', offset: null }, 'Read Pay · attempt 2 (status, output)'],
    ['get_span', { fields: ['output'], span_id: 'b', offset: 3000 }, 'Read span b (output), continued'],
    ['get_path', { span_id: 'a' }, 'Looked at what led to Pay · attempt 2'],
    ['get_children', { span_id: 'a', cursor: null }, 'Listed the steps inside Pay · attempt 2'],
    ['search_trace', { text: '14 days', cursor: null }, "Searched for '14 days'"],
    ['submit_findings', null, 'Submitted findings'],
    ['get_span', {}, 'Read a span'],
    ['a_new_tool', {}, 'Used a_new_tool'],
  ])('%s %j', (tool, args, text) => expect(stepLabel({ tool, args }, name)).toBe(text))
})
