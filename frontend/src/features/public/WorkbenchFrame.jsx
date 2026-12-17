import { Component, Suspense, lazy } from 'react'

const RecordedWorkbench = lazy(() => import('./RecordedWorkbench.jsx'))

// The page stays usable when the workbench's chunk cannot be fetched.
class Boundary extends Component {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() { return this.state.failed ? <p className="lp-frame-note" role="alert">The trace workbench could not be loaded. Reload the page to try again.</p> : this.props.children }
}

// The recorded run in the app's workbench, under a bar. Its height is fixed in CSS, so nothing moves
// when the lazy chunk arrives. `mounted`: whether to load it yet. `tools` go at the end of the bar.
export default function WorkbenchFrame({ mounted = true, tools, ...props }) {
  return <div className="lp-frame">
    <div className="lp-frame-bar"><span>Tracing</span><span className="lp-frame-separator">/</span><span className="mono">cea5dc77…9428</span>{tools && <span className="lp-frame-tools">{tools}</span>}</div>
    <div className="lp-frame-body">{mounted && <Boundary><Suspense fallback={null}><RecordedWorkbench {...props}/></Suspense></Boundary>}</div>
  </div>
}
