// The trace header's way into the Investigation panel. Without an attempt yet it starts one;
// otherwise it shows the attempt's status and opens the panel.
export default function InvestigationControl({ investigation, panelOpen, openPanel, buttonRef, idPrefix = '' }) {
  const { connected, data, busy, working, stalled, status, provider, investigate, requestError } = investigation
  const opener = { ref: buttonRef, type: 'button', className: 'button small', 'aria-expanded': panelOpen, 'aria-controls': panelOpen ? `${idPrefix}investigation-panel` : undefined }
  const start = connected && !busy && !working && !stalled && !requestError && data?.state === 'Not requested'
  return start
    ? <button {...opener} title={provider ? `Provider: ${provider.label}` : undefined} onClick={() => { openPanel(); investigate() }}>Investigate</button>
    : <button {...opener} onClick={openPanel}>Investigation · {status}</button>
}
