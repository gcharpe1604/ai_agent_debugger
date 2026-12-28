import { Fragment, useEffect, useRef, useState } from 'react'
import Icon from '../../components/Icon.jsx'
import { useCopy, watchOnScreen } from './hooks.js'
import { REPO_URL, SDK_INSTALL } from './site.js'

// A fifth of it on screen is enough. An element taller than the screen may never show a fifth of itself, so
// for that one any part will do.
const enough = (seen, entry) => seen && (!entry || entry.intersectionRatio >= .2 || entry.boundingClientRect.height > window.innerHeight)

// Fades in when it first comes on screen. `onLoad`: fades in at once, wherever it is.
export function Reveal({ as: Tag = 'div', className = '', delay = 0, onLoad = false, ...props }) {
  const ref = useRef(null), [shown, setShown] = useState(false)
  useEffect(() => {
    if (shown) return
    if (!onLoad) return watchOnScreen(ref.current, (seen, entry) => { if (enough(seen, entry)) setShown(true) }, { threshold: [0, .2] })
    const frame = requestAnimationFrame(() => setShown(true))
    return () => cancelAnimationFrame(frame)
  }, [shown, onLoad])
  return <Tag ref={ref} className={`lp-reveal ${shown ? 'is-in ' : ''}${className}`} style={delay ? { transitionDelay: `${delay}s` } : undefined} {...props}/>
}

export function GitHubMark() {
  return <svg className="lp-github" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M6.766 11.328c-2.063-.25-3.516-1.734-3.516-3.656 0-.781.281-1.625.75-2.188-.203-.515-.172-1.609.063-2.062.625-.078 1.468.25 1.968.703.594-.187 1.219-.281 1.985-.281.765 0 1.39.094 1.953.265.484-.437 1.344-.765 1.969-.687.218.422.25 1.515.046 2.047.5.593.766 1.39.766 2.203 0 1.922-1.453 3.375-3.547 3.64.531.344.89 1.094.89 1.954v1.625c0 .468.391.734.86.547C13.781 14.359 16 11.53 16 8.03 16 3.61 12.406 0 7.984 0 3.563 0 0 3.61 0 8.031a7.88 7.88 0 0 0 5.172 7.422c.422.156.828-.125.828-.547v-1.25c-.219.094-.5.156-.75.156-1.031 0-1.64-.562-2.078-1.609-.172-.422-.36-.672-.719-.719-.187-.015-.25-.093-.25-.187 0-.188.313-.328.625-.328.453 0 .844.281 1.25.86.313.452.64.655 1.031.655s.641-.14 1-.5c.266-.265.47-.5.657-.656"/></svg>
}
export const GitHubLink = ({ className, children }) => <a className={className} href={REPO_URL} target="_blank" rel="noreferrer"><GitHubMark/>{children}<span className="sr-only"> (opens in a new tab)</span></a>

export function InstallChip() {
  const [copied, copy] = useCopy()
  return <button type="button" className="lp-chip" data-field="solid" aria-label={copied ? 'Copied the install command' : 'Copy install command'} onClick={() => copy(SDK_INSTALL)}>
    <span className="lp-prompt">$</span><span className="lp-chip-command">{SDK_INSTALL.split(/ (?=")/).map((part, index) => <Fragment key={part}>{index > 0 && ' '}<span>{part}</span></Fragment>)}</span><span className="lp-chip-copy">{copied ? 'Copied' : <Icon name="copy"/>}</span>
  </button>
}

// The app's filled status marks: a check or a cross. `partial`: a dash, for a score that is not full.
export function StatusMark({ error = false, partial = false }) {
  return <svg className="lp-mark" viewBox="0 0 16 16" aria-hidden="true">
    <circle cx="8" cy="8" r="7" fill={`var(--dot-${error ? 'error' : partial ? 'warning' : 'ok'})`}/>
    <path d={error ? 'M5.6 5.6l4.8 4.8M10.4 5.6l-4.8 4.8' : partial ? 'M5 8h6' : 'm5 8.2 2 2 4-4.2'} stroke="#fff" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round"/>
  </svg>
}
export const Status = ({ error = false }) => <span className="lp-status"><StatusMark error={error}/>{error ? 'ERROR' : 'OK'}</span>

export const Message = ({ from, className = '', children, ...props }) => <div className={`lp-message ${className}`} {...props}><b>{from}</b>{children}</div>
