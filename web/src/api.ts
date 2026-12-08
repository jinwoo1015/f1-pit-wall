import { useCallback, useEffect, useState } from 'react'

export type Standing = { position: number; points: number; wins: number; podiums: number; poles: number; dnfs: number; starts: number; avg_places_gained: number }
export type DriverStanding = Standing & { driver_code: string; driver_name: string; team: string }
export type TeamStanding = Standing & { constructor_name: string }
export type Leader = { name: string; team: string; points: number; gap: number; second: string | null }
export type Series = { name: string; team: string; cumulative: number[] }
export type Fact = {
  id: string; figure: string; sentence: string; colour: string
  chart: { kind: string; rows: Record<string, unknown>[] }
  detail: { head: string[]; rows: (string | number | null)[][] }
}
export type Teammate = {
  team: string; team_name: string; a: { code: string; name: string }; b: { code: string; name: string }
  q: [number, number]; r: [number, number]; dnf: [number, number]; gap: number; sentence: string
}
export type Versus = {
  a: { code: string; name: string; team: string }; b: { code: string; name: string; team: string }
  score: [number, number]; bars: { label: string; a: number | null; b: number | null }[]
  strip: { round: number; name: string; a: number | null; b: number | null }[]
}
export type StintTuple = [compound: string, first: number, last: number]
export type Plan = { sentence: string; share: number; stints: StintTuple[]; pits: number[] }
export type Chip = { kind: string; text: string }
export type WeekendDriver = { code: string; name: string; team: string }
export type WeekendRow = WeekendDriver & { team_name: string;
  pos: number; grid: number; gained: number | null; finish: number | null
  points: number; sprint_points: number; tyres: string; stops: number; p_podium: number | null; stints: StintTuple[]
}
export type PlanStints = { share: number; stints: StintTuple[]; pits: number[] }
export type WeekendData = {
  season: number; footer: string
  rounds: { round: number; name: string; race_id: string; run: boolean }[]
  view: 'next' | 'past'; round: number; race_id: string; circuit_id: string
  hero: { kicker: string; headline: string | null; pill?: string }
  track: {
    name: string; pole_sentence: string; chips: Chip[]
    winners: (WeekendDriver & { year: number; grid: number; stints: StintTuple[]; laps: number })[]
  }
  plan?: {
    laps: number; extra_stop_s?: number; extra_stop_sentence?: string
    best: PlanStints & { sentence: string; share_sentence: string }
    b?: PlanStints & { title: string; share_sentence: string }
  }
  podium?: {
    place: string; show_win: boolean; source: 'form' | 'model'
    rows: (WeekendDriver & { team_name: string; p_podium: number; p_win: number | null })[]
    field: (WeekendDriver & { team_name: string; p_podium: number; p_win: number | null })[]
  }
  on_the_day?: { weather: string; safety_cars: number; vscs: number; red_flags: number; laps: number; retirements: number }
  result?: { podium: WeekendDriver[]; rows: WeekendRow[] }
  prediction?: {
    cards: { podium: string | null; surprise: string | null; miss: string | null }
    rows: { code: string; name: string; team: string | null; tip: number; p_podium: number; finish: number | null }[]
  }
  replay_race_id?: string
}
export type SeasonData = {
  year: number; rounds_run: number; rounds_total: number | null
  tiles: {
    driver_leader: Leader; constructor_leader: Leader
    title: { status: 'decided' | 'open'; gap: number; points_available: number; rounds_left: number }
    so_far: { races: number; safety_cars: number; wet_races: number }
  }
  drivers: DriverStanding[]; constructors: TeamStanding[]
  points_race: { rounds: number[]; drivers: Series[]; constructors: Series[]; lead: { drivers: string; constructors: string } }
  hero: { headline: string | null; pill: string }
  facts: Fact[]
  h2h: Teammate[]
  winners: { round: number; race_name: string; driver_code: string; team: string; grid: number }[]
}
export type Circuit = { circuit_id: string; circuit_name: string; country: string; races: number }
export type StrategyData = {
  circuit: { circuit_id: string; circuit_name: string; country: string }
  weather: {
    races: number; wet_races: number; air_c: [number, number] | null; track_c: [number, number] | null; safety_cars: number; vscs: number; stops: number; stops_under_neutralisation_share: number | null
    sentence: string; rain: { figure: string; sentence: string }
  }
  tyres: { laps: number[]; series: Record<string, number[]>; sentence?: string }
  plans: { strategy: string; n: number; races: number; places_gained_vs_expected: number; podium_rate: number; low_n: boolean }[]
  plans_sentence: string | null
  pit_window: { median_lap: number; p25: number; p75: number } | null
  hero?: { sentence: string; chips: Chip[] }
  sim?: { runs: number; laps: number; extra_stop_s: number | null; plans: { plan: string; share: number; sentence: string; share_sentence: string; stints: StintTuple[]; pits: number[] }[] } | null
  pit_battles?: { kind: 'Pit first' | 'Stay out'; attempts: number; successes: number; rate: number; ci_low: number; ci_high: number; range: string }[]
  pit_answer?: { figure: string; sentence: string } | null
}
export type OddsRow = { driver_id: string; driver_code: string; driver_name: string; constructor_id: string; grid: number; p_podium: number; actual_podium: number | null }
export type WhatIf = { available: true; driver_id: string; grid: number; p_podium_before: number; p_podium_after: number } | { available: false; note: string }
export type OddsData = {
  race: { race_id: string; race_name: string; season: number } | null
  source: 'rds' | 's3' | 'csv'; field: OddsRow[]
  calibration: { predicted: number; happened: number; n: number }[]
  what_if?: WhatIf
}
export type Race = { race_id: string; round: number; race_name: string; circuit_name: string; race_date: string }
export type Pos = { pos: number; driver: string; team: string; gap_ms: number | null; interval_ms: number | null; compound: string; tyre_age: number; pitted: boolean }
export type ReplayData = {
  race_id: string; headline: string | null; laps: number[]; order: Pos[][]
  drivers: { code: string; team: string }[]
  positions: Record<string, (number | null)[]>
  neutralised: { kind: 'SC' | 'VSC'; from_lap: number; to_lap: number }[]
  moments: { lap: number; kind: string; text: string }[]
}

// The demo build (npm run build:demo) reads saved answers from web/demo instead of the API.
const DEMO = import.meta.env.MODE === 'demo'
/** '/api/h2h/2025?a=VER&b=NOR' -> 'api/h2h/2025/a=VER_b=NOR.json'. Must match demo_path in scripts/export_demo.py. */
export const demoPath = (url: string) => url.slice(1).replace('?', '/').replaceAll('&', '_') + '.json'
export const isDemo = DEMO

export type ApiState<T> = { data?: T; error?: string; loading: boolean; retry: () => void }

/** Fetch url (skip when null). Keeps the previous data while a new request loads, so sliders don't flash; drops it on failure. */
export function useApi<T>(url: string | null): ApiState<T> {
  const [state, setState] = useState<{ data?: T; error?: string; loading: boolean }>({ loading: url != null })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (url == null) { setState({ loading: false }); return }
    let live = true
    setState(s => ({ data: s.data, loading: true }))
    fetch(DEMO ? demoPath(url) : url)
      .then(async r => {
        const body = await r.json().catch(() => ({}))
        if (!r.ok || body.__status) throw new Error(body.detail ?? `HTTP ${body.__status ?? r.status}`)
        return body as T
      })
      .then(data => { if (live) setState({ data, loading: false }) })
      .catch((e: Error) => { if (live) setState({ error: e.message, loading: false }) })
    return () => { live = false }
  }, [url, attempt])
  const retry = useCallback(() => setAttempt(a => a + 1), [])
  return { ...state, retry }
}
