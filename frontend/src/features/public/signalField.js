import { SPANS, TOTAL, clamp, offsetText } from './refundRun.js'

// Geometry of the signal field behind the hero and the final call to action: the recorded spans as
// waves, one lane each, faded around the real text. Boxes are [left, top, right, bottom] in canvas pixels.
const LANES = { run: 0, agent: 1, m1: 2, m2: 3, refund: 4, m3: 5 }
const COLORS = { run: [152, 162, 179], agent: [139, 92, 246], model: [59, 130, 246] }
const refund = SPANS.find(span => span.key === 'refund')
export const HOME = refund.start / TOTAL
export const TOOLS_AT = SPANS.find(span => span.key === 'order').start / TOTAL

// `rest`: the field behind the final call to action, whose playhead rests on issue_refund. It keeps that
// wave in its own lane. The hero instead puts the tool waves on one line under the buttons.
export function fieldLayout({ width, height, lines, solid, rest = false }) {
  const band = height / 6, x = HOME * width
  const bottom = Math.max(0, ...solid.map(box => box[3])), room = height - bottom
  const labelY = height - (room < 90 ? 30 : 36)
  if (!rest) {
    const half = Math.max(4, Math.min(36, (room - 76) / 2)), y = bottom + 8 + half
    const top = y + half + (room > 140 ? 14 : 8)
    return { labelY, refund: { x, y, half }, row: y, reply: { y: (top + height - 2) / 2, half: Math.max(2, (height - 2 - top) / 2) } }
  }
  let y = band * 4.5, half = band * .5
  // The wave leaves its lane only where a text line or a button is in the way.
  const near = [...lines, ...solid].filter(box => box[0] < x + 42 && box[2] > x - 42)
  if (near.some(box => box[1] - 8 < y + half && box[3] + 8 > y - half)) {
    const top = Math.max(...near.map(box => box[3])) + 8, end = labelY - 4
    y = (top + end) / 2; half = Math.max(2, (end - top) / 2)
  }
  return { labelY, refund: { x, y, half }, row: null, reply: null }
}

// The thin bars of every model, agent and run wave: { x, y, half, alpha, color }.
export function fieldCells({ width, height, lines }, layout) {
  const band = height / 6, text = Math.min(width * .62, 900) / 2, floor = width < 760 ? .1 : .14
  const cells = []
  for (const span of SPANS) {
    if (span.duration < 1) continue
    const lane = LANES[span.key], own = layout.reply && span.key === 'm3'
    for (let x = 4; x < width; x += 8) {
      const time = x / width * TOTAL
      if (time < span.start || time > span.start + span.duration) continue
      const amplitude = Math.abs(Math.sin(x * .021 + lane * 1.7) * Math.cos(x * .0063 + lane))
      const y = own ? layout.reply.y : band * (lane + .5)
      const half = own ? layout.reply.half / 1.5 * (.37 + .63 * amplitude) : band * (.2 + .34 * amplitude)
      const distance = Math.hypot((x - width / 2) / text, (y - height * .52) / (height * .5) * .8)
      let alpha = clamp((distance - .55) / .75, floor, 1)
      // The same soft fade around the ends of each text line.
      for (const box of lines) {
        const dx = Math.max(box[0] - x, x - box[2], 0), dy = Math.max(box[1] - y - half * 1.5, y - half * 1.5 - box[3], 0)
        alpha = Math.min(alpha, floor + (1 - floor) * clamp((Math.hypot(dx, dy) - 8) / 40))
      }
      if (layout.row === null && Math.abs(x - layout.refund.x) < 44 && Math.abs(y - layout.refund.y) < half + layout.refund.half) alpha *= .3
      cells.push({ x, y, half, alpha, color: COLORS[span.type] })
    }
  }
  return cells
}

// What the label at the playhead says: the tool calls at this point, else the deepest running span.
export function fieldLabel(head, width) {
  const time = head * TOTAL
  const near = SPANS.filter(span => span.duration < 1 && Math.abs(span.start / TOTAL - head) * width < Math.max(7, width * .009))
  const running = SPANS.filter(span => span.duration > 1 && time >= span.start && time <= span.start + span.duration)
  const span = running.reduce((deepest, item) => item.depth >= deepest.depth ? item : deepest, SPANS[0])
  return { time: offsetText(near.length ? near[0].start : time), name: (near.length ? near : [span]).map(item => item.name).join(', '), error: near.includes(refund) }
}

// The playhead's line as [top, bottom] pieces: it skips the text lines it would cross.
export function playhead(x, height, lines) {
  const pieces = []
  let top = 0
  for (const box of lines.filter(line => x > line[0] - 6 && x < line[2] + 6).sort((a, b) => a[1] - b[1])) {
    if (box[1] > top) pieces.push([top, box[1]])
    top = Math.max(top, box[3])
  }
  if (height > top) pieces.push([top, height])
  return pieces
}
