import { PRIORITIES } from './investigationLabels.js'
import { isOriginatingError } from '../trace/treeModel.js'

const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`
const rank = priority => { const at = PRIORITIES.indexOf(String(priority).toUpperCase()); return at < 0 ? PRIORITIES.length : at }

// HIGH, then MEDIUM, then LOW; findings of one priority keep the server's order.
export const sortFindings = findings => [...findings].sort((a, b) => rank(a.priority) - rank(b.priority))

// A recorded failure, an error an OK span reported in its output, or a contradiction that matters.
// A possible origin is part of the story of another failure, and a recovered retry or a coverage
// note is not a failure.
const isFailure = finding => ['observed_failure', 'reported_error', 'inconsistency'].includes(finding.claimType) && rank(finding.priority) < 2

// The sentences of a text. A full stop after one of these abbreviations does not end one.
const ABBREVIATION = /(?:^|[\s(])(?:e\.g|i\.e|vs|cf|approx)\.$/i
function sentences(text) {
  const list = []
  for (const piece of String(text ?? '').trim().split(/(?<=[.!?]["'”’)\]]*)\s+/)) {
    if (list.length && ABBREVIATION.test(list.at(-1))) list.push(`${list.pop()} ${piece}`)
    else if (piece) list.push(piece)
  }
  return list
}
// About 100 characters, cut at a word. A sentence only a little longer stays whole.
const HEADLINE = 100
function shorten(text) {
  const characters = [...text]
  if (characters.length <= HEADLINE * 1.1) return text
  const cut = characters.slice(0, HEADLINE).join('')
  return cut.replace(/\s+\S*$/, '').replace(/[\s,;:.–—-]+$/, '') + '…'
}
// An explanation for a first read: its first sentence, the one or two after it, and, when that leaves
// something out, what "more" shows instead of `detail`.
export function summarize(explanation) {
  const [first = '', ...others] = sentences(explanation)
  const text = shorten(first), detail = others.slice(0, 2).join(' ')
  const more = text !== first ? [first, ...others].join(' ') : others.length > 2 ? others.join(' ') : null
  return { text, detail, more }
}

// What a finished attempt says at the top of the panel: its icon's kind and one plain sentence.
// With findings, the sentence is the most important finding's own.
export function verdict(attempt) {
  const findings = attempt?.findings || []
  if (attempt?.state === 'Failed') return { kind: 'failed', ...summarize(attempt.error || 'The investigation failed.') }
  if (findings.length) return { kind: findings.some(isFailure) ? 'failures' : 'findings', ...findingSummary(sortFindings(findings)[0]) }
  if (attempt?.outcome === 'no_issue_found') return { kind: 'clear', text: 'No problems found in this run.' }
  if (attempt?.outcome === 'insufficient_evidence') return { kind: 'unsure', text: 'Not enough recorded data to say what went wrong.' }
  return { kind: 'unsure', text: 'No grounded findings returned' }
}
// Kept findings split into failures and everything else, which is related to them: a possible origin,
// a recovered retry, a coverage note, a Low item of any type. An observed failure counts only on an
// originating error (ERROR, no ERROR descendant in `tree`, a buildIndex result); on a span above one it
// is the same failure propagated. Its span is the suspect, else the first cited span; a span missing
// from the tree keeps the claim and priority rule.
const findingSpan = finding => finding.spanId || finding.citations?.find(citation => citation.spanId)?.spanId
function countsAsFailure(finding, tree) {
  if (!isFailure(finding)) return false
  // reported_error is on an OK span, which has no ERROR descendant by definition: it is an originating cause.
  if (finding.claimType !== 'observed_failure') return true
  return isOriginatingError(tree, findingSpan(finding)) ?? true
}
export function headlineCounts(findings = [], tree = null) {
  const failures = findings.filter(finding => countsAsFailure(finding, tree)).length
  return { failures, related: findings.length - failures }
}
// "1 failure · 1 related", "2 failures", "No failures · 1 related"; null with no findings.
export function headlineText({ failures, related }) {
  if (!failures && !related) return null
  return [failures ? plural(failures, 'failure') : related ? 'No failures' : null, related ? `${related} related` : null].filter(Boolean).join(' · ')
}
export const findingKind = finding => isFailure(finding) ? 'failures' : 'findings'
export const findingSummary = finding => summarize(finding.explanation || finding.title)

// Everything the run could not check, each text once: the attempt's own limits, then those of its findings.
export function limitationList(attempt) {
  if (attempt?.state !== 'Completed') return []
  return [...new Set([...(attempt.limitationList || []), ...attempt.findings.flatMap(finding => finding.limitations || [])])]
}

// Suspected span -> the highest priority of the findings that name it, for the tree badges.
export function spanPriorities(findings = []) {
  const badges = new Map()
  for (const finding of sortFindings(findings)) if (finding.spanId && !badges.has(finding.spanId)) badges.set(finding.spanId, String(finding.priority).toUpperCase())
  return badges
}

const tokens = count => count < 1000 ? plural(count, 'token') : `${(count / 1000).toFixed(1)}k tokens`
// "3 turns · 2 tool calls · 8.4k tokens"; a count that was not recorded is left out.
export const effortLine = effort => [plural(effort.turns, 'turn'), plural(effort.toolCalls, 'tool call'), effort.tokens > 0 ? tokens(effort.tokens) : null].filter(Boolean).join(' · ')

// "No claims rejected" / "1 claim rejected".
export const rejectedLine = count => count ? `${plural(count, 'claim')} rejected` : 'no claims rejected'
