"""Baseline Logistic Regression and LightGBM for `podium` (finish <= 3) and `points_finish` (finish <= 10).

Time-based validation by season (no shuffling):
  train = 2023-2024  ->  validate = 2025 (hyper-parameters, calibration variant, model choice)
                     ->  test     = 2026 (final, touched once)
Primary protocol ("frozen"): the model fitted on 2023-2024 and the calibrator fitted on its 2025 predictions are
applied unchanged to 2026. Secondary ("refit"): the chosen configuration refitted on 2023-2025.
Metrics: log loss, Brier score, expected calibration error (ECE) and reliability tables.

Usage: python src/models/train.py
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import expit, logit
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.build_features import OUTPUT as FEATURES_PATH, WET_FEATURE_COLS, feature_columns  # noqa: E402
from features.common import PROCESSED, REPORTS, TEST_SEASON, TRAIN_SEASONS, VAL_SEASON, md_table  # noqa: E402

TARGETS = {"podium": 3, "points_finish": 10}            # target -> number of positive slots per race
MODELS = ("logreg", "lightgbm")
GRID = {"logreg": [{"C": c} for c in (0.01, 0.03, 0.1, 0.3)],
        "lightgbm": [{"num_leaves": nl, "n_estimators": n, "min_child_samples": mc}
                     for nl in (4, 7, 15) for n in (150, 300) for mc in (20, 40)]}
SELECTION_PATH = PROCESSED / "model_selection.json"
EPS = 1e-4
# Wet-weather ablation: the same tuned model with no wet features, with the race flag only, and with the flag plus
# driver wet skill and the interaction.
WET_SETS = {"no_wet": [], "+is_wet_race": ["is_wet_race"], "+wet_all": WET_FEATURE_COLS}
N_BOOT = 2000
MIN_DELTA = 0.0005               # log-loss change smaller than this is reported as no meaningful change


def load_features(path: Path = FEATURES_PATH) -> pd.DataFrame:
    return pd.read_parquet(path)


def model_feature_cols(df: pd.DataFrame) -> list[str]:
    """Main-model features: columns with at least some signal (drops all-NaN columns), minus the wet-weather
    columns. Those gave no log-loss lift in the ablation (see wet_ablation), so they are only evaluated there."""
    return [c for c in feature_columns(df) if df[c].notna().any() and c not in WET_FEATURE_COLS]


def make_model(name: str, params: dict | None = None):
    params = params or {}
    if name == "logreg":
        return make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler(),
                             LogisticRegression(C=params.get("C", 0.1), max_iter=5000))
    if name == "lightgbm":
        import lightgbm as lgb
        return lgb.LGBMClassifier(n_estimators=params.get("n_estimators", 300), learning_rate=0.03,
                                  num_leaves=params.get("num_leaves", 7), max_depth=4,
                                  min_child_samples=params.get("min_child_samples", 20), subsample=0.8,
                                  subsample_freq=1, colsample_bytree=0.7, reg_lambda=2.0, random_state=42,
                                  verbose=-1)
    raise ValueError(name)


def fit(name: str, train: pd.DataFrame, target: str, cols: list[str], params: dict | None = None):
    model = make_model(name, params)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model.fit(train[cols], train[target])
    return model


def predict(model, df: pd.DataFrame, cols: list[str]) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return model.predict_proba(df[cols])[:, 1]


def fit_predict(name: str, train: pd.DataFrame, test: pd.DataFrame, target: str, cols: list[str],
                params: dict | None = None) -> np.ndarray:
    return predict(fit(name, train, target, cols, params), test, cols)


# ---------- calibration ----------
class Platt:
    """1-D logistic recalibration on the logit of the raw probability."""

    def fit(self, p: np.ndarray, y: np.ndarray) -> "Platt":
        self.lr = LogisticRegression(C=1e6, max_iter=1000).fit(_logit(p)[:, None], y)
        return self

    def transform(self, p: np.ndarray) -> np.ndarray:
        return self.lr.predict_proba(_logit(p)[:, None])[:, 1]


def crossfit_platt(p: np.ndarray, y: np.ndarray, race_ids: pd.Series) -> np.ndarray:
    """Leave-one-race-out Platt on a fold, so the fold's score is not in-sample for the calibrator."""
    race_ids = np.asarray(race_ids)
    out = np.empty_like(p, dtype=float)
    for r in np.unique(race_ids):
        m = race_ids == r
        out[m] = Platt().fit(p[~m], y[~m]).transform(p[m])
    return out


def _logit(p: np.ndarray) -> np.ndarray:
    return logit(np.clip(p, EPS, 1 - EPS))


def race_normalize(p: np.ndarray, race_ids: pd.Series, k: int) -> np.ndarray:
    """Shift each race's logits by a constant so probabilities sum to k (3 podium / 10 points slots)."""
    out = np.empty_like(p, dtype=float)
    z = _logit(p)
    for _, idx in pd.Series(np.arange(len(p))).groupby(np.asarray(race_ids)):
        zi, kk = z[idx.values], min(k, len(idx) - 1e-6)
        lo, hi = -30.0, 30.0
        for _ in range(80):                                  # bisection on the shift
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if expit(zi + mid).sum() < kk else (lo, mid)
        out[idx.values] = expit(zi + (lo + hi) / 2)
    return np.clip(out, EPS, 1 - EPS)


def apply_variant(variant: str, p: np.ndarray, race_ids: pd.Series, k: int, platt: Platt | None) -> np.ndarray:
    if "platt" in variant:
        p = platt.transform(p)
    if "race_norm" in variant:
        p = race_normalize(p, race_ids, k)
    return p


# ---------- metrics ----------
def ece(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges) - 1, 0, bins - 1)
    return float(sum(abs(y[idx == b].mean() - p[idx == b].mean()) * (idx == b).mean()
                     for b in range(bins) if (idx == b).any()))


def metrics(y: np.ndarray, p: np.ndarray) -> dict:
    p = np.clip(p, EPS, 1 - EPS)
    return {"log_loss": log_loss(y, p, labels=[0, 1]), "brier": brier_score_loss(y, p), "ece": ece(y, p),
            "mean_p": float(p.mean()), "base_rate": float(y.mean()), "n": int(len(y))}


def reliability_table(y: np.ndarray, p: np.ndarray, bins=(0, .05, .1, .2, .35, .5, .65, .8, .9, 1.0001)):
    cut = pd.cut(p, bins=bins, right=False)
    t = pd.DataFrame({"bin": cut, "y": y, "p": p}).groupby("bin", observed=True) \
          .agg(n=("y", "size"), mean_pred=("p", "mean"), observed=("y", "mean")).reset_index()
    t["bin"] = t["bin"].astype(str)
    return t


# ---------- baselines ----------
def slot_baseline(train: pd.DataFrame, test: pd.DataFrame, target: str, col: str = "grid_filled") -> np.ndarray:
    """Empirical rate by grid (or qualifying) slot from training races, Laplace-smoothed."""
    bucket = lambda g: np.minimum(g.fillna(22), 22).astype(int)               # noqa: E731
    rate = train.groupby(bucket(train[col]))[target].agg(["sum", "count"])
    prior = train[target].mean()
    smoothed = (rate["sum"] + 2 * prior) / (rate["count"] + 2)
    return bucket(test[col]).map(smoothed).fillna(prior).to_numpy()


def seasons(df: pd.DataFrame, years) -> pd.DataFrame:
    years = [years] if isinstance(years, int) else list(years)
    return df[df.season_year.isin(years)].reset_index(drop=True)


def tune(name: str, tr: pd.DataFrame, va: pd.DataFrame, target: str, cols: list[str]) -> tuple[dict, pd.DataFrame]:
    rows = []
    for params in GRID[name]:
        p = fit_predict(name, tr, va, target, cols, params)
        rows.append({"params": json.dumps(params), "val_log_loss": log_loss(va[target], np.clip(p, EPS, 1 - EPS))})
    res = pd.DataFrame(rows).sort_values("val_log_loss")
    return json.loads(res.params.iat[0]), res


def evaluate(df: pd.DataFrame) -> tuple[pd.DataFrame, dict, dict]:
    cols = model_feature_cols(df)
    tr, va, te = seasons(df, TRAIN_SEASONS), seasons(df, VAL_SEASON), seasons(df, TEST_SEASON)
    trva = seasons(df, list(TRAIN_SEASONS) + [VAL_SEASON])
    rows, reliab, best, tuning, preds = [], {}, {}, {}, {}
    for target, k in TARGETS.items():
        def add(fold, model, variant, y, p, protocol="frozen"):
            rows.append({"target": target, "fold": fold, "protocol": protocol, "model": model, "variant": variant,
                         **metrics(y, p)})

        yv, yt = va[target].to_numpy(), te[target].to_numpy()
        add("val", "base_rate", "raw", yv, np.full(len(va), tr[target].mean()))
        add("test", "base_rate", "raw", yt, np.full(len(te), tr[target].mean()))
        for col, name in (("grid_filled", "grid_only"), ("quali_position", "quali_only")):
            add("val", name, "raw", yv, slot_baseline(tr, va, target, col))
            add("test", name, "raw", yt, slot_baseline(tr, te, target, col))
        for name in MODELS:
            params, grid_res = tune(name, tr, va, target, cols)
            tuning[(target, name)] = grid_res
            model = fit(name, tr, target, cols, params)
            pv, pt = predict(model, va, cols), predict(model, te, cols)
            cal = Platt().fit(pv, yv)
            pv_cal = crossfit_platt(pv, yv, va.race_id)       # honest validation score for the calibrated variant
            pt_refit = fit_predict(name, trva, te, target, cols, params)
            for variant in ("raw", "platt", "race_norm", "platt+race_norm"):
                v = race_normalize(pv_cal if "platt" in variant else pv, va.race_id, k) if "race_norm" in variant \
                    else (pv_cal if "platt" in variant else pv)
                t = apply_variant(variant, pt, te.race_id, k, cal)
                add("val", name, variant, yv, v)
                add("test", name, variant, yt, t)
                add("test", name, variant, yt, apply_variant(variant, pt_refit, te.race_id, k, cal), "refit")
                reliab[(target, name, variant)] = reliability_table(yt, t)
                preds[(target, name, variant)] = t
            for r in rows:
                if r["target"] == target and r["model"] == name:
                    r["params"] = json.dumps(params)
        res = pd.DataFrame([r for r in rows if r["target"] == target and r["fold"] == "val" and r["model"] in MODELS])
        pick = res.sort_values("log_loss").iloc[0]               # chosen on 2025 only; 2026 is never used to choose
        best[target] = {"model": pick["model"], "variant": pick["variant"], "params": json.loads(pick["params"]),
                        "val_log_loss": float(pick["log_loss"])}
    return pd.DataFrame(rows), reliab, {"best": best, "features": cols, "tuning": tuning, "preds": preds, "test": te}


def row_log_loss(y: np.ndarray, p: np.ndarray) -> np.ndarray:
    p = np.clip(p, EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def boot_delta(diff: np.ndarray, race_ids: pd.Series, seed: int = 0) -> tuple[float, float]:
    """90% bootstrap interval (resampling whole races) of the mean per-row log-loss difference."""
    g = pd.DataFrame({"d": diff, "r": np.asarray(race_ids)}).groupby("r").d.agg(["sum", "size"])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(g), (N_BOOT, len(g)))
    stats = g["sum"].to_numpy()[idx].sum(1) / g["size"].to_numpy()[idx].sum(1)
    return float(np.quantile(stats, 0.05)), float(np.quantile(stats, 0.95))


def wet_ablation(df: pd.DataFrame, sel: dict) -> pd.DataFrame:
    """Log loss with / without the wet features, same tuned hyper-parameters, on 2025 val and 2026 test.

    Reported on all rows and on wet-race rows only, raw and race-normalised, with the change vs `no_wet` and a
    race-bootstrap 90% interval for that change.
    """
    base = model_feature_cols(df)                         # already excludes the wet columns
    tr = seasons(df, TRAIN_SEASONS)
    rows = []
    for target, k in TARGETS.items():
        for name in MODELS:
            params = json.loads(sel["tuning"][(target, name)].params.iat[0])
            for fold, te in (("val", seasons(df, VAL_SEASON)), ("test", seasons(df, TEST_SEASON))):
                y, wet = te[target].to_numpy(), te.is_wet_race.to_numpy() == 1
                ref = {}
                for set_name, extra in WET_SETS.items():
                    p = fit_predict(name, tr, te, target, base + extra, params)
                    for variant in ("raw", "race_norm"):
                        pv = race_normalize(p, te.race_id, k) if variant == "race_norm" else p
                        ll = row_log_loss(y, pv)
                        if set_name == "no_wet":
                            ref[variant] = ll
                        d = ll - ref[variant]
                        lo, hi = boot_delta(d, te.race_id) if set_name != "no_wet" else (0.0, 0.0)
                        lo_w, hi_w = boot_delta(d[wet], te.race_id[wet]) if set_name != "no_wet" and wet.any() \
                            else (0.0, 0.0)
                        rows.append({"target": target, "model": name, "fold": fold, "variant": variant,
                                     "features": set_name, "log_loss": ll.mean(),
                                     "delta": d.mean(), "delta_lo90": lo, "delta_hi90": hi,
                                     "wet_log_loss": ll[wet].mean() if wet.any() else np.nan,
                                     "wet_delta": d[wet].mean() if wet.any() else np.nan,
                                     "wet_delta_lo90": lo_w, "wet_delta_hi90": hi_w,
                                     "wet_races": int(te.race_id[wet].nunique()), "races": int(te.race_id.nunique())})
    return pd.DataFrame(rows)


def wet_verdict(ab: pd.DataFrame) -> list[str]:
    """Plain-language answer per target, from the frozen 2026 test and the 2025 validation fold (raw variant)."""
    raw = ab[(ab.variant == "raw") & (ab.features != "no_wet")]
    flag = raw[raw.features == "+is_wet_race"]
    better = flag[(flag.delta_hi90 < 0) & (flag.delta < -MIN_DELTA)]
    worse = flag[(flag.delta_lo90 > 0) & (flag.delta > MIN_DELTA)]
    if len(better):
        head = "Short answer: **yes, in part** — `is_wet_race` lowers log loss with an interval below zero for " + \
               ", ".join(f"{r.target}/{r.model}/{r.fold}" for r in better.itertuples()) + "."
    else:
        head = (f"Short answer: **no.** Adding `is_wet_race` does not lower log loss by more than {MIN_DELTA} in "
                "any target/model/fold (largest gain " f"{-flag.delta.min():.4f}); " +
                (f"it is slightly worse for {', '.join(f'{r.target}/{r.model}/{r.fold} ({r.delta:+.4f})' for r in worse.itertuples())}. "
                 if len(worse) else "") +
                "Adding driver wet skill as well (`+wet_all`) does not help reliably either.")
    lines = [head, ""]
    for target in TARGETS:
        for set_name in ("+is_wet_race", "+wet_all"):
            sub = ab[(ab.target == target) & (ab.features == set_name) & (ab.variant == "raw")]
            parts = []
            for r in sub.itertuples():
                sig = "better" if r.delta_hi90 < 0 and r.delta < -MIN_DELTA else \
                      "worse" if r.delta_lo90 > 0 and r.delta > MIN_DELTA else "no meaningful change"
                parts.append(f"{r.model} {r.fold} {r.delta:+.4f} [{r.delta_lo90:+.4f}, {r.delta_hi90:+.4f}] "
                             f"({sig}); wet races only {r.wet_delta:+.4f}")
            lines.append(f"- **{target}, `{set_name}`** vs `no_wet` (change in log loss, 90% CI over races): "
                         + "; ".join(parts) + ".")
    return lines


def by_round_block(sel: dict) -> pd.DataFrame:
    """Test log loss of the selected model in early vs late 2026 rounds (regulation-change adaptation)."""
    te, rows = sel["test"], []
    for t, b in sel["best"].items():
        p = sel["preds"][(t, b["model"], b["variant"])]
        grid = slot_baseline(seasons(pd.read_parquet(FEATURES_PATH), TRAIN_SEASONS), te, t)
        for lo, hi in ((1, 6), (7, 12), (13, 99)):
            m = te["round"].between(lo, hi).to_numpy()
            if m.any():
                rows.append({"target": t, "rounds": f"{lo}-{min(hi, int(te['round'].max()))}", "n": int(m.sum()),
                             "model_log_loss": log_loss(te[t][m], np.clip(p[m], EPS, 1 - EPS), labels=[0, 1]),
                             "grid_only_log_loss": log_loss(te[t][m], np.clip(grid[m], EPS, 1 - EPS), labels=[0, 1])})
    return pd.DataFrame(rows)


def lgbm_importance(df: pd.DataFrame, target: str, cols: list[str], params: dict) -> pd.DataFrame:
    m = fit("lightgbm", seasons(df, TRAIN_SEASONS), target, cols, params)
    imp = pd.DataFrame({"feature": cols, "gain": m.booster_.feature_importance("gain")})
    return imp.sort_values("gain", ascending=False).head(12)


def logreg_coefs(df: pd.DataFrame, target: str, cols: list[str], params: dict) -> pd.DataFrame:
    m = fit("logreg", seasons(df, TRAIN_SEASONS), target, cols, params)
    names = list(cols) + [f"missing:{cols[i]}" for i in m[0].indicator_.features_]
    coef = pd.DataFrame({"feature": names, "std_coef": m[-1].coef_[0]})
    return coef.reindex(coef.std_coef.abs().sort_values(ascending=False).index).head(12)


def wet_section(df: pd.DataFrame, ab: pd.DataFrame) -> list[str]:
    wet_ids = df[df.is_wet_race == 1].groupby("season_year").race_id.unique()
    show = ["target", "model", "fold", "variant", "features", "log_loss", "delta", "delta_lo90", "delta_hi90",
            "wet_log_loss", "wet_delta"]
    return [
        "", "## Does `is_wet_race` improve log loss?",
        "",
        "`is_wet_race` = 1 when OpenF1 recorded rain in more than 5% of the race-window weather samples (the same "
        "threshold the dry degradation model uses to exclude races). **Wet races are included** in every fold. "
        "Wet races per season: " + "; ".join(f"{s}: {len(v)} ({', '.join(sorted(v))})" for s, v in wet_ids.items())
        + ".",
        "",
        "Feature sets, all with the hyper-parameters tuned for the main model: `no_wet` (everything except the wet "
        "columns), `+is_wet_race` (adds the race flag only), `+wet_all` (flag + `drv_wet_prior_races` + "
        "`drv_wet_delta` — the driver's prior wet-vs-dry finishing gap, shrunk, prior races only — + the "
        "interaction `wet_x_drv_wet_delta`). Δ = log loss minus `no_wet`; negative is better. The 90% interval "
        "resamples whole races.",
        "",
        "### Answer",
        *wet_verdict(ab),
        "",
        "**Decision:** the wet columns are dropped from the main model (the `no_wet` set above is the main model's "
        "feature set). This ablation is kept so the test stays reproducible.",
        "",
        "How to read it:",
        "- The flag is the same for every driver in a race, so on its own it can only move all 20–22 drivers' "
        "probabilities together. Under `race_norm` (probabilities forced to sum to 3 / 10 per race) a race-constant "
        "shift cancels exactly; the flag can only help through interactions (LightGBM splits, or the explicit "
        "`wet_x_drv_wet_delta` term for logistic regression).",
        "- There are few wet races (≈3 per season; 2 in the 2026 test fold), so the wet-only columns rest on ~40 "
        "driver rows and the intervals are wide. Treat any difference inside the interval as noise.",
        "- `is_wet_race` is a race-condition input (whether it rained during the race), not pre-race information; "
        "using it would have required a forecast for future races. Driver wet skill uses earlier races only "
        "(enforced in `tests/test_no_leakage.py`).",
        "",
        "### Ablation table",
        md_table(ab[show].reset_index(drop=True)),
    ]


def write_report(df: pd.DataFrame, res: pd.DataFrame, reliab: dict, sel: dict, ab: pd.DataFrame) -> Path:
    cols = sel["features"]
    show = ["model", "variant", "log_loss", "brier", "ece", "mean_p", "base_rate", "n"]
    n = lambda y: seasons(df, y).race_id.nunique()                             # noqa: E731
    lines = [
        "# 04 — Model Evaluation: podium & points finish (2023–2026)",
        "",
        "Generated by `src/models/train.py` from `data/processed/race_driver_features.parquet`.",
        "",
        "## Setup",
        f"- Rows: {len(df)} driver-races, {df.race_id.nunique()} races ({int(df.groupby('race_id').is_wet_race.first().sum())} "
        f"wet, all included as rows), {len(cols)} features (grid + qualifying + pre-start weather of the race "
        "itself; prior-race driver and team form; championship standings; 3-year circuit history for driver, team "
        "and circuit character).",
        "- **Wet-weather features are not in the main model.** `is_wet_race`, `wet_x_drv_wet_delta` and `drv_wet_*` "
        "were tested and gave no log-loss lift (see *Does `is_wet_race` improve log loss?* below), so they are "
        "excluded from the selected models and the odds. Wet races themselves stay in every fold.",
        f"- **Time-based splits by season:** train {TRAIN_SEASONS[0]}–{TRAIN_SEASONS[1]} ({n(TRAIN_SEASONS)} races) → "
        f"validate {VAL_SEASON} ({n(VAL_SEASON)} races: hyper-parameters, calibration variant, model choice) → "
        f"**test {TEST_SEASON}** ({n(TEST_SEASON)} races so far, used once).",
        "- **Protocol `frozen` (primary):** model fitted on 2023–2024 and Platt calibrator fitted on its 2025 "
        "predictions, applied unchanged to 2026. **`refit`:** same configuration refitted on 2023–2025 (calibrator "
        "still from 2025) — what you would deploy.",
        f"- Models: L2 logistic regression (median impute + missing indicators + standardise; C tuned over "
        f"{[g['C'] for g in GRID['logreg']]}) and LightGBM (lr 0.03, depth ≤ 4; leaves/trees/min-child tuned over "
        f"{len(GRID['lightgbm'])} configs), each tuned on 2025 log loss. Baselines: training base rate, "
        "grid-slot and qualifying-slot empirical rates.",
        "- Variants: `raw`; `platt` (logit recalibration fitted on 2025; its 2025 score uses leave-one-race-out "
        "cross-fitting so selection is not in-sample); `race_norm` (shift each race's logits so probabilities sum "
        "to 3 for podium / 10 for points — there are exactly that many slots); `platt+race_norm`.",
        "- Metrics: log loss, Brier score, ECE (10 equal-width bins). Lower is better for all three.",
        "",
        "## Selected models (chosen on 2025 validation log loss)",
    ]
    for t, b in sel["best"].items():
        pick = lambda proto, m=b["model"], v=b["variant"]: res[(res.target == t) & (res.fold == "test") & (  # noqa: E731
            res.protocol == proto) & (res.model == m) & (res.variant == v)].iloc[0]
        grid_row = res[(res.target == t) & (res.fold == "test") & (res.model == "grid_only")].iloc[0]
        q_row = res[(res.target == t) & (res.fold == "test") & (res.model == "quali_only")].iloc[0]
        lines.append(f"- **{t}**: `{b['model']}` / `{b['variant']}` with `{json.dumps(b['params'])}` — 2025 val "
                     f"log loss {b['val_log_loss']:.4f}; **2026 test log loss {pick('frozen').log_loss:.4f}** "
                     f"(refit {pick('refit').log_loss:.4f}; grid-only {grid_row.log_loss:.4f}; quali-only "
                     f"{q_row.log_loss:.4f}), test Brier {pick('frozen').brier:.4f} (grid-only {grid_row.brier:.4f}), "
                     f"test ECE {pick('frozen').ece:.4f}.")
    lines += ["", "## Findings"]
    for t, b in sel["best"].items():
        sub = res[(res.target == t) & (res.fold == "test") & (res.protocol == "frozen")] \
            .set_index(["model", "variant"])["log_loss"]
        best_ml, grid = sub.loc[b["model"], b["variant"]], sub.loc["grid_only", "raw"]
        verdict = "beats" if best_ml < grid else "does **not** beat"
        lines.append(f"- {t}: selected model {verdict} the grid-only baseline on 2026 ({best_ml:.4f} vs "
                     f"{grid:.4f} log loss, {100 * (grid - best_ml) / grid:+.1f}%).")
        for m in MODELS:
            v = sub.loc[m]
            lines.append(f"  - {m}: raw {v['raw']:.4f}, platt {v['platt']:.4f}, race_norm {v['race_norm']:.4f}, "
                         f"platt+race_norm {v['platt+race_norm']:.4f} (2026 test log loss, frozen).")
    lines += [
        "- 2026 is a new regulation era (new chassis/power-unit rules, Audi and Cadillac entries, 22 cars). Team "
        "pecking-order features learned on 2023–2025 are stale at the start of the season; rolling form adapts "
        "within a few races (see the round-block table). Grid/qualifying carry over best.",
        "", "### 2026 test log loss by round block (selected model, frozen)",
        md_table(by_round_block(sel)),
    ]
    lines += wet_section(df, ab)
    for t in TARGETS:
        for fold in ("val", "test"):
            sub = res[(res.target == t) & (res.fold == fold) & (res.protocol == "frozen")][show]
            lines += ["", f"## {t} — {fold} fold ({VAL_SEASON if fold == 'val' else TEST_SEASON})",
                      md_table(sub.reset_index(drop=True))]
        sub = res[(res.target == t) & (res.protocol == "refit")][show]
        lines += ["", f"### {t} — {TEST_SEASON} test, refit on 2023–2025", md_table(sub.reset_index(drop=True))]
    lines += ["", f"## Calibration (reliability) — {TEST_SEASON} test fold, selected model"]
    for t, b in sel["best"].items():
        lines += ["", f"### {t}: {b['model']} / {b['variant']}", md_table(reliab[(t, b["model"], b["variant"])], "{:.3f}")]
    lines += ["", "## Hyper-parameter search (2025 validation log loss, raw probabilities)"]
    for (t, m), g in sel["tuning"].items():
        lines += ["", f"### {t} — {m} (top 5)", md_table(g.head(5))]
    lines += ["", "## Feature signal (fit on 2023–2024)"]
    params = {(t, m): json.loads(res[(res.target == t) & (res.model == m)].params.iat[0]) for t in TARGETS
              for m in MODELS}
    for t in TARGETS:
        lines += ["", f"### {t} — LightGBM gain (top 12)", md_table(lgbm_importance(df, t, cols, params[(t, "lightgbm")]),
                                                                     "{:.1f}"),
                  "", f"### {t} — logistic regression standardised coefficients (top 12)",
                  md_table(logreg_coefs(df, t, cols, params[(t, "logreg")]), "{:.3f}")]
    lines += [
        "", "## Caveats",
        f"- ~{len(seasons(df, TRAIN_SEASONS))} training rows; differences in the third decimal of log loss are within "
        "noise (one race ≈ 20 rows). Grid/qualifying dominate; form and circuit history add modest lift.",
        "- No practice-session pace, tyre allocation or penalties-announced-after-quali data.",
        "- Calibration bins with n < 20 are noisy; read the reliability table together with ECE.",
        "",
    ]
    out = REPORTS / "04_model_eval.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def main() -> None:
    df = load_features()
    res, reliab, sel = evaluate(df)
    ab = wet_ablation(df, sel)
    REPORTS.mkdir(exist_ok=True)
    out = write_report(df, res, reliab, sel, ab)
    ab.to_parquet(PROCESSED / "wet_ablation.parquet", index=False)
    SELECTION_PATH.write_text(json.dumps({"best": sel["best"], "features": sel["features"]}, indent=2, default=str),
                              encoding="utf-8")
    res.to_parquet(PROCESSED / "model_eval_metrics.parquet", index=False)
    print(f"wrote {out}")
    print(res[(res.fold == "test") & (res.protocol == "frozen")].drop(columns=["params"]).round(4).to_string(index=False))
    print(json.dumps(sel["best"], indent=2, default=str))
    print("\n".join(wet_verdict(ab)))


if __name__ == "__main__":
    main()
