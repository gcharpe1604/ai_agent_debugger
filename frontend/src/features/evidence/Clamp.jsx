import { useLayoutEffect, useRef, useState } from 'react'

// Text cut after `lines` lines, with a "more" button only when something is cut.
export default function Clamp({ lines = 3, className, children }) {
  const text = useRef(null)
  const [cut, setCut] = useState(false), [open, setOpen] = useState(false)
  useLayoutEffect(() => {
    const element = text.current
    if (!element || open) return
    const measure = () => setCut(element.scrollHeight > element.clientHeight + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [children, open])
  return <div className={className}>
    <div ref={text} className="clamp" data-open={open || undefined} style={{ '--lines': lines }}>{children}</div>
    {cut && <button type="button" className="text-button clamp-more" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'less' : 'more'}</button>}
  </div>
}
