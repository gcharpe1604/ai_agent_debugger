import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import Icon from '../../components/Icon.jsx'
import StatusLabel from '../../components/StatusLabel.jsx'
import { useSpanRead } from './useTraceRead.js'
import { durationText, statusText, typeLabel, operationLabel } from './treeModel.js'
import { exactDuration } from '../../app/format.js'
import Timestamp from '../../components/Timestamp.jsx'
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui/Popover.jsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../../components/ui/Tabs.jsx'
import { flagLabels } from '../../data/durableRepository.js'
import Marked from './Marked.jsx'
import Payload from './Payload.jsx'
import JsonView from './JsonView.jsx'
import { captureLabels, hasCapturedValue } from './capture.js'
import { breadcrumb, inspectorTabs, spanErrorCount } from './inspectorModel.js'
import { CITE_MS } from './quote.js'

// Internal tab keys stay stable (URL/cache state); labels follow developer vocabulary.
const tabLabels = { Content: 'Input / Output', Attributes: 'Metadata', Events: 'Events', Errors: 'Errors' }
// Readable metadata, in display order. Everything else stays in the raw table.
const metadataFields = [
  ['debugger.execution.mode', 'Execution mode'],
  ['debugger.step', 'Step'],
  ['debugger.attempt', 'Attempt'],
  ['debugger.model.name', 'Model'],
  ['debugger.model.provider', 'Provider'],
  ['debugger.result.status', 'Result status'],
  ['http.response.status_code', 'HTTP status'],
  ['resource.service.name', 'Service'],
]

// What marks the place of a cited field (`data-cited`), and the quote to highlight in it. When the quote is
// not in the displayed text, or there is none, the whole marked place is highlighted.
const cited = (cite, field) => cite?.field === field || undefined
const quoteIn = (cite, field) => cite?.field === field ? cite.quote : undefined

// The recorded status message and error type, where there is one.
function ErrorFacts({ data, cite, always = false }) {
  return <>
    {(data.statusDescription || (always && data.statusDescription !== undefined)) && <div><dt>Status description</dt><dd data-cited={cited(cite, 'status_description')}>{data.statusDescription ? <span><Marked text={data.statusDescription} quote={quoteIn(cite, 'status_description')}/></span> : <span className="secondary">Not recorded</span>}</dd></div>}
    {data.recordedErrorType && <div><dt>Error type</dt><dd data-cited={cited(cite, 'error_type')}>{data.recordedErrorType}</dd></div>}
  </>
}

function SpanMetadata({ span, data, ui, patch, copy, cite }) {
  const attributes = data.attributes || {}
  const retryOf = data.retryOfId ?? data.retryOf?.id
  const idRow = (label, value, field) => value ? <div><dt>{label}</dt><dd data-cited={field && cited(cite, field)}><code>{value}</code><button className="trace-icon-button" aria-label={`Copy ${label.toLowerCase()}`} title={`Copy ${label.toLowerCase()}`} onClick={() => copy(value)}><Icon name="copy"/></button></dd></div> : null
  const started = attributes['otel.start_time_unix_nano'], ended = attributes['otel.end_time_unix_nano']
  const facts = metadataFields.flatMap(([key, label]) => {
    const value = attributes[key]
    return ['string', 'number', 'boolean'].includes(typeof value) && value !== '' ? [[label, String(value), key]] : []
  })
  const raw = Object.entries(attributes).filter(([key, value]) => value !== undefined && (key + ' ' + JSON.stringify(value)).toLowerCase().includes(ui.attributeSearch.toLowerCase()))
  return <div className="inspector-tab-content">
    <dl className="span-metadata">
      <div><dt>Operation</dt><dd data-cited={cited(cite, 'span_name')}>{span.name}</dd></div>
      <div><dt>Type</dt><dd>{typeLabel(span.type)}</dd></div>
      <div><dt>Status</dt><dd data-cited={cited(cite, 'status_code')}>{statusText(span.status)}</dd></div>
      <ErrorFacts data={data} cite={cite}/>
      <div><dt>Duration</dt><dd className="tabular" title={exactDuration(span.duration)}>{durationText(span.duration)}</dd></div>
      {typeof started === 'string' && <div><dt>Started</dt><dd><Timestamp value={started}/></dd></div>}
      {typeof ended === 'string' && <div><dt>Ended</dt><dd><Timestamp value={ended}/></dd></div>}
      {facts.map(([label, value, key]) => <div key={label}><dt>{label}</dt><dd data-cited={key === 'debugger.attempt' ? cited(cite, 'attempt') : undefined}>{value}</dd></div>)}
      {idRow('Span ID', span.id)}
      {idRow('Parent span ID', span.recordedParentId === undefined ? span.parentId : span.recordedParentId)}
      {idRow('Retry of', retryOf, 'retry_of_span_id')}
      {idRow('Trace ID', attributes['otel.trace_id'])}
    </dl>
    <details className="raw-attributes" open={ui.rawAttributes || undefined} onToggle={event => { if (event.currentTarget.open !== !!ui.rawAttributes) patch({ rawAttributes: event.currentTarget.open }) }}>
      <summary>All recorded attributes <span className="secondary">({Object.keys(attributes).length})</span></summary>
      <label className="attribute-search">Filter attributes<input type="search" value={ui.attributeSearch} onChange={event => patch({ attributeSearch: event.target.value })}/></label>
      <table className="span-attributes"><tbody>{raw.map(([key, value]) => <tr key={key}><th scope="row">{key}</th><td data-cited={cite?.key === key ? cited(cite, 'attribute') : undefined}><code><Marked text={typeof value === 'string' ? value : JSON.stringify(value)} quote={cite?.key === key ? quoteIn(cite, 'attribute') : undefined}/></code></td></tr>)}</tbody></table>
      {!raw.length && <p>No matching captured attributes.</p>}
    </details>
  </div>
}
const summaryFields = [
  ['debugger.result.status', 'Result status'],
  ['http.response.status_code', 'HTTP status'],
  ['debugger.model.name', 'Model'],
  ['debugger.model.provider', 'Provider'],
]

function SpanContent({ data, span, ui, patch, jump, cite }) {
  const isTool = span.type === 'tool'
  const payloads = [
    { slot: 'input', label: isTool ? 'Arguments' : 'Input', value: data.input, capture: data.inputCapture },
    { slot: 'output', label: isTool ? 'Result' : 'Output', value: data.output, capture: data.outputCapture },
  ]
  const disabled = payloads.every(({ capture }) => capture?.state === 'disabled')
  const disabledReasons = disabled ? [...new Set(payloads.map(({ capture }) => capture.reason).filter(Boolean))] : []
  const capturedFacts = summaryFields.flatMap(([field, label]) => {
    const value = data.attributes?.[field]
    return typeof value === 'number' || (typeof value === 'string' && value.length > 0) ? [[label, value]] : []
  })
  const retries = data.retries || []

  const versions = data.versions?.length > 1 ? data.versions : []
  const structure = (data.flags || []).filter(flag => flag !== 'conflict' && flagLabels[flag])

  return <>
    {versions.length > 0 && <div className="inspector-structure" role="note" aria-label="Conflicting versions">
      <Icon name="error"/>
      <div>
        <strong>{versions.length} conflicting versions received</strong>
        <p>The same span ID arrived with different content. Version 1 is shown below; none is treated as the correct one.</p>
        <ol>{versions.map(version => <li key={version.contentHash}><code title={version.contentHash}>{version.contentHash.slice(0, 12)}</code> · {version.name} · {statusText(version.status)} · received <Timestamp value={version.receivedAt} fallback="time not recorded"/></li>)}</ol>
      </div>
    </div>}
    {structure.length > 0 && <div className="inspector-structure" role="note" aria-label="Structure flags"><Icon name="error"/><div><strong>{structure.map(flag => flagLabels[flag]).join(' · ')}</strong><p>{data.flags.includes('missing_parent') ? <>Recorded parent <code>{data.recordedParentId}</code> is not in this trace, so the span is shown at the top level. </> : null}{data.flags.includes('cycle') ? 'This span is part of a parent cycle. The cycle was cut at one span so the trace can be shown.' : null}</p></div></div>}
    {(data.error || data.errorType || data.status === 'ERROR') && <div className="inspector-error"><Icon name="error"/><div><strong>{data.errorType || 'Recorded error'}</strong><p>{data.error || 'Exception message unavailable.'}</p></div></div>}
    {(data.retryOf || retries.length > 0) && <div className="retry-navigation">
      <Icon name="retry"/>
      <div>
        {data.retryOf && <button className="text-button" onClick={() => jump(data.retryOf.id)}>Recorded previous → {operationLabel(data.retryOf)} · {statusText(data.retryOf.status)}</button>}
        {retries.map(target => <button className="text-button" key={target.id} onClick={() => jump(target.id)} aria-label={`Open recorded retry ${operationLabel(target)}`}>Recorded retry → {operationLabel(target)} · {statusText(target.status)}</button>)}
      </div>
    </div>}
    {capturedFacts.length > 0 && <dl className="span-summary-facts">{capturedFacts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
    {disabled ? <div className="payload-disabled">
      <strong>Input and output not captured</strong>
      {disabledReasons.map(reason => <p key={reason}>{reason}</p>)}
      <p>Name, type, status and timing are recorded; see Metadata.{data.source === 'durable' ? '' : ' Input/output capture with redaction is planned for durable ingestion.'}</p>
    </div> : <div className="payload-layout">{payloads.map(payload => <Payload key={payload.slot} {...payload} quote={quoteIn(cite, `${payload.slot}_payload`)} cited={cited(cite, `${payload.slot}_payload`)} format={ui.formats?.[payload.slot] || 'Readable'} onFormat={format => patch({ formats: { ...ui.formats, [payload.slot]: format } })}/>)}</div>}
  </>
}

// Errors tab: recorded fields only. The stored error payload ({type, message}) with
// its capture state, the status and its description, and any recorded exception
// events. Nothing is assembled or filled in here.
function SpanErrors({ data, span, ui, patch, cite }) {
  const status = data.status ?? span.status
  const exceptions = (data.events || []).filter(event => event.name === 'exception')
  const readable = hasCapturedValue(data.errorPayload, data.errorCapture)
  return <div className="inspector-tab-content span-errors">
    <dl className="span-metadata">
      <div><dt>Status</dt><dd data-cited={cited(cite, 'status_code')}>{statusText(status)}</dd></div>
      <ErrorFacts data={data} cite={cite} always/>
    </dl>
    {readable
      ? <Payload label="Error payload" slot="error" quote={quoteIn(cite, 'error_payload')} cited={cited(cite, 'error_payload')} value={data.errorPayload} capture={data.errorCapture} format={ui.formats?.error || 'Readable'} onFormat={format => patch({ formats: { ...ui.formats, error: format } })}/>
      : <section className="payload-section" data-payload="error" data-cited={cited(cite, 'error_payload')} aria-label="Error payload">
        <div className="payload-heading"><h3>Error payload</h3>{data.errorCapture?.state && <span className="payload-state" data-state={data.errorCapture.state}>{captureLabels[data.errorCapture.state] || 'Capture state unknown'}</span>}</div>
        <p className="payload-unavailable">No error payload recorded.</p>
        {data.errorCapture?.reason && <p className="capture-reason">{data.errorCapture.reason}</p>}
      </section>}
    {exceptions.map((event, index) => <section className="recorded-event" key={index} aria-label="Exception event">
      <h3>Exception event</h3>
      <JsonView value={event.attributes || {}}/>
    </section>)}
  </div>
}

function SpanDetails({ span, data, copy }) {
  const inferredEnd = !Object.hasOwn(span, 'end')
  const end = inferredEnd && Number.isFinite(span.start) && Number.isFinite(span.duration) && span.duration >= 0 ? span.start + span.duration : span.end
  const startTime = data?.attributes?.['otel.start_time_unix_nano']
  const endTime = data?.attributes?.['otel.end_time_unix_nano']
  return <Popover>
    <PopoverTrigger><button type="button" className="trace-icon-button" aria-label="Details" title="Span identifiers and timing"><Icon name="info"/></button></PopoverTrigger>
    <PopoverContent className="trace-popover identity-details" align="end">
      <dl>
        <dt>Operation</dt><dd>{span.name}</dd>
        <dt>Span ID</dt><dd><code>{span.id}</code><button className="trace-icon-button" aria-label="Copy span ID" onClick={() => copy(span.id)}><Icon name="copy"/></button></dd>
        <dt>Recorded parent</dt><dd><code>{(span.recordedParentId === undefined ? span.parentId : span.recordedParentId) ?? 'Root'}</code>{span.parentId && <button className="trace-icon-button" aria-label="Copy parent span ID" onClick={() => copy(span.parentId)}><Icon name="copy"/></button>}</dd>
        <dt>Raw status</dt><dd><code>{span.status ?? 'Not recorded'}</code></dd>
        <dt>Start offset</dt><dd>{exactDuration(span.start)}</dd>
        <dt>End offset</dt><dd>{exactDuration(end)}{inferredEnd && Number.isFinite(end) && <span className="secondary"> · start + captured duration</span>}</dd>
        <dt>Captured duration (ms)</dt><dd>{span.duration == null ? 'Not recorded' : String(span.duration)}</dd>
        {typeof startTime === 'string' && <><dt>Start (Unix ns)</dt><dd><code>{startTime}</code></dd></>}
        {typeof endTime === 'string' && <><dt>End (Unix ns)</dt><dd><code>{endTime}</code></dd></>}
      </dl>
    </PopoverContent>
  </Popover>
}

export default function SpanInspector({ repository, projectId, runId, span, path = [], ui, patch, dispatch, backLabel, close, jump, inspectorRef, idPrefix = '' }) {
  const { data, busy, error, retry } = useSpanRead(repository, projectId, runId, span.id)
  const body = useRef(null)
  // What an investigation finding cites on this span, for a few seconds: { field, key, eventIndex, quote }.
  const cite = ui.cite?.spanId === span.id ? ui.cite : null
  const [copyNotice, setCopyNotice] = useState('')
  const errors = spanErrorCount(span, data)
  const tabs = inspectorTabs(errors)
  const tab = tabs.includes(ui.tab) ? ui.tab : 'Content'
  const readingKey = `${span.id}:${tab}`
  const readingPosition = ui.reading[readingKey] || 0
  const startTime = data?.attributes?.['otel.start_time_unix_nano']
  useLayoutEffect(() => { if (body.current && data) body.current.scrollTop = readingPosition }, [span.id, tab, data, readingPosition])
  // Scrolls the cited place to the middle of the panel, and drops the highlight after a while.
  useEffect(() => {
    if (!cite || busy) return
    const panel = body.current
    const place = panel?.querySelector('.cited-quote') || panel?.querySelector('[data-cited]')
    if (place) {
      const at = place.getBoundingClientRect()
      panel.scrollTop += at.top - panel.getBoundingClientRect().top - Math.max(8, (panel.clientHeight - at.height) / 2)
    }
    const timer = setTimeout(() => patch({ cite: null }), CITE_MS)
    return () => clearTimeout(timer)
  }, [cite, busy, patch])
  async function copy(value) {
    try { await navigator.clipboard.writeText(value); setCopyNotice('Span identifier copied') }
    catch { setCopyNotice(`Copy unavailable. Identifier: ${value}`) }
  }
  function content() {
    if (busy) return <p className="inspector-read-state" role="status">Loading selected span details…</p>
    if (error) return <div className="inspector-read-state" role="alert"><p>{error}</p><button className="button" onClick={retry}>Retry span read</button></div>
    if (!data) return null
    if (tab === 'Content') return <SpanContent data={data} span={span} ui={ui} patch={patch} jump={jump} cite={cite}/>
    if (tab === 'Attributes') return <SpanMetadata span={span} data={data} ui={ui} patch={patch} copy={copy} cite={cite}/>
    if (tab === 'Events') return <div className="inspector-tab-content">{data.events === undefined ? <p>Events unavailable in this capture.</p> : !data.events.length ? <p>No recorded events.</p> : data.events.map((event, index) => { const eventCite = cite?.eventIndex === index ? cite : null; return <section className="recorded-event" key={index} data-cited={cited(eventCite, 'event')}><h3><Marked text={event.name} quote={quoteIn(eventCite, 'event')}/></h3><p className="secondary">{Number.isFinite(event.atMs) ? `Recorded offset ${durationText(event.atMs)}` : 'Time not recorded'}</p><JsonView value={event.attributes || {}} quote={quoteIn(eventCite, 'event')}/></section> })}</div>
    return <SpanErrors data={data} span={span} ui={ui} patch={patch} cite={cite}/>
  }
  return <section id={`${idPrefix}span-inspector`} className="span-inspector" role="region" aria-label="Span inspector" aria-describedby={`${idPrefix}span-title`} tabIndex="-1" ref={inspectorRef}>
    {backLabel && <button className="inspector-back" onClick={close}><Icon name="back"/>{backLabel}</button>}
    <header className="inspector-header">
      <div className="inspector-identity">
        {path.length > 0 && <nav className="inspector-path" aria-label="Span ancestry"><ol>{breadcrumb(path).map((item, position) => <li key={item.span?.id ?? `hidden-${position}`}>{item.span ? <button type="button" className="text-button" onClick={() => jump(item.span.id)} title={`${item.span.name} · ${item.span.id}`}>{operationLabel(item.span)}</button> : <span title={`${item.hidden} more ${item.hidden === 1 ? 'ancestor' : 'ancestors'}`}>…</span>}</li>)}</ol></nav>}
        <div className="inspector-operation" data-type={span.type}><Icon name={span.type}/><h2 id={`${idPrefix}span-title`} title={span.name}>{operationLabel(span)}</h2></div>
        <div className="inspector-meta">
          <StatusLabel state={span.status}>{statusText(span.status)}</StatusLabel>
          <span className="inspector-fact tabular" title={exactDuration(span.duration)}><Icon name="timer"/>{durationText(span.duration)}</span>
          {typeof startTime === 'string' && <span className="inspector-fact"><Icon name="calendar"/><Timestamp value={startTime}/></span>}
          <span className="inspector-fact">{typeLabel(span.type)}</span>
        </div>
      </div>
      <div className="inspector-actions">
        <SpanDetails span={span} data={data} copy={copy}/>
        <button className="trace-icon-button" aria-label="Close span inspector" title="Close inspector (Esc)" onClick={close}><Icon name="close"/></button>
      </div>
    </header>
    <Tabs className="inspector-tabs-root" value={tab} onValueChange={next => patch({ tab: next })}>
      <TabsList className="inspector-tabs" aria-label="Span detail sections">{tabs.map(key => <TabsTrigger key={key} value={key}>{tabLabels[key]}{key === 'Errors' && <span className="tab-count">{errors}</span>}</TabsTrigger>)}</TabsList>
      {/* One panel element for every tab, so the reading position logic keeps one scroll container. */}
      <TabsContent value={tab} className="inspector-body" aria-busy={busy} ref={body} onScroll={event => dispatch({ type: 'read-position', key: readingKey, top: event.currentTarget.scrollTop })}>{content()}</TabsContent>
    </Tabs>
    <span className="sr-only" aria-live="polite">{copyNotice}</span>
  </section>
}
