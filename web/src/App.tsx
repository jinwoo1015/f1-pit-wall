import { useEffect, useState } from 'react'
import { isDemo, useApi } from './api'
import Replay from './pages/Replay'
import Season from './pages/Season'
import Strategy from './pages/Strategy'
import Weekend from './pages/Weekend'
import { parseHash, type PageId } from './format'
import { teamKey } from './teams'

const PAGES: Record<PageId, string> = { race: 'Race weekend', season: 'Season', strategy: 'Strategy', replay: 'Race Replay' }
type Page = PageId
const fromHash = () => parseHash(location.hash)

export default function App() {
  const [{ page, arg }, setRoute] = useState(fromHash)
  const [team, setTeam] = useState<string | null>(null)          // a teamKey, or null for the neutral view
  const go = (p: Page) => { setRoute({ page: p, arg: null }); location.hash = p }
  useEffect(() => {                                              // back/forward and pasted links
    const sync = () => setRoute(fromHash())
    addEventListener('hashchange', sync)
    return () => removeEventListener('hashchange', sync)
  }, [])
  // sits with each page's own pickers and lists that page's season's teams; the choice carries across pages
  const picker = (season: number | null | undefined) => <TeamPicker season={season} team={team} setTeam={setTeam} />
  return (
    <>
      <header className="topbar">
        <span className="brand"><b aria-hidden /> Pit Wall</span>
        <nav className="tabs" aria-label="Pages">
          {(Object.keys(PAGES) as Page[]).map(p => (
            <button key={p} aria-current={p === page ? 'page' : undefined} onClick={() => go(p)}>{PAGES[p]}</button>
          ))}
        </nav>
        {isDemo && <DemoNote />}
      </header>
      {page === 'race' && <Weekend team={team} />}
      {page === 'season' && <Season team={team} picker={picker} />}
      {page === 'strategy' && <Strategy team={team} picker={picker} />}
      {page === 'replay' && <Replay key={arg ?? ''} team={team} picker={picker} initialRace={arg} />}
    </>
  )
}

function TeamPicker({ season, team, setTeam }: { season: number | null | undefined; team: string | null; setTeam: (t: string | null) => void }) {
  const teams = useApi<string[]>(season ? `/api/teams?season=${season}` : null)
  return (
    <select aria-label="Highlight team" value={team ?? ''} onChange={e => setTeam(e.target.value || null)}>
      <option value="">Highlight team: none</option>
      {teams.data?.map(t => <option key={t} value={teamKey(t)}>{t}</option>)}
    </select>
  )
}

function DemoNote() {
  const meta = useApi<{ as_of: string }>('/api/meta')
  return <span className="demo-note">Demo snapshot{meta.data ? `, data as of ${meta.data.as_of}` : ''}</span>
}
