import { useEffect, useId, useRef, useState } from 'react'
import Icon from '../../components/Icon.jsx'
import Timestamp from '../../components/Timestamp.jsx'
import { formatSpanDuration } from '../../app/format.js'
import { FORCED_LABELS, adjustmentLabel, rejectionLabel, stepLabel } from './investigationLabels.js'
import { effortLine, findingKind, findingSummary, headlineCounts, headlineText, limitationList, rejectedLine, sortFindings, verdict } from './investigationModel.js'
import './investigation.css'

// Verdict kind -> StatusLabel's icon and colour.
const VERDICT_STATUS = { clear: 'ok', failures: 'error', failed: 'error', findings: 'warning', unsure: 'unknown' }

// Whole seconds since `since` (ms); counted from now when the start is not known.
function Elapsed({ since }) {
  const [mounted] = useState(() => Date.now())
  const [now, setNow] = useState(mounted)
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer) }, [])
  return <span className="tabular">{Math.max(0, Math.floor((now - (since ?? mounted)) / 1000))} s</span>
}

// One line that opens what is under it. The content is rendered, and so read, only while it is open.
function Expander({ title, className, children }) {
  const [open, setOpen] = useState(false), id = useId()
  return <div className="investigation-expander">
    <button type="button" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}><Icon name="chevron"/>{title}</button>
    {open && <div id={id} className={className}>{children}</div>}
  </div>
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

// An icon and one plain sentence, with a little more under it.
function Summary({ level = 2, kind, text, detail, more, note }) {
  const [open, setOpen] = useState(false)
  const Heading = `h${level}`, status = VERDICT_STATUS[kind]
  const under = open ? more : detail
  return <div className="finding-summary">
    <span className="status-label" data-kind={status}><Icon name={`status-${status}`}/></span>
    <div>
      <Heading>{text}</Heading>
      {note && <p>{note}</p>}
      {under && <p>{under}</p>}
      {more && <button type="button" className="finding-more" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Show less' : 'Show more'}</button>}
    </div>
  </div>
}

const PROOF_ROWS = 3, VALUE_CHARS = 120
const cut = text => { const characters = [...text]; return characters.length > VALUE_CHARS ? characters.slice(0, VALUE_CHARS).join('') + '…' : text }

// A field and what it says; the whole row opens that place in the trace.
function ProofRow({ citation, finding, spanName, openSpan }) {
  const quote = citation.text ?? citation.quote
  const value = quote || citation.value
  // The row names its span only when it is not the one the finding is about.
  const place = !citation.spanId ? citation.title : citation.spanId !== finding.spanId ? spanName(citation.spanId, citation.title) : null
  const content = <>
    <span className="finding-field">{citation.label}</span>
    <span className="finding-value">
      {value ? <span className="mono">{cut(value)}</span> : <span className="finding-muted">No text quoted</span>}
      {place && <span className="finding-muted finding-place">in {place}</span>}
    </span>
  </>
  if (!citation.spanId) return <li><div className="finding-row">{content}</div></li>
  return <li><button type="button" className="finding-row" title="Show in the trace" onClick={() => openSpan(citation.spanId, { field: citation.recordedField, key: citation.key, eventIndex: citation.eventIndex, quote })}>{content}<Icon name="arrow"/></button></li>
}

// What happened, where, and the recorded values that show it.
function Finding({ finding, kind, level, spanName, openSpan }) {
  const [all, setAll] = useState(false)
  const Title = `h${level + 1}`, { citations } = finding
  const shown = all ? citations : citations.slice(0, PROOF_ROWS)
  return <div className="finding">
    <Summary level={level} kind={kind} {...findingSummary(finding)}/>
    {finding.spanId && <div className="finding-block">
      <Title>Where</Title>
      <button type="button" className="finding-row" title="Show in the trace" onClick={() => openSpan(finding.spanId)}><span className="finding-value">{spanName(finding.spanId, finding.spanName)}</span><Icon name="arrow"/></button>
    </div>}
    {citations.length > 0 && <div className="finding-block">
      <Title>Proof</Title>
      <ul aria-label="Proof">{shown.map(citation => <ProofRow key={citation.id} citation={citation} finding={finding} spanName={spanName} openSpan={openSpan}/>)}</ul>
      {citations.length > PROOF_ROWS && <button type="button" className="finding-more" aria-expanded={all} onClick={() => setAll(!all)}>{all ? 'Show fewer' : `+ ${citations.length - PROOF_ROWS} more`}</button>}
    </div>}
  </div>
}

// Provider, model, latency and time; then how the answer was reached and what it does not cover.
function Details({ attempt, repository, spanName }) {
  const limits = limitationList(attempt)
  const latency = Number.isFinite(attempt.latencyMs) ? formatSpanDuration(attempt.latencyMs) : null
  return <>
    <p className="investigation-subline">{[attempt.provider?.label || attempt.label, latency].filter(Boolean).join(' · ')}{attempt.finishedAt && <> · <Timestamp value={attempt.finishedAt}/></>}</p>
    {attempt.hasSteps && typeof repository.readSteps === 'function' && <section>
      <h3>How it investigated · {effortLine(attempt.effort)}</h3>
      {attempt.effort.forcedReason && <p>{FORCED_LABELS[attempt.effort.forcedReason] || 'It was asked to submit what it had.'}</p>}
      <Steps repository={repository} attemptId={attempt.id} spanName={spanName}/>
    </section>}
    {limits.length > 0 && <section><h3>What it couldn't check</h3><ul>{limits.map(text => <li key={text}>{text}</li>)}</ul></section>}
    {attempt.state === 'Completed' && attempt.rejected && <section>
      <h3>Verification · {rejectedLine(attempt.rejected.length)}</h3>
      {attempt.rejected.length + attempt.adjusted.length > 0 && <ul>
        {attempt.rejected.map((entry, i) => <li key={`r${i}`}>Claim {entry.claim} rejected: {rejectionLabel(entry.code)}</li>)}
        {attempt.adjusted.map((entry, i) => <li key={`a${i}`}>Claim {entry.claim} kept: {adjustmentLabel(entry.code)}</li>)}
      </ul>}
      {attempt.trimmed && <p>{adjustmentLabel('trimmed_text')}.</p>}
      <p>{attempt.groundingNote}</p>
    </section>}
  </>
}

// A finished attempt: the verdict with the most important finding, the other findings and the details.
function Result({ attempt, tree, repository, spanName, openSpan, retry }) {
  const headline = verdict(attempt)
  const [top, ...others] = sortFindings(attempt.findings)
  const failed = attempt.state === 'Failed'
  const counts = failed ? null : headlineText(headlineCounts(attempt.findings, tree))
  return <>
    {counts && <p className="investigation-counts" data-testid="investigation-counts">{counts}</p>}
    {failed ? <div className="investigation-failed"><div role="alert"><Summary {...headline}/></div>{retry && <button type="button" className="button small" onClick={retry}>Retry</button>}</div>
      : top ? <Finding finding={top} kind={headline.kind} level={2} spanName={spanName} openSpan={openSpan}/>
        // A scripted provider looked at nothing: the sentence alone would blame the recorded data.
        : <Summary {...headline} note={attempt.providerNote}/>}
    {!failed && others.length > 0 && <Expander title={`+ ${others.length} related ${others.length === 1 ? 'finding' : 'findings'}`} className="related-findings">
      {others.map(finding => <Finding key={finding.id} finding={finding} kind={findingKind(finding)} level={3} spanName={spanName} openSpan={openSpan}/>)}
    </Expander>}
    <Expander title="Details" className="investigation-details"><Details attempt={attempt} repository={repository} spanName={spanName}/></Expander>
  </>
}

// What the panel says about the investigation, by its state.
function Body({ investigation, tree, repository, spanName, openSpan }) {
  const { data, attempt, busy, error, reread, connected, provider, working, since, stalled, limitMinutes, checkAgain, investigate } = investigation
  if (working) return <div className="investigation-progress">
    <h2 role="status">Investigating…</h2>
    <div className="investigation-bar" aria-hidden="true"/>
    <p className="investigation-subline"><Elapsed since={since}/>{provider ? ` · ${provider.label}` : ''}</p>
  </div>
  if (stalled) return <div role="alert"><p>The investigation is still running after {limitMinutes} minutes. This page stopped checking.</p><button type="button" className="button small" onClick={checkAgain}>Check again</button></div>
  if (busy) return <p role="status">Loading investigation…</p>
  if (error) return <div role="alert"><p>{error}</p><button type="button" className="button small" onClick={reread}>Retry investigation read</button></div>
  if (attempt && ['Completed', 'Failed'].includes(data.state)) return <Result key={attempt.id} attempt={attempt} tree={tree} repository={repository} spanName={spanName} openSpan={openSpan} retry={connected ? investigate : null}/>
  return <>
    <h2>{data?.state === 'Not requested' ? 'Not investigated yet' : `Investigation ${String(data?.state || 'unavailable').toLowerCase()}`}</h2>
    {connected ? <button type="button" className="button small" onClick={investigate}>Investigate</button> : <p className="investigation-subline">Requesting an investigation is not connected here.</p>}
  </>
}

// The right-hand Investigation panel of a trace. `openSpan(id, cite)` selects a span in the tree and
// opens the inspector; `cite` ({ field, key, eventIndex, quote }) also shows and highlights the cited place.
// `focusKey` changes whenever the panel is opened on purpose, which moves focus into it.
export default function InvestigationPanel({ investigation, repository, labels, tree, openSpan, close, hidden = false, focusKey = 0, idPrefix = '' }) {
  const { data, working, stalled, busy, connected, investigate, requestError } = investigation
  const panel = useRef(null)
  useEffect(() => { if (focusKey) panel.current?.focus({ preventScroll: true }) }, [focusKey])
  const spanName = (id, fallback) => labels?.get(id) || fallback || `span ${id}`
  const rerun = connected && !working && !stalled && !busy && data?.state === 'Completed'
  return <section id={`${idPrefix}investigation-panel`} className="investigation-panel" role="region" aria-label="Investigation" tabIndex="-1" ref={panel} hidden={hidden}>
    <header className="investigation-panel-head">
      <span className="investigation-panel-title">Investigation</span>
      {rerun && <button type="button" className="button small" onClick={investigate}>Run again</button>}
      <button type="button" className="trace-icon-button" aria-label="Close investigation" title="Close (Esc)" onClick={close}><Icon name="close"/></button>
    </header>
    <div className="investigation-panel-body">
      {requestError && <p className="investigation-alert" role="alert">{requestError}</p>}
      <Body investigation={investigation} tree={tree} repository={repository} spanName={spanName} openSpan={openSpan}/>
    </div>
  </section>
}
