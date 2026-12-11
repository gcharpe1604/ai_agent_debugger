import { useEffect, useRef } from 'react'
import { findQuote } from './quote.js'

// A text with a cited quote highlighted and scrolled into view. Plain text when the quote is not in it.
export default function Marked({ text, quote }) {
  const mark = useRef(null)
  const range = findQuote(text, quote)
  useEffect(() => { mark.current?.scrollIntoView({ block: 'nearest' }) }, [text, quote])
  return range ? <>{text.slice(0, range[0])}<mark ref={mark} className="cited-quote">{text.slice(range[0], range[1])}</mark>{text.slice(range[1])}</> : text
}
