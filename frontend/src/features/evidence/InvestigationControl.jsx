import { useEffect, useState } from 'react'
import { evidenceHref } from '../../app/routes.jsx'
import { formatSpanDuration } from '../../app/format.js'
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui/Popover.jsx'
import { useInvestigationRead } from './useInvestigationRead.js'
import { evidenceQuery } from './evidenceState.js'
import './evidence.css'

const POLL_MS = 2000  // between two reads of a running attempt
const POLL_LIMIT_MS = 3 * 60 * 1000  // then stop reading and say so
const OPEN = ['Pending', 'Running']

const HEADLINES = { no_issue_found: 'No issue found', insufficient_evidence: 'Not enough evidence to conclude' }

// An attempt without findings: its headline, by state and outcome, and what limits it.
export function InvestigationState({ data, connected = false }) {
  const attempt = data.attempts[0]
  if (data.state === 'Not requested') return <><h2>Investigation not requested</h2><p>{connected ? 'Select Investigate to run the investigator on this trace.' : 'Requesting investigation is not connected.'}</p></>
  if (data.state === 'Pending') return <><h2>Investigation pending</h2><p>{connected ? 'The attempt is queued. No findings are available yet.' : 'No findings are available for this supplied pending attempt.'}</p></>
  if (data.state === 'Running') return <><h2>Investigation running</h2><p>{connected ? 'The attempt is in progress. No findings are available yet.' : 'This supplied attempt is in progress. No completed findings are available yet.'}</p></>
  if (data.state === 'Failed') return <><h2>Investigation failed</h2><p>{attempt?.error}</p>{!connected && <p>Retry is unavailable without an approved investigation integration.</p>}</>
  if (data.state !== 'Completed') return <><h2>Investigation unavailable</h2><p>Supplied state: {data.state || 'Unknown'}. Trace inspection remains available.</p></>
  return <><h2>{HEADLINES[attempt?.outcome] || 'No grounded findings returned'}</h2>{attempt?.limitations && <p>{attempt.limitations}</p>}</>
}

// What the tool loop did, one row per model turn and tool call. Read when the panel is first opened.
export function InvestigationSteps({ repository, attemptId }) {
  const [open, setOpen] = useState(false), [attempt, setAttempt] = useState(0)
  const [read, setRead] = useState(null)  // { key, steps } | { key, error }
  const key = `${attemptId}:${attempt}`
  useEffect(() => {
    if (!open) return
    const controller = new AbortController(); let current = true
    repository.readSteps({ attemptId, signal: controller.signal }).then(
      steps => { if (current) setRead({ key, steps }) },
      failure => { if (current && failure?.name !== 'AbortError') setRead({ key, error: failure?.kind === 'expired' ? failure.message : 'The step list could not be read.' }) },
    )
    return () => { current = false; controller.abort() }
  }, [repository, attemptId, open, key])
  const mine = read?.key === key ? read : null
  return <details className="investigation-steps" data-inline onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>How it investigated</summary>
    {!open ? null : !mine ? <p role="status">Loading steps…</p> : mine.error ? <><p role="alert">{mine.error}</p><button className="button small" onClick={() => setAttempt(n => n + 1)}>Retry step read</button></>
      : mine.steps.length === 0 ? <p>No steps were recorded for this attempt.</p>
        : <ol aria-label="Investigation steps">{mine.steps.map(step => <li key={step.no} className={step.isError ? 'investigation-step is-error' : 'investigation-step'}>
          <span className="investigation-step-head">
            <span className={step.tool ? 'mono' : undefined}>{step.title}</span>
            <span className="investigation-step-facts">{[step.isError ? 'error' : null, step.size, formatSpanDuration(step.latencyMs)].filter(Boolean).join(' · ')}</span>
          </span>
          {step.detail && <span className={step.tool ? 'investigation-step-args mono' : 'investigation-step-args'} title={step.fullArgs || undefined}>{step.detail}</span>}
        </li>)}</ol>}
  </details>
}

export default function InvestigationControl({ repository, projectId, runId, search, pollMs = POLL_MS, pollLimitMs = POLL_LIMIT_MS }) {
  const { data, busy, error, retry } = useInvestigationRead(repository, projectId, runId)
  const attempt = data?.attempts[0], count = attempt?.findings.length || 0
  // Connected only when the adapter can create attempts (durable source). Fixtures cannot.
  const connected = typeof repository.requestInvestigation === 'function'
  const [requesting, setRequesting] = useState(false), [requestError, setRequestError] = useState(null)
  const [started, setStarted] = useState(null)  // id of the attempt this page started and still waits for
  const [gaveUp, setGaveUp] = useState(null)  // id of the attempt whose polling reached the limit
  const provider = attempt?.provider || data?.provider
  // The attempt to wait for: the one just started, or a latest attempt that was still open when the page loaded.
  const watchId = started ?? (connected && attempt && OPEN.includes(attempt.state) ? attempt.id : null)
  const polling = !!watchId && gaveUp !== watchId

  useEffect(() => {
    if (!polling) return
    const controller = new AbortController(), began = Date.now()
    let live = true, timer
    async function poll() {
      let done
      try { done = (await repository.readAttempt({ projectId, runId, attemptId: watchId, signal: controller.signal })).done }
      // The session ended or the attempt is gone: nothing left to wait for. Any other failure is retried.
      catch (failure) { done = failure?.kind === 'expired' || failure?.status === 404 }
      if (!live) return
      if (done) { setStarted(null); retry(); return }
      if (Date.now() - began >= pollLimitMs) { setGaveUp(watchId); return }
      timer = setTimeout(poll, pollMs)
    }
    poll()
    return () => { live = false; clearTimeout(timer); controller.abort() }
  }, [repository, projectId, runId, watchId, polling, pollMs, pollLimitMs, retry])

  async function investigate() {
    setRequesting(true); setRequestError(null); setGaveUp(null)
    try { setStarted((await repository.requestInvestigation({ projectId, runId })).attemptId) }
    catch (failure) {
      setRequestError(failure?.message || 'Investigation could not start.')
      // A proxy timeout can hide an attempt that was created on the server: read the latest one.
      // 404 (no trace) and 429 (refused, nothing created) cannot have produced an attempt.
      if (![404, 429].includes(failure?.status)) retry()
    }
    finally { setRequesting(false) }
  }
  const working = requesting || polling
  const failed = !working && !busy && data?.state === 'Failed'
  const stalled = !!watchId && gaveUp === watchId
  return <div className="investigation-control">
    {connected && provider && <span className="investigation-provider" title="Investigator provider">Provider: {provider.label}</span>}
    {connected && <button className="button small" onClick={investigate} disabled={working || busy} aria-busy={working}>{working ? 'Investigating…' : failed ? 'Retry' : data?.attempts.length ? 'Investigate again' : 'Investigate'}</button>}
    {polling && <span className="sr-only" role="status">Investigation running. Checking every {Math.round(pollMs / 1000)} seconds.</span>}
    {stalled && <><p className="error-text" role="alert">The investigation is still running after {Math.round(pollLimitMs / 60000)} minutes. This page stopped checking.</p><button className="button small" onClick={() => setGaveUp(null)}>Check again</button></>}
    {requestError && <p className="error-text" role="alert">{requestError}</p>}
    {failed && !requestError && <p className="error-text" role="alert">Investigation failed. {attempt.error}</p>}
    {count > 0 && <a className="investigation-link" href={evidenceHref(projectId, runId, search)} aria-label={`View ${count} finding${count === 1 ? '' : 's'}`}>{count} finding{count === 1 ? '' : 's'}</a>}
    <Popover><PopoverTrigger><button type="button" className="button investigation-details" aria-label="Investigation details">{count > 0 ? 'Details' : `Investigation · ${busy ? 'Loading…' : polling ? 'Running' : data?.state || 'Unavailable'}`}</button></PopoverTrigger><PopoverContent className="trace-popover investigation-popover">
      {busy ? <p role="status">Loading supplied investigation…</p> : error ? <><p role="alert">{error}</p><button className="button small" onClick={retry}>Retry investigation read</button></> : <>
        {count > 0 ? <><h2>{count} finding{count === 1 ? '' : 's'}</h2>
          <ul className="investigation-findings" aria-label="Findings">{attempt.findings.map(finding => <li key={finding.id}>
            <a href={evidenceHref(projectId, runId, evidenceQuery(search, { Attempt: attempt.id, Finding: finding.id, A: '', B: '', Focus: '' }))}>{finding.title}</a>
            <span className="finding-priority">{finding.priority}</span>
          </li>)}</ul>
          {attempt.limitations && <p>{attempt.limitations}</p>}</> : <InvestigationState data={data} connected={connected}/>}
        {attempt?.providerNote && <p className="muted">{attempt.providerNote}</p>}
        {attempt && <><p>{attempt.providerNote ? 'Latest attempt' : attempt.label} · <span className="mono">{attempt.id}</span></p>
          {attempt.counters ? <p className="investigation-counters">{attempt.counters}</p> : <p>Analyzed <span className="mono">{attempt.snapshotId}</span></p>}
          <p>{attempt.referenceState}</p></>}
        {attempt?.hasSteps && typeof repository.readSteps === 'function' && <InvestigationSteps key={attempt.id} repository={repository} attemptId={attempt.id}/>}
        {data.attempts.slice(1).filter(previous => previous.state === 'Completed' && previous.findings.length > 0).map(previous => <p key={previous.id}><a href={evidenceHref(projectId, runId, evidenceQuery(search, { Attempt: previous.id, Finding: previous.findings[0].id, A: '', B: '', Focus: '' }))} aria-label={`View earlier findings · ${previous.label}`}>Earlier results · {previous.label} · {previous.findings.length} finding{previous.findings.length === 1 ? '' : 's'}</a></p>)}
        {!connected && <><p className="secondary">Request/retry is disconnected. This preview cannot create or advance an attempt.</p>
          <button className="button small" disabled>{data.state === 'Failed' ? 'Retry investigation' : 'Request investigation'}</button></>}
      </>}
    </PopoverContent></Popover>
  </div>
}
