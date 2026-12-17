import { useLayoutEffect, useMemo } from 'react'
import Icon from '../../components/Icon.jsx'
import { useElementSize } from './useElementSize.js'
import { ROW_HEIGHT, treeGuides, windowRows, restoreAnchor, statusText, durationText, typeLabel, types, childLabel, recordedAttempt } from './treeModel.js'
import TimelineTrack from './TimelineTrack.jsx'
import { intervalLabel, timeLabel } from './timelineModel.js'
import { exactDuration } from '../../app/format.js'
import DurationBar from './Waterfall.jsx'
import { flagLabels } from '../../data/durableRepository.js'

// Connector lines from treeGuides: a 1 px vertical line per open ancestor
// column, this row's rounded elbow (├ or └) from its parent's dot into its own
// status dot, and a stub from its dot down to its children. A row with a
// chevron shortens the elbow while the chevron shows (on hover or keyboard
// focus, or always when collapsed). `capped` rows draw no stub: their
// children are past the drawn depth.
export function TreeGuides({ row, branch = false, capped = false }) {
  const { lines, elbow, stub } = treeGuides(row)
  if (!elbow && !stub) return null
  return <span className="tree-guides" aria-hidden="true">
    {lines.map(column => <span key={column} className="tree-line" style={{ '--guide-column': column }}/>)}
    {elbow?.kind === 'tee' && <span className="tree-line" style={{ '--guide-column': elbow.column }}/>}
    {elbow && <span className="tree-elbow" data-kind={elbow.kind} data-branch={branch || undefined} data-collapsed={(branch && !row.expanded) || undefined} style={{ '--guide-column': elbow.column }}/>}
    {stub && !capped && <span className="tree-stub" style={{ '--guide-column': row.depth }}/>}
  </span>
}

export default function ExecutionTree({ index, rows, ui, treeRef, select, patch, toggle, filtered, columns = ['name', 'start', 'type', 'duration'], pathIds = new Set(), timing, timeWindow, receivedOnly, badges = new Map(), idPrefix = '' }) {
  const timeline = ui.view === 'timeline'
  const size = useElementSize(treeRef)
  const active = rows.some(row => row.id === ui.active && row.span) ? ui.active : rows.find(row => row.span)?.id
  const max = Math.max(0, rows.length * ROW_HEIGHT - size.height)
  const top = Math.min(max, ui.anchor ? restoreAnchor(rows, ui.anchor, index) : ui.scrollTop)
  const rendered = useMemo(() => windowRows(rows, top, size.height, active), [rows, top, size.height, active])
  const canExpand = row => row?.hasChildren && (!receivedOnly || row.childLoaded > 0)
  const badgeText = id => `${{ HIGH: 'High', MEDIUM: 'Medium', LOW: 'Low' }[badges.get(id)]} priority finding`
  const inlineType = timeline || !columns.includes('type')
  useLayoutEffect(() => { if (treeRef.current && Math.abs(treeRef.current.scrollTop - top) > 0.5) treeRef.current.scrollTop = top }, [treeRef, top])
  function move(id) {
    const position = rows.findIndex(row => row.id === id)
    if (position < 0) return
    const rowTop = position * ROW_HEIGHT
    const next = rowTop < top ? rowTop : rowTop + ROW_HEIGHT > top + size.height ? rowTop + ROW_HEIGHT - size.height : top
    const anchorRow = rows[Math.floor(next / ROW_HEIGHT)]
    patch({ active: id, scrollTop: next, anchor: anchorRow ? { id: anchorRow.id, offset: next % ROW_HEIGHT } : null })
  }
  function keyboard(event) {
    const position = rows.findIndex(row => row.id === active)
    const row = rows[position]
    const dataRows = rows.filter(item => item.span)
    const n = dataRows.findIndex(item => item.id === active)
    let target
    if (event.key === 'ArrowDown') target = dataRows[n + 1]
    if (event.key === 'ArrowUp') target = dataRows[n - 1]
    if (event.key === 'Home') target = dataRows[0]
    if (event.key === 'End') target = dataRows.at(-1)
    if (event.key === 'PageDown') target = dataRows[Math.min(dataRows.length - 1, n + Math.max(1, Math.floor(size.height / ROW_HEIGHT)))]
    if (event.key === 'PageUp') target = dataRows[Math.max(0, n - Math.max(1, Math.floor(size.height / ROW_HEIGHT)))]
    if (event.key === 'ArrowRight' && canExpand(row)) {
      if (!row.expanded && !filtered) toggle(row.id)
      else target = rows[position + 1]?.span ? rows[position + 1] : null
    }
    if (event.key === 'ArrowLeft' && row?.span) {
      if (row.expanded && row.hasChildren && !filtered) toggle(row.id)
      else { const parent = index.byId.get(row.span.parentId); if (parent) move(parent.id) }
    }
    if ((event.key === 'Enter' || event.key === ' ') && active) select(active)
    if (['ArrowDown', 'ArrowUp', 'Home', 'End', 'PageDown', 'PageUp', 'ArrowLeft', 'ArrowRight', 'Enter', ' '].includes(event.key)) event.preventDefault()
    if (target) move(target.id)
  }
  return <div className="trace-tree" role="tree" aria-label="Execution spans" aria-activedescendant={active ? `${idPrefix}trace-row-${active}` : undefined} tabIndex="0" ref={treeRef} onKeyDown={keyboard} onScroll={event => {
    const scrollTop = event.currentTarget.scrollTop
    const row = rows[Math.floor(scrollTop / ROW_HEIGHT)]
    patch({ scrollTop, anchor: row ? { id: row.id, offset: scrollTop % ROW_HEIGHT } : null })
  }}>
    <div className="trace-canvas" style={{ height: Math.max(rows.length * ROW_HEIGHT, 1) }}>
      {rendered.map(row => {
        if (row.group) return <div className="trace-group-row" key={row.id} style={{ top: row.index * ROW_HEIGHT }}><Icon name="error"/>{row.name}<span>UI grouping · not an operation</span></div>
        const attempt = recordedAttempt(row.span)
        const name = attempt && attempt.label !== row.span.name ? `${attempt.label} · ${row.span.name}` : row.span.name
        // Only a recorded total is worth a chip; received-only counts add noise.
        const showChildCount = row.childKnown !== null && (row.childLoaded > 0 || row.childKnown > 0)
        const disclosure = canExpand(row)
        const cap = timeline ? 3 : 6
        const type = types.includes(row.span.type) ? row.span.type : 'custom'
        return <div key={row.id} id={`${idPrefix}trace-row-${row.id}`} role="treeitem" data-span-id={row.id} className={`trace-row trace-grid${ui.selected === row.id ? ' selected' : ''}${active === row.id ? ' keyboard-active' : ''}`} data-on-path={pathIds.has(row.id) || undefined} style={{ top: row.index * ROW_HEIGHT }} aria-level={row.depth + 1} aria-posinset={row.position} aria-setsize={row.siblings} aria-selected={ui.selected === row.id} aria-expanded={disclosure ? row.expanded : undefined} aria-label={`${name} · ${typeLabel(row.span.type)} · ${statusText(row.span.status)} · ${durationText(row.span.duration)} · ${row.id}${badges.has(row.id) ? ` · ${badgeText(row.id)}` : ''}${row.context ? ' · Ancestor context' : ''}`} aria-description={(timeline ? intervalLabel(timing.byId.get(row.id)) + '; ' : '') + `${row.childLoaded} loaded children; ${row.childKnown === null ? 'total unknown' : `${row.childKnown} known children`}`} title={`${row.span.name}\nSpan ${row.id}\nRecorded parent ${(row.span.recordedParentId === undefined ? row.span.parentId : row.span.recordedParentId) ?? 'root'}\nDepth ${row.depth + 1}`} onClick={() => { treeRef.current.focus({ preventScroll: true }); select(row.id) }}>
        <div className="trace-operation" data-type={type} data-error={row.span.status === 'ERROR' || undefined} style={{ '--span-depth': Math.min(row.depth, cap) }}>
          {row.depth <= cap && <TreeGuides row={row} branch={disclosure} capped={row.depth >= cap}/>}
          {disclosure ? <button className={`tree-disclosure ${row.expanded ? 'expanded' : ''}`} data-disclosure="true" tabIndex="-1" aria-label={`${row.expanded ? 'Collapse' : 'Expand'} ${row.span.name}`} aria-disabled={filtered} title={filtered ? 'Matching ancestor paths stay visible while filtering' : undefined} onClick={event => { event.stopPropagation(); if (!filtered) toggle(row.id) }}><Icon name="chevron"/></button> : <span className="tree-disclosure"/>}
          <span className="status-dot" data-state={row.span.status ?? 'unknown'} aria-hidden="true" title={statusText(row.span.status)}/>
          <Icon name={type}/>
          {row.depth > cap && <span className="depth-marker" title={`Recorded depth ${row.depth + 1}`}>↳{row.depth + 1}</span>}
          <span className="trace-name-stack">
            {attempt ? <span className="trace-operation-name trace-attempt-name"><span>{attempt.step}</span><span className="trace-attempt">· <span className="trace-attempt-word">attempt </span>{attempt.attempt}</span></span> : <span className="trace-operation-name">{row.span.name}</span>}
            {inlineType && <span className="trace-inline-type">{typeLabel(row.span.type)} · {timeline ? <span className={row.span.status === 'ERROR' ? 'error-text' : ''}>{statusText(row.span.status)}</span> : `${Number.isFinite(row.span.start) && row.span.start >= 0 ? '+' : ''}${timeLabel(row.span.start)}`}{timeline && showChildCount ? ` · ${childLabel(row)}` : ''}{row.context ? ' · ancestor' : ''}</span>}
          </span>
          {badges.has(row.id) && <span className="finding-badge" data-priority={badges.get(row.id)} title={badgeText(row.id)} aria-hidden="true"><Icon name="finding"/></span>}
          {!timeline && showChildCount && <span className="trace-child-count" title={`${row.childLoaded} loaded children; ${row.childKnown === null ? 'total unknown' : `${row.childKnown} known`}`}>{childLabel(row)}</span>}
          {row.span.retryOf && <span className="trace-retry-glyph" title={`Recorded retry of ${row.span.retryOf}`}><Icon name="retry"/></span>}
          {row.span.flags?.map(flag => flagLabels[flag] && <span key={flag} className="trace-flag" data-flag={flag} title={flag === 'conflict' ? `${row.span.versionCount} versions of this span were received` : flag === 'missing_parent' ? `Recorded parent ${row.span.recordedParentId} was not received` : 'This span is part of a parent cycle'}>{flagLabels[flag]}</span>)}
        </div>
        {timeline ? <><TimelineTrack timing={timing.byId.get(row.id)} window={timeWindow} status={row.span.status} type={type} label={durationText(row.span.duration)}/><span className="sr-only">{timing.byId.get(row.id)?.state === 'valid' ? `Recorded interval ${timeLabel(timing.byId.get(row.id).start)} to ${timeLabel(timing.byId.get(row.id).end)}` : timing.byId.get(row.id)?.reason}</span></> : <>
          {columns.includes('id') && <span className="trace-id-cell mono" title={row.id}>{row.id}</span>}
          {columns.includes('start') && <span className="trace-start-cell tabular" title={`Recorded offset from run start: ${exactDuration(row.span.start)}`}>{Number.isFinite(row.span.start) && row.span.start >= 0 ? '+' : ''}{timeLabel(row.span.start)}</span>}
          {columns.includes('type') && <span className="trace-type-cell">{typeLabel(row.span.type)}</span>}
          <DurationBar span={row.span} timing={timing.byId.get(row.id)} extent={timing.extent}/>
        </>}
      </div>})}
    </div>
    {!rows.length && <div className="empty-state"><h3>No matching loaded spans</h3><p>Change the loaded-only search or filters.</p></div>}
  </div>
}
