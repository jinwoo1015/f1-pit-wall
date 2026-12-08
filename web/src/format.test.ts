import { describe, expect, it } from 'vitest'
import { demoPath } from './api'
import { gap, parseHash, pct, range, signed, splitTerms, stintWidths } from './format'

describe('format', () => {
  it('demoPath', () => {
    expect(demoPath('/api/h2h/2025?a=VER&b=NOR')).toBe('api/h2h/2025/a=VER_b=NOR.json')
    expect(demoPath('/api/seasons')).toBe('api/seasons.json')
  })
  it('pct', () => { expect(pct(0.314)).toBe('31%'); expect(pct(null)).toBe('–') })
  it('gap', () => { expect(gap(0)).toBe('Leader'); expect(gap(3216)).toBe('+3.2s'); expect(gap(null)).toBe('') })
  it('signed', () => { expect(signed(1.62)).toBe('+1.6'); expect(signed(-0.5)).toBe('−0.5'); expect(signed(0)).toBe('0.0') })
  it('range', () => { expect(range([15.2, 20.6])).toBe('15 to 21'); expect(range([30, 30])).toBe('30'); expect(range(null)).toBe('–') })
  it('splitTerms', () => {
    expect(splitTerms('Max Verstappen beat Red Bull rival Max', ['Max Verstappen', 'Red Bull', 'Max']))
      .toEqual([{ text: 'Max Verstappen', term: true }, { text: ' beat ', term: false }, { text: 'Red Bull', term: true },
        { text: ' rival ', term: false }, { text: 'Max', term: true }])
    expect(splitTerms('PIA takes the lead from VER', ['VER', 'PI'])).toEqual([{ text: 'PIA takes the lead from ', term: false }, { text: 'VER', term: true }])
    expect(splitTerms('no names', [])).toEqual([{ text: 'no names', term: false }])
  })
  it('stintWidths', () => {
    expect(stintWidths([['M', 1, 25], ['H', 26, 58]], 58))
      .toEqual([{ c: 'M', from: 1, to: 25, w: 25 / 58 }, { c: 'H', from: 26, to: 58, w: 33 / 58 }])
  })
  it('parseHash', () => {
    expect(parseHash('#replay/2025_12_silverstone')).toEqual({ page: 'replay', arg: '2025_12_silverstone' })
    expect(parseHash('')).toEqual({ page: 'race', arg: null })
    expect(parseHash('#season')).toEqual({ page: 'season', arg: null })
    expect(parseHash('#nope/1')).toEqual({ page: 'race', arg: null })
  })
})
