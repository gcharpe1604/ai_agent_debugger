import { useEffect, useRef } from 'react'
import { useActive, useFrames, useReducedMotion, watchSize } from './hooks.js'
import { clamp } from './refundRun.js'
import { HOME, TOOLS_AT, fieldCells, fieldLabel, fieldLayout, playhead } from './signalField.js'

// Layout position inside an ancestor; the reveal transform does not count.
function topIn(element, host) {
  let top = 0
  for (let node = element; node && node !== host; node = node.offsetParent) top += node.offsetTop
  return top
}
// The real text lines and buttons the field has to keep clear of, in canvas pixels.
function boxesIn(host) {
  const origin = host.getBoundingClientRect(), lines = [], solid = []
  host.querySelectorAll('[data-field="text"]').forEach(element => {
    const range = document.createRange()
    range.selectNodeContents(element)
    const shift = topIn(element, host) - element.getBoundingClientRect().top
    for (const line of range.getClientRects()) lines.push([line.left - origin.left, line.top + shift, line.right - origin.left, line.bottom + shift])
  })
  host.querySelectorAll('[data-field="solid"]').forEach(element => {
    const box = element.getBoundingClientRect(), top = topIn(element, host)
    solid.push([box.left - origin.left, top, box.right - origin.left, top + element.offsetHeight])
  })
  return { lines, solid }
}

function paint(context, field, head, flare) {
  const { width, height, lines, layout, cells } = field, at = head * width
  const glow = x => Math.exp(-(((x - at) / (width * .075)) ** 2))
  context.clearRect(0, 0, width, height)
  for (const { x, y, half, alpha, color } of cells) {
    const near = glow(x), reach = half * (1 + .5 * near)
    context.fillStyle = `rgba(${color},${(.2 + .8 * near) * alpha * (width < 760 ? .45 : 1)})`
    context.fillRect(x, y - reach, 2, reach * 2)
  }
  const wave = (x, y, swell, color) => {
    for (let i = -4; i <= 4; i++) {
      const reach = layout.refund.half * Math.cos(i / 4 * 1.3) * swell(x + i * 8)
      context.fillStyle = color(x + i * 8, 1 - Math.abs(i) * .07)
      context.fillRect(x + i * 8 - 1, y - reach, 2, reach * 2)
    }
  }
  // get_order and search_policy both start at +1.70 s: one wave for both, not to scale.
  if (layout.row !== null) wave(TOOLS_AT * width, layout.row, x => .72 + .28 * glow(x), (x, fade) => `rgba(217,119,6,${(.35 + .55 * glow(x)) * fade})`)
  const channel = 128 + 80 * flare
  wave(layout.refund.x, layout.refund.y, () => .72 + .28 * flare, (x, fade) => `rgba(255,${channel},${channel},${fade})`)
  context.fillStyle = 'rgba(240,240,240,.16)'
  for (const [top, bottom] of playhead(at, height, lines)) context.fillRect(at, top, 1, bottom - top)
}

// The recorded spans as a texture behind the text, with a playhead that names the span under it.
// It moves by itself, or follows the mouse; `rest` settles on issue_refund. `until` is a ref to the
// element the field ends above (default: the whole host).
export default function SignalField({ host, until, rest = false }) {
  const canvas = useRef(null), label = useRef(null), field = useRef(null)
  const motion = useRef({ head: HOME, phase: HOME, aim: null, flareAt: -1e9 })
  const reduced = useReducedMotion(), active = useActive(canvas)
  const draw = useRef(() => {})

  useEffect(() => {
    const context = typeof CanvasRenderingContext2D === 'undefined' ? null : canvas.current.getContext('2d')
    const element = host.current
    if (!context) return
    draw.current = now => {
      const { width, layout } = field.current, { head, flareAt } = motion.current
      paint(context, field.current, head, Math.exp(-Math.max(0, now - flareAt) / 420))
      const { time, name, error } = fieldLabel(head, width), [timeText, nameText] = label.current.children
      if (timeText.textContent !== time) timeText.textContent = time
      if (nameText.textContent !== name) nameText.textContent = name
      label.current.classList.toggle('is-error', error)
      const wide = label.current.offsetWidth
      label.current.style.transform = `translate(${clamp(head * width - wide / 2, 12, Math.max(12, width - wide - 12))}px,${layout.labelY}px)`
    }
    const measure = () => {
      const ratio = Math.min(2, window.devicePixelRatio || 1), width = element.clientWidth
      const height = until ? topIn(until.current, element) : element.clientHeight
      const surface = canvas.current
      surface.width = width * ratio; surface.height = height * ratio; surface.style.height = `${height}px`
      context.setTransform(ratio, 0, 0, ratio, 0, 0)
      const size = { width, height, ...boxesIn(element), rest }, layout = fieldLayout(size)
      field.current = { ...size, layout, cells: fieldCells(size, layout) }
      draw.current(performance.now())
    }
    if (reduced) motion.current.head = HOME
    else motion.current.head = motion.current.phase = rest ? HOME - .05 : .62
    measure()
    let current = true
    document.fonts?.ready.then(() => { if (current) measure() })
    const stop = watchSize(element, measure)
    return () => { current = false; stop(); draw.current = () => {} }
  }, [host, until, rest, reduced])

  useEffect(() => {
    if (reduced) return
    const element = host.current, state = motion.current
    const move = event => {
      if (event.pointerType !== 'mouse') return
      const box = canvas.current.getBoundingClientRect()
      state.aim = event.clientY < box.bottom && box.width ? (event.clientX - box.left) / box.width : null
      if (state.aim === null) state.phase = state.head
    }
    const leave = () => { state.aim = null; state.phase = state.head }
    element.addEventListener('pointermove', move); element.addEventListener('pointerleave', leave)
    return () => { element.removeEventListener('pointermove', move); element.removeEventListener('pointerleave', leave) }
  }, [host, reduced])

  useFrames(active && !reduced, (elapsed, now) => {
    const state = motion.current, before = state.head, target = state.aim ?? (rest ? HOME : null)
    if (target === null) { state.phase += elapsed / 14000; state.head = state.phase % 1 }
    else {
      state.head += (target - state.head) * Math.min(1, elapsed / 110)
      if (Math.abs(target - state.head) < 2e-4) state.head = target
    }
    // The red wave lights up when the playhead passes it.
    if (Math.abs(state.head - before) < .5 && (before - HOME) * (state.head - HOME) <= 0 && before !== state.head) state.flareAt = now
    draw.current(now)
  })

  return <>
    <canvas ref={canvas} className="lp-field" aria-hidden="true"/>
    {/* Written by draw(), on every frame. */}
    <div ref={label} className="lp-field-label" aria-hidden="true"><span/><b/></div>
  </>
}
