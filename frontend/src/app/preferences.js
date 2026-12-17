import { useState, useEffect, useLayoutEffect, useSyncExternalStore } from 'react'

const prefix = 'agent-debugger.frontend.v1.'
// `allowed` is a list of accepted values or a predicate for open-ended ones
// (for example a comma-separated column list). Stored values are re-checked on read.
const accepts = (allowed, value) => typeof value === 'string' && (typeof allowed === 'function' ? allowed(value) : allowed.includes(value))
export function readPreference(key, allowed, fallback) {
  try { const value = localStorage.getItem(prefix + key); return accepts(allowed, value) ? value : fallback } catch { return fallback }
}
export function writePreference(key, value) {
  try { localStorage.setItem(prefix + key, value) } catch { /* Presentation works without persistent storage. */ }
}
export function usePreference(key, allowed, fallback) {
  const [value, setValue] = useState(() => readPreference(key, allowed, fallback))
  function update(next) { if (accepts(allowed, next)) { setValue(next); writePreference(key, next) } }
  return [value, update]
}
const media = () => window.matchMedia('(prefers-color-scheme: dark)')
const subscribe = callback => { const query = media(); query.addEventListener('change', callback); return () => query.removeEventListener('change', callback) }
const snapshot = () => media().matches

// The theme is one shared store: every useTheme() (landing page, theme pill, app
// menu) sees the same value, and a change in another tab of this origin (the docs
// site writes the same key) arrives through the storage event.
const THEMES = ['light', 'dark', 'system']
const themeListeners = new Set()
let themeMemory = 'system' // only used when localStorage is unavailable
function themeSnapshot() {
  try { const value = localStorage.getItem(prefix + 'theme'); return accepts(THEMES, value) ? value : 'system' } catch { return themeMemory }
}
function setThemePreference(next) {
  if (!accepts(THEMES, next)) return
  themeMemory = next
  writePreference('theme', next)
  themeListeners.forEach(listener => listener())
}
function subscribeTheme(callback) {
  const storage = event => { if (event.key === null || event.key === prefix + 'theme') callback() }
  themeListeners.add(callback); window.addEventListener('storage', storage)
  return () => { themeListeners.delete(callback); window.removeEventListener('storage', storage) }
}
const applyTheme = theme => { document.documentElement.dataset.theme = theme; document.documentElement.style.colorScheme = theme }
export function useTheme() {
  const preference = useSyncExternalStore(subscribeTheme, themeSnapshot, () => 'system')
  const setPreference = setThemePreference
  const systemDark = useSyncExternalStore(subscribe, snapshot, () => false)
  const resolved = preference === 'system' ? systemDark ? 'dark' : 'light' : preference
  useEffect(() => { applyTheme(resolved) }, [resolved])
  return { preference, setPreference, resolved }
}
// One theme for a page that has only one, while it is mounted. The saved preference is not written,
// and the document goes back to it when the page leaves. Not for a page that also calls useTheme().
export function useFixedTheme(theme) {
  useLayoutEffect(() => {
    applyTheme(theme)
    return () => {
      const preference = themeSnapshot()
      applyTheme(preference === 'system' ? snapshot() ? 'dark' : 'light' : preference)
    }
  }, [theme])
}
