// In-page links: the app's routes live in the hash, so these scroll without changing it.
export function scrollToId(id, { block = 'start' } = {}) {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const target = document.getElementById(id)
  target?.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block })
  return target
}
// For an <a href="#id">: scrolls there and moves the keyboard's place with it.
export const inPageLink = id => ({
  href: `#${id}`,
  onClick: event => { event.preventDefault(); scrollToId(id)?.focus({ preventScroll: true }) },
})
