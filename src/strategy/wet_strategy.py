"""Wet-weather tyre crossover: when to leave slicks for INTERMEDIATEs (and come back), 2023 onward.

Rule: if the race has rain and a car on slicks is losing more than X seconds per lap to its dry baseline, pit for
INTERMEDIATEs. X is where the two compounds are equally fast; the pit stop itself raises the bar a little.

Measurement (wet races only: `is_wet_race`, rain in > 5% of race-window weather samples):
  - dry baseline  = the driver's median green, rain-free slick lap in that race (>= MIN_BASE_LAPS such laps)
  - slick delta s = lap time on slicks - dry baseline; inter delta i = lap time on inters - dry baseline
  - green laps only: no SC/VSC/RED, no lap 1, no in/out laps, |delta| <= MAX_DELTA
Two kinds of observation pair a slick delta with an inter delta under the same conditions:
  - same_lap: race-laps with >= 2 cars on each compound (field medians of s and i on that lap)
  - switch:   a driver changing slick <-> inter under green (median of the 2 laps before the stop vs the 2 laps
              after the out-lap, on the other compound)
Model (Theil-Sen, robust to the odd crashed / unflagged slow lap):
    gap(s) = i - s = a + b * s        (a > 0: inters are slower on a dry track; b < 0: they gain as it gets wetter)
    crossover X = -a / b              (slick delta where both compounds lap equally fast)
Decision with a pit stop of L seconds and conditions expected to last N more laps (gain per lap = -b * (s - X)):
    on slicks: pit for inters when s > X + L / (-b * N)
    on inters: pit for slicks when the slick-equivalent delta falls below X - L / (-b * N)
Uncertainty: bootstrap over races. The dry degradation model (src/strategy/degradation.py) keeps excluding these
wet races; this module is the only place they are used for tyre strategy.

Usage: python src/strategy/wet_strategy.py
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import theilslopes

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.build_features import WET_RAIN_SHARE, wet_races  # noqa: E402
from features.common import PROCESSED, REPORTS, load, md_table  # noqa: E402
from strategy.degradation import DRY, NEUTRAL, lap_table  # noqa: E402

INTER = "INTERMEDIATE"
MIN_BASE_LAPS = 5
MAX_DELTA = 40.0                 # s off dry pace; slower green laps are incidents, not conditions
MIN_PER_COMPOUND = 2             # cars needed on each compound for a same_lap observation
HORIZON = 10                     # laps the current conditions are assumed to last when deciding
N_BOOT = 500
RACE_LAPS = 60                   # simulated race length
OBS_PATH = PROCESSED / "wet_crossover_obs.parquet"


@dataclass
class Crossover:
    a: float                     # inter - slick gap (s/lap) on a dry track
    b: float                     # change in that gap per second of slick delta (negative)
    pit_loss: float              # s lost by a green-flag tyre change in the wet

    @property
    def x(self) -> float:
        """Slick delta (s off dry pace) at which slicks and inters are equally fast."""
        return -self.a / self.b

    def inter_delta(self, slick_delta):
        return slick_delta + self.a + self.b * slick_delta

    def slick_equivalent(self, inter_delta):
        """Invert inter_delta: the slick delta that conditions with this inter delta correspond to."""
        return (inter_delta - self.a) / (1 + self.b)

    def gain_per_lap(self, slick_delta):
        """Seconds per lap inters are faster than slicks (negative = slicks faster)."""
        return -(self.a + self.b * slick_delta)

    def to_inters_threshold(self, laps_ahead: float = HORIZON) -> float:
        return self.x + self.pit_loss / (-self.b * laps_ahead)

    def to_slicks_threshold(self, laps_ahead: float = HORIZON) -> float:
        return self.x - self.pit_loss / (-self.b * laps_ahead)

    def should_pit(self, on: str, slick_delta: float, laps_ahead: float = HORIZON) -> bool:
        """Pit now? `on` is the current tyre class ("slick" or "inter"); slick_delta describes the conditions."""
        if laps_ahead <= 0:
            return False
        if on == "slick":
            return slick_delta > self.to_inters_threshold(laps_ahead)
        return slick_delta < self.to_slicks_threshold(laps_ahead)


# --------------------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------------------
def wet_lap_table(m: pd.DataFrame, wet_ids: list[str]) -> pd.DataFrame:
    """Laps of wet races with the driver's dry baseline and delta to it."""
    w = m[m.race_id.isin(wet_ids)].sort_values(["result_id", "lap_number"]).copy()
    w["slick"] = w.compound_name.isin(DRY)
    w["inter"] = w.compound_name.eq(INTER)
    rain = w["rain_at_lap"] if "rain_at_lap" in w else pd.Series(False, index=w.index)
    w["ok"] = (~w.track_status.isin(NEUTRAL) & ~w.is_pit_in & ~w.is_pit_out & (w.lap_number > 1)
               & w.lap_s.notna())
    base = w[w.ok & w.slick & ~rain].groupby("result_id").lap_s.agg(["median", "size"])
    w["base_s"] = w.result_id.map(base.loc[base["size"] >= MIN_BASE_LAPS, "median"])
    w["delta"] = w.lap_s - w.base_s
    w["ok"] &= w.base_s.notna() & w.delta.between(-5, MAX_DELTA)
    return w


def same_lap_obs(w: pd.DataFrame) -> pd.DataFrame:
    d = w[w.ok & (w.slick | w.inter)]
    g = d.groupby(["race_id", "lap_number"])
    per = pd.DataFrame({"n_slick": g.slick.sum(), "n_inter": g.inter.sum(),
                        "s": d[d.slick].groupby(["race_id", "lap_number"]).delta.median(),
                        "i": d[d.inter].groupby(["race_id", "lap_number"]).delta.median()})
    per = per[(per.n_slick >= MIN_PER_COMPOUND) & (per.n_inter >= MIN_PER_COMPOUND)].dropna(subset=["s", "i"])
    return per.reset_index().assign(source="same_lap", kind="", result_id=None)[
        ["race_id", "lap_number", "result_id", "source", "kind", "s", "i"]]


def switch_obs(w: pd.DataFrame) -> pd.DataFrame:
    """Slick <-> inter changes under green: the driver's first laps on the new compound, paired with the
    conditions on those same laps.

    Conditions = the field median on the old compound over the same laps when at least MIN_PER_COMPOUND cars are
    still on it every lap (`matched`); otherwise the driver's own last laps before the stop. Matching matters: rain
    builds or dries within a few laps, so a before/after pair is biased (a wetter track after the stop inflates
    the gap for slick->inter and deflates it for inter->slick).
    """
    st = (w.groupby(["race_id", "result_id", "stint_number"])
           .agg(comp=("compound_name", "first"), first=("lap_number", "min"), last=("lap_number", "max"))
           .reset_index().sort_values(["result_id", "stint_number"]))
    ok = w[w.ok].set_index(["result_id", "lap_number"]).delta
    good = w[w.ok]
    field = {cls: (good[good[cls]].groupby(["race_id", "lap_number"]).delta.median(),
                   good[good[cls]].groupby(["race_id", "lap_number"]).size()) for cls in ("slick", "inter")}

    def field_on(cls: str, race_id: str, laps: list[int]) -> float | None:
        med, n = field[cls]
        idx = [(race_id, x) for x in laps]
        if not laps or (n.reindex(idx).fillna(0) < MIN_PER_COMPOUND).any():
            return None
        return float(med.reindex(idx).median())

    rows = []
    for rid, g in st.groupby("result_id", sort=False):
        g = g.reset_index(drop=True)
        for k in range(len(g) - 1):
            a, b = g.loc[k], g.loc[k + 1]
            if a.comp in DRY and b.comp == INTER:
                kind = "slick->inter"
            elif a.comp == INTER and b.comp in DRY:
                kind = "inter->slick"
            else:
                continue
            after = ok.reindex([(rid, n) for n in range(int(b["first"]) + 1, int(b["first"]) + 3)]).dropna()
            if after.empty:
                continue
            old_cls = "slick" if kind == "slick->inter" else "inter"
            same = field_on(old_cls, a.race_id, [n for _, n in after.index])
            if same is None:
                before = ok.reindex([(rid, n) for n in range(int(a["last"]) - 2, int(a["last"]))]).dropna()
                if before.empty:
                    continue
                same = before.median()
            post = after.median()
            s, i = (same, post) if kind == "slick->inter" else (post, same)
            rows.append({"race_id": a.race_id, "lap_number": int(a["last"]), "result_id": rid, "source": "switch",
                         "kind": kind, "s": s, "i": i,
                         "matched": field_on(old_cls, a.race_id, [n for _, n in after.index]) is not None})
    return pd.DataFrame(rows, columns=["race_id", "lap_number", "result_id", "source", "kind", "s", "i", "matched"])


def observations(w: pd.DataFrame) -> pd.DataFrame:
    obs = pd.concat([same_lap_obs(w), switch_obs(w)], ignore_index=True)
    obs["gap"] = obs.i - obs.s
    return obs[obs.s.between(-5, MAX_DELTA) & obs.i.between(-5, MAX_DELTA)].reset_index(drop=True)


def wet_pit_loss(w: pd.DataFrame) -> pd.Series:
    """Green slick <-> inter stops: in-lap + out-lap minus the median of non-pitting cars on those two laps."""
    field = w[~w.is_pit_in & ~w.is_pit_out].groupby(["race_id", "lap_number"]).lap_s.median()
    nxt = w[["result_id", "lap_number", "lap_s", "compound_name", "track_status"]].assign(
        lap_number=lambda d: d.lap_number - 1).rename(columns={"lap_s": "out_s", "compound_name": "out_comp",
                                                             "track_status": "out_status"})
    s = w[w.is_pit_in].merge(nxt, on=["result_id", "lap_number"])
    change = (s.compound_name.isin(DRY) & s.out_comp.eq(INTER)) | (s.compound_name.eq(INTER) & s.out_comp.isin(DRY))
    green = ~s.track_status.isin(NEUTRAL) & ~s.out_status.isin(NEUTRAL)
    s = s[change & green]
    ref = (field.reindex(pd.MultiIndex.from_arrays([s.race_id, s.lap_number])).to_numpy()
           + field.reindex(pd.MultiIndex.from_arrays([s.race_id, s.lap_number + 1])).to_numpy())
    loss = pd.Series(s.lap_s.to_numpy() + s.out_s.to_numpy() - ref, index=s.index)
    return loss[loss.between(3, 60)]


# --------------------------------------------------------------------------------------
# Fit
# --------------------------------------------------------------------------------------
def fit_gap(obs: pd.DataFrame) -> tuple[float, float]:
    """Theil-Sen fit of gap = a + b * s. Returns (a, b)."""
    # "joint" intercept = median(gap - slope * s); the default median(gap) - slope * median(s) is outlier-sensitive
    slope, intercept, _, _ = theilslopes(obs.gap.to_numpy(), obs.s.to_numpy(), method="joint")
    return float(intercept), float(slope)


def fit_crossover(obs: pd.DataFrame, pit_loss: float, n_boot: int = N_BOOT, seed: int = 0
                  ) -> tuple[Crossover, pd.DataFrame]:
    a, b = fit_gap(obs)
    races = obs.race_id.unique()
    rng = np.random.default_rng(seed)
    by_race = {r: g for r, g in obs.groupby("race_id")}
    boots = []
    for _ in range(n_boot):
        sample = pd.concat([by_race[r] for r in rng.choice(races, len(races))], ignore_index=True)
        if sample.s.nunique() < 3:
            continue
        ba, bb = fit_gap(sample)
        boots.append({"a": ba, "b": bb, "x": -ba / bb if bb < 0 else np.nan})
    return Crossover(a, b, pit_loss), pd.DataFrame(boots)


# --------------------------------------------------------------------------------------
# Simulation
# --------------------------------------------------------------------------------------
def lap_times(c: Crossover, slick_delta: np.ndarray, plan: np.ndarray) -> np.ndarray:
    """Seconds off dry pace per lap; plan[t] is True when lap t is run on inters. Pit loss on each change lap."""
    t = np.where(plan, c.inter_delta(slick_delta), slick_delta).astype(float)
    t[1:] += c.pit_loss * (plan[1:] != plan[:-1])
    return t


def rule_plan(c: Crossover, slick_delta: np.ndarray, horizon: int = HORIZON, start: str = "slick") -> np.ndarray:
    """The threshold rule run live: conditions seen on lap t decide the tyre for lap t+1."""
    n = len(slick_delta)
    plan = np.zeros(n, dtype=bool)
    on = start
    plan[0] = on == "inter"
    for t in range(n - 1):
        if c.should_pit(on, slick_delta[t], min(horizon, n - 1 - t)):
            on = "inter" if on == "slick" else "slick"
        plan[t + 1] = on == "inter"
    return plan


def oracle_plan(c: Crossover, slick_delta: np.ndarray, start: str = "slick") -> np.ndarray:
    """Best possible tyre sequence with perfect foresight (dynamic programme over slick/inter per lap)."""
    n = len(slick_delta)
    cost = np.vstack([slick_delta, c.inter_delta(slick_delta)]).astype(float)       # [0]=slick, [1]=inter
    best = np.full((n, 2), np.inf)
    prev = np.zeros((n, 2), dtype=int)
    s0 = 1 if start == "inter" else 0
    best[0, s0] = cost[s0, 0]
    for t in range(1, n):
        for k in (0, 1):
            stay, swap = best[t - 1, k], best[t - 1, 1 - k] + c.pit_loss
            prev[t, k] = k if stay <= swap else 1 - k
            best[t, k] = min(stay, swap) + cost[k, t]
    k = int(np.argmin(best[-1]))
    plan = np.zeros(n, dtype=bool)
    for t in range(n - 1, -1, -1):
        plan[t] = k == 1
        k = prev[t, k]
    return plan


def scenarios(n: int = RACE_LAPS) -> dict[str, np.ndarray]:
    """Slick delta per lap (s off dry pace) for a few rain patterns on a 60-lap race."""
    lap = np.arange(1, n + 1)
    ramp = lambda start, rate, top: np.clip((lap - start + 1) * rate, 0, top)  # noqa: E731
    return {
        "passing shower (peaks 8 s, 6 laps)": np.where((lap >= 30) & (lap <= 35), 8.0, 0.0),
        "drizzle that settles at 12 s": ramp(25, 2.0, 12.0),
        "heavy rain to the flag (25 s)": ramp(30, 3.0, 25.0),
        "downpour then drying": np.maximum(ramp(25, 4.0, 20.0) - np.clip((lap - 40) * 1.5, 0, None), 0),
        "late shower, 6 laps to go (18 s)": np.where(lap >= n - 5, 18.0, 0.0),
    }


def compare_policies(c: Crossover, horizon: int = HORIZON) -> pd.DataFrame:
    rows = []
    for name, d in scenarios().items():
        plans = {"stay on slicks": np.zeros(len(d), dtype=bool), f"threshold rule (N={horizon})":
                 rule_plan(c, d, horizon), "perfect foresight": oracle_plan(c, d)}
        base = None
        for pol, plan in plans.items():
            total = lap_times(c, d, plan).sum()
            base = total if base is None else base
            changes = np.flatnonzero(plan[1:] != plan[:-1]) + 2                  # first lap on the new tyre
            rows.append({"scenario": name, "policy": pol, "time_lost_s": total,
                         "vs_stay_out_s": total - base,
                         "tyre_changes_on_lap": ", ".join(map(str, changes)) or "-"})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# Replay on real wet races
# --------------------------------------------------------------------------------------
def replay(w: pd.DataFrame, c: Crossover, horizon: int = HORIZON) -> pd.DataFrame:
    """Field-median slick delta per lap vs when the rule would call inters, and when the field actually switched."""
    rows = []
    for race_id, g in w.groupby("race_id"):
        slick = g[g.ok & g.slick].groupby("lap_number").delta.median()
        last = int(g.lap_number.max())
        on_inter = g[g.inter].groupby("lap_number").result_id.nunique()
        running = g.groupby("lap_number").result_id.nunique()
        share = (on_inter.reindex(running.index).fillna(0) / running)
        # first lap on inters after a slick stint (a real change, not a car that started on inters)
        prev_slick = g.slick.groupby(g.result_id).shift(1, fill_value=False)
        firsts = g[g.inter & prev_slick].groupby("result_id").lap_number.min()
        trig = [n for n, s in slick.items() if c.should_pit("slick", s, min(horizon, last - n))]
        rows.append({"race_id": race_id, "laps": last,
                     "max_field_slick_delta_s": slick.max() if len(slick) else np.nan,
                     "rule_calls_inters_after_lap": trig[0] if trig else None,
                     "first_switch_lap": int(firsts.min()) if len(firsts) else None,
                     "half_field_on_inters_lap": int(share[share >= 0.5].index.min()) if (share >= 0.5).any()
                     else None,
                     "started_on_inters": int((g[g.lap_number == 1].inter).sum())})
    return pd.DataFrame(rows)


def switch_timing(obs: pd.DataFrame, c: Crossover) -> pd.DataFrame:
    sw = obs[obs.source == "switch"]
    return sw.groupby("kind").agg(stops=("s", "size"), median_slick_delta_s=("s", "median"),
                                  median_inter_delta_s=("i", "median"),
                                  share_beyond_crossover=("s", lambda s: float((s > c.x).mean()))).reset_index()


# --------------------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------------------
def switch_text(timing: pd.DataFrame, c: Crossover) -> str:
    med = timing.set_index("kind").median_slick_delta_s.get("slick->inter", np.nan)
    if not np.isfinite(med):
        return "No green-flag slick → inter changes with a dry baseline."
    if med < c.x - 1:
        return (f"Teams went to inters at a median slick delta of {med:.1f} s, well below the {c.x:.1f} s break-even. "
                "Two reasons this can be rational: (1) the rain usually keeps getting heavier, so the last slick "
                "laps understate the coming ones; (2) one lap too late on slicks in heavy rain can cost far more "
                "than the average (aquaplaning, spins, going off). With a trustworthy radar, apply the trigger to "
                "the forecast delta, not the current one.")
    if med > c.to_inters_threshold(HORIZON) + 1:
        return (f"Teams went to inters at a median slick delta of {med:.1f} s, later than the trigger "
                f"({c.to_inters_threshold(HORIZON):.1f} s for {HORIZON} laps of rain). Under this model, waiting that "
                "long costs time.")
    return (f"Teams went to inters at a median slick delta of {med:.1f} s, close to the {c.x:.1f} s break-even and "
            f"below the {c.to_inters_threshold(HORIZON):.1f} s trigger for {HORIZON} laps of rain. Real calls are "
            "consistent with the model, and if anything slightly early. That is sensible when the rain is still "
            "building (the coming laps will be slower than the last one) and because one lap too late on slicks "
            "can cost far more than the average.")


def write_report(c: Crossover, boots: pd.DataFrame, obs: pd.DataFrame, losses: pd.Series, wet_ids: list[str],
                 w: pd.DataFrame) -> Path:
    q = lambda col: boots[col].quantile([0.05, 0.95]).to_numpy()  # noqa: E731
    xlo, xhi = q("x")
    alo, ahi = q("a")
    blo, bhi = q("b")
    curve = pd.DataFrame({"slick_delta_s": [0, 2, 4, 6, 8, 10, 12, 14, 16, 20, 25, 30]})
    curve["inter_delta_s"] = c.inter_delta(curve.slick_delta_s)
    curve["inters_faster_by_s_per_lap"] = c.gain_per_lap(curve.slick_delta_s)
    thr = pd.DataFrame({"laps_ahead": [3, 5, 10, 20, 40]})
    thr["pit_for_inters_when_slicks_slower_than_s"] = [c.to_inters_threshold(n) for n in thr.laps_ahead]
    thr["back_to_slicks_when_below_s"] = [c.to_slicks_threshold(n) for n in thr.laps_ahead]
    binned = (obs.assign(bin=pd.cut(obs.s, [-5, 1, 3, 5, 8, 11, 15, 20, MAX_DELTA]))
                 .groupby("bin", observed=True).agg(n=("gap", "size"), median_gap_s=("gap", "median"))
                 .reset_index().assign(bin=lambda d: d["bin"].astype(str)))
    per_src = obs.groupby(["source", "kind"]).agg(n=("gap", "size"), races=("race_id", "nunique")).reset_index()
    rep = replay(w, c)
    sims = compare_policies(c)
    timing = switch_timing(obs, c)
    lines = [
        "# 09 — Wet-weather strategy: the slick → intermediate crossover",
        "",
        "Generated by `src/strategy/wet_strategy.py` from `data/silver/` (lap, stint, weather, race control).",
        "",
        "## The rule",
        f"> If a race has rain and a car on slicks is losing more than **X = {c.x:.1f} s per lap** to its dry "
        f"baseline, intermediates are faster. Pit for INTERMEDIATEs once the loss exceeds X plus the pit-stop "
        f"cost spread over the laps the rain is expected to last: **{c.to_inters_threshold(HORIZON):.1f} s** if it "
        f"lasts {HORIZON} more laps, **{c.to_inters_threshold(20):.1f} s** for 20 laps.",
        "",
        f"X = {c.x:.1f} s (90% interval over races {xlo:.1f}–{xhi:.1f} s). Wet pit-stop cost L = {c.pit_loss:.1f} s "
        f"(median of {len(losses)} green slick↔inter stops).",
        "",
        "## How the crossover works",
        "- **Dry baseline.** For each driver in a wet race: the median green, rain-free lap on slicks in that same "
        f"race (at least {MIN_BASE_LAPS} such laps). This removes car, driver and circuit pace, so a delta of 6 s "
        "means the same thing at Monaco and Silverstone.",
        "- **Slick delta** = lap time on slicks − dry baseline. It is the live wetness gauge: it grows as the track "
        "gets wetter. **Inter delta** is the same for laps on intermediates.",
        "- **Intermediates have a fixed cost and a slope.** On a dry track inters are slower (they overheat and "
        "have less grip): the gap is **a = "
        f"{c.a:.1f} s/lap** ({alo:.1f}–{ahi:.1f}). Every extra second slicks lose to the water, inters lose only "
        f"{1 + c.b:.2f} s, so the gap closes by **|b| = {-c.b:.2f} s** per second of slick delta "
        f"({-bhi:.2f}–{-blo:.2f}).",
        f"- **Crossover.** Gap = a + b·s reaches zero at s = −a/b = **{c.x:.1f} s**. Below it slicks are faster "
        "(stay out); above it inters are faster.",
        "- **The stop has to pay for itself.** Above the crossover inters gain |b|·(s − X) per lap. Over N laps that "
        "must beat the pit loss L, so the trigger is s > X + L / (|b|·N). The longer the rain is expected to last, the "
        "closer the trigger is to X. With a few laps left it is almost never worth switching.",
        "- **Coming back.** The same line works in reverse on a drying track: go back to slicks once the "
        "slick-equivalent delta drops below X − L/(|b|·N). On inters you see the inter delta, which moves only "
        f"{1 + c.b:.2f} s per second of wetness. That is a weak signal, so in practice the cue is the lap times of "
        "cars that are already on slicks.",
        "",
        "### Gap curve (fitted)",
        md_table(curve, "{:.1f}"),
        "",
        "### Trigger by expected rain duration",
        md_table(thr, "{:.1f}"),
        "",
        "## Data",
        f"- Wet races (`is_wet_race`: rain in > {WET_RAIN_SHARE:.0%} of race-window weather samples, "
        f"{len(wet_ids)}): {', '.join(wet_ids)}.",
        f"- Drivers with a dry baseline: {w.dropna(subset=['base_s']).result_id.nunique()} of "
        f"{w.result_id.nunique()} driver-races. Races that were wet from the start (e.g. 2024 Interlagos, 2025 "
        "Albert Park) have no dry baseline and contribute nothing.",
        "- Two kinds of observation, each a slick delta and an inter delta under the same conditions: `same_lap` "
        f"(race-laps with ≥ {MIN_PER_COMPOUND} cars on each compound, field medians) and `switch` (a driver "
        "changing compound under green: 2 laps before the stop vs 2 laps after the out-lap).",
        md_table(per_src),
        "- Fit: Theil–Sen line of gap on slick delta (robust to the odd incident lap), observations with "
        f"|delta| ≤ {MAX_DELTA:.0f} s; 90% intervals from {len(boots)} race-bootstrap resamples.",
        "",
        "### Observed gap by slick delta (all observations)",
        md_table(binned, "{:.2f}"),
        "",
        "## When did teams actually switch?",
        md_table(timing, "{:.2f}"),
        "",
        switch_text(timing, c),
        "",
        "## Replay on the wet races (field-median slick delta, rule with N = "
        f"{HORIZON})",
        md_table(rep, "{:.1f}"),
        "",
        "`rule_calls_inters_after_lap` is the first lap on which the field-median slick delta exceeds the trigger. "
        "Empty means the field on slicks never got slow enough, either because the shower was short or because "
        "the cars had already switched before the slick laps got that slow. `first_switch_lap` is the first lap "
        "any car ran on inters after a slick stint. Races started on inters (`started_on_inters` > 0) are mostly "
        "about the reverse decision.",
        "",
        f"## Simulation ({RACE_LAPS}-lap race, fitted crossover, L = {c.pit_loss:.1f} s)",
        "Lap time is measured as seconds off dry pace. The threshold rule uses the conditions seen on lap t to "
        "pick the tyre for lap t+1. `perfect foresight` is the best possible sequence for that rain pattern "
        "(dynamic programme).",
        md_table(sims, "{:.1f}"),
        "",
        "## Caveats",
        "- Few wet races (12 in 2023–2026) and fewer with laps where slicks and inters ran at the same time. "
        "The crossover is a pooled average over circuits, temperatures and rain intensities. The binned gaps are "
        "not a perfectly straight line (see the table above): there are few observations above 10 s of slick "
        "delta, and some resamples flatten the slope. That is why the 90% interval for X is lopsided "
        f"({xlo:.1f}–{xhi:.1f} s). Read X as \"about {c.x:.0f} s, possibly more\", not as a precise number.",
        f"- `switch` observations are matched on conditions where possible ({int(obs.get('matched', pd.Series(dtype=bool)).fillna(False).sum())} "
        f"of {int((obs.source == 'switch').sum())}): the driver's laps on the new compound are paired with cars still on "
        "the old compound on the same laps. The rest fall back to the driver's own last laps before the stop, a few "
        "minutes earlier. When rain is building, the inter laps then run in slightly wetter conditions than the slick "
        "laps they are paired with (and the reverse on a drying track), which blurs the line. A synthetic test in "
        "`tests/test_wet_strategy.py` checks that the matched estimate recovers a known crossover.",
        "- Full WET tyres are not modelled: they are mostly used behind the safety car or under red flags, so too "
        "few green laps exist.",
        "- The rule needs the delta for the coming laps. Live, that comes from the radar or forecast plus the lap "
        "times of the cars that are slowest on slicks. Track position, safety-car timing and free stops are not "
        "modelled.",
        "- Dry tyre degradation (`reports/06_degradation.md`) still excludes these wet races, so its compound "
        "slopes are dry-only.",
        "",
    ]
    out = REPORTS / "09_wet_strategy.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def main() -> None:
    wr = wet_races(load("weather"))
    wet_ids = sorted(wr[wr].index)
    w = wet_lap_table(lap_table(), wet_ids)
    obs = observations(w)
    losses = wet_pit_loss(w)
    c, boots = fit_crossover(obs, float(losses.median()))
    PROCESSED.mkdir(parents=True, exist_ok=True)
    obs.to_parquet(OBS_PATH, index=False)
    REPORTS.mkdir(exist_ok=True)
    out = write_report(c, boots, obs, losses, wet_ids, w)
    print(f"wrote {out}")
    print(f"a={c.a:.2f} b={c.b:.3f} X={c.x:.2f} pit_loss={c.pit_loss:.1f} n_obs={len(obs)} "
          f"X90=[{boots.x.quantile(.05):.2f}, {boots.x.quantile(.95):.2f}]")
    print(compare_policies(c).round(1).to_string(index=False))


if __name__ == "__main__":
    main()
