import { findQuote } from './quote.js'

// A text with a cited quote highlighted; the inspector scrolls to it. Plain text when the quote is not in it.
export default function Marked({ text, quote }) {
  const range = findQuote(text, quote)
  return range ? <>{text.slice(0, range[0])}<mark className="cited-quote">{text.slice(range[0], range[1])}</mark>{text.slice(range[1])}</> : text
}
