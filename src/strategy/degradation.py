"""Tyre degradation per compound (lap time vs tyre age) from stint.csv + lap.csv, 2023 onward.

Model (fixed effects per driver-race, so car/driver/circuit/day pace cancels):
    lap_time = a[driver-race] + fuel * lap_number + offset[compound] + slope[compound] * tyre_age
               (+ quad[compound] * age^2) (+ temp * track_temp_dev + temp_x_age * age * track_temp_dev)
Within one stint tyre age and lap number move together, so the fuel/track-evolution slope is identified from
age resets at pit stops (multi-stint drivers). Uncertainty: race-level bootstrap.

Clean-lap filter. Neutralised laps come from the real `lap.track_status` flag (derived from OpenF1 race control
in src/ingest/parse_bronze.py) — the old 107%-of-field-median safety-car proxy is gone:
  slick compounds only; drop races with > WET_RACE_SHARE of laps on INTERMEDIATE/WET or of race-window weather
  samples with rain; drop laps with rainfall at
  the lap (OpenF1 weather); drop lap 1, pit-in laps, pit-out laps / first lap of a stint; drop SC / VSC / RED laps
  and the first lap after one (restart); finally drop laps > OUTLIER_RATIO x the driver-stint median (traffic,
  mistakes, damage — an outlier rule, not a neutralisation proxy).

Usage: python src/strategy/degradation.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import PROCESSED, REPORTS, load, md_table  # noqa: E402

DRY = ("SOFT", "MEDIUM", "HARD")
NEUTRAL = ("SC", "VSC", "RED")
WET_RACE_SHARE = 0.05
OUTLIER_RATIO = 1.07
LEGACY_PROXY_RATIO = 1.07          # old safety-car proxy, computed only to compare against the real flag
MIN_LAPS_PER_COMPOUND = 40         # per-race / per-circuit fit needs this many clean laps on a compound
N_BOOT = 200
LAPS_PATH = PROCESSED / "degradation_laps.parquet"
POOLED_PATH = PROCESSED / "degradation_pooled.parquet"
BY_RACE_PATH = PROCESSED / "degradation_by_race.parquet"
BY_CIRCUIT_PATH = PROCESSED / "degradation_by_circuit.parquet"


def _as_bool(s: pd.Series) -> pd.Series:
    return s.astype(str).str.lower().eq("true")


def lap_table(silver: dict[str, pd.DataFrame] | None = None) -> pd.DataFrame:
    """One row per lap with its stint, compound, tyre age (laps already done on the set at lap start), track
    status and the weather sample nearest the lap start (when weather is supplied)."""
    s = silver or {t: load(t) for t in ("lap", "stint", "result", "race", "tire_compound", "weather")}
    lap = s["lap"].merge(s["result"][["result_id", "race_id", "driver_id"]], on="result_id")
    race_cols = [c for c in ("race_id", "season_year", "round", "circuit_id", "scheduled_laps") if c in s["race"]]
    lap = lap.merge(s["race"][race_cols], on="race_id")
    st = s["stint"].dropna(subset=["lap_start", "lap_end"]).merge(
        s["tire_compound"][["compound_id", "compound_name"]], on="compound_id")
    m = lap.merge(st, on="result_id", how="left")
    m = m[(m.lap_number >= m.lap_start) & (m.lap_number <= m.lap_end)]
    m = m.sort_values(["result_id", "lap_number", "stint_number"]).drop_duplicates(["result_id", "lap_number"])
    m["tyre_age"] = m.tyre_age_start + (m.lap_number - m.lap_start)
    m["is_pit_in"] = _as_bool(m.is_pit_in)
    m["is_pit_out"] = _as_bool(m.is_pit_out)
    if "track_status" not in m:
        m["track_status"] = "GREEN"
    m["track_status"] = m.track_status.fillna("GREEN")
    m["lap_s"] = m.lap_time_ms / 1000.0
    m = m.reset_index(drop=True)
    if "weather" in s and "lap_start_utc" in m:
        m = attach_weather(m, s["weather"])
    return m


def attach_weather(m: pd.DataFrame, weather: pd.DataFrame) -> pd.DataFrame:
    """Nearest weather sample (within 3 minutes) to each lap start: track temperature and rainfall."""
    w = weather[["race_id", "sample_utc", "track_temp_c", "air_temp_c", "rainfall"]].copy()
    w["sample_utc"] = pd.to_datetime(w.sample_utc)
    w["track_temp_c"] = w.track_temp_c.where(w.track_temp_c >= 5)          # sensor glitches
    w["rainfall"] = _as_bool(w.rainfall)
    m = m.assign(_t=pd.to_datetime(m.lap_start_utc), _i=np.arange(len(m)))
    have = m._t.notna()
    j = pd.merge_asof(m[have].sort_values("_t"), w.sort_values("sample_utc"), left_on="_t", right_on="sample_utc",
                      by="race_id", direction="nearest", tolerance=pd.Timedelta(minutes=3))
    m = m.merge(j[["_i", "track_temp_c", "air_temp_c", "rainfall"]], on="_i", how="left")
    m["rain_at_lap"] = m.rainfall.fillna(False).astype(bool)
    in_race = weather[~_as_bool(weather.is_pre_start)]
    m["race_rain_share"] = m.race_id.map(_as_bool(in_race.rainfall).groupby(in_race.race_id).mean()).fillna(0.0)
    return m.drop(columns=["_t", "_i", "rainfall"])


def clean_laps(m: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (clean laps, per-race filter summary)."""
    wet_share = m.groupby("race_id").compound_name.apply(lambda c: (~c.isin(DRY)).mean())
    rain_share = m.groupby("race_id").race_rain_share.first() if "race_rain_share" in m else wet_share * 0
    wet_race = (wet_share > WET_RACE_SHARE) | (rain_share > WET_RACE_SHARE)       # drying track counts as wet
    neutral = m.track_status.isin(NEUTRAL)
    after_neutral = neutral.groupby(m.result_id).shift(1, fill_value=False) & ~neutral
    race_med = m.groupby("race_id").lap_s.transform("median")
    lap_med = m.groupby(["race_id", "lap_number"]).lap_s.transform("median")
    flags = pd.DataFrame({
        "wet_race": m.race_id.map(wet_race),
        "non_slick": ~m.compound_name.isin(DRY),
        "rain": m.get("rain_at_lap", pd.Series(False, index=m.index)).astype(bool),
        "lap1": m.lap_number == 1,
        "pit_in_out": m.is_pit_in | m.is_pit_out | ((m.lap_number == m.lap_start) & (m.stint_number > 1)),
        "neutralised": neutral,
        "restart": after_neutral,
    })
    keep = ~flags.any(axis=1)
    stint_med = m[keep].groupby(["result_id", "stint_number"]).lap_s.transform("median")
    flags["outlier"] = False
    flags.loc[keep, "outlier"] = m.loc[keep, "lap_s"] > OUTLIER_RATIO * stint_med
    keep &= ~flags.outlier
    flags["legacy_proxy"] = lap_med > LEGACY_PROXY_RATIO * race_med                # comparison only
    summary = (flags.assign(race_id=m.race_id, kept=keep).groupby("race_id").sum()
                    .assign(total=m.groupby("race_id").size(), wet_share=wet_share.round(3),
                            rain_share=rain_share.round(3)))
    out = m[keep].copy()
    return out, summary.reset_index()


def proxy_vs_flag(m: pd.DataFrame) -> pd.DataFrame:
    """How the retired 107% field-median proxy compares with the race-control flag (laps 2+)."""
    race_med = m.groupby("race_id").lap_s.transform("median")
    lap_med = m.groupby(["race_id", "lap_number"]).lap_s.transform("median")
    d = m[m.lap_number > 1]
    proxy = (lap_med > LEGACY_PROXY_RATIO * race_med)[d.index]
    return pd.crosstab(d.track_status.rename("track_status (race control)"), proxy.rename("legacy proxy flagged")) \
             .reindex(["GREEN", "YELLOW", "VSC", "SC", "RED"]).fillna(0).astype(int).reset_index()


def design(d: pd.DataFrame, quadratic: bool, fuel: float | None = None, ref: str = "SOFT",
           temp: bool = False) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Within-transform (demean by driver-race) of the regressors; fuel slope fixed when `fuel` is given.

    Compound offsets are relative to `ref` (its dummy is omitted to avoid collinearity with the intercepts).
    `temp` adds the within-race track-temperature deviation and its interaction with tyre age.
    """
    X = pd.DataFrame(index=d.index)
    if fuel is None:
        X["fuel_per_lap"] = d.lap_number.astype(float)
    for c in DRY:
        on = (d.compound_name == c).astype(float)
        if c != ref:
            X[f"offset_{c}"] = on
        X[f"slope_{c}"] = on * d.tyre_age
        if quadratic:
            X[f"quad_{c}"] = on * d.tyre_age ** 2
    if temp:
        dev = d.track_temp_c - d.groupby("race_id").track_temp_c.transform("mean")
        X["track_temp_per_C"] = dev
        X["age_x_track_temp"] = d.tyre_age * dev
    y = d.lap_s - (fuel * d.lap_number if fuel is not None else 0.0)
    g = d.result_id
    Xd = X - X.groupby(g).transform("mean")
    yd = y - y.groupby(g).transform("mean")
    keep = Xd.columns[(Xd.abs().sum() > 1e-9)]
    return Xd[keep].to_numpy(), yd.to_numpy(), list(keep)


def ols(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    return np.linalg.lstsq(X, y, rcond=None)[0]


def fit_pooled(d: pd.DataFrame, quadratic: bool = False, n_boot: int = N_BOOT, seed: int = 0,
               temp: bool = False) -> pd.DataFrame:
    if temp:
        d = d.dropna(subset=["track_temp_c"])
    X, y, names = design(d, quadratic, temp=temp)
    beta = ols(X, y)
    races = d.race_id.unique()
    rng = np.random.default_rng(seed)
    by_race = {r: np.flatnonzero(d.race_id.to_numpy() == r) for r in races}
    boots = []
    for _ in range(n_boot):
        idx = np.concatenate([by_race[r] for r in rng.choice(races, len(races))])
        boots.append(ols(X[idx], y[idx]) if len(np.unique(d.result_id.to_numpy()[idx])) > 1 else beta)
    boots = np.array(boots)
    return pd.DataFrame({"term": names, "estimate_s": beta, "boot_se": boots.std(axis=0),
                         "ci_lo": np.percentile(boots, 2.5, axis=0), "ci_hi": np.percentile(boots, 97.5, axis=0)})


def _fit_group(g: pd.DataFrame, fuel: float) -> dict | None:
    counts = g.compound_name.value_counts()
    usable = [c for c in DRY if counts.get(c, 0) >= MIN_LAPS_PER_COMPOUND]
    if not usable:
        return None
    g = g[g.compound_name.isin(usable)]
    X, y, names = design(g, quadratic=False, fuel=fuel, ref=usable[0])
    beta = ols(X, y)
    coef = dict(zip(names, beta))
    row = {"clean_laps": len(g), "resid_sd_s": float((y - X @ beta).std()), "fuel_per_lap": fuel,
           "offset_ref": usable[0]}
    for c in DRY:
        row[f"laps_{c}"] = int(counts.get(c, 0))
        row[f"slope_{c}"] = coef.get(f"slope_{c}", np.nan) if c in usable else np.nan
        row[f"offset_{c}"] = (0.0 if c == usable[0] else coef.get(f"offset_{c}", np.nan)) if c in usable else np.nan
    return row


def fit_by_race(d: pd.DataFrame, fuel: float) -> pd.DataFrame:
    """Per-race linear compound slopes and offsets with the pooled fuel/track slope held fixed.

    Offsets are relative to the softest compound with enough clean laps in that race (`offset_ref`).
    """
    rows = []
    for race_id, g in d.groupby("race_id"):
        row = _fit_group(g, fuel)
        if row is None:
            continue
        rows.append({"race_id": race_id, "season_year": int(g.season_year.iat[0]) if "season_year" in g else None,
                     "round": int(g["round"].iat[0]), "circuit_id": g.circuit_id.iat[0], **row})
    return pd.DataFrame(rows)


def fit_by_circuit(d: pd.DataFrame, fuel: float) -> pd.DataFrame:
    """Per-circuit fits pooling every season's race there (one intercept per driver-race)."""
    rows = []
    for circuit_id, g in d.groupby("circuit_id"):
        row = _fit_group(g, fuel)
        if row is None:
            continue
        seasons = sorted(g.season_year.unique()) if "season_year" in g else []
        rows.append({"circuit_id": circuit_id, "races": g.race_id.nunique(),
                     "seasons": ",".join(map(str, seasons)), **row})
    return pd.DataFrame(rows)


def raw_age_profile(d: pd.DataFrame) -> pd.DataFrame:
    """Descriptive: median fuel-corrected, driver-race-demeaned lap delta by compound and tyre-age bucket."""
    bins = [0, 5, 10, 15, 20, 25, 30, 40, 80]
    t = d.assign(age_bin=pd.cut(d.tyre_age, bins, right=False).astype(str))
    t["delta"] = t.lap_s_fc - t.groupby("result_id").lap_s_fc.transform("median")
    p = t.pivot_table(index="age_bin", columns="compound_name", values="delta", aggfunc="median", observed=True)
    n = t.pivot_table(index="age_bin", columns="compound_name", values="delta", aggfunc="size", observed=True)
    out = p.round(3).astype(str) + " (n=" + n.fillna(0).astype(int).astype(str) + ")"
    order = [b for b in (str(pd.Interval(bins[i], bins[i + 1], closed="left")) for i in range(len(bins) - 1))
             if b in out.index]
    return out.reindex(order)[[c for c in DRY if c in out.columns]].reset_index()


def season_table(by_season: dict[int, pd.DataFrame]) -> pd.DataFrame:
    rows = []
    for season, t in by_season.items():
        e = t.set_index("term")
        row = {"season": season, "fuel_per_lap": e.estimate_s.get("fuel_per_lap", np.nan)}
        for c in DRY:
            row[f"slope_{c}"] = e.estimate_s.get(f"slope_{c}", np.nan)
            row[f"slope_{c}_ci"] = (f"[{e.ci_lo.get(f'slope_{c}', np.nan):+.3f}, "
                                    f"{e.ci_hi.get(f'slope_{c}', np.nan):+.3f}]")
        row["offset_MEDIUM"] = e.estimate_s.get("offset_MEDIUM", np.nan)
        row["offset_HARD"] = e.estimate_s.get("offset_HARD", np.nan)
        rows.append(row)
    return pd.DataFrame(rows)


def write_report(m, d, summary, lin, quad, temp, by_season, by_race, by_circuit) -> Path:
    l = lin.set_index("term")
    fuel = l.loc["fuel_per_lap", "estimate_s"]
    excluded_wet = summary.loc[(summary.wet_share > WET_RACE_SHARE) | (summary.rain_share > WET_RACE_SHARE),
                               ["race_id", "wet_share", "rain_share"]]
    stint_lengths = (d.groupby(["result_id", "stint_number", "compound_name"]).tyre_age.max()
                       .groupby("compound_name").quantile(0.9).reindex(DRY))
    tt = temp.set_index("term")
    removed = summary[["lap1", "pit_in_out", "neutralised", "restart", "rain", "outlier", "non_slick", "wet_race"]].sum()
    lines = [
        "# 06 — Tyre Degradation by Compound (2023–2026)",
        "",
        "Generated by `src/strategy/degradation.py` from `data/silver/lap.csv` + `stint.csv` (+ `weather.csv`).",
        "",
        "## Method",
        "- Each lap is joined to its stint; `tyre_age` = `tyre_age_start` + laps since stint start "
        "(laps already on the set when the lap begins; used sets start > 0).",
        "- Fixed-effects regression with one intercept per driver-race (absorbs car, driver, circuit and the day's "
        "conditions): `lap_time = a[driver-race] + fuel·lap + offset[compound] + slope[compound]·age (+ quad·age²)`.",
        "- `fuel·lap` captures fuel burn **and** track evolution combined (both reduce lap time with race distance). "
        "It is identified because tyre age resets at each stop while lap number does not.",
        "- **Neutralised laps come from the real track-status flag** (`lap.track_status`, derived from OpenF1 race "
        "control): SC, VSC and red-flag laps and the first lap after each are removed. The 107% field-median "
        "safety-car proxy used in the 2025-only build is retired (see the comparison below).",
        f"- Other filters: slick only; races with > {WET_RACE_SHARE:.0%} wet-compound laps **or** > {WET_RACE_SHARE:.0%} "
        "of race-window weather samples showing rain excluded (a drying track on slicks is not a dry race); laps with rainfall "
        f"at the lap (OpenF1 weather) removed; lap 1 and pit in/out laps removed; laps > {OUTLIER_RATIO:.2f}× the "
        "driver-stint median removed as outliers (traffic, mistakes, damage).",
        f"- Uncertainty: {N_BOOT} race-level bootstrap resamples (95% percentile CI).",
        "",
        f"Laps: {len(m)} joined to a stint → **{len(d)} clean dry laps** across {d.race_id.nunique()} races "
        f"({', '.join(f'{s}: {n}' for s, n in d.groupby('season_year').race_id.nunique().items())}).",
        f"Laps removed by filter (a lap can hit several): {', '.join(f'{k} {int(v)}' for k, v in removed.items())}.",
        f"Excluded as wet races ({len(excluded_wet)}; wet-compound lap share / race-window rain share): "
        f"{', '.join(f'{r} ({w:.0%}/{x:.0%})' for r, w, x in excluded_wet.itertuples(index=False)) or 'none'}.",
        "",
        "### Real flag vs the retired 107% proxy (laps 2+)",
        "The proxy marks every car on a lap whose field-median time is > 107% of the race median. It misses most "
        "VSC laps and the first/last laps of SC periods, and fires on green laps in rain-affected races:",
        "",
        md_table(proxy_vs_flag(m)),
        "",
        "## Pooled linear model, all seasons (seconds)",
        md_table(lin),
        "",
        "### Interpretation",
        f"- Fuel + track evolution: **{fuel:+.3f} s per lap** of race distance.",
    ]
    for c in DRY:
        off = 0.0 if c == "SOFT" else l.loc[f"offset_{c}", "estimate_s"]
        lines.append(f"- **{c}**: degradation {l.loc[f'slope_{c}', 'estimate_s']:+.4f} s per lap of tyre age "
                     f"(95% CI {l.loc[f'slope_{c}', 'ci_lo']:+.4f} to {l.loc[f'slope_{c}', 'ci_hi']:+.4f}); "
                     f"new-tyre pace offset vs SOFT {off:+.3f} s; 90th-pct observed stint length "
                     f"{stint_lengths[c]:.0f} laps.")
    lines += [
        "- Degradation estimates are **net of selection and tyre management**: teams run softer compounds in "
        "shorter stints and manage pace, so observed slopes understate 'push' degradation. SOFT/MEDIUM/HARD are "
        "relative labels (Pirelli picks three of C1–C6 per event), so pooled values average over allocations.",
        "",
        "## By season (pooled linear model fitted separately per season)",
        "2026 brings new cars (and Pirelli's narrower 2026 tyres), so the season split matters for strategy:",
        "",
        md_table(season_table(by_season), "{:+.4f}"),
        "",
        "## Track temperature (OpenF1 weather joined to each lap)",
        f"Same pooled model plus within-race track-temperature deviation and its interaction with tyre age "
        f"({int(d.track_temp_c.notna().sum())} laps with a weather match):",
        "",
        md_table(temp[temp.term.isin(["track_temp_per_C", "age_x_track_temp", "slope_SOFT", "slope_MEDIUM",
                                      "slope_HARD"])]),
        "",
        f"- Each +1 °C of track temperature within a race changes lap time by {tt.loc['track_temp_per_C', 'estimate_s']:+.4f} s "
        f"and degradation by {tt.loc['age_x_track_temp', 'estimate_s']:+.5f} s per lap of tyre age "
        f"(95% CI {tt.loc['age_x_track_temp', 'ci_lo']:+.5f} to {tt.loc['age_x_track_temp', 'ci_hi']:+.5f}). "
        "Within-race temperature swings are small (a few °C), so this is identified weakly.",
        "",
        "## Pooled quadratic model (curvature check)",
        md_table(quad),
        "",
        "## Descriptive profile — median fuel-corrected lap delta vs driver-race median, by tyre age (s)",
        md_table(raw_age_profile(d.assign(lap_s_fc=d.lap_s - fuel * d.lap_number))),
        "",
        "## Per-circuit fits (all seasons at the circuit; fuel slope fixed at pooled value)",
        f"Offsets are relative to `offset_ref`; compounds with < {MIN_LAPS_PER_COMPOUND} clean laps are blank. Used by "
        "`src/strategy/pit_sim.py`.",
        "",
        md_table(by_circuit.drop(columns=["fuel_per_lap"]).sort_values("circuit_id"), "{:.3f}"),
        "",
        "## Per-race linear fits (fuel slope fixed at pooled value)",
        "",
        md_table(by_race.drop(columns=["fuel_per_lap"]).sort_values(["season_year", "round"]), "{:.3f}"),
        "",
        "## Lap filter summary per race",
        md_table(summary[["race_id", "total", "kept", "wet_share", "rain_share", "lap1", "pit_in_out", "neutralised", "restart",
                          "rain", "outlier", "non_slick", "legacy_proxy"]]),
        "",
        "## Caveats",
        "- Laps behind a slower car (dirty air) are not removed beyond the 107% outlier rule and add noise.",
        "- Per-race compound offsets are only meaningful when several drivers ran both compounds in clean air; "
        "per-circuit fits pool 1–4 editions with different compound allocations.",
        "- Track status relies on OpenF1 race control; the one known gap is `2025_13_spa` (start behind the safety "
        "car with no SC message) — that race is wet anyway and excluded.",
        "",
    ]
    out = REPORTS / "06_degradation.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def main() -> None:
    m = lap_table()
    d, summary = clean_laps(m)
    lin = fit_pooled(d, quadratic=False)
    quad = fit_pooled(d, quadratic=True)
    temp = fit_pooled(d, temp=True)
    by_season = {int(s): fit_pooled(g, n_boot=100, seed=int(s)) for s, g in d.groupby("season_year")}
    fuel = float(lin.set_index("term").loc["fuel_per_lap", "estimate_s"])
    by_race = fit_by_race(d, fuel)
    by_circuit = fit_by_circuit(d, fuel)
    PROCESSED.mkdir(parents=True, exist_ok=True)
    d.to_parquet(LAPS_PATH, index=False)
    pooled = [lin.assign(model="linear", season="all"), quad.assign(model="quadratic", season="all"),
              temp.assign(model="linear+temp", season="all")]
    pooled += [t.assign(model="linear", season=str(s)) for s, t in by_season.items()]
    pd.concat(pooled).to_parquet(POOLED_PATH, index=False)
    by_race.to_parquet(BY_RACE_PATH, index=False)
    by_circuit.to_parquet(BY_CIRCUIT_PATH, index=False)
    REPORTS.mkdir(exist_ok=True)
    out = write_report(m, d, summary, lin, quad, temp, by_season, by_race, by_circuit)
    print(f"wrote {out}")
    print(lin.round(4).to_string(index=False))
    print(season_table(by_season).round(4).to_string(index=False))
    print(temp.round(5).to_string(index=False))
    print(by_circuit.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
