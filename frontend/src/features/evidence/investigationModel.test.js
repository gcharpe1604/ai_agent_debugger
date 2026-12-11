import { describe, it, expect } from 'vitest'
import { effortLine, limitationList, rejectedLine, relationLine, sortFindings, spanPriorities, verdict } from './investigationModel.js'

const finding = (claimType, priority, more = {}) => ({ id: `${claimType}-${priority}`, claimType, priority, limitations: [], ...more })
const completed = (findings, more = {}) => ({ state: 'Completed', outcome: 'findings', findings, ...more })

describe('verdict headline', () => {
  it.each([
    ['one failure', completed([finding('observed_failure', 'High')]), 'failures', '1 failure found'],
    ['two failures', completed([finding('observed_failure', 'HIGH'), finding('inconsistency', 'MEDIUM')]), 'failures', '2 failures found'],
    ['a failure and where it may come from', completed([finding('observed_failure', 'HIGH'), finding('suspected_origin', 'MEDIUM')]), 'failures', '1 failure found'],
    ['only a recovered retry', completed([finding('recovered_failure', 'LOW')]), 'findings', '1 finding'],
    ['only low priorities', completed([finding('observed_failure', 'LOW'), finding('completeness', 'LOW')]), 'findings', '2 findings'],
    ['no issue', completed([], { outcome: 'no_issue_found' }), 'clear', 'No issue found'],
    ['not enough evidence', completed([], { outcome: 'insufficient_evidence' }), 'unsure', 'Not enough evidence to conclude'],
    ['a failed attempt', { state: 'Failed', findings: [] }, 'failed', 'Investigation failed'],
  ])('%s', (_, attempt, kind, text) => expect(verdict(attempt)).toEqual({ kind, text }))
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
  it('tells a relation from the finding\'s own span', () => {
    const name = id => id.toUpperCase()
    const line = (...relations) => relationLine({ spanId: 's', relations }, name)
    expect(line({ kind: 'parent_of', from: 'p', to: 's' }, { kind: 'retry_of', from: 's', to: 'x' })).toBe('Under: P · Retry of: X')
    expect(line({ kind: 'parent_of', from: 's', to: 'c' })).toBe('Contains: C')
    expect(line({ kind: 'parent_of', from: 'p', to: 'c' })).toBe('C is under P')
    expect(line({ kind: 'retry_of', from: 'y', to: 's' })).toBe('Retried by: Y')
    expect(line({ kind: 'retry_of', from: 'y', to: 'x' })).toBe('Y is a retry of X')
    expect(line({ kind: 'link', from: 's', to: 'x' })).toBe('Linked to: X')
    expect(line()).toBe('')
  })
  it('writes the effort and the rejected count', () => {
    expect(effortLine({ turns: 1, toolCalls: 2, tokens: 8420 })).toBe('1 turn · 2 tool calls · 8.4k tokens')
    expect(effortLine({ turns: 3, toolCalls: 1, tokens: 0 })).toBe('3 turns · 1 tool call')
    expect([rejectedLine(0), rejectedLine(1), rejectedLine(2)]).toEqual(['no claims rejected', '1 claim rejected', '2 claims rejected'])
  })
})
