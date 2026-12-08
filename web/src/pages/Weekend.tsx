import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useApi, type OddsData, type PlanStints, type StintTuple, type WeekendData, type WeekendRow } from '../api'
import { Chips, Detail, Panel, SrTable, TableWrap, TyreBar } from '../components/ui'
import { pct } from '../format'
import { dimmed, TYRE_NAME, teamColour, tyreColour } from '../teams'
import { Odds } from './Strategy'

const short = (name: string) => name.replace(' Grand Prix', '')
const op = (team: string | null, t: string) => ({ opacity: dimmed(team, t) ? 0.35 : 1 })

export default function Weekend({ team }: { team: string | null }) {
  const [round, setRound] = useState<number | null>(null)
  const state = useApi<WeekendData>(round == null ? '/api/race-weekend' : `/api/race-weekend?round=${round}`)
  const d = state.data
  // keep the last good round list so the strip still works after a round fails to load
  const [rounds, setRounds] = useState<WeekendData['rounds']>([])
  useEffect(() => { if (d) setRounds(d.rounds) }, [d])
  const odds = useApi<OddsData>(d?.view === 'next' ? `/api/odds/${d.circuit_id}` : null)
  const strip = useRef<HTMLDivElement>(null)
  const current = d?.round
  useEffect(() => {
    strip.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ inline: 'center', block: 'nearest' })
  }, [current, rounds.length])
  const next = d?.view === 'next'
  return (
    <main>
      <div className="pagebar">
        <h1>Race weekend</h1>
        <div className="rounds" ref={strip} role="group" aria-label="Round">
          {rounds.map(r => (
            <button key={r.round} aria-pressed={r.round === (d?.round ?? round)} onClick={() => setRound(r.round)}>
              <b>{r.run ? `R${r.round}` : 'Next'}</b><span>{short(r.name)}</span>
            </button>
          ))}
        </div>
      </div>
      {d && (
        <>
          <div className="kicker">{d.hero.kicker}</div>
          <h2 className="headline">{d.hero.headline}</h2>
          {d.hero.pill && <div className="wide"><span className="pill"><span className="badge">1</span>{d.hero.pill}</span></div>}
        </>
      )}
      {!d && <Panel title="Race weekend" state={state} wide>{null}</Panel>}
      {d && next && d.podium && <Podium d={d} team={team} />}
      {d && !next && <Past d={d} team={team} />}
      {d && <Track d={d} />}
      {d && next && d.plan && <Plan d={d} />}
      {d && next && (
        <div className="wide">
          {/* last year's priced race here: technical, so it sits behind the toggle */}
          <Detail summary="What if a driver started elsewhere? The model on last year's race here">
            <Odds key={d.circuit_id} id={d.circuit_id} base={odds} team={team} />
          </Detail>
        </div>
      )}
      {d && <p className="muted wide" style={{ fontSize: 12 }}>{d.footer}</p>}
    </main>
  )
}

function Podium({ d, team }: { d: WeekendData; team: string | null }) {
  const p = d.podium!
  return (
    <section className="panel">
      <h3>Who makes the podium in {p.place}?</h3>
      <p className="sub">Our prediction for Sunday. The bar is each driver's chance of a top-three finish.</p>
      {p.rows.map(r => (
        <div key={r.code} className="prow" style={op(team, r.team)}>
          <span>{r.name}</span>
          <div className="bar" style={{ width: `${r.p_podium * 100}%`, background: teamColour(r.team) }} />
          <strong className="num">{pct(r.p_podium)}</strong>
          {p.show_win && <span className="muted num">{pct(r.p_win)}</span>}
        </div>
      ))}
      {p.show_win && <p className="muted" style={{ fontSize: 12 }}>Right-hand column: chance to win.</p>}
      <Detail>
        <TableWrap>
          <table className="table">
            <thead><tr><th>Driver</th><th>Team</th><th className="num">Podium %</th>{p.show_win && <th className="num">Win %</th>}</tr></thead>
            <tbody>{p.field.map(r => (
              <tr key={r.code} style={op(team, r.team)}>
                <td><span className="swatch" style={{ background: teamColour(r.team) }} />{r.name}</td>
                <td>{r.team_name}</td><td className="num">{pct(r.p_podium)}</td>{p.show_win && <td className="num">{pct(r.p_win)}</td>}
              </tr>
            ))}</tbody>
          </table>
        </TableWrap>
        <p className="muted">
          {p.source === 'model'
            ? 'The LightGBM podium model priced this race.'
            : 'A form estimate: podium and win shares from the last eight races, newer races weighted more, plus earlier podiums at this track, scaled so podium chances add up to 3.'}
        </p>
      </Detail>
    </section>
  )
}

function Legend({ stints }: { stints: StintTuple[][] }) {
  const used = [...new Set(stints.flat().map(s => s[0]))]
  return (
    <div className="legend small">{used.map(c => (
      <span key={c}><span className="dot" style={{ background: tyreColour(c) }} />{TYRE_NAME[c] ?? c}</span>
    ))}</div>
  )
}

function Track({ d }: { d: WeekendData }) {
  const t = d.track
  const day = d.on_the_day
  return (
    <section className="panel">
      <h3>{t.name} in short</h3>
      <p><strong>{t.pole_sentence}</strong></p>
      <Chips items={t.chips} />
      {t.winners.length > 0 && (
        <>
          <h3 style={{ marginTop: 16 }}>Past winners and their tires</h3>
          {t.winners.map(w => (
            <div key={w.year} className="wrow">
              <span>{w.year}</span>
              <span><span className="swatch" style={{ background: teamColour(w.team) }} />{w.name}</span>
              <span className="muted">from P{w.grid}</span>
              <TyreBar stints={w.stints} laps={w.laps} />
            </div>
          ))}
          <Legend stints={t.winners.map(w => w.stints)} />
        </>
      )}
      {day && (
        <dl className="facts">
          <dt>Weather</dt><dd>{day.weather}</dd>
          <dt>Safety cars</dt><dd>{day.safety_cars}</dd>
          <dt>Virtual safety cars</dt><dd>{day.vscs}</dd>
          <dt>Red flags</dt><dd>{day.red_flags}</dd>
          <dt>Laps</dt><dd>{day.laps}</dd>
          <dt>Retirements</dt><dd>{day.retirements}</dd>
        </dl>
      )}
    </section>
  )
}

function Axis({ laps }: { laps: number }) {
  const ticks = [1, ...Array.from({ length: Math.floor(laps / 10) }, (_, i) => (i + 1) * 10).filter(x => laps - x >= 4), laps]
  return <div className="axis" aria-hidden>{ticks.map(l => <span key={l} style={{ left: `${((l - 0.5) / laps) * 100}%` }}>{l}</span>)}</div>
}

function Plan({ d }: { d: WeekendData }) {
  const p = d.plan!
  const bar = (x: PlanStints) => <><TyreBar stints={x.stints} laps={p.laps} pits={x.pits} /><Axis laps={p.laps} /></>
  return (
    <section className="panel wide">
      <h3>Best tire plan for {d.podium?.place ?? short(d.track.name)}</h3>
      <p><strong>{p.best.sentence}</strong></p>
      {bar(p.best)}
      <p className="muted">{p.best.share_sentence}</p>
      {p.b && (
        <>
          <p><strong>{p.b.title}</strong></p>
          {bar(p.b)}
          <p className="muted">{p.b.share_sentence}</p>
        </>
      )}
      {p.extra_stop_sentence && <p>{p.extra_stop_sentence}</p>}
      <Legend stints={[p.best.stints, ...(p.b ? [p.b.stints] : [])]} />
      <Detail>
        <TableWrap>
          <table className="table">
            <thead><tr><th>Plan</th><th className="num">Stops</th><th className="num">Fastest in</th></tr></thead>
            <tbody>
              {[['Best', p.best] as const, ...(p.b ? [['Plan B', p.b] as const] : [])].map(([n, x]) => (
                <tr key={n}><td>{n}: {x.stints.map(s => s[0]).join('-')}</td><td className="num">{x.pits.length}</td><td className="num">{pct(x.share)}</td></tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      </Detail>
    </section>
  )
}

const finishText = (f: number | null) => (f == null ? 'Out' : `P${f}`)

function Past({ d, team }: { d: WeekendData; team: string | null }) {
  const res = d.result
  return (
    <>
      {d.prediction ? <Prediction d={d} team={team} /> : <p className="muted wide">No model odds for this race.</p>}
      {res && <Result d={d} team={team} />}
    </>
  )
}

function Prediction({ d, team }: { d: WeekendData; team: string | null }) {
  const p = d.prediction!
  const c = p.cards
  const rows = d.result?.rows ?? []
  const tipped = new Set(p.rows.map(r => r.code))
  const finishers = rows.filter(r => r.finish != null && r.finish <= 10).sort((a, b) => a.finish! - b.finish!)
  const untipped = finishers.filter(r => !tipped.has(r.code))
  const H = 36, top = 50, W = 1000, xl = 350, xr = 650
  const y = (i: number) => top + i * H
  const bucket = y(10.4)
  const curve = (y1: number, y2: number) => `M${xl} ${y1} C${(xl + xr) / 2} ${y1} ${(xl + xr) / 2} ${y2} ${xr} ${y2}`
  const GOOD = '#3ecf6e', BAD = '#ff5a52', SAME = '#6b7079'
  const colour = (cmp: number) => (cmp > 0 ? GOOD : cmp < 0 ? BAD : SAME)
  const drop = (r: typeof p.rows[number]) => (r.finish != null && r.finish <= 10 ? r.finish : 11) - r.tip
  const worst = p.rows.reduce((m, r) => (drop(r) > drop(m) ? r : m), p.rows[0])   // biggest miss gets the thick line
  return (
    <section className="panel wide feature">
      <h3>Our prediction vs what happened</h3>
      <div className="cards3">
        {c.podium && <div className="card3"><div className="v">{c.podium}</div><div className="k">podium finishers we tipped</div></div>}
        {c.surprise && <div className="card3 good"><div className="k">Best surprise</div><div className="v">{c.surprise}</div></div>}
        {c.miss && <div className="card3 bad"><div className="k">Biggest miss</div><div className="v">{c.miss}</div></div>}
      </div>
      <svg className="slope" viewBox={`0 0 ${W} ${bucket + 20}`} width="100%" role="img"
        aria-label="Each driver we tipped for the top 10, joined to where they finished">
        <rect x={0} y={y(0) - H / 2} width={W} height={3 * H} rx={8} className="band" />
        <text className="lab" x={(14 + xl) / 2} y={16} textAnchor="middle">Podium chance</text>
        <text className="lab" x={(xr + W) / 2} y={16} textAnchor="middle">Finish</text>
        <line x1={0} x2={W} y1={26} y2={26} className="rule" />
        {p.rows.map(r => {
          const inTop = r.finish != null && r.finish <= 10
          return <path key={r.code} d={curve(y(r.tip - 1), inTop ? y(r.finish! - 1) : bucket)} fill="none"
            strokeWidth={r === worst && drop(r) > 0 ? 4 : 2} stroke={colour(inTop ? r.tip - r.finish! : -1)} style={op(team, r.team ?? '')} />
        })}
        {untipped.map(r => <path key={r.code} d={curve(bucket, y(r.finish! - 1))} fill="none" strokeWidth={2} stroke={GOOD} style={op(team, r.team)} />)}
        {p.rows.map(r => (
          <g key={r.code} style={op(team, r.team ?? '')}>
            <rect x={0} y={y(r.tip - 1) - 9} width={4} height={18} rx={1} fill={teamColour(r.team ?? '')} />
            <text className="n" x={14} y={y(r.tip - 1) + 5}>{r.name}</text>
            <text className="h" x={xl - 14} y={y(r.tip - 1) + 5} textAnchor="end">{pct(r.p_podium)}</text>
            <circle cx={xl} cy={y(r.tip - 1)} r={4} className="pt" />
          </g>
        ))}
        {Array.from({ length: 10 }, (_, k) => (
          <g key={k}><circle cx={xr} cy={y(k)} r={4} className="pt" /><text className="h" x={xr + 14} y={y(k) + 5}>P{k + 1}</text></g>
        ))}
        {finishers.map(r => (
          <g key={r.code} style={op(team, r.team)}>
            <text className="n" x={W - 14} y={y(r.finish! - 1) + 5} textAnchor="end">{r.name}</text>
            <rect x={W - 4} y={y(r.finish! - 1) - 9} width={4} height={18} rx={1} fill={teamColour(r.team)} />
          </g>
        ))}
        <text className="h i" x={14} y={bucket + 5}>not in our top 10</text>
        <circle cx={xl} cy={bucket} r={4} className="pt" />
        <circle cx={xr} cy={bucket} r={4} className="pt" />
        <text className="h i" x={W - 14} y={bucket + 5} textAnchor="end">outside top 10 or out</text>
      </svg>
      <p className="slope-note"><b>Podium chance:</b> our chance of a top-three finish, set before the race.</p>
      <div className="legend" style={{ justifyContent: 'flex-start' }}>
        <span><span className="dot" style={{ background: GOOD }} />did better than we tipped</span>
        <span><span className="dot" style={{ background: BAD }} />did worse</span>
        <span><span className="dot" style={{ background: SAME }} />as tipped</span>
        <span><span className="band-swatch" />podium places</span>
      </div>
      <SrTable caption="Our tips against the finishing order" head={['Tip', 'Driver', 'Podium chance', 'Finished']}
        rows={p.rows.map(r => [r.tip, r.name, pct(r.p_podium), finishText(r.finish)])} />
      <Detail>
        <TableWrap>
          <table className="table">
            <thead><tr><th className="num">Tip</th><th>Driver</th><th className="num">Podium chance</th><th className="num">Finished</th></tr></thead>
            <tbody>{p.rows.map(r => (
              <tr key={r.code} style={op(team, r.team ?? '')}>
                <td className="num">{r.tip}</td><td>{r.name}</td><td className="num">{pct(r.p_podium)}</td><td className="num">{finishText(r.finish)}</td>
              </tr>
            ))}</tbody>
          </table>
        </TableWrap>
      </Detail>
    </section>
  )
}

function Places({ n }: { n: number | null }) {
  return !n ? <>–</> : <span className={n > 0 ? 'better' : 'worse'}>{n > 0 ? `+${n}` : `−${-n}`}</span>
}

function Result({ d, team }: { d: WeekendData; team: string | null }) {
  const res = d.result!
  const laps = d.on_the_day?.laps ?? d.track.winners[0]?.laps ?? 1
  const sprint = res.rows.some((r: WeekendRow) => r.sprint_points > 0)
  const [p1, p2, p3] = res.podium
  const steps = [[p2, 2, 70], [p1, 1, 100], [p3, 3, 52]] as const
  return (
    <section className="panel">
      <h3>Result</h3>
      <div className="steps">
        {steps.map(([r, n, h]) => r && (
          <div key={n} className="step" style={op(team, r.team)}>{r.name}<div style={{ height: h, background: teamColour(r.team) }}>{n}</div></div>
        ))}
      </div>
      <TableWrap>
        <table className="table">
          <thead><tr><th className="num">Pos</th><th>Driver</th><th className="num">Started</th><th className="num">Places</th><th>Tires</th></tr></thead>
          <tbody>{res.rows.slice(0, 10).map(r => (
            <tr key={r.code} style={op(team, r.team)}>
              <td className="num">{r.pos}</td>
              <td><span className="swatch" style={{ background: teamColour(r.team) }} />{r.name}</td>
              <td className="num">P{r.grid}</td><td className="num"><Places n={r.gained} /></td>
              <td style={{ minWidth: 160 }}><TyreBar stints={r.stints} laps={laps} /></td>
            </tr>
          ))}</tbody>
        </table>
      </TableWrap>
      <Detail>
        <TableWrap>
          <table className="table">
            <thead><tr>
              <th className="num">Pos</th><th>Driver</th><th>Team</th><th className="num">Started</th><th className="num">Finished</th>
              <th className="num">Places gained</th><th>Tires</th><th className="num">Points</th>{sprint && <th className="num">Sprint pts</th>}<th className="num">Stops</th><th className="num">Pre-race podium chance</th>
            </tr></thead>
            <tbody>{res.rows.map(r => (
              <tr key={r.code} style={op(team, r.team)}>
                <td className="num">{r.pos}</td><td>{r.name}</td><td>{r.team_name}</td><td className="num">P{r.grid}</td>
                <td className="num">{finishText(r.finish)}</td><td className="num"><Places n={r.gained} /></td>
                <td>{r.tyres}</td><td className="num">{r.points}</td>
                {sprint && <td className="num">{r.sprint_points}</td>}
                <td className="num">{r.stops}</td><td className="num">{pct(r.p_podium)}</td>
              </tr>
            ))}</tbody>
          </table>
        </TableWrap>
      </Detail>
      {d.replay_race_id && <p><button className="primary" onClick={() => { location.hash = 'replay/' + d.replay_race_id }}>Watch the replay</button></p>}
    </section>
  )
}
