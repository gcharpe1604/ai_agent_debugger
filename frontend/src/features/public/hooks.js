import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'

// Calls back with whether the element is on screen, and the observer's entry. Where the browser cannot
// tell, it counts as on screen and there is no entry.
export function watchOnScreen(element, callback, options) {
  if (typeof IntersectionObserver === 'undefined') { callback(true); return () => {} }
  const observer = new IntersectionObserver(entries => callback(entries.at(-1).isIntersecting, entries.at(-1)), options)
  observer.observe(element)
  return () => observer.disconnect()
}
export function watchSize(element, callback) {
  if (typeof ResizeObserver === 'undefined') return () => {}
  const observer = new ResizeObserver(callback)
  observer.observe(element)
  return () => observer.disconnect()
}

export function useMedia(query) {
  const subscribe = useCallback(callback => { const media = window.matchMedia(query); media.addEventListener('change', callback); return () => media.removeEventListener('change', callback) }, [query])
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches, () => false)
}
export const useReducedMotion = () => useMedia('(prefers-reduced-motion: reduce)')

const subscribeVisible = callback => { document.addEventListener('visibilitychange', callback); return () => document.removeEventListener('visibilitychange', callback) }
const usePageVisible = () => useSyncExternalStore(subscribeVisible, () => !document.hidden, () => true)

// On screen. With `once` it stays true after the first time.
export function useOnScreen(ref, { threshold = 0, rootMargin, once = false } = {}) {
  const [seen, setSeen] = useState(false)
  const done = once && seen
  useEffect(() => done ? undefined : watchOnScreen(ref.current, setSeen, { threshold, rootMargin }), [ref, done, threshold, rootMargin])
  return seen
}
// On screen in a tab that is showing: what a canvas, timer or loop needs to run.
export function useActive(ref, options) {
  const seen = useOnScreen(ref, options), visible = usePageVisible()
  return seen && visible
}

// Runs `frame(elapsed ms, timestamp)` on every animation frame while `active`.
export function useFrames(active, frame) {
  const latest = useRef(frame)
  useEffect(() => { latest.current = frame })
  useEffect(() => {
    if (!active) return
    let last = performance.now()
    let request = requestAnimationFrame(function tick(now) {
      request = requestAnimationFrame(tick)
      const elapsed = Math.min(50, Math.max(0, now - last))
      last = now
      latest.current(elapsed, now)
    })
    return () => cancelAnimationFrame(request)
  }, [active])
}

// setTimeout that ends with the component. `clear()` drops what is still waiting.
export function useTimers() {
  const waiting = useRef(new Set())
  const clear = useCallback(() => { waiting.current.forEach(clearTimeout); waiting.current.clear() }, [])
  const later = useCallback((ms, run) => {
    const timer = setTimeout(() => { waiting.current.delete(timer); run() }, ms)
    waiting.current.add(timer)
  }, [])
  useEffect(() => clear, [clear])
  return { later, clear }
}

// Copies text and says so for 1.5 s.
export function useCopy() {
  const [copied, setCopied] = useState(false)
  const { later, clear } = useTimers()
  const copy = text => {
    navigator.clipboard?.writeText(text).then(() => { clear(); setCopied(true); later(1500, () => setCopied(false)) }, () => {})
  }
  return [copied, copy]
}
