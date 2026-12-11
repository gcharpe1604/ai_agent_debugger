import { PRIORITIES } from './investigationLabels.js'

const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`
const rank = priority => { const at = PRIORITIES.indexOf(String(priority).toUpperCase()); return at < 0 ? PRIORITIES.length : at }

// HIGH, then MEDIUM, then LOW; findings of one priority keep the server's order.
export const sortFindings = findings => [...findings].sort((a, b) => rank(a.priority) - rank(b.priority))

// A recorded failure or a contradiction that matters. A possible origin is part of the
// story of another failure, and a recovered retry or a coverage note is not a failure.
const isFailure = finding => ['observed_failure', 'inconsistency'].includes(finding.claimType) && rank(finding.priority) < 2

// The panel's headline for a finished attempt.
export function verdict(attempt) {
  const findings = attempt?.findings || []
  if (attempt?.state === 'Failed') return { kind: 'failed', text: 'Investigation failed' }
  if (findings.length) {
    const failures = findings.filter(isFailure).length
    return failures ? { kind: 'failures', text: `${plural(failures, 'failure')} found` } : { kind: 'findings', text: plural(findings.length, 'finding') }
  }
  if (attempt?.outcome === 'no_issue_found') return { kind: 'clear', text: 'No issue found' }
  if (attempt?.outcome === 'insufficient_evidence') return { kind: 'unsure', text: 'Not enough evidence to conclude' }
  return { kind: 'unsure', text: 'No grounded findings returned' }
}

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

// "Under: Plan · Retry of: Pay · attempt 1": a finding's verified links, told from its own span.
export function relationLine(finding, spanName) {
  const own = finding.spanId
  return (finding.relations || []).map(({ kind, from, to }) => {
    if (kind === 'parent_of') return to === own ? `Under: ${spanName(from)}` : from === own ? `Contains: ${spanName(to)}` : `${spanName(to)} is under ${spanName(from)}`
    if (kind === 'retry_of') return from === own ? `Retry of: ${spanName(to)}` : to === own ? `Retried by: ${spanName(from)}` : `${spanName(from)} is a retry of ${spanName(to)}`
    return `Linked to: ${spanName(from === own ? to : from)}`
  }).join(' · ')
}

const tokens = count => count < 1000 ? plural(count, 'token') : `${(count / 1000).toFixed(1)}k tokens`
// "3 turns · 2 tool calls · 8.4k tokens"; a count that was not recorded is left out.
export const effortLine = effort => [plural(effort.turns, 'turn'), plural(effort.toolCalls, 'tool call'), effort.tokens > 0 ? tokens(effort.tokens) : null].filter(Boolean).join(' · ')

// "No claims rejected" / "1 claim rejected".
export const rejectedLine = count => count ? `${plural(count, 'claim')} rejected` : 'no claims rejected'
