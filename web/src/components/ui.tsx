import type { ReactNode } from 'react'
import type { ApiState } from '../api'
import { splitTerms, stintWidths, type Stint } from '../format'
import { TYRE_NAME, tyreColour } from '../teams'

export const tooltipStyle = { background: '#25272b', border: '1px solid #3a3d44', borderRadius: 8, color: '#f4f4f5' }

export function Panel({ title, state, children, wide }: { title: string; state: ApiState<unknown>; children: ReactNode; wide?: boolean }) {
  return (
    <section className={`panel${wide ? ' wide' : ''}`} aria-busy={state.loading}>
      <h3>{title}</h3>
      {state.error ? (
        <p className="err">Couldn't load {title.toLowerCase()}. <button onClick={state.retry}>Try again</button></p>
      ) : state.data === undefined ? (
        <p className="muted">Loading…</p>
      ) : (
        children
      )}
    </section>
  )
}

export function Tile({ label, value, note }: { label: string; value: ReactNode; note?: ReactNode }) {
  return (
    <div className="tile">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {note && <div className="note">{note}</div>}
    </div>
  )
}

export function Toggle<T extends string>({ value, onChange, options, label }: { value: T; onChange: (v: T) => void; options: Record<T, string>; label: string }) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {(Object.keys(options) as T[]).map(k => (
        <button key={k} aria-pressed={k === value} onClick={() => onChange(k)}>{options[k]}</button>
      ))}
    </div>
  )
}

/** Screen-reader table for a chart. The wrapper clips it (a table ignores height on itself). */
export function SrTable({ caption, head, rows }: { caption: string; head: string[]; rows: (string | number)[][] }) {
  return (
    <div className="sr">
      <table>
        <caption>{caption}</caption>
        <thead><tr>{head.map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
      </table>
    </div>
  )
}

/** Text with the given names in bold; a name mapped to a colour also gets its team dot. */
export function Emph({ text, terms }: { text: string; terms: Record<string, string | null> }) {
  return <>{splitTerms(text, Object.keys(terms)).map((p, i) => !p.term ? p.text : (
    <strong key={i} className="term">{terms[p.text] && <span className="dot" style={{ background: terms[p.text]! }} />}{p.text}</strong>
  ))}</>
}

export function Detail({ summary = 'See the detail', open, children }: { summary?: string; open?: boolean; children: ReactNode }) {
  return <details className="detail" open={open}><summary>{summary}</summary><div className="detail-body">{children}</div></details>
}

export function AnswerCard({ figure, sentence, colour, children }: { figure: ReactNode; sentence: ReactNode; colour: string; children?: ReactNode }) {
  return (
    <div className="answer" style={{ borderTopColor: colour }}>
      <div className="figure">{figure}</div>
      <div className="sentence">{sentence}</div>
      {children}
    </div>
  )
}

export function TyreBar({ stints, laps, pits }: { stints: Stint[]; laps: number; pits?: number[] }) {
  const label = stints.map(([c, a, b]) => `${TYRE_NAME[c] ?? c} laps ${a}\u2013${b}`).join(', ')
  const bar = (
    <div className="tyrebar" role="img" aria-label={label + (pits?.length ? `; pit on lap ${pits.join(' and ')}` : '')}>
      {stintWidths(stints, laps).map((s, i) => (
        <span key={i} style={{ flex: s.w, background: tyreColour(s.c), color: 'MH'.includes(s.c) ? '#14181f' : '#fff' }}>{s.c}</span>
      ))}
    </div>
  )
  if (!pits?.length) return bar
  // plan bars: each pit lap gets a red marker with its lap number above the bar
  return (
    <div className="tyrebar-pits">
      {bar}
      {pits.map(p => (
        <span key={p} className="pit-mark" style={{ left: `${(p / laps) * 100}%` }} aria-hidden><b>Pit L{p}</b></span>
      ))}
    </div>
  )
}

const stopwatch = (
  <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden><circle cx="8" cy="9" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.8" />
    <path d="M8 9V6M6.5 1.8h3" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
)
// small badge in front of each track chip, as in the Fan Hub mock-up
const CHIP_ICON: Record<string, ReactNode> = { sc: 'SC', stops: stopwatch, overtaking: '\u2194', rain: '\u2602' }

export function Chips({ items }: { items: { kind: string; text: string }[] }) {
  return (
    <div className="chips">{items.map(c => (
      <span key={c.kind + c.text} className="chip">
        {CHIP_ICON[c.kind] != null && <span className={`chip-icon ${c.kind}`} aria-hidden>{CHIP_ICON[c.kind]}</span>}{c.text}
      </span>
    ))}</div>
  )
}

export const TableWrap = ({ children }: { children: ReactNode }) => <div className="table-wrap">{children}</div>
