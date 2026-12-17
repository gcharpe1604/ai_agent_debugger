// Arrow keys, Home and End for a role="tablist": focuses the next tab and reports its index.
export function tabKeys(event, select) {
  const tabs = [...event.currentTarget.querySelectorAll('[role="tab"]')], at = tabs.indexOf(event.target.closest('[role="tab"]'))
  const next = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0, End: tabs.length - 1 }[event.key]
  if (at < 0 || next === undefined) return
  event.preventDefault()
  const index = (next + tabs.length) % tabs.length
  tabs[index].focus({ preventScroll: true })
  select(index)
}
