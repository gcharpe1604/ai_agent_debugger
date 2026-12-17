// The architecture diagram, in its own units (1040 × 304): boxes, the lines between them and their labels.
export const VIEW = { width: 1040, height: 304 }
export const NODES = [
  { id: 'agent', x: 0, y: 40, title: 'Your agent', note: 'Python SDK', icon: ['M7 7h10a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2z', 'M12 7V4M9 12h.01M15 12h.01M9 15h6'] },
  { id: 'ingest', x: 220, y: 40, title: 'Ingest API', note: 'FastAPI', icon: ['M4 12h4M16 12h4M8 8h8v8H8z'] },
  { id: 'kafka', x: 440, y: 40, title: 'Kafka', note: 'traces topic', icon: ['M3 7h12M3 12h18M3 17h9', 'm18 9 3 3-3 3'] },
  { id: 'writer', x: 660, y: 40, title: 'Trace writer', note: 'Kafka consumer', icon: ['M12 3v12M7 10l5 5 5-5M5 20h14'] },
  { id: 'store', x: 880, y: 40, title: 'ClickHouse', note: 'span store', hub: true, icon: ['M5 20V8M10 20V4M15 20v-9M20 20V6'] },
  { id: 'web', x: 0, y: 236, title: 'Web UI', note: 'React', icon: ['M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z', 'M3 9h18M7 6.5h.01M10 6.5h.01'] },
  { id: 'api', x: 220, y: 236, title: 'API', note: 'FastAPI', icon: ['M4 12h4M16 12h4M8 8h8v8H8z'] },
  { id: 'postgres', x: 440, y: 236, width: 236, title: 'PostgreSQL', note: 'accounts · investigations', icon: ['M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3z', 'M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3'] },
  // Wider than the rest, so "read-only tools" keeps clear of its edge.
  { id: 'investigator', x: 856, y: 236, width: 184, title: 'Investigator', note: 'read-only tools', icon: ['M17 11a6 6 0 1 1-12 0 6 6 0 0 1 12 0z', 'm20 20-4.5-4.5'] },
].map(node => ({ width: 160, height: 64, ...node }))
// `delay`: when the line is drawn, in seconds; `arrow`: its head.
export const LINES = [
  { id: 'send', path: 'M161 72H213', arrow: 'M220 72l-7-4.5v9z', delay: .1 },
  { id: 'publish', path: 'M381 72H433', arrow: 'M440 72l-7-4.5v9z', delay: .3 },
  { id: 'consume', path: 'M601 72H653', arrow: 'M660 72l-7-4.5v9z', delay: .5 },
  { id: 'insert', path: 'M821 72H873', arrow: 'M880 72l-7-4.5v9z', delay: .7 },
  { id: 'investigate', path: 'M960 105V229', arrow: 'M960 236l-4.5-7h9z', delay: 1 },
  { id: 'query', path: 'M920 105C920 190 300 150 300 229', arrow: 'M300 236l-4.5-7h9z', delay: 1 },
  { id: 'show', path: 'M219 268H167', arrow: 'M160 268l7-4.5v9z', delay: 1.5 },
  { id: 'accounts', path: 'M381 268H439', delay: 1.5 },
]
export const CHIPS = [['HTTPS', 190, 47], ['publish', 410, 47], ['consume', 630, 47], ['insert', 850, 47], ['query', 610, 157]]
// Where a dot goes when it reaches the end of a line. The writer's line is the caller's (it waits in Kafka);
// every third insert sends one dot on to a reader, by turns.
export function nextLine(line, inserts) {
  if (line === 'send') return 'publish'
  if (line === 'consume') return 'insert'
  if (line === 'query') return 'show'
  if (line === 'insert' && inserts % 3 === 0) return inserts % 2 ? 'investigate' : 'query'
  return null
}
export const travelTime = line => line === 'investigate' || line === 'query' ? 1300 : 480
