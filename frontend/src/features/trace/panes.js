import { INSPECTOR_MIN_WIDTH, TREE_MIN_WIDTH } from './treeColumns.js'

const DIVIDER = 1
const INVESTIGATION_WIDTH = 480  // its default, where that much fits
const MIN = INSPECTOR_MIN_WIDTH
const clamp = (value, max) => Math.max(MIN, Math.min(max, value))

// What the trace workbench shows, and how wide: the tree, the span inspector and the
// investigation panel. The tree keeps its minimum width. When only one side pane fits beside it,
// `front` ('inspector' or 'investigation') is the one shown; when none fits, that pane covers the tree.
export function paneLayout({ width, inspector, investigation, front, inspectorWidth, investigationWidth }) {
  const room = width - TREE_MIN_WIDTH
  const single = room < MIN + DIVIDER
  const both = inspector && investigation
  const three = both && room >= 2 * (MIN + DIVIDER)
  const shown = { inspector: inspector && (!both || three || front === 'inspector'), investigation: investigation && (!both || three || front === 'investigation') }
  const count = Number(shown.inspector) + Number(shown.investigation)
  const mode = !count ? 'explore' : single ? 'single' : 'split'
  if (single) return { mode, single, shown, inspector: width, investigation: width, max: { inspector: width, investigation: width }, tree: width }
  const alone = Math.floor(room - DIVIDER)  // the most one side pane can take
  const free = Math.floor(room - 2 * DIVIDER)  // the most two can take together
  const investigationMax = three ? free - MIN : alone
  const investigationPx = clamp(investigationWidth ?? INVESTIGATION_WIDTH, investigationMax)
  const inspectorMax = three ? free - investigationPx : alone
  const inspectorPx = clamp(inspectorWidth ?? Math.min(560, Math.round(width * 0.42)), inspectorMax)
  const tree = width - (shown.inspector ? inspectorPx + DIVIDER : 0) - (shown.investigation ? investigationPx + DIVIDER : 0)
  return { mode, single, shown, inspector: inspectorPx, investigation: investigationPx, max: { inspector: inspectorMax, investigation: investigationMax }, tree }
}
