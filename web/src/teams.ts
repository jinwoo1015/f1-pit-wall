// Team identity colours. Keys are normalised so "Red Bull", "red_bull" and "Haas F1 Team" all match.
const COLOURS: Record<string, string> = {
  mercedes: '#27F4D2', red_bull: '#3671C6', ferrari: '#E8002D', mclaren: '#FF8000', aston_martin: '#229971',
  alpine: '#FF87BC', williams: '#64C4FF', alphatauri: '#6692FF', rb: '#6692FF', racing_bulls: '#6692FF',
  sauber: '#52E252', kick_sauber: '#52E252', alfa_romeo: '#52E252', audi: '#BB0A30', haas: '#B6BABD',
  cadillac: '#D4AF37',
}

export const teamKey = (name: string) =>
  name.toLowerCase().replace(/ f1 team$/, '').replace(/[^a-z]+/g, '_').replace(/^_|_$/g, '')

export const teamColour = (name: string) => COLOURS[teamKey(name)] ?? '#8A8F98'

/** true when a team is highlighted and this row belongs to another team */
export const dimmed = (highlight: string | null, team: string) => highlight != null && teamKey(team) !== highlight

export const TYRE: Record<string, string> = {
  SOFT: '#DA291C', MEDIUM: '#FFD12E', HARD: '#E8E8E8', INTERMEDIATE: '#43B02A', WET: '#0067AD', UNKNOWN: '#555B66',
}

const FACT_COLOURS: Record<string, string> = {
  red: '#e10600', green: '#43B02A', gold: '#FFD12E', purple: '#B388FF', blue: '#4FA3FF',
}

/** Fact/answer colour: a named accent, otherwise a team id (e.g. "red_bull"). */
export const factColour = (key: string) => FACT_COLOURS[key] ?? teamColour(key)

export const TYRE_NAME: Record<string, string> = { S: 'Soft', M: 'Medium', H: 'Hard', I: 'Intermediate', W: 'Wet' }
export const tyreColour = (letter: string) => TYRE[(TYRE_NAME[letter] ?? '').toUpperCase()] ?? TYRE.UNKNOWN
