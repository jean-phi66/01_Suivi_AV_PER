"""Moteur quantitatif pur NumPy/Pandas pour l'analyse des listes de fonds types.

Aucune dépendance à `scipy` (fonctionne à l'identique sur macOS dev et Windows).
Inclut :
- Cache local et parsing des exports CSV Quantalys Optimiz-Portfolio
- Enrichissement par classe d'actif simplifiée (via `typage_fonds_utils`)
- Découpage par horizon temporel et alignement des séries
- Backtest de portefeuille (4 modes de rééquilibrage) et métriques classiques
- Analyse des corrélations (groupement par classe, intra-groupe, inter-groupes)
- Contribution marginale au risque et à la performance (quadrant 4 zones)
- Frontière efficiente de Markowitz long-only (plafond optionnel) via FISTA + Lagrangien augmenté
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import numpy as np
import pandas as pd

from config import REAL_DATA_FONDS_MODELES_DIR, REAL_DATA_FONDS_PATH, TYPAGE_FONDS_FILE
from typage_fonds_utils import SIMPLIFIED_CATEGORIES, load_typage_config, map_simplified_type

SYNTHETIC_ISINS = {"", "PORTEFEUILLE", "AA"}
HORIZON_YEARS: dict[str, int] = {
    "1 an": 1,
    "3 ans": 3,
    "5 ans": 5,
}


def _slugify_id(list_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(list_id or "").strip()).strip("_") or "liste"


def _normalize_isin(value: Any) -> str:
    return str(value or "").strip().upper()


def get_model_list_cache_paths(
    list_id: str,
    cache_dir: Path = REAL_DATA_FONDS_MODELES_DIR,
) -> tuple[Path, Path]:
    """Retourne les chemins `(csv_path, meta_path)` du cache local pour une liste type."""
    base = Path(cache_dir)
    slug = _slugify_id(list_id)
    return base / f"{slug}.csv", base / f"{slug}.meta.json"


def load_model_list_cache_meta(
    list_id: str,
    cache_dir: Path = REAL_DATA_FONDS_MODELES_DIR,
) -> dict[str, Any] | None:
    """Charge le fichier `.meta.json` du cache local si disponible."""
    _, meta_path = get_model_list_cache_paths(list_id, cache_dir=cache_dir)
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def parse_quantalys_returns_csv(
    csv_path: Path,
    isins: list[str] | None = None,
    frequency: str = "daily_bdays",
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Parse un CSV `ExportPerfs` de Quantalys Optimiz-Portfolio.

    Exclut les lignes synthétiques (`Portefeuille`, `AA`, vides), gère les virgules décimales
    et la notation scientifique (`E-05`), et filtre les week-ends à `0` en mode `daily_bdays`.
    """
    target_path = Path(csv_path)
    if not target_path.is_file():
        return pd.DataFrame(), {}

    raw_df = None
    for enc in ("latin-1", "utf-8-sig", "utf-8"):
        try:
            raw_df = pd.read_csv(
                target_path,
                sep=";",
                decimal=",",
                encoding=enc,
                dtype={"Code ISIN": str, "Nom": str, "Date": str},
                low_memory=False,
            )
            break
        except UnicodeDecodeError:
            continue

    if raw_df is None or raw_df.empty:
        return pd.DataFrame(), {}

    required_cols = {"Code ISIN", "Date", "Rendement"}
    if not required_cols.issubset(set(raw_df.columns)):
        return pd.DataFrame(), {}

    work = raw_df.copy()
    work["Code ISIN"] = work["Code ISIN"].fillna("").astype(str).str.strip().str.upper()
    work = work[~work["Code ISIN"].isin(SYNTHETIC_ISINS)]

    if isins is not None:
        wanted = {_normalize_isin(x) for x in isins if _normalize_isin(x)}
        if not wanted:
            return pd.DataFrame(), {}
        work = work[work["Code ISIN"].isin(wanted)]

    if work.empty:
        return pd.DataFrame(), {}

    work["Date"] = pd.to_datetime(work["Date"].astype(str).str.strip(), format="%d/%m/%Y", errors="coerce")
    if pd.api.types.is_numeric_dtype(work["Rendement"]):
        work["Rendement"] = pd.to_numeric(work["Rendement"], errors="coerce")
    else:
        work["Rendement"] = pd.to_numeric(
            work["Rendement"].astype(str).str.strip().str.replace(" ", "", regex=False).str.replace(",", ".", regex=False),
            errors="coerce",
        )
    work = work.dropna(subset=["Date", "Rendement"])
    if work.empty:
        return pd.DataFrame(), {}

    names_by_isin: dict[str, str] = {}
    if "Nom" in work.columns:
        for isin_u, grp in work.groupby("Code ISIN", sort=False):
            non_empty = [str(v).strip() for v in grp["Nom"].dropna().tolist() if str(v).strip()]
            names_by_isin[str(isin_u)] = non_empty[-1] if non_empty else str(isin_u)

    work = work.sort_values(["Date", "Code ISIN"]).drop_duplicates(subset=["Date", "Code ISIN"], keep="last")
    returns_df = work.pivot(index="Date", columns="Code ISIN", values="Rendement").sort_index()
    returns_df = returns_df.astype("float64")
    returns_df.columns.name = None

    if frequency == "daily_bdays":
        returns_df = returns_df[returns_df.index.dayofweek < 5]
    elif frequency == "weekly":
        def _compound_week(col: pd.Series) -> float:
            vals = col.dropna()
            if vals.empty:
                return np.nan
            return float(np.prod(1.0 + vals.to_numpy(dtype="float64")) - 1.0)

        returns_df = returns_df.resample("W-FRI").apply(_compound_week)
        returns_df = returns_df.dropna(how="all")

    return returns_df, names_by_isin


def _find_latest_global_csv(global_dir: Path) -> Path | None:
    if not global_dir.is_dir():
        return None
    candidates = [p for p in global_dir.glob("*.csv") if p.is_file()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def load_model_list_returns(
    list_id: str,
    isins: list[str],
    frequency: str = "daily_bdays",
    cache_dir: Path = REAL_DATA_FONDS_MODELES_DIR,
    fallback_global_dir: Path | None = None,
) -> dict[str, Any]:
    """Charge les rendements d'une liste type depuis son cache local ou l'export global Quantalys."""
    clean_isins: list[str] = []
    seen: set[str] = set()
    for raw in isins:
        isin_u = _normalize_isin(raw)
        if isin_u and isin_u not in seen:
            seen.add(isin_u)
            clean_isins.append(isin_u)

    csv_path, _ = get_model_list_cache_paths(list_id, cache_dir=cache_dir)
    meta = load_model_list_cache_meta(list_id, cache_dir=cache_dir)

    returns_df = pd.DataFrame()
    names_by_isin: dict[str, str] = {}
    source = "aucune"
    used_csv_path: Path | None = None

    if csv_path.is_file():
        returns_df, names_by_isin = parse_quantalys_returns_csv(csv_path, isins=clean_isins, frequency=frequency)
        if not returns_df.empty:
            source = "cache_liste"
            used_csv_path = csv_path

    missing_isins = [i for i in clean_isins if i not in returns_df.columns]
    global_dir = Path(fallback_global_dir) if fallback_global_dir is not None else Path(REAL_DATA_FONDS_PATH)
    if missing_isins:
        global_csv = _find_latest_global_csv(global_dir)
        if global_csv is not None:
            g_df, g_names = parse_quantalys_returns_csv(global_csv, isins=missing_isins, frequency=frequency)
            if not g_df.empty:
                if returns_df.empty:
                    returns_df = g_df
                    source = "export_global"
                    used_csv_path = global_csv
                else:
                    returns_df = returns_df.join(g_df, how="outer").sort_index()
                    source = "cache_liste+global"
                for k, v in g_names.items():
                    names_by_isin.setdefault(k, v)

    coverage_rows: list[dict[str, Any]] = []
    for isin_u in clean_isins:
        if isin_u not in returns_df.columns:
            coverage_rows.append(
                {
                    "Code ISIN": isin_u,
                    "first_date": None,
                    "last_date": None,
                    "n_obs": 0,
                    "n_nonzero": 0,
                    "years_span": 0.0,
                    "status": "Absent",
                }
            )
            continue
        col = returns_df[isin_u].dropna()
        if col.empty:
            coverage_rows.append(
                {
                    "Code ISIN": isin_u,
                    "first_date": None,
                    "last_date": None,
                    "n_obs": 0,
                    "n_nonzero": 0,
                    "years_span": 0.0,
                    "status": "Absent",
                }
            )
            continue
        first_dt = col.index[0]
        last_dt = col.index[-1]
        n_obs = int(len(col))
        n_nz = int((col.abs() > 1e-12).sum())
        years_span = max((last_dt - first_dt).days, 0) / 365.25
        std_val = float(col.std(ddof=1)) if n_obs > 1 else 0.0
        obs_per_yr = n_obs / max(years_span, 1e-6) if years_span > 0.05 else 252.0
        ann_vol = std_val * np.sqrt(obs_per_yr)

        if ann_vol < 0.002 and n_obs >= 20:
            status = "Quasi-constant / Fonds €"
        elif n_obs < 60 or years_span < 0.5:
            status = "Historique court"
        else:
            status = "OK"

        coverage_rows.append(
            {
                "Code ISIN": isin_u,
                "first_date": first_dt,
                "last_date": last_dt,
                "n_obs": n_obs,
                "n_nonzero": n_nz,
                "years_span": round(years_span, 2),
                "status": status,
            }
        )

    coverage_df = pd.DataFrame(coverage_rows)
    return {
        "returns_df": returns_df,
        "names_by_isin": names_by_isin,
        "source": source,
        "csv_path": str(used_csv_path) if used_csv_path is not None else "",
        "meta": meta,
        "coverage": coverage_df,
    }


def enrich_funds_metadata(
    funds: list[dict[str, Any]],
    typage_path: Path = TYPAGE_FONDS_FILE,
) -> list[dict[str, Any]]:
    """Enrichit chaque support avec sa `Classe d'actif` simplifiée."""
    category_mapping, support_rules = load_typage_config(Path(typage_path))
    enriched: list[dict[str, Any]] = []
    for entry in (funds or []):
        if not isinstance(entry, dict):
            continue
        isin_u = _normalize_isin(entry.get("Code ISIN") or entry.get("isin") or "")
        nom = str(entry.get("Nom") or entry.get("nom") or isin_u).strip()
        raw_type = str(entry.get("Type") or entry.get("type") or "").strip()
        try:
            poids = float(str(entry.get("Poids (%)", entry.get("poids_pct", 0.0)) or 0.0).replace(",", "."))
        except (TypeError, ValueError):
            poids = 0.0
        classe = str(entry.get("Classe d'actif") or "").strip()
        if not classe or classe not in SIMPLIFIED_CATEGORIES:
            classe = map_simplified_type(raw_type, nom, category_mapping, support_rules)
        enriched.append(
            {
                "Nom": nom or isin_u,
                "Code ISIN": isin_u,
                "Type": raw_type or "OPC",
                "Classe d'actif": classe,
                "Poids (%)": round(max(poids, 0.0), 4),
            }
        )
    return enriched


def slice_returns_window(
    returns_df: pd.DataFrame,
    isins: list[str],
    horizon: str = "3 ans",
    start_date: pd.Timestamp | None = None,
    end_date: pd.Timestamp | None = None,
    min_obs: int = 20,
) -> dict[str, Any]:
    """Aligne les séries de rendements sur une fenêtre commune selon l'horizon choisi."""
    wanted = [_normalize_isin(x) for x in isins if _normalize_isin(x)]
    if returns_df is None or returns_df.empty or not wanted:
        return {
            "aligned_df": pd.DataFrame(),
            "active_isins": [],
            "excluded_isins": list(wanted),
            "limiting_funds": [],
            "start_date": None,
            "end_date": None,
            "actual_years": 0.0,
            "obs_per_year": 0.0,
            "shorter_than_requested": False,
        }

    active_isins: list[str] = []
    excluded_isins: list[str] = []
    first_dates: dict[str, pd.Timestamp] = {}
    last_dates: dict[str, pd.Timestamp] = {}

    for isin_u in wanted:
        if isin_u not in returns_df.columns:
            excluded_isins.append(isin_u)
            continue
        col = returns_df[isin_u].dropna()
        if len(col) < min_obs:
            excluded_isins.append(isin_u)
            continue
        active_isins.append(isin_u)
        first_dates[isin_u] = col.index[0]
        last_dates[isin_u] = col.index[-1]

    if not active_isins:
        return {
            "aligned_df": pd.DataFrame(),
            "active_isins": [],
            "excluded_isins": excluded_isins,
            "limiting_funds": [],
            "start_date": None,
            "end_date": None,
            "actual_years": 0.0,
            "obs_per_year": 0.0,
            "shorter_than_requested": False,
        }

    common_start = max(first_dates.values())
    common_end = min(last_dates.values())

    if end_date is not None:
        end_ts = min(pd.Timestamp(end_date), common_end)
    else:
        end_ts = common_end

    requested_years = HORIZON_YEARS.get(horizon)
    if horizon == "Personnalisé" and start_date is not None:
        target_start = pd.Timestamp(start_date)
    elif requested_years is not None:
        target_start = end_ts - pd.DateOffset(years=requested_years)
    else:
        target_start = common_start

    actual_start = max(target_start, common_start)
    shorter_than_requested = bool(
        (requested_years is not None or (horizon == "Personnalisé" and start_date is not None))
        and common_start > target_start + pd.Timedelta(days=15)
    )

    limiting_funds: list[str] = []
    if shorter_than_requested:
        cutoff = target_start + pd.Timedelta(days=15)
        limiting_funds = [i for i in active_isins if first_dates[i] > cutoff]
        limiting_funds.sort(key=lambda i: first_dates[i], reverse=True)

    # Remplissage uniquement des trous internes isolés entre first_valid et last_valid de chaque fonds
    sub = returns_df[active_isins].copy()
    sub = sub.loc[(sub.index >= actual_start) & (sub.index <= end_ts)]
    for col_isin in active_isins:
        col_mask = (sub.index >= first_dates[col_isin]) & (sub.index <= last_dates[col_isin])
        sub.loc[col_mask, col_isin] = sub.loc[col_mask, col_isin].fillna(0.0)
    aligned_df = sub.dropna(how="any").sort_index()

    if len(aligned_df) < 2:
        return {
            "aligned_df": pd.DataFrame(),
            "active_isins": [],
            "excluded_isins": excluded_isins + active_isins,
            "limiting_funds": limiting_funds,
            "start_date": None,
            "end_date": None,
            "actual_years": 0.0,
            "obs_per_year": 0.0,
            "shorter_than_requested": shorter_than_requested,
        }

    eff_start = aligned_df.index[0]
    eff_end = aligned_df.index[-1]
    total_days = max((eff_end - eff_start).days, 1)
    actual_years = total_days / 365.25
    obs_per_year = len(aligned_df) / max(actual_years, 1e-6)

    return {
        "aligned_df": aligned_df,
        "active_isins": active_isins,
        "excluded_isins": excluded_isins,
        "limiting_funds": limiting_funds,
        "start_date": eff_start,
        "end_date": eff_end,
        "actual_years": float(actual_years),
        "obs_per_year": float(obs_per_year),
        "shorter_than_requested": shorter_than_requested,
    }


def _compute_obs_per_year(index: pd.DatetimeIndex) -> float:
    if len(index) < 2:
        return 252.0
    total_days = max((index[-1] - index[0]).days, 1)
    years = total_days / 365.25
    return float(len(index) / max(years, 1e-6))


def compute_series_metrics(r: pd.Series, rf_annual: float = 0.0) -> dict[str, Any]:
    """Calcule les indicateurs de performance et de risque d'une série de rendements."""
    clean = r.dropna().astype("float64")
    if len(clean) < 2:
        return {
            "total_return": np.nan,
            "cagr": np.nan,
            "volatility": np.nan,
            "sharpe": np.nan,
            "sortino": np.nan,
            "max_drawdown": np.nan,
            "calmar": np.nan,
            "best_month": np.nan,
            "worst_month": np.nan,
            "pct_positive_months": np.nan,
            "obs_per_year": np.nan,
            "years": 0.0,
        }

    cum_series = (1.0 + clean).cumprod()
    total_return = float(cum_series.iloc[-1] - 1.0)
    total_days = max((clean.index[-1] - clean.index[0]).days, 1)
    years = total_days / 365.25
    obs_per_year = len(clean) / max(years, 1e-6)

    if 1.0 + total_return > 0:
        cagr = float((1.0 + total_return) ** (1.0 / years) - 1.0)
    else:
        cagr = -1.0

    vol = float(clean.std(ddof=1) * np.sqrt(obs_per_year))
    sharpe = float((cagr - rf_annual) / vol) if vol > 1e-9 else np.nan

    # Semi-déviation standard sous 0 sur l'ensemble de l'échantillon
    downside_sq = np.minimum(clean.to_numpy(dtype="float64"), 0.0) ** 2
    downside_dev = float(np.sqrt(np.mean(downside_sq) * obs_per_year))
    sortino = float((cagr - rf_annual) / downside_dev) if downside_dev > 1e-9 else np.nan

    running_max = cum_series.cummax()
    dd_series = cum_series / running_max - 1.0
    max_dd = float(dd_series.min())
    calmar = float(cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else np.nan

    monthly = (1.0 + clean).resample("ME").prod() - 1.0
    monthly = monthly.dropna()
    if not monthly.empty:
        best_month = float(monthly.max())
        worst_month = float(monthly.min())
        pct_positive_months = float((monthly > 0.0).mean())
    else:
        best_month = np.nan
        worst_month = np.nan
        pct_positive_months = np.nan

    return {
        "total_return": total_return,
        "cagr": cagr,
        "volatility": vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown": max_dd,
        "calmar": calmar,
        "best_month": best_month,
        "worst_month": worst_month,
        "pct_positive_months": pct_positive_months,
        "obs_per_year": float(obs_per_year),
        "years": float(years),
    }


def _normalize_weights_vector(
    cols: list[str],
    weights: dict[str, float],
) -> tuple[np.ndarray, bool]:
    raw = np.array([max(float(weights.get(c, 0.0) or 0.0), 0.0) for c in cols], dtype="float64")
    total = float(raw.sum())
    if total <= 1e-12:
        n = len(cols)
        return np.full(n, 1.0 / n, dtype="float64"), True
    return raw / total, False


def simulate_portfolio_returns(
    aligned_df: pd.DataFrame,
    weights: dict[str, float],
    rebalance: str = "monthly",
) -> tuple[pd.Series, bool, dict[str, float]]:
    """Simule les rendements périodiques d'un portefeuille pondéré selon le mode de rééquilibrage."""
    cols = list(aligned_df.columns)
    w, used_eq = _normalize_weights_vector(cols, weights)
    norm_dict = {c: float(wi) for c, wi in zip(cols, w)}

    if aligned_df.empty:
        return pd.Series(dtype="float64"), used_eq, norm_dict

    mat = aligned_df.to_numpy(dtype="float64")
    idx = aligned_df.index

    if rebalance == "daily":
        port_arr = mat @ w
    elif rebalance == "buy_and_hold":
        growth = np.cumprod(1.0 + mat, axis=0) * w[None, :]
        vals = growth.sum(axis=1)
        prev = np.concatenate(([1.0], vals[:-1]))
        port_arr = np.where(prev > 1e-12, vals / prev - 1.0, 0.0)
    else:
        # Rééquilibrage périodique (mensuel ou annuel) au premier point de chaque nouvelle période
        if rebalance == "annual":
            periods = idx.year
        else:
            periods = idx.year * 100 + idx.month
        port_arr = np.zeros(len(idx), dtype="float64")
        cur_w = w.copy()
        prev_period = periods[0]
        for t in range(len(idx)):
            if t > 0 and periods[t] != prev_period:
                cur_w = w.copy()
                prev_period = periods[t]
            r_t = mat[t]
            p_ret = float(cur_w @ r_t)
            port_arr[t] = p_ret
            denom = 1.0 + p_ret
            if denom > 1e-12:
                cur_w = cur_w * (1.0 + r_t) / denom
            else:
                cur_w = w.copy()

    return pd.Series(port_arr, index=idx, name="Portefeuille", dtype="float64"), used_eq, norm_dict


def compute_backtest(
    aligned_df: pd.DataFrame,
    funds_meta: list[dict[str, Any]],
    weights_by_isin: dict[str, float],
    rebalance: str = "monthly",
    rf_annual: float = 0.0,
) -> dict[str, Any]:
    """Calcule le backtest complet du portefeuille et de chacun des supports actifs."""
    meta_map = {_normalize_isin(m.get("Code ISIN")): m for m in funds_meta}
    port_r, used_eq, norm_w = simulate_portfolio_returns(aligned_df, weights_by_isin, rebalance=rebalance)
    port_metrics = compute_series_metrics(port_r, rf_annual=rf_annual)

    # Courbes Base 100
    wealth_cols: dict[str, pd.Series] = {}
    dd_cols: dict[str, pd.Series] = {}

    port_cum = (1.0 + port_r).cumprod() * 100.0
    wealth_cols["Portefeuille"] = port_cum
    dd_cols["Portefeuille"] = (port_cum / port_cum.cummax() - 1.0) * 100.0

    metrics_rows: list[dict[str, Any]] = [
        {
            "Support": "Portefeuille (liste pondérée)",
            "Code ISIN": "—",
            "Classe d'actif": "Portefeuille",
            "Poids (%)": 100.0,
            "Perf. cumulée (%)": port_metrics["total_return"] * 100.0,
            "Perf. annualisée (%)": port_metrics["cagr"] * 100.0,
            "Volatilité (%)": port_metrics["volatility"] * 100.0,
            "Ratio de Sharpe": port_metrics["sharpe"],
            "Ratio de Sortino": port_metrics["sortino"],
            "Max Drawdown (%)": port_metrics["max_drawdown"] * 100.0,
            "Ratio de Calmar": port_metrics["calmar"],
            "Meilleur mois (%)": port_metrics["best_month"] * 100.0,
            "Pire mois (%)": port_metrics["worst_month"] * 100.0,
            "Mois positifs (%)": port_metrics["pct_positive_months"] * 100.0,
        }
    ]

    cal_returns_dict: dict[str, pd.Series] = {}
    port_yearly = (1.0 + port_r).groupby(port_r.index.year).prod() - 1.0
    cal_returns_dict["Portefeuille"] = port_yearly * 100.0

    for isin_u in aligned_df.columns:
        m = meta_map.get(isin_u, {})
        label = str(m.get("Nom") or isin_u)
        classe = str(m.get("Classe d'actif") or "Allocation flexible")
        r_i = aligned_df[isin_u]
        met = compute_series_metrics(r_i, rf_annual=rf_annual)

        cum_i = (1.0 + r_i).cumprod() * 100.0
        wealth_cols[label] = cum_i
        dd_cols[label] = (cum_i / cum_i.cummax() - 1.0) * 100.0

        metrics_rows.append(
            {
                "Support": label,
                "Code ISIN": isin_u,
                "Classe d'actif": classe,
                "Poids (%)": norm_w.get(isin_u, 0.0) * 100.0,
                "Perf. cumulée (%)": met["total_return"] * 100.0,
                "Perf. annualisée (%)": met["cagr"] * 100.0,
                "Volatilité (%)": met["volatility"] * 100.0,
                "Ratio de Sharpe": met["sharpe"],
                "Ratio de Sortino": met["sortino"],
                "Max Drawdown (%)": met["max_drawdown"] * 100.0,
                "Ratio de Calmar": met["calmar"],
                "Meilleur mois (%)": met["best_month"] * 100.0,
                "Pire mois (%)": met["worst_month"] * 100.0,
                "Mois positifs (%)": met["pct_positive_months"] * 100.0,
            }
        )

        yr_i = (1.0 + r_i).groupby(r_i.index.year).prod() - 1.0
        cal_returns_dict[label] = yr_i * 100.0

    wealth_base100 = pd.DataFrame(wealth_cols, index=aligned_df.index)
    drawdown_df = pd.DataFrame(dd_cols, index=aligned_df.index)
    funds_metrics_df = pd.DataFrame(metrics_rows)
    calendar_returns_df = pd.DataFrame(cal_returns_dict).T
    calendar_returns_df.columns = [str(c) for c in calendar_returns_df.columns]

    return {
        "portfolio_returns": port_r,
        "wealth_base100": wealth_base100,
        "drawdown_df": drawdown_df,
        "portfolio_metrics": port_metrics,
        "funds_metrics_df": funds_metrics_df,
        "calendar_returns_df": calendar_returns_df,
        "used_equal_weight": used_eq,
        "normalized_weights": norm_w,
    }


def _corr_level_label(val: float) -> str:
    if np.isnan(val):
        return "N/D"
    if val < 0.60:
        return "Faible (< 0,60)"
    if val <= 0.90:
        return "Moyen (0,60–0,90)"
    return "Fort (> 0,90)"


def compute_correlation_analysis(
    aligned_df: pd.DataFrame,
    funds_meta: list[dict[str, Any]],
    weights_by_isin: dict[str, float],
    sort_mode: str = "asset_class",
    group_by_class: bool = True,
) -> dict[str, Any]:
    """Calcule la matrice de corrélation, l'analyse intra-groupe et inter-classes d'actifs."""
    meta_map = {_normalize_isin(m.get("Code ISIN")): m for m in funds_meta}
    active_isins = list(aligned_df.columns)
    _, _, norm_w = simulate_portfolio_returns(aligned_df, weights_by_isin, rebalance="daily")

    obs_per_year = _compute_obs_per_year(aligned_df.index)
    vols: dict[str, float] = {
        i: float(aligned_df[i].std(ddof=1) * np.sqrt(obs_per_year)) for i in active_isins
    }
    classes: dict[str, str] = {
        i: str((meta_map.get(i) or {}).get("Classe d'actif") or "Allocation flexible")
        for i in active_isins
    }
    names: dict[str, str] = {
        i: str((meta_map.get(i) or {}).get("Nom") or i)
        for i in active_isins
    }

    effective_sort = "asset_class" if (group_by_class and sort_mode == "asset_class") else sort_mode
    class_rank = {c: idx for idx, c in enumerate(SIMPLIFIED_CATEGORIES)}

    if effective_sort == "asset_class":
        ordered_isins = sorted(
            active_isins,
            key=lambda i: (class_rank.get(classes[i], 99), classes[i], vols[i], names[i].lower()),
        )
    elif effective_sort == "volatility":
        if group_by_class:
            ordered_isins = sorted(
                active_isins,
                key=lambda i: (class_rank.get(classes[i], 99), vols[i], names[i].lower()),
            )
        else:
            ordered_isins = sorted(active_isins, key=lambda i: (vols[i], names[i].lower()))
    else:
        ordered_isins = list(active_isins)

    raw_corr = aligned_df[ordered_isins].corr(method="pearson")
    # Assurer une diagonale exacte à 1.0 même si un fonds est constant (0 variance)
    for i in ordered_isins:
        raw_corr.loc[i, i] = 1.0

    # Frontières entre classes d'actifs (indices de fin de groupe pour séparateurs visuels)
    class_boundaries: list[tuple[str, int, int]] = []
    if group_by_class and ordered_isins:
        start_idx = 0
        cur_cls = classes[ordered_isins[0]]
        for idx in range(1, len(ordered_isins)):
            nxt_cls = classes[ordered_isins[idx]]
            if nxt_cls != cur_cls:
                class_boundaries.append((cur_cls, start_idx, idx - 1))
                cur_cls = nxt_cls
                start_idx = idx
        class_boundaries.append((cur_cls, start_idx, len(ordered_isins) - 1))

    # Analyse intra-groupe par classe d'actif
    groups_map: dict[str, list[str]] = {}
    for i in ordered_isins:
        groups_map.setdefault(classes[i], []).append(i)

    intragroup_rows: list[dict[str, Any]] = []
    intragroup_matrices: dict[str, pd.DataFrame] = {}
    for cls_name, cls_isins in groups_map.items():
        sub_corr = raw_corr.loc[cls_isins, cls_isins].copy()
        intragroup_matrices[cls_name] = sub_corr
        poids_cum = sum(norm_w.get(i, 0.0) for i in cls_isins) * 100.0
        n_cls = len(cls_isins)
        if n_cls >= 2:
            vals = []
            for a in range(n_cls):
                for b in range(a + 1, n_cls):
                    v = float(sub_corr.iloc[a, b])
                    if not np.isnan(v):
                        vals.append(v)
            if vals:
                arr = np.array(vals, dtype="float64")
                mean_c = float(arr.mean())
                min_c = float(arr.min())
                max_c = float(arr.max())
                n_high = int((arr > 0.90).sum())
                n_mid = int(((arr >= 0.60) & (arr <= 0.90)).sum())
                n_low = int((arr < 0.60).sum())
            else:
                mean_c = min_c = max_c = np.nan
                n_high = n_mid = n_low = 0
        else:
            mean_c = min_c = max_c = np.nan
            n_high = n_mid = n_low = 0

        intragroup_rows.append(
            {
                "Classe d'actif": cls_name,
                "Nb supports": n_cls,
                "Poids cumulé (%)": round(poids_cum, 2),
                "Corr. moyenne intra-groupe": mean_c,
                "Corr. min": min_c,
                "Corr. max": max_c,
                "Paires > 0,90": n_high,
                "Paires 0,60–0,90": n_mid,
                "Paires < 0,60": n_low,
            }
        )

    intragroup_summary_df = pd.DataFrame(intragroup_rows)

    # Liste exhaustive des paires (i < j)
    pair_rows: list[dict[str, Any]] = []
    n_tot = len(ordered_isins)
    for a in range(n_tot):
        ia = ordered_isins[a]
        for b in range(a + 1, n_tot):
            ib = ordered_isins[b]
            v = float(raw_corr.loc[ia, ib])
            if np.isnan(v):
                continue
            pair_rows.append(
                {
                    "Fonds 1": names[ia],
                    "ISIN 1": ia,
                    "Classe 1": classes[ia],
                    "Fonds 2": names[ib],
                    "ISIN 2": ib,
                    "Classe 2": classes[ib],
                    "Même classe": bool(classes[ia] == classes[ib]),
                    "Corrélation": v,
                    "Niveau": _corr_level_label(v),
                }
            )
    pairs_df = pd.DataFrame(pair_rows)
    if not pairs_df.empty:
        pairs_df = pairs_df.sort_values("Corrélation", ascending=False).reset_index(drop=True)

    # Matrice inter-classes d'actifs (poches pondérées par les poids au sein de chaque classe)
    class_series: dict[str, pd.Series] = {}
    for cls_name, cls_isins in groups_map.items():
        raw_cw = np.array([max(float(weights_by_isin.get(i, 0.0) or 0.0), 0.0) for i in cls_isins], dtype="float64")
        if raw_cw.sum() <= 1e-12:
            raw_cw = np.full(len(cls_isins), 1.0 / len(cls_isins), dtype="float64")
        else:
            raw_cw = raw_cw / raw_cw.sum()
        class_series[cls_name] = pd.Series(
            aligned_df[cls_isins].to_numpy(dtype="float64") @ raw_cw,
            index=aligned_df.index,
            name=cls_name,
        )

    intergroup_df = pd.DataFrame(class_series)
    intergroup_corr_df = intergroup_df.corr(method="pearson")
    for c in intergroup_corr_df.columns:
        intergroup_corr_df.loc[c, c] = 1.0

    return {
        "ordered_isins": ordered_isins,
        "names": names,
        "classes": classes,
        "volatilities": vols,
        "corr_matrix": raw_corr,
        "intragroup_summary_df": intragroup_summary_df,
        "intragroup_matrices": intragroup_matrices,
        "pairs_df": pairs_df,
        "intergroup_corr_df": intergroup_corr_df,
        "class_boundaries": class_boundaries,
    }


def compute_marginal_contributions(
    aligned_df: pd.DataFrame,
    funds_meta: list[dict[str, Any]],
    weights_by_isin: dict[str, float],
    rebalance: str = "daily",
) -> pd.DataFrame:
    """Calcule la contribution marginale de chaque fonds au couple rendement/risque du portefeuille.

    - Pour un fonds investi (`w_i > 0`) : écart entre le portefeuille complet et le portefeuille
      sans ce fonds (poids restants renormalisés à 100 %).
    - Pour un fonds à 0 % : écart obtenu en y allouant une poche sonde de 10 %.
    """
    if aligned_df.empty or aligned_df.shape[1] < 2:
        return pd.DataFrame()

    meta_map = {_normalize_isin(m.get("Code ISIN")): m for m in funds_meta}
    cols = list(aligned_df.columns)
    port_r, _, norm_w = simulate_portfolio_returns(aligned_df, weights_by_isin, rebalance=rebalance)
    full_m = compute_series_metrics(port_r, rf_annual=0.0)
    full_cagr = full_m["cagr"]
    full_vol = full_m["volatility"]

    rows: list[dict[str, Any]] = []
    for isin_u in cols:
        m = meta_map.get(isin_u, {})
        nom = str(m.get("Nom") or isin_u)
        classe = str(m.get("Classe d'actif") or "Allocation flexible")
        w_i = float(norm_w.get(isin_u, 0.0))

        if w_i > 1e-6 and w_i < 1.0 - 1e-6:
            w_wo = {k: (0.0 if k == isin_u else v / (1.0 - w_i)) for k, v in norm_w.items()}
            r_wo, _, _ = simulate_portfolio_returns(aligned_df, w_wo, rebalance=rebalance)
            wo_m = compute_series_metrics(r_wo, rf_annual=0.0)
            delta_perf_pct = (full_cagr - wo_m["cagr"]) * 100.0
            delta_risk_pct = (full_vol - wo_m["volatility"]) * 100.0
            mode_label = "Présent (impact retrait)"
        elif w_i >= 1.0 - 1e-6:
            delta_perf_pct = 0.0
            delta_risk_pct = 0.0
            mode_label = "Unique support (100 %)"
        else:
            probe = 0.10
            w_probe = {k: (probe if k == isin_u else v * (1.0 - probe)) for k, v in norm_w.items()}
            r_probe, _, _ = simulate_portfolio_returns(aligned_df, w_probe, rebalance=rebalance)
            pr_m = compute_series_metrics(r_probe, rf_annual=0.0)
            delta_perf_pct = (pr_m["cagr"] - full_cagr) * 100.0
            delta_risk_pct = (pr_m["volatility"] - full_vol) * 100.0
            mode_label = "Non investi (sonde 10 %)"

        if delta_risk_pct <= 0.0 and delta_perf_pct >= 0.0:
            zone = "Optimale (+Perf / -Risque)"
        elif delta_risk_pct > 0.0 and delta_perf_pct >= 0.0:
            zone = "Moteur (+Perf / +Risque)"
        elif delta_risk_pct <= 0.0 and delta_perf_pct < 0.0:
            zone = "Amortisseur (-Perf / -Risque)"
        else:
            zone = "Sous-optimale (-Perf / +Risque)"

        rows.append(
            {
                "Support": nom,
                "Code ISIN": isin_u,
                "Classe d'actif": classe,
                "Poids (%)": round(w_i * 100.0, 2),
                "Delta Perf. (pts)": float(delta_perf_pct),
                "Delta Risque (pts)": float(delta_risk_pct),
                "Zone": zone,
                "Mode": mode_label,
            }
        )

    return pd.DataFrame(rows)


def _project_capped_simplex(v: np.ndarray, upper: float = 1.0) -> np.ndarray:
    """Projette exactement `v` sur `{w : 0 <= w_i <= upper, sum(w) = 1}` par dichotomie."""
    n = len(v)
    if n == 0:
        return v.copy()
    eff_upper = max(float(upper), 1.0 / n)
    if eff_upper >= 1.0 - 1e-12:
        # Projection exacte standard sur le simplexe (Duchi et al., 2008)
        u = np.sort(v)[::-1]
        cssv = np.cumsum(u) - 1.0
        ind = np.arange(1, n + 1, dtype="float64")
        cond = u - cssv / ind > 0.0
        rho = int(np.nonzero(cond)[0][-1])
        theta = cssv[rho] / (rho + 1.0)
        return np.maximum(v - theta, 0.0)

    lo = float(np.min(v)) - eff_upper
    hi = float(np.max(v))
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        s = float(np.clip(v - mid, 0.0, eff_upper).sum())
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    w = np.clip(v - 0.5 * (lo + hi), 0.0, eff_upper)
    s_w = float(w.sum())
    if s_w > 0:
        w /= s_w
    return w


def _greedy_max_return_weights(mu: np.ndarray, upper: float = 1.0) -> np.ndarray:
    """Allocation long-only maximisant `mu @ w` sous `0 <= w_i <= upper, sum(w) = 1`."""
    n = len(mu)
    eff_upper = min(max(float(upper), 1.0 / n), 1.0)
    order = np.argsort(-mu)
    w = np.zeros(n, dtype="float64")
    rem = 1.0
    for idx in order:
        if rem <= 1e-12:
            break
        alloc = min(eff_upper, rem)
        w[idx] = alloc
        rem -= alloc
    s = float(w.sum())
    if s > 0:
        w /= s
    return w


def _fista_min_quad(
    H: np.ndarray,
    g: np.ndarray,
    w0: np.ndarray,
    upper: float = 1.0,
    max_iter: int = 800,
    tol: float = 1e-10,
) -> np.ndarray:
    """Minimise `0.5 * w^T H w + g^T w` sur le simplexe plafonné par FISTA avec redémarrage adaptatif."""
    eigvals = np.linalg.eigvalsh(H)
    L = max(float(eigvals.max()), 1e-10)
    step = 1.0 / L

    w = _project_capped_simplex(w0, upper=upper)
    y = w.copy()
    t = 1.0

    for _ in range(max_iter):
        grad_y = H @ y + g
        w_new = _project_capped_simplex(y - step * grad_y, upper=upper)
        diff = w_new - w
        if float(np.max(np.abs(diff))) < tol:
            w = w_new
            break
        # Redémarrage adaptatif (O'Donoghue & Candès) pour supprimer les oscillations
        if float(np.dot(y - w_new, diff)) > 0.0:
            y = w_new.copy()
            t = 1.0
        else:
            t_new = 0.5 * (1.0 + np.sqrt(1.0 + 4.0 * t * t))
            y = w_new + ((t - 1.0) / t_new) * diff
            t = t_new
        w = w_new

    return w


def _solve_min_var_target_return(
    mu: np.ndarray,
    cov: np.ndarray,
    target_ret: float | None,
    max_weight: float = 1.0,
    w_init: np.ndarray | None = None,
) -> np.ndarray:
    """Résout le problème de Markowitz long-only (GMV ou rendement cible) en pure NumPy."""
    n = len(mu)
    eff_upper = min(max(float(max_weight), 1.0 / n), 1.0)
    sym_cov = 0.5 * (cov + cov.T)

    # Normalisation numérique pour gérer simultanément fonds euros (var ~1e-6) et actions (var ~0.04)
    cov_scale = max(float(np.max(np.diag(sym_cov))), 1e-8)
    cov_s = sym_cov / cov_scale + 1e-9 * np.eye(n, dtype="float64")

    if w_init is None:
        w = np.full(n, 1.0 / n, dtype="float64")
    else:
        w = _project_capped_simplex(w_init.astype("float64"), upper=eff_upper)

    if target_ret is None:
        return _fista_min_quad(cov_s, np.zeros(n, dtype="float64"), w, upper=eff_upper, max_iter=2000, tol=1e-11)

    mu_span = max(float(np.max(mu) - np.min(mu)), 1e-8)
    a = (mu - target_ret) / mu_span
    if float(np.max(np.abs(a))) < 1e-10:
        return _fista_min_quad(cov_s, np.zeros(n, dtype="float64"), w, upper=eff_upper, max_iter=2000, tol=1e-11)

    # Lagrangien augmenté : min 0.5 w^T cov_s w + lam * (a^T w) + 0.5 * rho * (a^T w)^2
    lam = 0.0
    rho = 10.0
    outer_a = np.outer(a, a)
    for outer in range(18):
        H = cov_s + rho * outer_a
        g = lam * a
        w = _fista_min_quad(H, g, w, upper=eff_upper, max_iter=600, tol=1e-10)
        residual = float(a @ w)
        if abs(residual) < 1e-7 and outer >= 3:
            break
        lam += rho * residual
        rho = min(rho * 3.0, 1e6)

    # Nettoyage des résidus numériques négligeables et renormalisation exacte
    w = np.clip(w, 0.0, eff_upper)
    w = _project_capped_simplex(w, upper=eff_upper)
    return w


def _weights_to_class_breakdown(
    isins: list[str],
    w_pct: np.ndarray,
    meta_map: dict[str, dict[str, Any]],
) -> dict[str, float]:
    totals: dict[str, float] = {}
    for isin_u, wp in zip(isins, w_pct):
        if wp <= 1e-4:
            continue
        cls_name = str((meta_map.get(isin_u) or {}).get("Classe d'actif") or "Allocation flexible")
        totals[cls_name] = totals.get(cls_name, 0.0) + float(wp)
    return {k: round(v, 2) for k, v in sorted(totals.items(), key=lambda kv: -kv[1])}


def _clean_weights_pct(w: np.ndarray, upper: float = 1.0) -> np.ndarray:
    """Élimine les poussières `< 0.01 %` et renormalise exactement à 100.00 %."""
    cleaned = np.where(w < 1e-4, 0.0, w)
    s = float(cleaned.sum())
    if s > 0:
        cleaned = cleaned / s
    # Respecter le plafond après nettoyage
    if upper < 1.0 - 1e-9:
        cleaned = _project_capped_simplex(cleaned, upper=upper)
    pct = np.round(cleaned * 100.0, 2)
    diff = round(100.0 - float(pct.sum()), 2)
    if abs(diff) > 0.0:
        idx_max = int(np.argmax(pct))
        pct[idx_max] = round(pct[idx_max] + diff, 2)
    return pct


def compute_efficient_frontier(
    aligned_df: pd.DataFrame,
    funds_meta: list[dict[str, Any]],
    current_weights: dict[str, float],
    rf_annual: float = 0.0,
    max_weight: float = 1.0,
    n_points: int = 25,
) -> dict[str, Any]:
    """Calcule la frontière efficiente de Markowitz (long-only) et les poids (%) de chaque point."""
    cols = list(aligned_df.columns)
    n = len(cols)
    if n < 2 or len(aligned_df) < 5:
        raise ValueError("Au moins 2 supports et 5 observations communes sont requis pour calculer la frontière efficiente.")

    meta_map = {_normalize_isin(m.get("Code ISIN")): m for m in funds_meta}
    obs_per_year = _compute_obs_per_year(aligned_df.index)
    mu = aligned_df.mean().to_numpy(dtype="float64") * obs_per_year
    cov = aligned_df.cov(ddof=1).to_numpy(dtype="float64") * obs_per_year
    cov = 0.5 * (cov + cov.T) + 1e-10 * np.eye(n, dtype="float64")

    eff_max_weight = min(max(float(max_weight), 1.0 / n + 1e-6), 1.0)
    n_pts = max(int(n_points), 5)

    def _eval_port(w_vec: np.ndarray) -> tuple[float, float, float]:
        ret = float(mu @ w_vec)
        var = max(float(w_vec @ cov @ w_vec), 0.0)
        vol = float(np.sqrt(var))
        sharpe = float((ret - rf_annual) / vol) if vol > 1e-8 else 0.0
        return ret, vol, sharpe

    # 1. Portefeuille à variance minimale globale (GMV)
    w_gmv = _solve_min_var_target_return(mu, cov, target_ret=None, max_weight=eff_max_weight)
    r_gmv, v_gmv, s_gmv = _eval_port(w_gmv)

    # 2. Portefeuille de rendement maximal faisable
    w_max = _greedy_max_return_weights(mu, upper=eff_max_weight)
    r_max, v_max, s_max = _eval_port(w_max)

    # 3. Grille de points efficients entre r_gmv et r_max
    if r_max <= r_gmv + 1e-7:
        target_returns = np.array([r_gmv], dtype="float64")
    else:
        target_returns = np.linspace(r_gmv, r_max, n_pts)

    points: list[dict[str, Any]] = []
    prev_w = w_gmv.copy()
    for idx, r_t in enumerate(target_returns):
        if idx == 0:
            w_sol = w_gmv.copy()
        elif idx == len(target_returns) - 1:
            w_sol = w_max.copy()
        else:
            w_sol = _solve_min_var_target_return(
                mu,
                cov,
                target_ret=float(r_t),
                max_weight=eff_max_weight,
                w_init=prev_w,
            )
            prev_w = w_sol.copy()

        ret, vol, sharpe = _eval_port(w_sol)
        w_pct = _clean_weights_pct(w_sol, upper=eff_max_weight)
        weights_dict = {c: float(wp) for c, wp in zip(cols, w_pct)}
        label = f"P{idx + 1}"
        if idx == 0:
            label = f"P1 (Min Vol)"
        elif idx == len(target_returns) - 1:
            label = f"P{idx + 1} (Max Rend.)"

        points.append(
            {
                "index": idx,
                "label": label,
                "expected_return_pct": round(ret * 100.0, 3),
                "volatility_pct": round(vol * 100.0, 3),
                "sharpe": round(sharpe, 4),
                "weights_vec": w_sol,
                "weights_pct": weights_dict,
                "class_weights_pct": _weights_to_class_breakdown(cols, w_pct, meta_map),
            }
        )

    # 4. Raffinement du portefeuille Max Sharpe par recherche dorée sur r in [r_gmv, r_max]
    min_vol_pt = dict(points[0])
    best_grid_idx = int(np.argmax([p["sharpe"] for p in points]))
    if len(target_returns) >= 3:
        lo_idx = max(0, best_grid_idx - 1)
        hi_idx = min(len(target_returns) - 1, best_grid_idx + 1)
        a_r = float(target_returns[lo_idx])
        b_r = float(target_returns[hi_idx])
        gr = (np.sqrt(5.0) - 1.0) / 2.0
        best_r = float(target_returns[best_grid_idx])
        best_w = points[best_grid_idx]["weights_vec"].copy()
        best_s = float(points[best_grid_idx]["sharpe"])

        for _ in range(18):
            c_r = b_r - gr * (b_r - a_r)
            d_r = a_r + gr * (b_r - a_r)
            w_c = _solve_min_var_target_return(mu, cov, target_ret=c_r, max_weight=eff_max_weight, w_init=best_w)
            w_d = _solve_min_var_target_return(mu, cov, target_ret=d_r, max_weight=eff_max_weight, w_init=best_w)
            _, _, s_c = _eval_port(w_c)
            _, _, s_d = _eval_port(w_d)
            if s_c > s_d:
                b_r = d_r
                if s_c > best_s:
                    best_s = s_c
                    best_r = c_r
                    best_w = w_c
            else:
                a_r = c_r
                if s_d > best_s:
                    best_s = s_d
                    best_r = d_r
                    best_w = w_d

        ms_ret, ms_vol, ms_sharpe = _eval_port(best_w)
        ms_wpct = _clean_weights_pct(best_w, upper=eff_max_weight)
        max_sharpe_pt = {
            "index": best_grid_idx,
            "label": "Max Sharpe",
            "expected_return_pct": round(ms_ret * 100.0, 3),
            "volatility_pct": round(ms_vol * 100.0, 3),
            "sharpe": round(ms_sharpe, 4),
            "weights_vec": best_w,
            "weights_pct": {c: float(wp) for c, wp in zip(cols, ms_wpct)},
            "class_weights_pct": _weights_to_class_breakdown(cols, ms_wpct, meta_map),
        }
    else:
        max_sharpe_pt = dict(points[best_grid_idx])
        max_sharpe_pt["label"] = "Max Sharpe"

    # 5. Portefeuille actuel dans le même espace (mu, cov)
    w_cur, used_eq = _normalize_weights_vector(cols, current_weights)
    c_ret, c_vol, c_sharpe = _eval_port(w_cur)
    c_wpct = _clean_weights_pct(w_cur, upper=1.0)
    current_pt = {
        "label": "Portefeuille actuel",
        "expected_return_pct": round(c_ret * 100.0, 3),
        "volatility_pct": round(c_vol * 100.0, 3),
        "sharpe": round(c_sharpe, 4),
        "used_equal_weight": used_eq,
        "weights_pct": {c: float(wp) for c, wp in zip(cols, c_wpct)},
        "class_weights_pct": _weights_to_class_breakdown(cols, c_wpct, meta_map),
    }

    # 6. Point efficient le plus proche en volatilité du portefeuille actuel
    same_vol_idx = int(np.argmin([abs(p["volatility_pct"] - current_pt["volatility_pct"]) for p in points]))
    same_vol_pt = dict(points[same_vol_idx])

    # 7. Positions des fonds individuels
    funds_points: list[dict[str, Any]] = []
    for idx, isin_u in enumerate(cols):
        m = meta_map.get(isin_u, {})
        vol_i = float(np.sqrt(max(cov[idx, idx], 0.0)))
        ret_i = float(mu[idx])
        sh_i = float((ret_i - rf_annual) / vol_i) if vol_i > 1e-8 else 0.0
        funds_points.append(
            {
                "Code ISIN": isin_u,
                "Support": str(m.get("Nom") or isin_u),
                "Classe d'actif": str(m.get("Classe d'actif") or "Allocation flexible"),
                "expected_return_pct": round(ret_i * 100.0, 3),
                "volatility_pct": round(vol_i * 100.0, 3),
                "sharpe": round(sh_i, 4),
            }
        )

    # 8. Tableau complet de tous les points de la frontière (% par fonds)
    table_rows: list[dict[str, Any]] = []
    for p in points:
        row: dict[str, Any] = {
            "Point": p["label"],
            "Rendement attendu (%)": p["expected_return_pct"],
            "Volatilité attendue (%)": p["volatility_pct"],
            "Ratio de Sharpe": p["sharpe"],
        }
        for isin_u in cols:
            nom = str((meta_map.get(isin_u) or {}).get("Nom") or isin_u)
            row[nom] = p["weights_pct"].get(isin_u, 0.0)
        table_rows.append(row)
    weights_table_df = pd.DataFrame(table_rows)

    return {
        "points": points,
        "min_vol": min_vol_pt,
        "max_sharpe": max_sharpe_pt,
        "current": current_pt,
        "same_vol": same_vol_pt,
        "funds_points": funds_points,
        "eff_max_weight": float(eff_max_weight),
        "weights_table_df": weights_table_df,
        "obs_per_year": float(obs_per_year),
        "mu_annual": {c: float(m) for c, m in zip(cols, mu)},
    }
