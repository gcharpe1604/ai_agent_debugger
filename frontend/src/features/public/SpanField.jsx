import { useEffect, useEffectEvent, useImperativeHandle, useRef } from 'react'
import { watchSize } from './hooks.js'
import { dotAt, dotGrid, dotsNear } from './spanField.js'

// A canvas of dots, one per span, with at most one failed span (`bad`: its index, or -1). Dots near the
// mouse light up; `ref.find(instant)` zooms a box onto the failed one. `onHit` runs when it is clicked.
export default function SpanField({ ref, count, bad, onHit }) {
  const canvas = useRef(null)
  const view = useRef({ grid: null, still: null, x: -1e4, y: -1e4, found: 0, request: 0 })

  function draw() {
    const state = view.current, { grid, still, x: mouseX, y: mouseY, found } = state
    if (!grid) return
    const context = canvas.current.getContext('2d'), { width, height, radius } = grid
    context.clearRect(0, 0, width, height)
    context.globalAlpha = 1 - .72 * found
    context.drawImage(still, 0, 0, width, height)
    context.globalAlpha = 1
    if (mouseX > -999) for (const dot of dotsNear(grid, mouseX, mouseY, 110)) {
      if (dot.index === bad) continue
      const size = radius * (1 + .55 * dot.closeness)
      context.fillStyle = `rgba(240,240,240,${dot.closeness * (1 - .6 * found)})`
      context.fillRect(dot.x - size, dot.y - size, size * 2, size * 2)
    }
    if (bad < 0) return
    const [x, y] = dotAt(grid, bad), lit = Math.max(found, 1 - Math.hypot(x - mouseX, y - mouseY) / 70), size = 3 + 3 * found
    context.fillStyle = `rgb(${112 + 140 * lit},${112 + 53 * lit},${112 + 53 * lit})`
    context.fillRect(x - size, y - size, size * 2, size * 2)
    if (!found) return
    const reach = 14 + (1 - found) * Math.max(width, height) * .6
    context.strokeStyle = `rgba(245,199,121,${found})`; context.lineWidth = 1.5
    context.strokeRect(x - reach, y - reach, reach * 2, reach * 2)
    if (found <= .98) return
    const left = x > width / 2, text = left ? x - 26 : x + 26, styles = getComputedStyle(canvas.current)
    context.font = `13px ${styles.getPropertyValue('--font-mono')}`; context.textAlign = left ? 'right' : 'left'; context.textBaseline = 'middle'
    const wide = context.measureText('status ERROR').width
    context.fillStyle = styles.getPropertyValue('--color-bg'); context.fillRect(left ? text - wide - 6 : text - 6, y - 12, wide + 12, 24)
    context.fillStyle = styles.getPropertyValue('--color-danger'); context.fillText('status ERROR', text, y)
  }
  function schedule(step = draw) { cancelAnimationFrame(view.current.request); view.current.request = requestAnimationFrame(step) }

  const measure = useEffectEvent(() => {
    const surface = canvas.current, width = surface.clientWidth
    if (!width || typeof CanvasRenderingContext2D === 'undefined') return
    const grid = dotGrid({ width, count }), ratio = Math.min(2, window.devicePixelRatio || 1), still = document.createElement('canvas')
    for (const target of [surface, still]) { target.width = width * ratio; target.height = grid.height * ratio; target.getContext('2d').setTransform(ratio, 0, 0, ratio, 0, 0) }
    surface.style.height = `${grid.height}px`
    const context = still.getContext('2d')
    context.fillStyle = 'rgb(112,112,112)'
    for (let index = 0; index < count; index++) if (index !== bad) { const [x, y] = dotAt(grid, index); context.fillRect(x - grid.radius, y - grid.radius, grid.radius * 2, grid.radius * 2) }
    Object.assign(view.current, { grid, still })
    draw()
  })
  useEffect(() => { const state = view.current; state.found = 0; measure(); return () => cancelAnimationFrame(state.request) }, [count, bad])
  useEffect(() => {
    let width = canvas.current.clientWidth
    return watchSize(canvas.current, () => { if (canvas.current.clientWidth !== width) { width = canvas.current.clientWidth; measure() } })
  }, [])
  useImperativeHandle(ref, () => ({
    find(instant) {
      const state = view.current
      if (instant) { state.found = 1; draw(); return }
      const from = performance.now()
      schedule(function grow(now) {
        const share = Math.min(1, Math.max(0, now - from) / 900)
        state.found = 1 - (1 - share) ** 3
        draw()
        if (share < 1) state.request = requestAnimationFrame(grow)
      })
    },
  }))
  const at = event => { const box = canvas.current.getBoundingClientRect(); return [event.clientX - box.left, event.clientY - box.top] }
  const growing = () => view.current.found > 0 && view.current.found < 1  // the zoom draws by itself
  return <canvas ref={canvas} className="lp-dots" role="img" aria-label="A field of dots, one for each span in the test run"
    onPointerMove={event => { [view.current.x, view.current.y] = at(event); if (!growing()) schedule() }}
    onPointerLeave={() => { view.current.x = view.current.y = -1e4; if (!growing()) schedule() }}
    onClick={event => { const { grid } = view.current; if (!grid || bad < 0) return; const [x, y] = at(event), [badX, badY] = dotAt(grid, bad); if (Math.hypot(x - badX, y - badY) < 16) onHit() }}/>
}
