import { describe, it, expect } from 'vitest'
import { paneLayout } from './panes.js'

const layout = (width, more) => paneLayout({ width, inspector: false, investigation: false, front: 'investigation', inspectorWidth: null, investigationWidth: null, ...more })
const both = { inspector: true, investigation: true }

describe('trace panes', () => {
  it('shows only the tree when nothing is open', () => {
    expect(layout(1200)).toMatchObject({ mode: 'explore', shown: { inspector: false, investigation: false }, tree: 1200 })
  })
  it('shows one side pane beside the tree, as before, when one is open', () => {
    expect(layout(1200, { inspector: true })).toMatchObject({ mode: 'split', inspector: 504, max: { inspector: 779 }, tree: 695 })
    expect(layout(1200, { investigation: true })).toMatchObject({ mode: 'split', investigation: 480, tree: 719 })
  })
  it('opens the investigation panel at 480, or at what fits beside the tree', () => {
    expect([901, 900, 784].map(width => layout(width, { investigation: true }).investigation)).toEqual([480, 479, 363])
    expect(layout(1262, both)).toMatchObject({ investigation: 480, inspector: 360, tree: 420 })
    expect(layout(1200, both).investigation).toBe(418)
  })
  it('shows all three when the tree and both panes have their minimum', () => {
    const wide = layout(1200, both)
    expect(wide).toMatchObject({ mode: 'split', shown: both })
    expect(wide.tree).toBeGreaterThanOrEqual(420)
    expect(Math.min(wide.inspector, wide.investigation)).toBeGreaterThanOrEqual(360)
    expect(wide.tree + wide.inspector + wide.investigation + 2).toBe(1200)
    expect(layout(1142, both).shown).toEqual(both)
    expect(layout(1200, { ...both, investigationWidth: 900, inspectorWidth: 900 })).toMatchObject({ investigation: 418, inspector: 360, tree: 420 })
  })
  it('shows the pane opened last when only one fits beside the tree', () => {
    expect(layout(1141, both).shown).toEqual({ inspector: false, investigation: true })
    expect(layout(784, { ...both, front: 'inspector' })).toMatchObject({ mode: 'split', shown: { inspector: true, investigation: false }, inspector: 360 })
  })
  it('covers the tree when not even one fits', () => {
    expect(layout(780, both)).toMatchObject({ mode: 'single', shown: { inspector: false, investigation: true }, investigation: 780 })
    expect(layout(781, { investigation: true }).mode).toBe('split')
  })
})
