// In-page links: the app's routes live in the hash, so these scroll without changing it. Only #quickstart is
// also a route, for a link opened in a new tab (src/app/routes.jsx).
export function scrollToId(id, { block = 'start', behavior } = {}) {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const target = document.getElementById(id)
  target?.scrollIntoView({ behavior: behavior || (reduced ? 'auto' : 'smooth'), block })
  return target
}
// For an <a href="#id">: scrolls there and moves the keyboard's place with it.
export const inPageLink = id => ({
  href: `#${id}`,
  onClick: event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return  // a new tab or window: the browser's own
    event.preventDefault(); scrollToId(id)?.focus({ preventScroll: true })
  },
})
