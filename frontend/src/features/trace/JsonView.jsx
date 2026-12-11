import { useState } from 'react'
import Icon from '../../components/Icon.jsx'
import Marked from './Marked.jsx'
import { findQuote } from './quote.js'

// A small collapsible JSON viewer. Objects and arrays fold; arrays over 10 items
// and strings over 400 characters start shortened with "Show more". Values are
// rendered as text only, never as HTML. `quote` is highlighted in the values that hold it.
export const ARRAY_PREVIEW = 10
export const STRING_PREVIEW = 400
// Nodes deeper than this start folded.
const OPEN_DEPTH = 3

export function StringValue({ value, quoted = true, quote }) {
  const [full, setFull] = useState(false)
  const long = value.length > STRING_PREVIEW
  const cut = long && !full && !findQuote(value, quote)
  const text = cut ? value.slice(0, STRING_PREVIEW) : value
  // Quotes come from CSS, so the element's text is exactly the value.
  return <><span className={quoted ? 'json-string quoted' : 'json-string'}><Marked text={text} quote={quote}/>{cut && '…'}</span>{long && <button type="button" className="json-more" onClick={() => setFull(!full)}>{full ? 'Show less' : `Show more (${(value.length - STRING_PREVIEW).toLocaleString('en')} characters)`}</button>}</>
}

function Scalar({ value, quote }) {
  if (typeof value === 'string') return <StringValue value={value} quote={quote}/>
  if (typeof value === 'number') return <span className="json-number"><Marked text={String(value)} quote={quote}/></span>
  if (typeof value === 'boolean') return <span className="json-boolean">{String(value)}</span>
  if (value === null) return <span className="json-null">null</span>
  return <span className="json-null">{JSON.stringify(value) ?? 'Not recorded'}</span>
}

function Node({ name, value, depth, last, quote }) {
  const branch = value !== null && typeof value === 'object'
  const isArray = Array.isArray(value)
  const entries = branch ? (isArray ? value.map((item, index) => [index, item]) : Object.entries(value).filter(([, item]) => item !== undefined)) : []
  const [open, setOpen] = useState(depth < OPEN_DEPTH)
  const [all, setAll] = useState(false)
  const key = name === undefined ? null : <><span className="json-key">{typeof name === 'number' ? name : `"${name}"`}</span><span className="json-punct">: </span></>
  const comma = last ? null : <span className="json-punct">,</span>
  if (!branch || !entries.length) return <div className="json-line" style={{ '--json-depth': depth }}>{key}{branch ? <span className="json-punct">{isArray ? '[]' : '{}'}</span> : <Scalar value={value} quote={quote}/>}{comma}</div>
  const [start, end] = isArray ? ['[', ']'] : ['{', '}']
  const summary = isArray ? `${entries.length} ${entries.length === 1 ? 'item' : 'items'}` : `${entries.length} ${entries.length === 1 ? 'key' : 'keys'}`
  const shown = isArray && !all && entries.length > ARRAY_PREVIEW ? entries.slice(0, ARRAY_PREVIEW) : entries
  const label = name === undefined ? 'value' : String(name)
  return <div className="json-node">
    <div className="json-line" style={{ '--json-depth': depth }}>
      <button type="button" className="json-toggle" aria-expanded={open} aria-label={`${open ? 'Collapse' : 'Expand'} ${label}`} onClick={() => setOpen(!open)}><Icon name="chevron"/></button>
      {key}<span className="json-punct">{start}</span>{!open && <><span className="json-summary">{summary}</span><span className="json-punct">{end}</span>{comma}</>}
    </div>
    {open && <>
      {shown.map(([childName, child], position) => <Node key={childName} name={childName} value={child} depth={depth + 1} last={position === entries.length - 1} quote={quote}/>)}
      {shown.length < entries.length && <div className="json-line" style={{ '--json-depth': depth + 1 }}><button type="button" className="json-more" onClick={() => setAll(true)}>Show {entries.length - shown.length} more {entries.length - shown.length === 1 ? 'item' : 'items'}</button></div>}
      <div className="json-line" style={{ '--json-depth': depth }}><span className="json-punct">{end}</span>{comma}</div>
    </>}
  </div>
}

// A top-level string is shown as text (no quotes), still shortened when long.
export default function JsonView({ value, quote }) {
  return <div className="json-view" role="group" aria-label="JSON value">
    {typeof value === 'string' ? <div className="json-text"><StringValue value={value} quoted={false} quote={quote}/></div> : <Node value={value} depth={0} last quote={quote}/>}
  </div>
}
