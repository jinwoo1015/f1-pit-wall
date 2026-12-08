"""Compare 1-stop vs 2-stop strategies for a selected circuit (all seasons of data at that circuit).

Race time for a plan = sum over stints of the stint cost + stops * pit_loss, where with the degradation model
    lap delta = offset[compound] + slope[compound] * age (+ quad[compound] * age^2)
a stint of L laps costs  L*offset + slope*sum(age) + quad*sum(age^2).  The fuel/track term and the base pace are
identical for every plan of the same race distance, so they cancel in comparisons.

Pit loss is measured from laps: (in-lap + out-lap) - 2 x the driver's median clean lap. Green-flag stops are those
whose in- and out-lap are both GREEN/YELLOW on the race-control track-status flag; stops with an SC/VSC lap are
reported separately (the "cheap stop"). Rules: at least two different dry compounds; minimum stint MIN_STINT laps;
stint length capped at the longest clean stint observed on that compound at the circuit (fallback: pooled), since a
linear model has no tyre cliff.

Usage: python src/strategy/pit_sim.py [circuit_id]      (default: americas)
"""
from __future__ import annotations

import itertools
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import REPORTS, load, md_table  # noqa: E402
from strategy.degradation import (BY_CIRCUIT_PATH, BY_RACE_PATH, DRY, LAPS_PATH, NEUTRAL, POOLED_PATH,  # noqa: E402
                                  lap_table)

DEFAULT_CIRCUIT = "americas"     # 4 dry editions, all three compounds well sampled, monotone offsets and slopes
MIN_STINT = 8
START_TYRE_AGE = 0                # laps on the race-start set (top-10 cars often start on used softs)


@dataclass
class Params:
    laps: int
    pit_loss: float
    offset: dict[str, float]
    slope: dict[str, float]
    quad: dict[str, float]
    max_stint: dict[str, int]

    def compounds(self) -> list[str]:
        return [c for c in DRY if np.isfinite(self.slope.get(c, np.nan)) and np.isfinite(self.offset.get(c, np.nan))]


def stint_cost(p: Params, comp: str, length: int, age0: int = 0) -> float:
    a = np.arange(age0, age0 + length, dtype=float)
    return length * p.offset[comp] + p.slope[comp] * a.sum() + p.quad.get(comp, 0.0) * (a ** 2).sum()


def compositions(total: int, parts: int, lo: int, his: list[int]):
    """All stint-length tuples summing to `total`, each within [lo, his[i]]."""
    if parts == 1:
        if lo <= total <= his[0]:
            yield (total,)
        return
    for first in range(lo, min(his[0], total - lo * (parts - 1)) + 1):
        for rest in compositions(total - first, parts - 1, lo, his[1:]):
            yield (first,) + rest


def best_plans(p: Params, stops: int) -> pd.DataFrame:
    rows = []
    comps = p.compounds()
    for seq in itertools.product(comps, repeat=stops + 1):
        if len(set(seq)) < 2:
            continue                                          # must use two different dry compounds
        best = None
        for lengths in compositions(p.laps, stops + 1, MIN_STINT, [p.max_stint[c] for c in seq]):
            t = sum(stint_cost(p, c, L, START_TYRE_AGE if i == 0 else 0) for i, (c, L) in enumerate(zip(seq, lengths)))
            if best is None or t < best[0]:
                best = (t, lengths)
        if best is None:
            continue
        stop_laps = np.cumsum(best[1])[:-1].tolist()
        rows.append({"stops": stops, "sequence": "-".join(c[0] for c in seq), "stint_laps": "/".join(map(str, best[1])),
                     "pit_laps": ",".join(map(str, stop_laps)), "tyre_cost_s": best[0],
                     "pit_cost_s": stops * p.pit_loss, "total_s": best[0] + stops * p.pit_loss})
    cols = ["stops", "sequence", "stint_laps", "pit_laps", "tyre_cost_s", "pit_cost_s", "total_s"]
    return pd.DataFrame(rows, columns=cols).sort_values("total_s").reset_index(drop=True)


def compare(p: Params) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    one, two = best_plans(p, 1), best_plans(p, 2)
    if one.empty or two.empty:
        return one, two, {}
    b1, b2 = one.iloc[0], two.iloc[0]
    return one, two, {"best_1stop": b1, "best_2stop": b2, "delta_2_minus_1": b2.total_s - b1.total_s,
                      "crossover_pit_loss": b1.tyre_cost_s - b2.tyre_cost_s,
                      "winner": "2-stop" if b2.total_s < b1.total_s else "1-stop"}


def sensitivity(p: Params, pit_deltas=(-6, -3, 0, 3, 6), deg_mult=(0.5, 0.75, 1.0, 1.25, 1.5)) -> pd.DataFrame:
    """Time of best 2-stop minus best 1-stop (s); negative = 2-stop faster."""
    out = {}
    for m in deg_mult:
        q = Params(p.laps, p.pit_loss, p.offset, {c: v * m for c, v in p.slope.items()},
                   {c: v * m for c, v in p.quad.items()}, p.max_stint)
        one, two = best_plans(q, 1), best_plans(q, 2)
        base = two.iloc[0].tyre_cost_s - one.iloc[0].tyre_cost_s
        out[f"deg x{m}"] = {f"pit {p.pit_loss + d:.1f}s": base + (p.pit_loss + d) for d in pit_deltas}
    return pd.DataFrame(out).T.reset_index(names="scenario")


# ---------- inputs from data ----------
def pit_losses(m: pd.DataFrame, clean: pd.DataFrame) -> pd.DataFrame:
    """Per-stop time lost vs staying out, tagged green or neutralised.

    Green stops: in-lap + out-lap - 2 x the driver's median clean lap. Neutralised stops (SC/VSC on the in- or
    out-lap): the whole field is slow, so the reference is the median lap of cars not pitting on those same laps.
    """
    ref = clean.groupby("result_id").lap_s.median()
    nxt = m[["result_id", "lap_number", "lap_s", "track_status"]].assign(lap_number=lambda d: d.lap_number - 1) \
        .rename(columns={"lap_s": "out_s", "track_status": "out_status"})
    s = m[m.is_pit_in].merge(nxt, on=["result_id", "lap_number"], how="inner")
    s = s[s.result_id.isin(ref.index)]
    s["neutralised"] = s.track_status.isin(NEUTRAL) | s.out_status.isin(NEUTRAL)
    field = m[~m.is_pit_in & ~m.is_pit_out].groupby(["race_id", "lap_number"]).lap_s.median()
    field_ref = (field.reindex(pd.MultiIndex.from_arrays([s.race_id, s.lap_number])).to_numpy()
                 + field.reindex(pd.MultiIndex.from_arrays([s.race_id, s.lap_number + 1])).to_numpy())
    s["loss_s"] = np.where(s.neutralised, s.lap_s + s.out_s - field_ref,
                           s.lap_s + s.out_s - 2 * s.result_id.map(ref))
    s = s[s.loss_s.between(3, 60) & ~s.track_status.eq("RED") & ~s.out_status.eq("RED")]  # drop red-flag changes
    s["full_sc"] = s.track_status.eq("SC") & s.out_status.eq("SC")          # whole stop behind the safety car
    return s[["race_id", "circuit_id", "season_year", "result_id", "lap_number", "loss_s", "neutralised", "full_sc"]]


def max_stints(clean: pd.DataFrame, circuit_id: str) -> dict[str, int]:
    st = clean.groupby(["circuit_id", "result_id", "stint_number", "compound_name"]).tyre_age.agg(["min", "max"])
    st = (st["max"] - st["min"] + 3).rename("len").reset_index()    # +3: lap 1/in/out laps removed by the filter
    pooled = st.groupby("compound_name").len.quantile(0.95)
    here = st[st.circuit_id == circuit_id].groupby("compound_name").len.max()
    return {c: int(here.get(c, pooled.get(c, 30))) for c in DRY}


def params_for(circuit_id: str, offsets: str = "circuit", losses: pd.DataFrame | None = None,
               clean: pd.DataFrame | None = None) -> tuple[Params, dict]:
    by_circ = pd.read_parquet(BY_CIRCUIT_PATH).set_index("circuit_id")
    pooled = pd.read_parquet(POOLED_PATH)
    lin = pooled[(pooled.model == "linear") & (pooled.season == "all")].set_index("term").estimate_s
    clean = pd.read_parquet(LAPS_PATH) if clean is None else clean
    losses = pit_losses(lap_table(), clean) if losses is None else losses
    race = load("race")
    here = race[race.circuit_id == circuit_id].sort_values("race_date")
    row = by_circ.loc[circuit_id]
    if offsets == "circuit":
        off = {c: row[f"offset_{c}"] for c in DRY}
    else:
        off = {"SOFT": 0.0, "MEDIUM": lin["offset_MEDIUM"], "HARD": lin["offset_HARD"]}
    green = losses[(losses.circuit_id == circuit_id) & ~losses.neutralised]
    p = Params(laps=int(here.scheduled_laps.iat[-1]), pit_loss=float(green.loss_s.median()),
               offset=off, slope={c: row[f"slope_{c}"] for c in DRY}, quad={}, max_stint=max_stints(clean, circuit_id))
    meta = {"race_name": here.race_name.iat[-1], "races": here.race_id.tolist(), "losses": losses, "row": row,
            "pooled": lin, "green": green, "sc": losses[(losses.circuit_id == circuit_id) & losses.neutralised]}
    return p, meta


def actual_strategies(race_id: str) -> pd.DataFrame:
    res = load("result")
    res = res[res.race_id == race_id].merge(load("status"), on="status_id")
    st = load("stint").merge(load("tire_compound")[["compound_id", "compound_name"]], on="compound_id")
    st = st[st.result_id.isin(res.result_id)].sort_values(["result_id", "stint_number"])
    seq = st.groupby("result_id").agg(sequence=("compound_name", lambda s: "-".join(c[0] for c in s)),
                                      stints=("stint_number", "size"),
                                      pit_laps=("lap_end", lambda s: ",".join(str(int(x)) for x in s.iloc[:-1]
                                                                             if pd.notna(x))))
    out = res.merge(seq, left_on="result_id", right_index=True, how="left")
    out["stops"] = out.stints - 1
    return out.sort_values("finish_position")[["finish_position", "driver_id", "constructor_id", "grid",
                                               "status_category", "stops", "sequence", "pit_laps"]]


def all_circuit_verdicts(losses: pd.DataFrame, clean: pd.DataFrame) -> pd.DataFrame:
    by_circ = pd.read_parquet(BY_CIRCUIT_PATH)
    rows = []
    for circuit_id in by_circ.sort_values("circuit_id").circuit_id:
        p, meta = params_for(circuit_id, losses=losses, clean=clean)
        if len(p.compounds()) < 2 or not np.isfinite(p.pit_loss):
            continue
        _, _, c = compare(p)
        if c:
            rows.append({"circuit_id": circuit_id, "races": len(meta["races"]), "laps": p.laps,
                         "pit_loss_s": p.pit_loss, "compounds": "".join(x[0] for x in p.compounds()),
                         "best_1stop": f"{c['best_1stop'].sequence} ({c['best_1stop'].pit_laps})",
                         "best_2stop": f"{c['best_2stop'].sequence} ({c['best_2stop'].pit_laps})",
                         "delta_2_minus_1_s": c["delta_2_minus_1"], "crossover_pit_loss_s": c["crossover_pit_loss"],
                         "model_pick": c["winner"]})
    return pd.DataFrame(rows)


def fmt_plans(df: pd.DataFrame, n: int = 6) -> str:
    return md_table(df.head(n)[["sequence", "stint_laps", "pit_laps", "tyre_cost_s", "pit_cost_s", "total_s"]], "{:.1f}")


def write_report(circuit_id: str) -> Path:
    clean = pd.read_parquet(LAPS_PATH)
    losses = pit_losses(lap_table(), clean)
    p, meta = params_for(circuit_id, "circuit", losses, clean)
    one, two, c = compare(p)
    p_pool, _ = params_for(circuit_id, "pooled", losses, clean)
    _, _, c_pool = compare(p_pool)
    all_green = losses[~losses.neutralised].groupby("race_id").loss_s.median()
    all_sc = losses[losses.full_sc].groupby("race_id").loss_s.median()
    sc_ratio = float((all_sc / all_green).dropna().median())                  # SC stop as a share of a green stop
    n_sc = int(losses.full_sc.sum())
    p_sc = Params(p.laps, p.pit_loss * sc_ratio, p.offset, p.slope, p.quad, p.max_stint)
    _, _, c_sc = compare(p_sc)
    by_race = pd.read_parquet(BY_RACE_PATH)
    editions = by_race[by_race.circuit_id == circuit_id][["race_id", "clean_laps", "slope_SOFT", "slope_MEDIUM",
                                                         "slope_HARD", "offset_ref", "offset_MEDIUM", "offset_HARD"]]
    latest = meta["races"][-1]
    acts = actual_strategies(latest)
    stop_mix = acts[acts.status_category.isin(["FINISHED", "LAPPED"])].stops.value_counts().sort_index()
    loss_by_race = (losses[losses.circuit_id == circuit_id].groupby(["race_id", "neutralised"]).loss_s
                    .agg(["median", "size"]).reset_index().rename(columns={"median": "median_loss_s", "size": "stops"}))
    param_tbl = pd.DataFrame({"compound": DRY,
                              "offset_vs_ref_s": [p.offset[x] for x in DRY],
                              "slope_s_per_lap": [p.slope[x] for x in DRY],
                              "pooled_slope": [meta["pooled"][f"slope_{x}"] for x in DRY],
                              "max_stint_laps": [p.max_stint[x] for x in DRY]})
    b1, b2 = c["best_1stop"], c["best_2stop"]
    lines = [
        f"# 07 — Strategy: 1-stop vs 2-stop at `{circuit_id}` ({meta['race_name']})",
        "",
        "Generated by `src/strategy/pit_sim.py` using the per-circuit degradation fit from "
        "`src/strategy/degradation.py`.",
        "",
        "## Why this circuit",
        f"`{circuit_id}` has {len(meta['races'])} editions in the data ({', '.join(meta['races'])}), all dry, with "
        "long clean stints on all three dry compounds. The pooled fit gives slopes and offsets in the expected order "
        "(SOFT fastest new / highest degradation, HARD slowest / lowest). Run "
        "`python src/strategy/pit_sim.py <circuit_id>` for another circuit.",
        "",
        "## Inputs",
        f"- Race distance: {p.laps} laps (latest edition). Start tyre age: {START_TYRE_AGE}. Minimum stint: "
        f"{MIN_STINT} laps.",
        f"- **Pit loss (green flag): {p.pit_loss:.1f} s** — median of {len(meta['green'])} stops across all editions "
        "whose in- and out-lap are GREEN/YELLOW on the race-control flag, measured as in-lap + out-lap − 2× the "
        f"driver's median clean lap. Stops with an SC/VSC in- or out-lap here: {len(meta['sc'])}; across all "
        f"circuits {n_sc} stops made entirely behind the safety car (SC in-lap and out-lap) cost a median "
        f"**{sc_ratio:.0%}** of the same race's green-flag stop in lap time vs non-pitting cars on the same laps. "
        "This understates the real SC benefit: the field bunches up behind the safety car, so part of the "
        "remaining loss is recovered as gaps close.",
        f"- Degradation (circuit fit pooling every edition; offsets relative to {meta['row']['offset_ref']}; "
        f"{int(meta['row']['clean_laps'])} clean laps):",
        "",
        md_table(param_tbl, "{:.3f}"),
        "",
        "Per-edition fits (same model, one race each) — the year-to-year spread is the real uncertainty:",
        "",
        md_table(editions, "{:.3f}"),
        "",
        "Pit loss per edition:",
        "",
        md_table(loss_by_race, "{:.1f}"),
        "",
        "## Result",
        f"- **Best 1-stop:** {b1.sequence}, stint laps {b1.stint_laps} (pit lap {b1.pit_laps}) — tyre cost "
        f"{b1.tyre_cost_s:.1f} s + pit {b1.pit_cost_s:.1f} s = **{b1.total_s:.1f} s**.",
        f"- **Best 2-stop:** {b2.sequence}, stint laps {b2.stint_laps} (pit laps {b2.pit_laps}) — tyre cost "
        f"{b2.tyre_cost_s:.1f} s + pit {b2.pit_cost_s:.1f} s = **{b2.total_s:.1f} s**.",
        f"- **Verdict: {c['winner']}** is faster by {abs(c['delta_2_minus_1']):.1f} s "
        f"(2-stop − 1-stop = {c['delta_2_minus_1']:+.1f} s).",
        f"- Break-even pit loss: the 2-stop wins only if a stop costs less than **{c['crossover_pit_loss']:.1f} s** "
        f"(measured green-flag {p.pit_loss:.1f} s).",
        f"- If every stop could be taken under SC/VSC (≈ {p_sc.pit_loss:.1f} s each): {c_sc['winner']} by "
        f"{abs(c_sc['delta_2_minus_1']):.1f} s. A single well-timed safety car saves ≈ "
        f"{p.pit_loss - p_sc.pit_loss:.1f} s on that stop, against a 2-stop deficit of {c['delta_2_minus_1']:+.1f} s.",
        f"- With pooled (all-circuit) compound offsets instead of the circuit's: {c_pool['winner']} by "
        f"{abs(c_pool['delta_2_minus_1']):.1f} s (best 1-stop {c_pool['best_1stop'].sequence} "
        f"{c_pool['best_1stop'].stint_laps}, best 2-stop {c_pool['best_2stop'].sequence} "
        f"{c_pool['best_2stop'].stint_laps}).",
        "",
        "### Best plans per compound sequence — 1-stop",
        fmt_plans(one),
        "",
        "### Best plans per compound sequence — 2-stop",
        fmt_plans(two),
        "",
        "## Sensitivity: best 2-stop minus best 1-stop (s; negative = 2-stop faster)",
        "Rows scale every compound's degradation slope; columns vary the pit loss.",
        "",
        md_table(sensitivity(p), "{:+.1f}"),
        "",
        f"## What teams actually did — {latest}",
        f"Stops among classified finishers: {', '.join(f'{int(k)}-stop × {v}' for k, v in stop_mix.items())}.",
        "",
        md_table(acts.head(10)),
        "",
        "## Model verdict for every circuit (per-circuit fits, same rules)",
        "Rough screen only — circuit offsets are noisy where few drivers overlapped compounds in clean air.",
        "",
        md_table(all_circuit_verdicts(losses, clean), "{:.1f}"),
        "",
        "## Caveats",
        "- Deterministic, single-car model: no traffic, undercut/overcut, tyre warm-up on the out-lap, or tyre cliff "
        "beyond the observed stint lengths. Safety cars enter only through the SC-stop scenario above.",
        "- Linear degradation from race data reflects managed pace; true push-pace degradation is higher, which "
        "favours more stops (see the `deg x1.25/1.5` rows).",
        "- The circuit fit pools 2023–2026; 2026 cars/tyres degrade differently (see `06_degradation.md`, by season).",
        "",
    ]
    out = REPORTS / "07_strategy.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    circuit_id = argv[0] if argv else DEFAULT_CIRCUIT
    REPORTS.mkdir(exist_ok=True)
    out = write_report(circuit_id)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
