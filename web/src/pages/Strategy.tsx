import { useState, type ReactNode } from 'react'
import { Area, AreaChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { useApi, type ApiState, type Circuit, type OddsData, type StrategyData, type WeekendData } from '../api'
import { AnswerCard, Chips, Detail, Panel, SrTable, TableWrap, Toggle, TyreBar } from '../components/ui'
import { pct, range, signed } from '../format'
import { dimmed, teamColour, TYRE } from '../teams'
import { tooltipStyle } from '../components/ui'

export default function Strategy({ team, picker }: { team: string | null; picker: (season: number | null | undefined) => ReactNode }) {
  const circuits = useApi<Circuit[]>('/api/circuits')
  const weekend = useApi<WeekendData>('/api/race-weekend')     // default to the next race's circuit
  const [picked, setPicked] = useState<string | null>(null)
  const nextId = weekend.data?.view === 'next' ? weekend.data.circuit_id : null
  const has = (c: string | null) => c != null && circuits.data?.some(x => x.circuit_id === c)
  const id = picked ?? (has(nextId) ? nextId : null) ?? (weekend.loading ? null : circuits.data?.[0]?.circuit_id ?? null)
  const [wet, setWet] = useState<'dry' | 'all'>('dry')
  const s = useApi<StrategyData>(id ? `/api/strategy/${id}?include_wet=${wet === 'all'}` : null)
  const d = s.data
  return (
    <main className="strategy">
      <div className="pagebar">
        <h1>Strategy</h1>
        <select aria-label="Circuit" value={id ?? ''} onChange={e => setPicked(e.target.value)}>
          {circuits.data?.map(c => <option key={c.circuit_id} value={c.circuit_id}>{c.circuit_name} ({c.races} {c.races === 1 ? 'race' : 'races'})</option>)}
        </select>
        <Toggle label="Races included" value={wet} onChange={setWet} options={{ dry: 'Dry races', all: 'Include wet' }} />
        {picker(weekend.data?.season)}        {/* teams of the current season */}
      </div>
      {d?.hero && <><h2 className="headline">{d.hero.sentence}</h2><div className="wide"><Chips items={d.hero.chips} /></div></>}
      {d && <Answers d={d} />}
      <Panel title="Weather to expect (pre-race, all races here)" state={s} wide>{d && <Weather d={d} />}</Panel>
      <Panel title="Tires used, by lap (share of cars on track)" state={s}>{d && <Tyres d={d} />}</Panel>
      <Panel title="Which plan worked" state={s}>{d && <Plans d={d} />}</Panel>
    </main>
  )
}

function Answers({ d }: { d: StrategyData }) {
  const best = d.sim?.plans[0]
  const w = d.weather
  const wet = w.wet_races > 0          // a 0% rain card says nothing
  if (!best && !wet) return null
  return (
    <div className="answers wide">
      {best && d.sim && (
        <AnswerCard colour="var(--accent)" figure="Best plan" sentence={best.share_sentence}>
          <TyreBar stints={best.stints} laps={d.sim.laps} pits={best.pits} />
        </AnswerCard>
      )}
      {wet && <AnswerCard colour="#3671C6" figure={w.rain.figure} sentence={w.rain.sentence} />}
    </div>
  )
}

function Weather({ d }: { d: StrategyData }) {
  const w = d.weather
  return (
    <>
      <p>{w.sentence}</p>
      <Detail open>
        <dl className="facts">
          <dt>Air temperature</dt><dd>{range(w.air_c)}°C</dd>
          <dt>Stops under a safety car or VSC</dt><dd>{pct(w.stops_under_neutralisation_share)}</dd>
        </dl>
      </Detail>
    </>
  )
}

function Tyres({ d }: { d: StrategyData }) {
  const t = d.tyres
  if (!t.laps.length) return <p className="muted">No stint data for these races.</p>
  const names = Object.keys(t.series)
  const rows = t.laps.map((lap, i) => ({ lap, ...Object.fromEntries(names.map(c => [c, t.series[c][i]])) }))
  const every = Math.max(1, Math.round(t.laps.length / 10))
  return (
    <>
      <p>{t.sentence}</p>
      <Detail open>
      <ResponsiveContainer width="100%" height={260}>
        <AreaChart data={rows} stackOffset="expand" margin={{ top: 4, right: 8, bottom: 16, left: 8 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis dataKey="lap" stroke="var(--muted)" tickLine={false}
            label={{ value: 'Lap', position: 'insideBottom', offset: -10, fill: 'var(--muted)', fontSize: 12 }} />
          <YAxis stroke="var(--muted)" tickLine={false} width={56} tickFormatter={v => pct(Number(v))}
            label={{ value: 'Share of cars', angle: -90, position: 'insideLeft', fill: 'var(--muted)', fontSize: 12, style: { textAnchor: 'middle' } }} />
          <Tooltip contentStyle={tooltipStyle} labelFormatter={l => `Lap ${l}`} formatter={v => pct(Number(v))} />
          {/* custom content: the default legend takes the panel-coloured stroke and disappears */}
          <Legend content={() => (
            <div className="legend" style={{ paddingTop: 12 }}>{names.map(c => (
              <span key={c}><span className="dot" style={{ background: TYRE[c] ?? TYRE.UNKNOWN }} />{c}</span>
            ))}</div>
          )} />
          {names.map(c => (
            <Area key={c} dataKey={c} stackId="1" type="stepAfter" stroke="var(--panel)" strokeWidth={2}
              fill={TYRE[c] ?? TYRE.UNKNOWN} fillOpacity={0.9} isAnimationActive={false} />
          ))}
        </AreaChart>
      </ResponsiveContainer>
      <SrTable caption="Share of cars on each compound, every few laps" head={['Lap', ...names]}
        rows={rows.filter((_, i) => i % every === 0).map(r => [r.lap, ...names.map(c => pct((r as Record<string, number>)[c]))])} />
      </Detail>
    </>
  )
}

function Plans({ d }: { d: StrategyData }) {
  return (
    <>
      {d.plans_sentence && <p>{d.plans_sentence}</p>}
      <Detail open>
      <TableWrap>
      <table className="table">
        <thead><tr><th>Plan</th><th className="num">Cars</th><th className="num">Places gained a race</th><th className="num">Podium rate</th></tr></thead>
        <tbody>
          {d.plans.map(p => (
            <tr key={p.strategy} className={p.low_n ? 'lown' : ''} title={p.low_n ? 'Fewer than 5 cars, so only a rough guide' : undefined}>
              <td>{p.strategy}</td><td className="num">{p.n}</td>
              <td className="num">{signed(p.places_gained_vs_expected)}</td><td className="num">{pct(p.podium_rate)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </TableWrap>
      <p className="muted">
        {d.pit_window ? `Pit window: half of all stops fall between lap ${Math.round(d.pit_window.p25)} and ${Math.round(d.pit_window.p75)} (median lap ${Math.round(d.pit_window.median_lap)}).` : 'No pit stops recorded here.'}
        {' '}Retirements, red-flag races and (unless included) wet races are left out.
      </p>
      <p className="muted">Places gained: how many places a car made up compared with a usual race from the same grid slot. Faded rows have fewer than 5 cars, so take them as a rough guide.</p>
      {d.sim && d.sim.plans.length > 0 && (
        <>
          <h3>Simulator: {d.sim.runs} simulated races</h3>
          <TableWrap>
            <table className="table">
              <thead><tr><th>Plan</th><th className="num">Fastest in</th></tr></thead>
              <tbody>{d.sim.plans.map(p => <tr key={p.plan}><td>{p.plan}</td><td className="num">{pct(p.share)}</td></tr>)}</tbody>
            </table>
          </TableWrap>
          {d.sim.extra_stop_s != null && <p className="muted">+{d.sim.extra_stop_s}s: what one extra stop costs.</p>}
        </>
      )}
      </Detail>
    </>
  )
}

export function Odds({ id, base, team }: { id: string; base: ApiState<OddsData>; team: string | null }) {
  const field = base.data?.field ?? []
  const [driver, setDriver] = useState<string | null>(null)
  const pick = field.find(f => f.driver_id === driver) ?? field[0]
  const [grid, setGrid] = useState<number | null>(null)       // committed slot: sent to the API
  const [drag, setDrag] = useState<number | null>(null)       // slot under the thumb while dragging
  const slot = drag ?? grid ?? pick?.grid ?? 1
  const wi = useApi<OddsData>(pick && grid != null ? `/api/odds/${id}?driver=${pick.driver_id}&grid=${grid}` : null)
  const r = wi.data?.what_if
  const w = r && (!r.available || (r.driver_id === pick?.driver_id && r.grid === grid)) ? r : undefined
  const commit = () => { if (drag != null) { setGrid(drag); setDrag(null) } }
  const chance = w?.available ? w.p_podium_after : pick?.p_podium
  const race = base.data?.race
  return (
    <Panel title="Podium odds (prediction model)" state={base} wide>
      {!race ? <p className="muted">The model hasn't priced a race at this circuit yet (it covers 2025 and 2026).</p> : (
        <div className="row" style={{ alignItems: 'flex-start' }}>
          <div style={{ flex: 2, minWidth: 280 }}>
            <p className="muted">Priced before the {race.season} {race.race_name}. Source: {{ rds: 'RDS', s3: 'weekly model file in S3', csv: 'model report file' }[base.data?.source ?? 'csv']}.</p>
            <div className="row">
              <select aria-label="Driver" value={pick?.driver_id ?? ''} onChange={e => { setDriver(e.target.value); setGrid(null); setDrag(null) }}>
                {field.map(f => <option key={f.driver_id} value={f.driver_id}>{f.driver_name}</option>)}
              </select>
              <label className="muted" htmlFor="grid">Start from P{slot}</label>
              <input id="grid" type="range" min={1} max={Math.max(field.length, 1)} step={1} value={slot}
                onChange={e => setDrag(Number(e.target.value))} onPointerUp={commit} onKeyUp={commit} onBlur={commit} />
            </div>
            <p><span className="big">{pct(chance)}</span> <span className="muted">podium chance{grid != null && w?.available ? ` (was ${pct(w.p_podium_before)} from P${pick?.grid})` : ''}</span></p>
            {w && !w.available && <p className="muted">{w.note}</p>}
            {wi.error && <p className="err">Couldn't run the what-if. <button onClick={wi.retry}>Try again</button></p>}
            <div className="bars">
              {field.slice(0, 8).map(f => (
                <div key={f.driver_id} className="row" style={{ opacity: dimmed(team, f.constructor_id) ? 0.35 : 1 }}>
                  <span style={{ width: 40 }}>{f.driver_code}</span>
                  <div className="bar" style={{ width: `${f.p_podium * 60}%`, background: teamColour(f.constructor_id) }} />
                  <span className="muted num">{pct(f.p_podium)}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </Panel>
  )
}
