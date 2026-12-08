import { useEffect, useRef, useState, type ReactNode } from 'react'
import { CartesianGrid, Legend, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { useApi, type Race, type ReplayData } from '../api'
import { Emph, Panel, TableWrap } from '../components/ui'
import { gap } from '../format'
import { dimmed, teamColour, teamKey, TYRE, TYRE_NAME } from '../teams'
import { tooltipStyle } from '../components/ui'

const TYRE_LETTER: Record<string, string> = { SOFT: 'S', MEDIUM: 'M', HARD: 'H', INTERMEDIATE: 'I', WET: 'W' }

export default function Replay({ team, picker, initialRace }: { team: string | null; picker: (season: number | null) => ReactNode; initialRace?: string | null }) {
  const seasons = useApi<number[]>('/api/seasons')
  const [year, setYear] = useState<number | null>(initialRace ? Number(initialRace.slice(0, 4)) || null : null)
  const y = year ?? seasons.data?.[0] ?? null
  const races = useApi<Race[]>(y != null ? `/api/races?season=${y}` : null)
  const [picked, setPicked] = useState<string | null>(initialRace ?? null)
  const raceId = picked && races.data?.some(r => r.race_id === picked) ? picked : races.data?.at(-1)?.race_id ?? null
  const rep = useApi<ReplayData>(raceId ? `/api/replay/${raceId}` : null)
  return (
    <main className="replay">
      <div className="pagebar">
        <h1>Race Replay</h1>
        <select aria-label="Season" value={y ?? ''} onChange={e => { setYear(Number(e.target.value)); setPicked(null) }}>
          {seasons.data?.map(v => <option key={v} value={v}>{v}</option>)}
        </select>
        <select aria-label="Race" value={raceId ?? ''} onChange={e => setPicked(e.target.value)}>
          {races.data?.map(r => <option key={r.race_id} value={r.race_id}>R{r.round} {r.race_name}</option>)}
        </select>
        {picker(y)}
      </div>
      {raceId && rep.data?.race_id === raceId
        ? <ReplayView key={raceId} d={rep.data} team={team} />
        : rep.error
          ? <Panel title="Race Replay" state={{ ...rep, error: undefined, data: true }} wide><p className="err">{rep.error} <button onClick={rep.retry}>Try again</button></p></Panel>
          : <Panel title="Race Replay" state={{ ...rep, data: undefined }} wide>{null}</Panel>}
    </main>
  )
}

function ReplayView({ d, team }: { d: ReplayData; team: string | null }) {
  const n = d.laps.length
  const [i, setI] = useState(0)
  const [playing, setPlaying] = useState(false)
  useEffect(() => {
    if (!playing) return
    const t = setInterval(() => setI(x => Math.min(x + 1, n - 1)), 350)
    return () => clearInterval(t)
  }, [playing, n])
  useEffect(() => { if (i >= n - 1) setPlaying(false) }, [i, n])
  const lap = d.laps[i]
  const rows = d.laps.map((l, k) => ({ lap: l, ...Object.fromEntries(d.drivers.map(dr => [dr.code, d.positions[dr.code][k]])) }))
  const seen = new Set<string>()
  const ok = { loading: false, retry: () => {}, data: d }
  const codes = Object.fromEntries(d.drivers.map(dr => [dr.code, teamColour(dr.team)]))   // driver code -> team colour
  const strip = useRef<HTMLDivElement>(null)
  useEffect(() => { strip.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ inline: 'center', block: 'nearest' }) }, [i])
  const go = (k: number) => { setPlaying(false); setI(Math.max(0, Math.min(n - 1, k))) }
  return (
    <>
      {d.headline && <h2 className="headline">{d.headline}</h2>}
      <div className="wide lapbar">
        <button className="primary" aria-label={playing ? 'Pause' : 'Play'} onClick={() => { if (i >= n - 1) setI(0); setPlaying(p => !p) }}>{playing ? 'Pause' : 'Play'}</button>
        <button aria-label="Previous lap" onClick={() => go(i - 1)} disabled={i === 0}>‹</button>
        <div className="laps" ref={strip} role="group" aria-label="Lap">
          {d.laps.map((l, k) => (
            <button key={l} aria-pressed={k === i} aria-label={`Lap ${l}`} onClick={() => go(k)}
              className={d.neutralised.some(p => l >= p.from_lap && l <= p.to_lap) ? 'sc' : undefined}>{l}</button>
          ))}
        </div>
        <button aria-label="Next lap" onClick={() => go(i + 1)} disabled={i >= n - 1}>›</button>
      </div>
      <Panel title={`Leaderboard, lap ${lap} of ${d.laps[n - 1]}`} state={ok}>
        <TableWrap>
        <table className="table tower">
          <thead><tr><th className="num">Pos</th><th>Driver</th><th className="num">Gap to leader</th><th className="num">Interval</th><th>Tire, laps on it</th></tr></thead>
          <tbody>
            {d.order[i].map(p => (
              <tr key={p.driver} className={dimmed(team, p.team) ? 'dim' : ''}>
                <td className="num"><b>{p.pos}</b></td>
                <td><span className="swatch" style={{ background: teamColour(p.team) }} /><b>{p.driver}</b>{p.pitted ? <span className="tag">PIT</span> : null}</td>
                <td className="num">{gap(p.gap_ms)}</td>
                <td className="num">{p.interval_ms == null ? '' : `+${(p.interval_ms / 1000).toFixed(1)}s`}</td>
                <td><span className="tyre" title={TYRE_NAME[TYRE_LETTER[p.compound]] ?? p.compound} style={{ background: TYRE[p.compound] ?? TYRE.UNKNOWN }}>{TYRE_LETTER[p.compound] ?? '?'}</span> {p.tyre_age} {p.tyre_age === 1 ? 'lap' : 'laps'}</td>
              </tr>
            ))}
          </tbody>
        </table>
        </TableWrap>
      </Panel>
      <Panel title="Key moments (click to jump)" state={ok}>
        {d.moments.length === 0 ? <p className="muted">No lead changes or safety-car stops in this race.</p> : (
          <ul className="moments">
            {d.moments.map(m => (
              <li key={`${m.lap}${m.text}`}><button onClick={() => go(d.laps.indexOf(m.lap))} aria-pressed={m.lap === lap}>
                <strong>Lap {m.lap}</strong> <Emph text={m.text} terms={codes} />
              </button></li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title="Positions over the race (shaded: safety car or VSC)" state={ok} wide>
        <ResponsiveContainer width="100%" height={560}>
          <LineChart data={rows} margin={{ top: 8, right: 48, bottom: 16, left: 8 }}
            onClick={e => { const l = Number(e?.activeLabel); if (!Number.isNaN(l)) go(d.laps.indexOf(l)) }}>
            <CartesianGrid stroke="var(--grid)" vertical={false} />
            <XAxis dataKey="lap" type="number" domain={['dataMin', 'dataMax']} stroke="var(--muted)" tickLine={false}
              label={{ value: 'Lap', position: 'insideBottom', offset: -10, fill: 'var(--muted)', fontSize: 12 }} />
            <YAxis reversed domain={[1, d.drivers.length]} ticks={Array.from({ length: d.drivers.length }, (_, k) => k + 1)} interval={0}
              stroke="var(--muted)" tickLine={false} width={40} fontSize={11}
              label={{ value: 'Position', angle: -90, position: 'insideLeft', fill: 'var(--muted)', fontSize: 12, style: { textAnchor: 'middle' } }} />
            <Tooltip contentStyle={tooltipStyle} labelFormatter={l => `Lap ${l}`} itemSorter={it => Number(it.value)} />
            <Legend iconSize={10} wrapperStyle={{ fontSize: 12, paddingTop: 12 }} />
            {d.neutralised.map(p => (
              <ReferenceArea key={`${p.kind}${p.from_lap}`} x1={p.from_lap} x2={p.to_lap} fill="var(--neutral)" label={{ value: p.kind, fill: 'var(--muted)', fontSize: 11, position: 'insideTop' }} />
            ))}
            <ReferenceLine x={lap} stroke="var(--accent)" strokeWidth={2} />
            {d.drivers.map(dr => {
              const k = teamKey(dr.team)
              const dash = seen.has(k) ? '6 4' : undefined
              seen.add(k)
              return <Line key={dr.code} dataKey={dr.code} stroke={teamColour(dr.team)} strokeWidth={dimmed(team, dr.team) ? 1 : 2.5}
                strokeOpacity={dimmed(team, dr.team) ? 0.2 : 1} strokeDasharray={dash} dot={false} connectNulls={false} isAnimationActive={false} />
            })}
          </LineChart>
        </ResponsiveContainer>
        <p className="muted" style={{ fontSize: 12 }}>Dashed line: the second driver of a team. Click the chart to jump to that lap.</p>
      </Panel>
    </>
  )
}
