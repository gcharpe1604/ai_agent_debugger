import { describe, it, expect } from 'vitest'
import { effortLine, findingKind, findingSummary, limitationList, rejectedLine, sortFindings, spanPriorities, summarize, verdict } from './investigationModel.js'

const finding = (claimType, priority, more = {}) => ({ id: `${claimType}-${priority}`, claimType, priority, limitations: [], ...more })
const completed = (findings, more = {}) => ({ state: 'Completed', outcome: 'findings', findings, ...more })

describe('verdict', () => {
  const says = text => ({ explanation: text })
  it.each([
    ['one failure', completed([finding('observed_failure', 'High', says('It failed. Why.'))]), 'failures', 'It failed.'],
    ['the highest priority speaks', completed([finding('suspected_origin', 'MEDIUM', says('Origin.')), finding('inconsistency', 'HIGH', says('Contradiction.'))]), 'failures', 'Contradiction.'],
    ['only a recovered retry', completed([finding('recovered_failure', 'LOW', says('A retry recovered.'))]), 'findings', 'A retry recovered.'],
    ['only low priorities', completed([finding('observed_failure', 'LOW', says('Minor.')), finding('completeness', 'LOW', says('Gap.'))]), 'findings', 'Minor.'],
    ['no issue', completed([], { outcome: 'no_issue_found' }), 'clear', 'No problems found in this run.'],
    ['not enough evidence', completed([], { outcome: 'insufficient_evidence' }), 'unsure', 'Not enough recorded data to say what went wrong.'],
    ['a failed attempt', { state: 'Failed', findings: [], error: 'The model declined to answer. No findings were stored.' }, 'failed', 'The model declined to answer.'],
    ['a failed attempt without a reason', { state: 'Failed', findings: [] }, 'failed', 'The investigation failed.'],
  ])('%s', (_, attempt, kind, text) => expect(verdict(attempt)).toMatchObject({ kind, text }))
  it('tells a failure from the other findings', () => {
    expect([finding('inconsistency', 'MEDIUM'), finding('observed_failure', 'LOW'), finding('suspected_origin', 'MEDIUM')].map(findingKind)).toEqual(['failures', 'findings', 'findings'])
  })
  it('falls back to the title of a finding without an explanation', () => {
    expect(findingSummary(finding('a', 'LOW', { explanation: '', title: 'Observed failure · Pay' })).text).toBe('Observed failure · Pay')
  })
})

describe('summary of an explanation', () => {
  it('takes the first sentence, then up to two more', () => {
    expect(summarize('One.')).toEqual({ text: 'One.', detail: '', more: null })
    expect(summarize('One. Two.\nThree.')).toEqual({ text: 'One.', detail: 'Two. Three.', more: null })
    expect(summarize('One. Two. Three. Four.')).toEqual({ text: 'One.', detail: 'Two. Three.', more: 'Two. Three. Four.' })
    expect(summarize(undefined)).toEqual({ text: '', detail: '', more: null })
  })
  it('ends a sentence at its full stop only', () => {
    const first = text => summarize(text).text
    expect(first('It answered "30 days." The source says 14.')).toBe('It answered "30 days."')
    expect(first('Model claude-5.5 read v1.2 (e.g. the plan) at 8.5 s. Then it stopped.')).toBe('Model claude-5.5 read v1.2 (e.g. the plan) at 8.5 s.')
    expect(first('The call failed. reserve_inventory got 0.')).toBe('The call failed.')
  })
  it('cuts a long first sentence at a word near 100 characters, with all of it in `more`', () => {
    const long = `${'word '.repeat(30)}end. Next.`
    const { text, detail, more } = summarize(long)
    expect(text).toBe(`${'word '.repeat(20).trim()}…`)
    expect([detail, more]).toEqual(['Next.', long])
    const slightly = `${'x'.repeat(108)}.`
    expect(summarize(slightly)).toEqual({ text: slightly, detail: '', more: null })  // not worth cutting
  })
})

describe('panel model', () => {
  it('sorts HIGH, MEDIUM, LOW and keeps the order inside one priority', () => {
    const list = [finding('a', 'Low'), finding('b', 'High'), finding('c', 'Medium'), finding('d', 'HIGH')]
    expect(sortFindings(list).map(item => item.claimType)).toEqual(['b', 'd', 'c', 'a'])
    expect(list[0].claimType).toBe('a')  // the input is not reordered
  })
  it('gives each suspected span its highest priority', () => {
    const list = [finding('a', 'Low', { spanId: 's1' }), finding('b', 'High', { spanId: 's1' }), finding('c', 'Medium', { spanId: 's2' }), finding('d', 'High', { spanId: null })]
    expect([...spanPriorities(list)]).toEqual([['s1', 'HIGH'], ['s2', 'MEDIUM']])
    expect(spanPriorities(undefined).size).toBe(0)
  })
  it('lists each limitation once, the attempt first', () => {
    expect(limitationList(completed([finding('a', 'Low', { limitations: ['B', 'C'] })], { limitationList: ['A', 'B'] }))).toEqual(['A', 'B', 'C'])
    expect(limitationList({ state: 'Failed', findings: [], limitationList: ['A'] })).toEqual([])
  })
  it('writes the effort and the rejected count', () => {
    expect(effortLine({ turns: 1, toolCalls: 2, tokens: 8420 })).toBe('1 turn · 2 tool calls · 8.4k tokens')
    expect(effortLine({ turns: 3, toolCalls: 1, tokens: 0 })).toBe('3 turns · 1 tool call')
    expect([rejectedLine(0), rejectedLine(1), rejectedLine(2)]).toEqual(['no claims rejected', '1 claim rejected', '2 claims rejected'])
  })
})
