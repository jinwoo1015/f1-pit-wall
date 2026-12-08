"""Calibrated podium / points probabilities and fair decimal odds for every 2025 and 2026 race.

Walk-forward (expanding window across seasons), so every race's odds are genuinely pre-race:
  for each target race R in 2025-2026, fit the configuration selected in train.py on all races before R
  (2023 onward), predict R, then calibrate with the selected variant:
    - `race_norm`: shift the race's logits so probabilities sum to 3 (podium) / 10 (points);
    - `platt`: Platt recalibration fitted on out-of-sample predictions of earlier target races only.
Decimal odds = 1 / p (fair odds, no bookmaker margin). 2025 rows are the validation season, 2026 rows the test
season; races not yet run (no grid / qualifying) are not priced.

Usage: python src/models/predict_odds.py   (run src/models/train.py first to pick the model)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import PROCESSED, REPORTS, TEST_SEASON, VAL_SEASON, load, md_table  # noqa: E402
from models.train import (SELECTION_PATH, TARGETS, Platt, fit_predict, load_features, metrics,  # noqa: E402
                          model_feature_cols, race_normalize, slot_baseline)

PRICE_SEASONS = (VAL_SEASON, TEST_SEASON)
MIN_PLATT_RACES = 5               # earlier out-of-sample races needed before a Platt step is fitted
P_CLIP = (1e-3, 0.999)            # caps decimal odds at 1000.0
ODDS_PATH = REPORTS / "05_driver_odds.csv"
RAW_OOF_PATH = PROCESSED / "odds_raw_oof.parquet"   # uncalibrated walk-forward p; what_if fits Platt from it


def load_selection() -> dict:
    if SELECTION_PATH.exists():
        return json.loads(SELECTION_PATH.read_text(encoding="utf-8"))["best"]
    return {t: {"model": "lightgbm", "variant": "race_norm", "params": {}} for t in TARGETS}


def walk_forward(df: pd.DataFrame, target: str, model: str, variant: str, params: dict | None = None,
                 seasons=PRICE_SEASONS) -> pd.Series:
    """Out-of-sample probability for every row of the target seasons (NaN elsewhere)."""
    cols = model_feature_cols(df)
    k = TARGETS[target]
    oof = pd.Series(np.nan, index=df.index, name=f"p_{target}")
    raw_oof = pd.Series(np.nan, index=df.index)
    for seq in sorted(df.loc[df.season_year.isin(seasons), "race_seq"].unique()):
        train, test = df[df.race_seq < seq], df[df.race_seq == seq]
        p = fit_predict(model, train, test, target, cols, params)
        raw_oof.loc[test.index] = p
        if "platt" in variant:
            prior = raw_oof.notna() & (df.race_seq < seq)
            if df.loc[prior, "race_id"].nunique() >= MIN_PLATT_RACES:
                p = Platt().fit(raw_oof[prior].to_numpy(), df.loc[prior, target].to_numpy()).transform(p)
        if "race_norm" in variant:
            p = race_normalize(p, test.race_id, k)
        oof.loc[test.index] = np.clip(p, *P_CLIP)
    oof.attrs["raw"] = raw_oof
    return oof


def build_odds() -> tuple[pd.DataFrame, dict]:
    df = load_features()
    sel = load_selection()
    raw = df[["race_id", "race_seq", "driver_id"] + list(TARGETS)].copy()
    for target, s in sel.items():
        oof = walk_forward(df, target, s["model"], s["variant"], s.get("params"))
        df[f"p_{target}"] = oof
        raw[f"raw_p_{target}"] = oof.attrs["raw"]
    RAW_OOF_PATH.parent.mkdir(parents=True, exist_ok=True)
    raw[raw.filter(like="raw_p_").notna().any(axis=1)].to_parquet(RAW_OOF_PATH, index=False)
    # coherence: a podium is a points finish, so P(points) >= P(podium) (separate models can disagree slightly)
    df["p_points_finish"] = np.maximum(df.p_points_finish, df.p_podium)
    for t in TARGETS:                                          # grid-slot benchmark, also walk-forward
        df[f"grid_p_{t}"] = np.nan
        for seq in df.loc[df.p_podium.notna(), "race_seq"].unique():
            m = df.race_seq == seq
            df.loc[m, f"grid_p_{t}"] = slot_baseline(df[df.race_seq < seq], df[m], t)
    race = load("race")[["race_id", "race_name"]]
    drv = load("driver")[["driver_id", "driver_code", "given_name", "family_name"]]
    out = (df.merge(race, on="race_id").merge(drv, on="driver_id", how="left")
             .loc[lambda d: d.p_podium.notna()].copy())
    out["driver_name"] = out.given_name + " " + out.family_name
    for t in TARGETS:
        out[f"p_{t}"] = out[f"p_{t}"].round(4)
        out[f"odds_{t}"] = (1 / out[f"p_{t}"]).round(2)                   # from the published p, so 1/p holds
    out["model_podium"] = f"{sel['podium']['model']}/{sel['podium']['variant']}"
    out["model_points"] = f"{sel['points_finish']['model']}/{sel['points_finish']['variant']}"
    out["fold"] = np.where(out.season_year == TEST_SEASON, "test", "validation")
    first = df.loc[df.race_seq == 1, "race_id"].iat[0]
    out["trained_on"] = f"{first} .. previous race"
    cols = ["season_year", "round", "fold", "race_id", "race_name", "driver_id", "driver_code", "driver_name",
            "constructor_id", "grid_raw", "quali_position", "p_podium", "odds_podium", "p_points_finish",
            "odds_points_finish", "model_podium", "model_points", "trained_on", "finish_position", "podium",
            "points_finish", "grid_p_podium", "grid_p_points_finish"]
    out = (out[cols].rename(columns={"season_year": "season", "grid_raw": "grid", "podium": "actual_podium",
                                     "points_finish": "actual_points_finish",
                                     "finish_position": "actual_finish_position"})
              .sort_values(["season", "round", "p_podium", "p_points_finish"], ascending=[True, True, False, False]))
    out["quali_position"] = out.quali_position.astype("Int64")
    return out, sel


def summary(out: pd.DataFrame, sel: dict) -> str:
    rows = []
    for season in PRICE_SEASONS:
        o = out[out.season == season]
        for t in TARGETS:
            y = o[f"actual_{t}"].to_numpy()
            rows.append({"season": season, "target": t, "model": f"{sel[t]['model']}/{sel[t]['variant']}",
                         **metrics(y, o[f"p_{t}"].to_numpy())})
            rows.append({"season": season, "target": t, "model": "grid_only (walk-forward)",
                         **metrics(y, o[f"grid_p_{t}"].to_numpy())})
    m = pd.DataFrame(rows)
    sums = out.groupby(["season", "round"])[["p_podium", "p_points_finish"]].sum()
    last = out[(out.season == out.season.max()) & (out["round"] == out[out.season == out.season.max()]["round"].max())]
    fav = out.sort_values("p_podium", ascending=False).groupby(["season", "round"]).head(1)
    hit = fav.actual_podium.mean()
    return "\n".join([
        f"# 05 — Driver Odds ({VAL_SEASON}–{TEST_SEASON}, walk-forward)",
        "",
        f"CSV: `reports/05_driver_odds.csv` — {len(out)} driver-race rows: {VAL_SEASON} rounds "
        f"{out[out.season == VAL_SEASON]['round'].min()}–{out[out.season == VAL_SEASON]['round'].max()} "
        f"(validation season) and {TEST_SEASON} rounds {out[out.season == TEST_SEASON]['round'].min()}–"
        f"{out[out.season == TEST_SEASON]['round'].max()} (test season; later 2026 rounds have no grid yet).",
        "Each race is predicted by a model trained only on races before it (expanding window from 2023); odds are "
        f"fair decimal odds `1/p` (p clipped to [{P_CLIP[0]}, {P_CLIP[1]}]). Model: "
        f"podium `{sel['podium']['model']}/{sel['podium']['variant']}` {json.dumps(sel['podium'].get('params', {}))}, "
        f"points `{sel['points_finish']['model']}/{sel['points_finish']['variant']}` "
        f"{json.dumps(sel['points_finish'].get('params', {}))} (selected on 2025 in `04_model_eval.md`).",
        "",
        "## Out-of-sample quality of the published probabilities",
        md_table(m),
        "",
        f"- Podium favourite (highest p) finished on the podium in {hit:.0%} of priced races.",
        f"- Per-race probability sums: podium {sums.p_podium.min():.2f}–{sums.p_podium.max():.2f} (target 3), "
        f"points {sums.p_points_finish.min():.2f}–{sums.p_points_finish.max():.2f} (target 10; can exceed 10 "
        "slightly because P(points) is floored at P(podium) for coherence).",
        "- Note: the walk-forward model for 2026 also learns from earlier 2026 races, so it adapts to the new "
        "regulations faster than the frozen 2023–2024 model scored in `04_model_eval.md`.",
        "- Wet races are priced like any other. The model uses no wet-weather features (`is_wet_race` and driver wet "
        "skill gave no log-loss lift in `04_model_eval.md`), so the odds need no rain forecast and use only "
        "information available before lights out.",
        "",
        f"## Example — {last.season.iat[0]} round {last['round'].iat[0]} ({last.race_name.iat[0]}), top 10 by podium "
        "probability",
        md_table(last.head(10)[["driver_name", "constructor_id", "grid", "quali_position", "p_podium", "odds_podium",
                                "p_points_finish", "odds_points_finish", "actual_finish_position"]]),
        "",
    ])


def main() -> None:
    out, sel = build_odds()
    REPORTS.mkdir(exist_ok=True)
    out.drop(columns=["grid_p_podium", "grid_p_points_finish"]).to_csv(ODDS_PATH, index=False)
    (REPORTS / "05_driver_odds.md").write_text(summary(out, sel), encoding="utf-8")
    print(f"wrote {ODDS_PATH} rows={len(out)}")
    print(summary(out, sel))


if __name__ == "__main__":
    main()
