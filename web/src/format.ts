export const pct = (x: number | null | undefined, digits = 0) => (x == null ? '–' : `${(x * 100).toFixed(digits)}%`)

export const gap = (ms: number | null | undefined) => (ms == null ? '' : ms === 0 ? 'Leader' : `+${(ms / 1000).toFixed(1)}s`)

export const signed = (x: number, digits = 1) => `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x).toFixed(digits)}`

export const range = (r: [number, number] | null) =>
  r == null ? '–' : Math.round(r[0]) === Math.round(r[1]) ? `${Math.round(r[0])}` : `${Math.round(r[0])} to ${Math.round(r[1])}`

/** Split text around whole-word matches of terms (longest first), so the caller can emphasise them. */
export function splitTerms(text: string, terms: string[]): { text: string; term: boolean }[] {
  const t = [...new Set(terms.filter(Boolean))].sort((a, b) => b.length - a.length)
  if (!t.length) return [{ text, term: false }]
  const esc = t.map(s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const re = new RegExp(`(?<![\\p{L}\\d])(${esc.join('|')})(?![\\p{L}\\d])`, 'u')
  return text.split(re).filter(Boolean).map(s => ({ text: s, term: t.includes(s) }))
}

export type Stint = [compound: string, first: number, last: number]

/** Each stint's share of the race distance (laps run in the stint / total laps). */
export const stintWidths = (stints: Stint[], laps: number) =>
  stints.map(([c, from, to]) => ({ c, from, to, w: (to - from + 1) / laps }))

export const PAGE_IDS = ['race', 'season', 'strategy', 'replay'] as const
export type PageId = (typeof PAGE_IDS)[number]

/** "#replay/2025_12_silverstone" -> page + optional argument; anything unknown opens the race weekend. */
export function parseHash(hash: string): { page: PageId; arg: string | null } {
  const [p, ...rest] = hash.replace(/^#/, '').split('/')
  const page = (PAGE_IDS as readonly string[]).includes(p) ? (p as PageId) : null
  return page ? { page, arg: rest.join('/') || null } : { page: 'race', arg: null }
}
