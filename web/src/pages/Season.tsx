import { useState, type ReactNode } from 'react'
import { CartesianGrid, LabelList, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { useApi, type Fact, type SeasonData, type Teammate, type Versus } from '../api'
import { AnswerCard, Detail, Panel, SrTable, TableWrap, Tile, Toggle, tooltipStyle } from '../components/ui'
import { pct, signed } from '../format'
import { dimmed, factColour, teamColour, teamKey } from '../teams'

type View = 'drivers' | 'constructors'
const TOP = 10

export default function Season({ team, picker }: { team: string | null; picker: (season: number | null) => ReactNode }) {
  const seasons = useApi<number[]>('/api/seasons')
  const [year, setYear] = useState<number | null>(null)
  const y = year ?? seasons.data?.[0] ?? null
  const s = useApi<SeasonData>(y != null ? `/api/season/${y}` : null)
  const [view, setView] = useState<View>('drivers')
  const d = s.data
  return (
    <main>
      <div className="pagebar">
        <h1>Season</h1>
        <select aria-label="Season" value={y ?? ''} onChange={e => setYear(Number(e.target.value))}>
          {seasons.data?.map(v => <option key={v} value={v}>{v}</option>)}
        </select>
        <Toggle label="Standings view" value={view} onChange={setView} options={{ drivers: 'Drivers', constructors: 'Constructors' }} />
        {picker(y)}
        {d && <span className="muted">After {d.rounds_run} rounds{d.rounds_total ? ` of ${d.rounds_total}` : ''}</span>}
      </div>
      {d && (
        <>
          <h2 className="headline">{d.hero.headline}</h2>
          <div className="wide"><span className="pill"><span className="badge">1</span>{d.hero.pill}</span></div>
        </>
      )}
      <Panel title="Headline" state={s} wide>{d && <Tiles d={d} />}</Panel>
      <Panel title={`Points race, top 5 ${view}`} state={s} wide>
        {d && (
          <>
            <p className="sub">{d.points_race.lead[view]}</p>
            <PointsRace d={d} view={view} team={team} />
            <Detail>
              <TableWrap><Standings d={d} view={view} team={team} /></TableWrap>
              <p className="muted">Points include sprint races.</p>
            </Detail>
          </>
        )}
      </Panel>
      {team && d && <Panel title="Your team" state={s} wide><VersusAbove d={d} team={team} /></Panel>}
      <Panel title="Quick facts" state={s} wide>
        {d && (
          <>
            <p className="sub">Answers to the arguments fans have every weekend.</p>
            <div className="answers facts3">{d.facts.map(f => <FactCard key={f.id} f={f} />)}</div>
          </>
        )}
      </Panel>
      <Panel title="Head-to-head" state={s} wide>{d && <H2H d={d} team={team} />}</Panel>
      <Panel title="Winners by round (grid slot they started from)" state={s} wide>
        {d && (
          <div className="chips">
            {d.winners.map(w => (
              <span key={w.round} className={`chip${dimmed(team, w.team) ? ' dim' : ''}`} title={w.race_name}>
                <span className="dot" style={{ background: teamColour(w.team) }} />R{w.round} {w.driver_code} from P{w.grid}
              </span>
            ))}
          </div>
        )}
      </Panel>
    </main>
  )
}

function Tiles({ d }: { d: SeasonData }) {
  const { driver_leader: dl, constructor_leader: cl, title, so_far } = d.tiles
  return (
    <div className="tiles">
      <Tile label="Drivers' leader" value={dl.name} note={`${dl.points} pts, +${dl.gap} on ${dl.second ?? 'nobody'}`} />
      <Tile label="Constructors' leader" value={cl.name} note={`${cl.points} pts, +${cl.gap} on ${cl.second ?? 'nobody'}`} />
      <Tile
        label="Drivers' title"
        value={title.status === 'decided' ? 'Decided' : 'Still open'}
        note={`Gap ${title.gap} pts, ${title.points_available} pts left (${title.rounds_left} rounds, sprints included)`}
      />
      <Tile label="Races run" value={so_far.races}
        note={`Across them: ${so_far.safety_cars} safety-car periods; rain in ${so_far.wet_races} races`} />
    </div>
  )
}

function PointsRace({ d, view, team }: { d: SeasonData; view: View; team: string | null }) {
  const series = d.points_race[view]
  const rows = d.points_race.rounds.map((round, i) => ({ round, ...Object.fromEntries(series.map(s => [s.name, s.cumulative[i]])) }))
  const seen = new Set<string>()
  // direct-label only lines whose end points sit apart; the legend names the rest
  const top = Math.max(1, ...series.map(s => s.cumulative.at(-1) ?? 0))
  const labelled = new Set<string>()
  let last = Infinity
  for (const s of [...series].sort((a, b) => (b.cumulative.at(-1) ?? 0) - (a.cumulative.at(-1) ?? 0))) {
    const v = s.cumulative.at(-1) ?? 0
    if (last - v >= top * 0.06) { labelled.add(s.name); last = v }
  }
  return (
    <>
      <ResponsiveContainer width="100%" height={300}>
        <LineChart data={rows} margin={{ top: 8, right: 56, bottom: 16, left: 8 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis dataKey="round" stroke="var(--muted)" tickLine={false}
            label={{ value: 'Round', position: 'insideBottom', offset: -10, fill: 'var(--muted)', fontSize: 12 }} />
          <YAxis stroke="var(--muted)" tickLine={false} width={48}
            label={{ value: 'Points (cumulative)', angle: -90, position: 'insideLeft', fill: 'var(--muted)', fontSize: 12, style: { textAnchor: 'middle' } }} />
          <Tooltip contentStyle={tooltipStyle} labelFormatter={r => `Round ${r}`} itemSorter={i => -Number(i.value)} />
          <Legend iconSize={10} wrapperStyle={{ paddingTop: 12 }} />
          {series.map(s => {
            const k = teamKey(s.team)
            const dash = seen.has(k) ? '6 4' : undefined                    // second driver of a team is dashed
            seen.add(k)
            return (
              <Line key={s.name} dataKey={s.name} stroke={teamColour(s.team)} strokeWidth={2} strokeDasharray={dash}
                dot={false} strokeOpacity={dimmed(team, s.team) ? 0.2 : 1} isAnimationActive={false}>
                <LabelList dataKey={s.name} content={p => p.index === rows.length - 1 && labelled.has(s.name)
                  ? <text x={Number(p.x) + 6} y={Number(p.y) + 4} fill="var(--text)" fontSize={11}>{s.name}</text> : null} />
              </Line>
            )
          })}
        </LineChart>
      </ResponsiveContainer>
      <SrTable caption="Cumulative points by round" head={['Round', ...series.map(s => s.name)]}
        rows={rows.map(r => [r.round, ...series.map(s => (r as Record<string, number>)[s.name])])} />
    </>
  )
}

function Standings({ d, view, team }: { d: SeasonData; view: View; team: string | null }) {
  const all = view === 'drivers' ? d.drivers : d.constructors
  const [open, setOpen] = useState(false)
  const teamOf = (r: (typeof all)[number]) => ('team' in r ? r.team : r.constructor_name)
  // collapsed: top 10, plus the highlighted team's rows wherever they sit
  const rows = open ? all : all.filter((r, k) => k < TOP || (team != null && !dimmed(team, teamOf(r))))
  return (
    <>
    <table className="table">
      <thead>
        <tr>
          <th>#</th><th>{view === 'drivers' ? 'Driver' : 'Team'}</th>
          <th className="num">Pts</th><th className="num">Wins</th><th className="num">Podiums</th>
          <th className="num">Poles</th><th className="num">DNFs</th><th className="num">Avg places gained</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(r => {
          const name = 'driver_name' in r ? r.driver_name : r.constructor_name
          const t = teamOf(r)
          return (
            <tr key={name} className={dimmed(team, t) ? 'dim' : ''}>
              <td>{r.position}</td>
              <td><span className="swatch" style={{ background: teamColour(t) }} />{name}</td>
              <td className="num">{r.points}</td><td className="num">{r.wins}</td><td className="num">{r.podiums}</td>
              <td className="num">{r.poles}</td><td className="num">{r.dnfs}</td>
              <td className="num">{signed(r.avg_places_gained)}</td>
            </tr>
          )
        })}
      </tbody>
    </table>
    {all.length > TOP && (
      <button className="more" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        {open ? `Show top ${TOP} only` : `Show all ${all.length} ${view}`}
      </button>
    )}
    </>
  )
}

const ROW = { display: 'flex', alignItems: 'center', gap: 6, fontSize: 12 } as const

function Key({ items }: { items: [string, string][] }) {
  return <div className="legend small">{items.map(([c, t]) => (
    <span key={t}><span className="dot" style={{ background: c }} />{t}</span>
  ))}</div>
}

function FactChart({ f }: { f: Fact }) {
  const col = factColour(f.colour)
  const rows = f.chart.rows as any[] // shape depends on chart.kind
  const k = f.chart.kind
  if (k === 'squares') return (
    <>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 3 }}>
        {rows.map((r, i) => <span key={i} title={r.label} style={{ width: 14, height: 14, borderRadius: 3, background: r.on ? col : 'var(--line)' }} />)}
      </div>
      <Key items={[[col, 'won from pole'], ['var(--line)', 'won from further back']]} />
    </>
  )
  if (k === 'split') return (
    <>
      <div style={{ display: 'flex', height: 28, borderRadius: 6, overflow: 'hidden', gap: 1 }}>
        {rows.map(r => (
          <span key={r.code} title={`${r.code} ${r.value}`} style={{ flex: r.value, background: teamColour(r.team), color: '#14181f', fontSize: 11, fontWeight: 700, display: 'flex', alignItems: 'center', justifyContent: 'center', overflow: 'hidden', whiteSpace: 'nowrap' }}>
            {r.value >= 3 ? `${r.code} ${r.value}` : ''}
          </span>
        ))}
      </div>
      <Key items={rows.filter(r => r.value < 3).map(r => [teamColour(r.team), `${r.code} ${r.value}`])} />
    </>
  )
  if (k === 'range') {
    const r = rows[0]
    const dot = (fill: boolean) => <span style={{ width: 10, height: 10, borderRadius: '50%', border: `2px solid ${col}`, background: fill ? col : 'transparent', flex: 'none' }} />
    return (
      <div style={ROW}>
        {dot(false)}<span>started P{r.from}</span>
        <span style={{ flex: 1, height: 2, background: col, minWidth: 12 }} />
        {dot(true)}<span>finished P{r.to}</span>
      </div>
    )
  }
  if (k === 'bars') {
    const max = Math.max(...rows.map(r => r.value), 1e-9)
    const fmt = (v: number) => f.id === 'reliability' ? pct(v) : f.id === 'sunday' ? signed(v) : String(v)
    return (
      <div style={{ display: 'grid', gap: 4 }}>
        {rows.map(r => (
          <div key={r.label} title={`${r.label}: ${fmt(r.value)}`} style={{ display: 'grid', gridTemplateColumns: 'minmax(60px, 38%) 1fr 48px', gap: 8, alignItems: 'center', fontSize: 14 }}>
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.label}</span>
            <span style={{ height: 8, borderRadius: 4, width: `${(r.value / max) * 100}%`, background: r.team ? teamColour(r.team) : col }} />
            <span style={{ textAlign: 'right' }}>{fmt(r.value)}</span>
          </div>
        ))}
      </div>
    )
  }
  if (k === 'diverging') {
    const max = Math.max(...rows.map(r => Math.abs(r.value)), 1)
    return (
      <>
        <div style={{ display: 'grid', gap: 4 }}>
          {rows.map(r => {
            const w = `${(Math.abs(r.value) / max) * 50}%`
            const pos = r.value >= 0
            return (
              <div key={r.label} style={{ position: 'relative', height: 16, fontSize: 11 }} title={`${r.label} ${signed(r.value, 0)}s`}>
                <span style={{ position: 'absolute', left: '50%', top: 0, bottom: 0, width: 1, background: 'var(--muted)' }} />
                <span style={{ position: 'absolute', top: 2, bottom: 2, width: w, [pos ? 'left' : 'right']: '50%', background: pos ? '#FFD12E' : '#e10600', borderRadius: 3 }} />
                <span style={{ position: 'absolute', top: 0, [pos ? 'left' : 'right']: 0, color: 'var(--muted)' }}>{r.label} {signed(r.value, 0)}s</span>
              </div>
            )
          })}
        </div>
        <Key items={[['#FFD12E', 'time gained'], ['#e10600', 'time lost']]} />
      </>
    )
  }
  if (k === 'rings') return (
    <div style={{ display: 'flex', gap: 16, justifyContent: 'center' }}>
      {rows.map(r => (
        <div key={r.label} style={{ textAlign: 'center', fontSize: 12 }}>
          <svg width="72" height="72" viewBox="0 0 36 36" role="img" aria-label={`${r.label} ${pct(r.value)}`}>
            <circle cx="18" cy="18" r="14" fill="none" stroke="var(--line)" strokeWidth="5" />
            <circle cx="18" cy="18" r="14" fill="none" stroke={col} strokeWidth="5" pathLength="100" strokeDasharray={`${r.value * 100} 100`} transform="rotate(-90 18 18)" />
            <text x="18" y="21" textAnchor="middle" fontSize="8" fontWeight="700" fill="var(--text)">{pct(r.value)}</text>
          </svg>
          <div>{r.label}</div>
        </div>
      ))}
    </div>
  )
  if (k === 'columns') {
    const max = Math.max(...rows.map(r => r.sc + r.vsc), 1)
    return (
      <>
        <div style={{ display: 'flex', alignItems: 'flex-end', gap: 2, height: 60 }}>
          {rows.map((r, i) => (
            <span key={i} title={`${r.label}: ${r.sc} SC, ${r.vsc} VSC`} style={{ flex: 1, minWidth: 3, display: 'flex', flexDirection: 'column-reverse', height: '100%', justifyContent: 'flex-start' }}>
              <span style={{ height: `${(r.sc / max) * 100}%`, background: '#FFD12E' }} />
              <span style={{ height: `${(r.vsc / max) * 100}%`, background: '#FFE98A' }} />
            </span>
          ))}
        </div>
        <Key items={[['#FFD12E', 'safety car'], ['#FFE98A', 'virtual safety car']]} />
      </>
    )
  }
  return null
}

// numbers from the API can arrive unrounded; the screen-reader table shows them as a fan would read them
const cell = (c: unknown) => typeof c === 'number' && !Number.isInteger(c) ? c.toFixed(2) : String(c ?? '')

function FactCard({ f }: { f: Fact }) {
  const col = factColour(f.colour)
  return (
    <AnswerCard figure={<span style={{ color: col }}>{f.figure}</span>} sentence={f.sentence} colour={col}>
      <FactChart f={f} />
      <SrTable caption={f.sentence} head={f.detail.head} rows={f.detail.rows.map(r => r.map(cell))} />
    </AnswerCard>
  )
}

function H2H({ d, team }: { d: SeasonData; team: string | null }) {
  const [mode, setMode] = useState<'teammates' | 'drivers'>('teammates')
  return (
    <>
      <p className="sub">Teammates drive the same car, so this is the fairest fight in F1.</p>
      <Toggle label="Head-to-head view" value={mode} onChange={setMode} options={{ teammates: 'Teammates', drivers: 'Driver vs driver' }} />
      <div style={{ marginTop: 12 }}>
        {mode === 'teammates' ? (
          <div className="answers">{d.h2h.map(t => <TeammateCard key={`${t.a.code}${t.b.code}`} t={t} dim={dimmed(team, t.team)} />)}</div>
        ) : <DriverVs key={d.year} d={d} />}
      </div>
    </>
  )
}

const pair = (a: ReactNode, label: string, b: ReactNode) => (
  <div style={{ display: 'grid', gridTemplateColumns: '28px 1fr 28px', alignItems: 'center', fontSize: 13, textAlign: 'center' }}>
    <b>{a}</b><span className="muted">{label}</span><b>{b}</b>
  </div>
)

function TeammateCard({ t, dim }: { t: Teammate; dim: boolean }) {
  const col = teamColour(t.team)
  const w = Math.min(Math.abs(t.gap) / 0.5, 1) * 50 // percent of the full width
  const faster = t.gap > 0 ? 'b' : 'a'
  return (
    <div className="answer" style={{ borderTopColor: col, opacity: dim ? 0.35 : 1 }}>
      <div className="muted">{t.team_name}</div>
      <div style={{ fontWeight: 600, margin: '2px 0 8px' }}>{t.a.name} vs {t.b.name}</div>
      {pair(t.q[0], 'ahead in qualifying', t.q[1])}
      {pair(t.r[0], 'ahead at the flag', t.r[1])}
      <div role="img" aria-label={t.sentence} style={{ position: 'relative', height: 8, background: 'var(--line)', borderRadius: 4, margin: '10px 0 4px' }}>
        <span style={{ position: 'absolute', top: 0, bottom: 0, width: `${w}%`, background: col, borderRadius: 4, ...(faster === 'a' ? { right: '50%' } : { left: '50%' }) }} />
        <span style={{ position: 'absolute', left: '50%', top: -2, bottom: -2, width: 1, background: 'var(--muted)' }} />
      </div>
      <div style={{ fontSize: 12 }}>{t.sentence}</div>
      <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>retirements {t.dnf[0]} – {t.dnf[1]}</div>
    </div>
  )
}

function DriverVs({ d }: { d: SeasonData }) {
  const [pa, setA] = useState<string | null>(null)
  const [pb, setB] = useState<string | null>(null)
  const a = pa ?? d.drivers[0]?.driver_code
  const b = pb ?? d.drivers[1]?.driver_code
  const v = useApi<Versus>(a && b ? `/api/h2h/${d.year}?a=${a}&b=${b}` : null)
  const sel = (label: string, val: string | undefined, set: (c: string) => void) => (
    <select aria-label={label} value={val ?? ''} onChange={e => set(e.target.value)}>
      {d.drivers.map(r => <option key={r.driver_code} value={r.driver_code}>{r.driver_name}</option>)}
    </select>
  )
  const x = v.data
  return (
    <>
      <div className="pagebar" style={{ marginBottom: 12 }}>{sel('Driver A', a, setA)}<span className="muted">vs</span>{sel('Driver B', b, setB)}</div>
      {v.error ? <p className="err">Couldn't load this comparison. <button onClick={v.retry}>Try again</button></p> : !x ? <p className="muted">Loading…</p> : (
        <>
          <div style={{ textAlign: 'center', margin: '4px 0 12px' }}>
            <div style={{ fontSize: 26, fontWeight: 700 }}>{x.a.name.split(' ').pop()} {x.score[0]}–{x.score[1]} {x.b.name.split(' ').pop()}</div>
            <div className="muted">races finished ahead</div>
          </div>
          <div style={{ display: 'grid', gap: 6, maxWidth: 560, margin: '0 auto' }}>
            {x.bars.map(r => {
              const m = Math.max(r.a ?? 0, r.b ?? 0, 1e-9)
              const bar = (val: number | null, c: string, left: boolean) => (
                <span style={{ display: 'flex', alignItems: 'center', gap: 6, flexDirection: left ? 'row-reverse' : 'row', justifyContent: 'flex-start' }}>
                  <span style={{ height: 10, borderRadius: 5, width: `${((val ?? 0) / m) * 100}%`, background: c, minWidth: val ? 2 : 0 }} />
                  <span style={{ fontSize: 12 }}>{val ?? '–'}</span>
                </span>
              )
              return (
                <div key={r.label}>
                  <div className="muted" style={{ textAlign: 'center', fontSize: 12 }}>{r.label}</div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 4 }}>
                    {bar(r.a, teamColour(x.a.team), true)}{bar(r.b, teamColour(x.b.team), false)}
                  </div>
                </div>
              )
            })}
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 3, marginTop: 14 }}>
            {x.strip.map(r => {
              const ahead = r.a != null && r.b != null && r.a !== r.b ? (r.a < r.b ? x.a : x.b) : null
              return (
                <span key={r.round} title={`${r.name}: ${x.a.code} ${r.a ?? 'DNF'}, ${x.b.code} ${r.b ?? 'DNF'}`}
                  style={{ width: 26, height: 22, borderRadius: 4, fontSize: 11, display: 'flex', alignItems: 'center', justifyContent: 'center', background: ahead ? teamColour(ahead.team) : 'var(--line)', color: ahead ? '#14181f' : 'var(--muted)' }}>{r.round}</span>
              )
            })}
          </div>
          <Detail>
            <TableWrap>
              <table className="table">
                <thead><tr><th>Round</th><th>Race</th><th>{x.a.code}</th><th>{x.b.code}</th></tr></thead>
                <tbody>{x.strip.map(r => <tr key={r.round}><td>{r.round}</td><td>{r.name}</td><td>{r.a ?? 'DNF'}</td><td>{r.b ?? 'DNF'}</td></tr>)}</tbody>
              </table>
            </TableWrap>
          </Detail>
        </>
      )}
    </>
  )
}

function VersusAbove({ d, team }: { d: SeasonData; team: string }) {
  const i = d.constructors.findIndex(c => teamKey(c.constructor_name) === team)
  if (i < 0) return <p className="muted">This team didn't race in {d.year}.</p>
  const me = d.constructors[i]
  if (i === 0) {
    const next = d.constructors[1]
    return <p>{me.constructor_name} lead the constructors{next ? ` by ${me.points - next.points} points over ${next.constructor_name}` : ''}.</p>
  }
  const above = d.constructors[i - 1]
  return (
    <p>
      {me.constructor_name} are P{me.position}, {above.points - me.points} points behind {above.constructor_name}.
      {' '}Wins {me.wins} vs {above.wins}, podiums {me.podiums} vs {above.podiums}, DNFs {me.dnfs} vs {above.dnfs}.
    </p>
  )
}
