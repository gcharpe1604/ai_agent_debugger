import { clamp } from './refundRun.js'

// Evaluation: one dot per span, in a grid that fills the canvas width.
export function dotGrid({ width, count }) {
  const wide = width >= 560, full = wide ? 5 : 3
  // The canvas keeps the height of the 20,000-span field, whatever is shown.
  const height = wide ? 320 : Math.ceil(20000 / Math.floor(width / full)) * full
  let pitch = count < 20000 ? Math.sqrt(width * height / count) : wide ? Math.sqrt(width * height / 20000) : full
  let columns = Math.max(1, Math.floor(width / pitch))
  pitch = width / columns
  while (Math.ceil(count / columns) * pitch > height + 1) { columns++; pitch = width / columns }
  return { width, height: Math.ceil(count / columns) * pitch, pitch, columns, count, radius: count < 20000 ? 3 : Math.max(1, pitch * .3) }
}
export const dotAt = (grid, index) => [(index % grid.columns + .5) * grid.pitch, (Math.floor(index / grid.columns) + .5) * grid.pitch]
// The dots within `radius` of a point, with their closeness (0 to 1).
export function dotsNear(grid, x, y, radius) {
  const found = [], { pitch, columns, count } = grid
  for (let row = Math.max(0, Math.floor((y - radius) / pitch)); row <= (y + radius) / pitch; row++) {
    for (let column = Math.max(0, Math.floor((x - radius) / pitch)); column <= Math.min(columns - 1, (x + radius) / pitch); column++) {
      const index = row * columns + column
      if (index >= count) continue
      const [dotX, dotY] = dotAt(grid, index), closeness = clamp(1 - Math.hypot(dotX - x, dotY - y) / radius)
      if (closeness > 0) found.push({ index, x: dotX, y: dotY, closeness })
    }
  }
  return found
}
