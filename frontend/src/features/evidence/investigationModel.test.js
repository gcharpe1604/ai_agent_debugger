import { describe, it, expect } from 'vitest'
import { effortLine, findingKind, findingSummary, headlineCounts, headlineText, limitationList, rejectedLine, sortFindings, spanPriorities, summarize, verdict } from './investigationModel.js'
import { buildIndex } from '../trace/treeModel.js'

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

describe('headline counts', () => {
  const span = (id, status, parentId = null) => ({ id, status, parentId })
  // root OK -> e0, e1 (sibling originating errors) and ok0, ok1
  const grid = buildIndex([span('root', 'OK'), span('e0', 'ERROR', 'root'), span('e1', 'ERROR', 'root'), span('ok0', 'OK', 'root'), span('ok1', 'OK', 'root')])
  const failure = n => finding('observed_failure', 'HIGH', { id: `f${n}`, spanId: `e${n}` })
  const related = n => finding('suspected_origin', 'MEDIUM', { id: `r${n}`, spanId: `ok${n}` })
  const expected = {
    '0,0': null, '0,1': 'No failures · 1 related', '0,2': 'No failures · 2 related',
    '1,0': '1 failure', '1,1': '1 failure · 1 related', '1,2': '1 failure · 2 related',
    '2,0': '2 failures', '2,1': '2 failures · 1 related', '2,2': '2 failures · 2 related',
  }
  for (const [key, text] of Object.entries(expected)) {
    const [f, r] = key.split(',').map(Number)
    it(`${f} failures and ${r} related -> ${text}`, () => {
      const list = [...Array.from({ length: f }, (_, i) => failure(i)), ...Array.from({ length: r }, (_, i) => related(i))]
      expect(headlineCounts(list, grid)).toEqual({ failures: f, related: r })
      expect(headlineText(headlineCounts(list, grid))).toBe(text)
    })
  }
  it('TOOL-03: a failure on the ERROR root above the failed reserve call is related (propagated)', () => {
    const tree = buildIndex([span('root', 'ERROR'), span('agent', 'ERROR', 'root'), span('plan', 'OK', 'agent'), span('reserve', 'ERROR', 'agent')])
    const list = [finding('observed_failure', 'HIGH', { id: 'a', spanId: 'reserve' }), finding('observed_failure', 'MEDIUM', { id: 'b', spanId: 'root' })]
    expect(headlineText(headlineCounts(list, tree))).toBe('1 failure · 1 related')
  })
  it('without a suspect, the first cited span decides', () => {
    const tree = buildIndex([span('root', 'ERROR'), span('leaf', 'ERROR', 'root')])
    const cited = id => finding('observed_failure', 'HIGH', { id, spanId: null, citations: [{ id: 'c', spanId: null }, { id: 'd', spanId: id }] })
    expect(headlineCounts([cited('leaf'), cited('root')], tree)).toEqual({ failures: 1, related: 1 })
  })
  it('a failure on an OK span is related; on a span missing from the tree it keeps the old rule', () => {
    expect(headlineCounts([finding('observed_failure', 'HIGH', { spanId: 'ok0' })], grid)).toEqual({ failures: 0, related: 1 })
    expect(headlineCounts([finding('observed_failure', 'HIGH', { spanId: 'gone' })], grid)).toEqual({ failures: 1, related: 0 })
    expect(headlineCounts([finding('observed_failure', 'HIGH', { spanId: 'e0' })])).toEqual({ failures: 1, related: 0 })
  })
  it('RAG-04: an inconsistency on an OK span is still a failure', () => {
    const tree = buildIndex([span('root', 'OK'), span('answer', 'OK', 'root')])
    expect(headlineText(headlineCounts([finding('inconsistency', 'HIGH', { spanId: 'answer' })], tree))).toBe('1 failure')
  })
  it('a reported error on an OK span is a failure (an originating cause); Low after a recovered retry is related', () => {
    const tree = buildIndex([span('root', 'OK'), span('tool', 'OK', 'root')])
    expect(headlineText(headlineCounts([finding('reported_error', 'MEDIUM', { spanId: 'tool' })], tree))).toBe('1 failure')
    expect(headlineText(headlineCounts([finding('reported_error', 'LOW', { spanId: 'tool' })], tree))).toBe('No failures · 1 related')
  })
  it('a recovered retry alone is related (TOOL-07)', () => {
    expect(headlineText(headlineCounts([finding('recovered_failure', 'LOW', { spanId: 'e0' })], grid))).toBe('No failures · 1 related')
  })
  it('a Low observed failure is related; Medium inconsistency is a failure', () => {
    expect(headlineCounts([finding('observed_failure', 'LOW', { spanId: 'e0' }), finding('inconsistency', 'MEDIUM', { spanId: 'ok0' })], grid)).toEqual({ failures: 1, related: 1 })
    expect(headlineCounts([finding('completeness', 'HIGH', { spanId: 'e0' })], grid)).toEqual({ failures: 0, related: 1 })
  })
})
