import { useEffect, useId, useRef, useState } from 'react'
import Icon from '../../components/Icon.jsx'
import Timestamp from '../../components/Timestamp.jsx'
import { evidenceHref } from '../../app/routes.jsx'
import { formatSpanDuration } from '../../app/format.js'
import Clamp from './Clamp.jsx'
import { evidenceQuery } from './evidenceState.js'
import { FORCED_LABELS, adjustmentLabel, claimLabel, rejectionLabel, stepLabel } from './investigationLabels.js'
import { effortLine, limitationList, rejectedLine, relationLine, sortFindings, verdict } from './investigationModel.js'
import './investigation.css'

// Verdict kind -> StatusLabel's icon and colour.
const VERDICT_STATUS = { clear: 'ok', failures: 'error', failed: 'error', findings: 'warning', unsure: 'unknown' }
const PRIORITY_TEXT = { HIGH: 'High', MEDIUM: 'Medium', LOW: 'Low' }

// Whole seconds since `since` (ms); counted from now when the start is not known.
function Elapsed({ since }) {
  const [mounted] = useState(() => Date.now())
  const [now, setNow] = useState(mounted)
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer) }, [])
  return <span className="tabular">{Math.max(0, Math.floor((now - (since ?? mounted)) / 1000))} s</span>
}

// A collapsed section. Its content is rendered, and so read, only while it is open.
function Section({ title, children }) {
  const [open, setOpen] = useState(false), id = useId()
  return <section className="investigation-section">
    <h3><button type="button" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}><Icon name="chevron"/>{title}</button></h3>
    {open && <div id={id} className="investigation-section-body">{children}</div>}
  </section>
}

// What the tool loop did: one line per tool call. The model turns between them are not listed.
function Steps({ repository, attemptId, spanName }) {
  const [attempt, setAttempt] = useState(0), [read, setRead] = useState(null)  // { key, steps } | { key, error }
  const key = `${attemptId}:${attempt}`
  useEffect(() => {
    const controller = new AbortController(); let current = true
    repository.readSteps({ attemptId, signal: controller.signal }).then(
      steps => { if (current) setRead({ key, steps }) },
      failure => { if (current && failure?.name !== 'AbortError') setRead({ key, error: failure?.kind === 'expired' ? failure.message : 'The step list could not be read.' }) },
    )
    return () => { current = false; controller.abort() }
  }, [repository, attemptId, key])
  if (read?.key !== key) return <p role="status">Loading steps…</p>
  if (read.error) return <><p role="alert">{read.error}</p><button type="button" className="button small" onClick={() => setAttempt(n => n + 1)}>Retry step read</button></>
  const calls = read.steps.filter(step => step.tool)
  if (!calls.length) return <p>No steps were recorded for this attempt.</p>
  return <ol aria-label="Investigation steps">{calls.map(step => <li key={step.no}>{stepLabel(step, spanName)}{step.isError && <span className="error-text"> · returned an error</span>}</li>)}</ol>
}

const VALUE_CHARS = 120
// A cited value: the first 120 characters, the rest behind "more".
function CitedValue({ text }) {
  const [open, setOpen] = useState(false)
  const characters = [...text], long = characters.length > VALUE_CHARS
  return <div className="finding-quote">
    <span className="mono">{long && !open ? characters.slice(0, VALUE_CHARS).join('') + '…' : text}</span>
    {long && <button type="button" className="text-button clamp-more" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'less' : 'more'}</button>}
  </div>
}

function EvidenceRow({ citation, finding, spanName, openSpan }) {
  const quote = citation.text ?? citation.quote
  const value = quote || citation.value
  // The row names its span only when it is not the one the card is about.
  const place = !citation.spanId ? citation.title : citation.spanId !== finding.spanId ? spanName(citation.spanId, citation.title) : null
  const label = [citation.label, place].filter(Boolean).join(' · ')
  return <li>
    {citation.spanId
      ? <button type="button" className="text-button" title="Show in the trace" onClick={() => openSpan(citation.spanId, { field: citation.recordedField, key: citation.key, quote })}>{label}</button>
      : <span>{label}</span>}
    {value ? <CitedValue text={value}/> : <span className="finding-unquoted">No text quoted</span>}
  </li>
}

function Finding({ finding, href, spanName, openSpan }) {
  const priority = String(finding.priority).toUpperCase()
  const relations = relationLine(finding, spanName)
  return <li className="finding-card">
    <div className="finding-card-head">
      <span className="priority-badge" data-priority={priority}>{PRIORITY_TEXT[priority] || finding.priority}</span>
      <span className="finding-claim">{finding.claimType ? claimLabel(finding.claimType) : finding.category}</span>
    </div>
    {finding.spanId
      ? <button type="button" className="text-button finding-span" onClick={() => openSpan(finding.spanId)}>{spanName(finding.spanId, finding.spanName)}</button>
      : !finding.claimType && <p className="finding-span">{finding.title}</p>}
    <Clamp className="finding-explanation">{finding.explanation}</Clamp>
    {relations && <p className="finding-relations">{relations}</p>}
    {finding.citations.length > 0 && <>
      <h4>Evidence</h4>
      <ul className="finding-evidence" aria-label="Evidence">{finding.citations.map(citation => <EvidenceRow key={citation.id} citation={citation} finding={finding} spanName={spanName} openSpan={openSpan}/>)}</ul>
    </>}
    <a className="finding-view" href={href}>Open evidence view</a>
  </li>
}

// Provider · model · latency · time. A scripted provider says only that no model ran.
function Subline({ attempt }) {
  if (attempt.providerNote) return <p className="investigation-subline">{attempt.providerNote}</p>
  const latency = Number.isFinite(attempt.latencyMs) ? formatSpanDuration(attempt.latencyMs) : null
  return <p className="investigation-subline">{[attempt.provider?.label || attempt.label, latency].filter(Boolean).join(' · ')}{attempt.finishedAt && <> · <Timestamp value={attempt.finishedAt}/></>}</p>
}

// A finished attempt: the verdict, its findings and the collapsed sections.
function Result({ attempt, repository, findingHref, spanName, openSpan }) {
  const headline = verdict(attempt), kind = VERDICT_STATUS[headline.kind]
  const findings = sortFindings(attempt.findings), limits = limitationList(attempt)
  return <>
    <div className="investigation-verdict"><span className="status-label" data-kind={kind}><Icon name={`status-${kind}`}/></span><h2>{headline.text}</h2></div>
    {attempt.state === 'Failed' && <p role="alert">{attempt.error}</p>}
    <Subline attempt={attempt}/>
    {findings.length > 0 && <ul className="finding-cards" aria-label="Findings">{findings.map(finding => <Finding key={finding.id} finding={finding} href={findingHref(attempt, finding)} spanName={spanName} openSpan={openSpan}/>)}</ul>}
    {limits.length > 0 && <Section title={`What it couldn't check (${limits.length})`}><ul>{limits.map(text => <li key={text}>{text}</li>)}</ul></Section>}
    {attempt.state === 'Completed' && attempt.rejected && <Section title={`Verification: ${rejectedLine(attempt.rejected.length)}`}>
      {attempt.rejected.length + attempt.adjusted.length > 0 && <ul>
        {attempt.rejected.map((entry, i) => <li key={`r${i}`}>Claim {entry.claim} rejected: {rejectionLabel(entry.code)}</li>)}
        {attempt.adjusted.map((entry, i) => <li key={`a${i}`}>Claim {entry.claim} kept: {adjustmentLabel(entry.code)}</li>)}
      </ul>}
      <p>{attempt.groundingNote}</p>
    </Section>}
    {attempt.hasSteps && typeof repository.readSteps === 'function' && <Section title={`How it investigated · ${effortLine(attempt.effort)}`}>
      {attempt.effort.forcedReason && <p>{FORCED_LABELS[attempt.effort.forcedReason] || 'It was asked to submit what it had.'}</p>}
      <Steps repository={repository} attemptId={attempt.id} spanName={spanName}/>
    </Section>}
  </>
}

// What the panel says about the investigation, by its state.
function Body({ investigation, repository, findingHref, spanName, openSpan }) {
  const { data, attempt, busy, error, reread, connected, provider, working, since, stalled, limitMinutes, checkAgain, investigate } = investigation
  if (working) return <div className="investigation-progress">
    <h2 role="status">Investigating…</h2>
    <div className="investigation-bar" aria-hidden="true"/>
    <p className="investigation-subline"><Elapsed since={since}/>{provider ? ` · ${provider.label}` : ''}</p>
  </div>
  if (stalled) return <div role="alert"><p>The investigation is still running after {limitMinutes} minutes. This page stopped checking.</p><button type="button" className="button small" onClick={checkAgain}>Check again</button></div>
  if (busy) return <p role="status">Loading investigation…</p>
  if (error) return <div role="alert"><p>{error}</p><button type="button" className="button small" onClick={reread}>Retry investigation read</button></div>
  if (attempt && ['Completed', 'Failed'].includes(data.state)) return <Result key={attempt.id} attempt={attempt} repository={repository} findingHref={findingHref} spanName={spanName} openSpan={openSpan}/>
  return <>
    <h2>{data?.state === 'Not requested' ? 'Not investigated yet' : `Investigation ${String(data?.state || 'unavailable').toLowerCase()}`}</h2>
    {connected ? <button type="button" className="button small" onClick={investigate}>Investigate</button> : <p className="investigation-subline">Requesting an investigation is not connected here.</p>}
  </>
}

// The right-hand Investigation panel of a trace. `openSpan(id, cite)` selects a span in the tree and
// opens the inspector; `cite` ({ field, key, quote }) also shows and highlights the cited place.
// `focusKey` changes whenever the panel is opened on purpose, which moves focus into it.
export default function InvestigationPanel({ investigation, repository, projectId, runId, search, labels, openSpan, close, hidden = false, focusKey = 0 }) {
  const { data, working, stalled, busy, connected, investigate, requestError } = investigation
  const panel = useRef(null)
  useEffect(() => { if (focusKey) panel.current?.focus({ preventScroll: true }) }, [focusKey])
  const spanName = (id, fallback) => labels?.get(id) || fallback || `span ${id}`
  const findingHref = (attempt, finding) => evidenceHref(projectId, runId, evidenceQuery(search, { Attempt: attempt.id, Finding: finding.id, A: '', B: '', Focus: '' }))
  const rerun = connected && !working && !stalled && !busy && { Completed: 'Run again', Failed: 'Retry' }[data?.state]
  const earlier = (data?.attempts || []).slice(1).filter(previous => previous.state === 'Completed' && previous.findings.length > 0)
  return <section id="investigation-panel" className="investigation-panel" role="region" aria-label="Investigation" tabIndex="-1" ref={panel} hidden={hidden}>
    <header className="investigation-panel-head">
      <span className="investigation-panel-title">Investigation</span>
      {rerun && <button type="button" className="button small" onClick={investigate}>{rerun}</button>}
      <button type="button" className="trace-icon-button" aria-label="Close investigation" title="Close (Esc)" onClick={close}><Icon name="close"/></button>
    </header>
    <div className="investigation-panel-body">
      {requestError && <p className="investigation-alert" role="alert">{requestError}</p>}
      <Body investigation={investigation} repository={repository} findingHref={findingHref} spanName={spanName} openSpan={openSpan}/>
      {!working && earlier.map(previous => <p key={previous.id}><a href={findingHref(previous, previous.findings[0])} aria-label={`View earlier findings · ${previous.label}`}>Earlier results · {previous.label} · {previous.findings.length} finding{previous.findings.length === 1 ? '' : 's'}</a></p>)}
    </div>
  </section>
}
