"""
Chargement, normalisation et filtrage des données contrats / allocations / historique
pour l'application Suivi AV/PER (indépendant de Streamlit).
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

import pandas as pd

from config import (
    BASE_EXPORTS_PATH,
    CONTRACT_FILTERS_FILE,
    DEMO_DATA_ALLOCATIONS_FILE,
    DEMO_DATA_CONTRATS_FILE,
    REAL_DATA_ALLOCATIONS_PATH,
    REAL_DATA_CONTRATS_PATH,
)
from tri_integration import build_contract_aliases

BASE_DIR = Path(__file__).resolve().parent
CONTRACT_FILTERS_PATH = CONTRACT_FILTERS_FILE
EXCLUDED_HOLDERS = ["NAVARRO Camille", "NAVARRO Emilie", "CALMET Jean-marc", "DAVID Lionel"]


class ContractLookupError(ValueError):
    """Erreur levée lorsqu'un contrat/client est introuvable ou ambigu."""

    def __init__(self, message: str, candidates: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


def normalize_contract_number(series: pd.Series) -> pd.Series:
    """Normalise les numeros de contrat en supprimant les prefixes type 'B7 ' / '9E ' quand ils precedent un bloc numerique."""
    s = series.fillna("").astype(str).str.strip()
    # Exemples: 'B7 270745982' -> '270745982', '9E 269218752' -> '269218752'
    # Ne touche pas les formats sans espace (ex: '0010494244001-Le PER Eres').
    return s.str.replace(r"^[A-Z0-9]{1,4}\s+(?=\d{6,}$)", "", regex=True)


def to_numeric_amount(series: pd.Series) -> pd.Series:
    """Convertit des montants texte en numerique (gere espaces insécables, virgules et valeurs non disponibles)."""
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")
    cleaned = (
        series.astype(str)
        .str.strip()
        .str.replace("\u202f", "", regex=False)
        .str.replace("\xa0", "", regex=False)
        .str.replace(" ", "", regex=False)
        .str.replace(",", ".", regex=False)
    )
    return pd.to_numeric(cleaned, errors="coerce")


def detect_export_outliers(
    df_base: pd.DataFrame,
    seuil_filtrage_val: float = 0.25,
    seuil_filtrage_vn: float = 0.05,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Identifie les exports aberrants (variations anormales) et retourne un résumé et le détail."""
    exclusions_resume: list[dict[str, Any]] = []
    exclusions_details: list[dict[str, Any]] = []

    required_cols = {"Date export", "Valorisation", "Montant total des versements nets"}
    if df_base.empty or not required_cols.issubset(df_base.columns):
        return exclusions_resume, exclusions_details

    df_temp = df_base[df_base["Date export"].notna()].copy()
    if df_temp.empty:
        return exclusions_resume, exclusions_details

    export_test = (
        df_temp.groupby("Date export")
        .agg(
            {
                "Valorisation": "sum",
                "Montant total des versements nets": "sum",
            }
        )
        .reset_index()
        .sort_values("Date export")
    )

    for idx in range(1, len(export_test)):
        val_actuelle = export_test.iloc[idx]["Valorisation"]
        val_precedente = export_test.iloc[idx - 1]["Valorisation"]
        vn_actuel = export_test.iloc[idx]["Montant total des versements nets"]
        vn_precedent = export_test.iloc[idx - 1]["Montant total des versements nets"]

        exclure = False
        raison: list[str] = []

        if val_precedente > 0:
            variation_val = abs((val_actuelle - val_precedente) / val_precedente)
            if variation_val > seuil_filtrage_val:
                exclure = True
                raison.append(f"Variation valorisation: {variation_val * 100:.1f}%")

        if vn_precedent > 0:
            variation_vn = (vn_actuel - vn_precedent) / vn_precedent
            if variation_vn < -seuil_filtrage_vn:
                exclure = True
                raison.append(f"Versements nets en baisse: {variation_vn * 100:.1f}%")

        if exclure:
            date_export = export_test.iloc[idx]["Date export"]
            raison_str = " | ".join(raison)
            exclusions_resume.append({"date": date_export, "raison": raison_str})
            exclusions_details.append(
                {
                    "Date export": date_export,
                    "Val précédente": val_precedente,
                    "Val actuelle (exclue)": val_actuelle,
                    "VN précédent": vn_precedent,
                    "VN actuel": vn_actuel,
                    "Raison": raison_str,
                }
            )

    return exclusions_resume, exclusions_details


def load_contract_filter_presets(path: Path = CONTRACT_FILTERS_PATH) -> dict[str, list[str]]:
    """Charge les profils sauvegardés de filtrage de titulaires."""
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    sanitized: dict[str, list[str]] = {}
    for name, contracts in data.items():
        if isinstance(name, str) and isinstance(contracts, list):
            sanitized[name] = [str(c) for c in contracts]
    return sanitized


def save_contract_filter_presets(presets: dict[str, list[str]], path: Path = CONTRACT_FILTERS_PATH) -> None:
    """Sauvegarde les profils de filtrage de titulaires."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(presets, handle, ensure_ascii=True, indent=2)


def _detect_header_row(source: Any) -> int:
    """Détecte automatiquement si l'en-tête CSV est en ligne 0 ou 1 (ligne d'avertissement)."""
    first_line = ""
    if isinstance(source, (str, Path)):
        with open(source, "rb") as fh:
            raw = fh.readline()
        first_line = raw.decode("utf-8-sig", errors="ignore")
    elif hasattr(source, "read") and hasattr(source, "seek"):
        pos = source.tell()
        source.seek(0)
        raw = source.readline()
        source.seek(pos)
        if isinstance(raw, bytes):
            first_line = raw.decode("utf-8-sig", errors="ignore")
        else:
            first_line = str(raw).lstrip("\ufeff")

    header_markers = ("N° de contrat", "Titulaire(s)", "Numéro contrat", "Identifiant du contrat")
    if any(marker in first_line for marker in header_markers):
        return 0
    return 1


def _read_csv_auto(source: Any, **read_csv_kwargs: Any) -> pd.DataFrame:
    """Lit un CSV CSV/Proxeema/Demo avec détection auto de l'en-tête et gestion du BOM UTF-8."""
    hdr = _detect_header_row(source)
    if hasattr(source, "seek"):
        source.seek(0)
    default_dtypes = {
        "N° de contrat": str,
        "Numéro contrat": str,
        "Identifiant du contrat": str,
        "Identifiant": str,
    }
    dtype_arg = read_csv_kwargs.pop("dtype", None)
    if isinstance(dtype_arg, dict):
        default_dtypes.update(dtype_arg)
    df = pd.read_csv(
        source,
        header=hdr,
        sep=";",
        decimal=",",
        thousands=" ",
        encoding="utf-8-sig",
        dtype=default_dtypes,
        **read_csv_kwargs,
    )
    df.columns = [str(c).lstrip("\ufeff").strip() for c in df.columns]
    return df


def resolve_default_export_files(demo_mode: bool = False) -> tuple[str | None, str | None]:
    """Retourne les chemins des fichiers CSV contrats et allocations selon le mode."""
    if demo_mode:
        c_file = DEMO_DATA_CONTRATS_FILE if os.path.exists(DEMO_DATA_CONTRATS_FILE) else None
        a_file = DEMO_DATA_ALLOCATIONS_FILE if os.path.exists(DEMO_DATA_ALLOCATIONS_FILE) else None
        return c_file, a_file

    c_file = None
    if os.path.isdir(REAL_DATA_CONTRATS_PATH):
        csv_contrats = sorted(f for f in os.listdir(REAL_DATA_CONTRATS_PATH) if f.endswith(".csv"))
        if csv_contrats:
            c_file = os.path.join(REAL_DATA_CONTRATS_PATH, csv_contrats[-1])

    a_file = None
    if os.path.isdir(REAL_DATA_ALLOCATIONS_PATH):
        csv_allocs = sorted(f for f in os.listdir(REAL_DATA_ALLOCATIONS_PATH) if f.endswith(".csv"))
        if csv_allocs:
            a_file = os.path.join(REAL_DATA_ALLOCATIONS_PATH, csv_allocs[-1])

    return c_file, a_file


def _clean_contracts_frame(
    df: pd.DataFrame,
    source_label: str,
    file_name: str | None = None,
) -> tuple[pd.DataFrame, int, pd.DataFrame | None]:
    """Applique les règles communes de nettoyage et d'imputation à un DataFrame contrats."""
    if df.empty:
        return df.copy(), 0, None

    work = df.copy()
    if "N° de contrat" in work.columns:
        work["N° de contrat"] = normalize_contract_number(work["N° de contrat"])

    if "Agrégé auto" in work.columns:
        valeurs_agreage = work["Agrégé auto"].dropna().unique()
        if any(v in ["Oui", "Non"] for v in valeurs_agreage):
            work = work[work["Agrégé auto"].astype(str).str.contains("Oui", na=False)].copy()

    cols_a_supprimer = [c for c in ["Crédit", "Consultant", "Agrégé auto"] if c in work.columns]
    if cols_a_supprimer:
        work.drop(cols_a_supprimer, inplace=True, axis=1)

    if "Titulaire(s)" in work.columns:
        work = work[~work["Titulaire(s)"].isin(EXCLUDED_HOLDERS)].copy()

    if "Enveloppe" in work.columns:
        env_str = work["Enveloppe"].astype(str)
        work = work[~env_str.str.contains("Fip", na=False) & ~env_str.str.contains("PEA", na=False)].copy()

    for num_col in ["Valorisation", "Performance financière en euros (perf du contrat)"]:
        if num_col in work.columns:
            work[num_col] = to_numeric_amount(work[num_col]).fillna(0.0)

    if "Montant total des rachats bruts" in work.columns:
        work["Montant total des rachats bruts"] = to_numeric_amount(
            work["Montant total des rachats bruts"]
        ).fillna(0.0)
    else:
        work["Montant total des rachats bruts"] = 0.0

    versements_bruts_num = (
        to_numeric_amount(work["Montant total des versements bruts"])
        if "Montant total des versements bruts" in work.columns
        else pd.Series(float("nan"), index=work.index)
    )
    versements_nets_num = (
        to_numeric_amount(work["Montant total des versements nets"])
        if "Montant total des versements nets" in work.columns
        else pd.Series(0.0, index=work.index)
    )

    mask_bruts_absents = versements_bruts_num.isna() & versements_nets_num.notna()
    nb_imput = int(mask_bruts_absents.sum())

    work["Montant total des versements bruts"] = versements_bruts_num.fillna(0.0)
    work["Montant total des versements nets"] = versements_nets_num.fillna(0.0)
    work.loc[mask_bruts_absents, "Montant total des versements bruts"] = work.loc[
        mask_bruts_absents, "Montant total des versements nets"
    ]

    details_df: pd.DataFrame | None = None
    if nb_imput > 0:
        base_cols = ["Date export", "Titulaire(s)", "N° de contrat", "Enveloppe", "Contrat", "Partenaire"]
        cols_details = [c for c in base_cols if c in work.columns]
        details_df = work.loc[mask_bruts_absents, cols_details].copy() if cols_details else work.loc[mask_bruts_absents].copy()
        details_df["Source"] = source_label
        if file_name is not None:
            details_df["Fichier source"] = file_name

    work["Frais"] = -(work["Montant total des versements bruts"] - work["Montant total des versements nets"])

    if "Ouverture" in work.columns:
        work["Ouverture"] = pd.to_datetime(
            work["Ouverture"], format="mixed", dayfirst=True, errors="coerce"
        ).dt.normalize()
    if "Date de valorisation" in work.columns:
        work["Date de valorisation"] = pd.to_datetime(
            work["Date de valorisation"], format="mixed", dayfirst=True, errors="coerce"
        ).dt.normalize()

    return work, nb_imput, details_df


def load_contrats_df(source: Any) -> tuple[pd.DataFrame, int, list[pd.DataFrame]]:
    """Charge et nettoie le CSV courant des contrats."""
    if source is None:
        return pd.DataFrame(), 0, []
    df_raw = _read_csv_auto(source)
    df_clean, nb_imput, details_df = _clean_contracts_frame(df_raw, source_label="Courant")
    details_list = [details_df] if details_df is not None else []
    return df_clean, nb_imput, details_list


def load_allocations_df(source: Any) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Charge et nettoie le CSV courant des allocations détaillées et calcule le résumé par contrat."""
    if source is None:
        return pd.DataFrame(), pd.DataFrame()

    df_alloc = _read_csv_auto(source)
    if df_alloc.empty:
        return df_alloc, pd.DataFrame()

    if "Nom" in df_alloc.columns and "Prénom" in df_alloc.columns:
        nom_s = df_alloc["Nom"].fillna("").astype(str).str.strip()
        prenom_s = df_alloc["Prénom"].fillna("").astype(str).str.strip()
        df_alloc["Titulaire(s)"] = (nom_s + " " + prenom_s).str.strip()

    if "Numéro contrat" in df_alloc.columns:
        df_alloc["Numéro contrat"] = normalize_contract_number(df_alloc["Numéro contrat"])

    if "Titulaire(s)" in df_alloc.columns:
        df_alloc = df_alloc[~df_alloc["Titulaire(s)"].isin(EXCLUDED_HOLDERS)].copy()

    if "Prestation" in df_alloc.columns:
        prest_s = df_alloc["Prestation"].astype(str)
        df_alloc = df_alloc[~prest_s.str.contains("PEA PME", na=False) & ~prest_s.str.contains("FIP", na=False)].copy()

    if "Type" in df_alloc.columns and "Support" in df_alloc.columns:
        type_overrides = {
            "NextStage Croissance A": "Capital Risque",
            "EXCELTIS RENDEMENT OCTOBRE 24": "Fonds Structurés",
            "SUNNY OPPORTUNITÉS 2025 R": "Obligations à Echéance",
            "R-co Target 2027 HY F EUR": "Obligations à Echéance",
        }
        for support_name, new_type in type_overrides.items():
            df_alloc.loc[df_alloc["Support"] == support_name, "Type"] = new_type

    for col in ["+/- value (en €)", "Encours en €", "Nombre de parts", "Valeur unitaire en €"]:
        if col in df_alloc.columns:
            df_alloc[col] = to_numeric_amount(df_alloc[col]).fillna(0.0)

    col_pct = "+/- value (en %))"
    if col_pct in df_alloc.columns and "+/- value (en €)" in df_alloc.columns and "Encours en €" in df_alloc.columns:
        df_alloc[col_pct] = to_numeric_amount(df_alloc[col_pct])
        mask = df_alloc["+/- value (en €)"] == 0
        pct = df_alloc.loc[mask, col_pct] / 100.0
        encours = df_alloc.loc[mask, "Encours en €"]
        df_alloc.loc[mask, "+/- value (en €)"] = (encours * pct / (1.0 + pct).replace(0, float("nan"))).fillna(0.0)

    if "Type" in df_alloc.columns and "Numéro contrat" in df_alloc.columns and "+/- value (en €)" in df_alloc.columns:
        df_summary = df_alloc[~df_alloc["Type"].isin(["Fonds en Euros"])]
        df_summary = df_summary.groupby("Numéro contrat")["+/- value (en €)"].sum().reset_index()
    else:
        df_summary = pd.DataFrame(columns=["Numéro contrat", "+/- value (en €)"])

    return df_alloc, df_summary


def build_contrats_upd(df_contrats: pd.DataFrame, df_summary_allocations: pd.DataFrame) -> pd.DataFrame:
    """Fusionne les contrats avec le résumé des allocations pour calculer la performance embarquée."""
    if df_contrats.empty:
        return pd.DataFrame()
    if df_summary_allocations.empty:
        out = df_contrats.copy()
        out["Numéro contrat"] = out.get("N° de contrat")
        out["Performance allocation"] = 0.0
        if "Performance financière en euros (perf du contrat)" in out.columns:
            out["Performance embarquée"] = out["Performance financière en euros (perf du contrat)"]
        return out

    merged = pd.merge(
        df_contrats,
        df_summary_allocations,
        how="left",
        left_on="N° de contrat",
        right_on="Numéro contrat",
    )
    if "Performance financière en euros (perf du contrat)" in merged.columns and "+/- value (en €)" in merged.columns:
        merged["Performance embarquée"] = (
            merged["Performance financière en euros (perf du contrat)"] - merged["+/- value (en €)"]
        )
    if "+/- value (en €)" in merged.columns:
        merged.rename(columns={"+/- value (en €)": "Performance allocation"}, inplace=True)
    return merged


def _extract_export_date_from_filename(filename: str) -> pd.Timestamp:
    """Extrait la date d'export depuis le nom de fichier historique (DD_MM_YYYY ou YYYY_MM_DD)."""
    match_dmy = re.search(r"(\d{2})_(\d{2})_(\d{4})", filename)
    if match_dmy:
        day, month, year = match_dmy.groups()
        return pd.to_datetime(f"{year}-{month}-{day}", errors="coerce")
    match_ymd = re.search(r"(\d{4})_(\d{2})_(\d{2})", filename)
    if match_ymd:
        year, month, day = match_ymd.groups()
        return pd.to_datetime(f"{year}-{month}-{day}", errors="coerce")
    return pd.NaT


def load_historical_contracts(history_dir: str | Path | None = None) -> dict[str, Any]:
    """Charge l'historique des exports contrats et exclut les exports détectés aberrants."""
    hist_path = Path(history_dir) if history_dir is not None else Path(BASE_EXPORTS_PATH) / "old"
    if not hist_path.is_dir():
        return {
            "df_contrat_agg": pd.DataFrame(),
            "df_contrat_agg_filtered": pd.DataFrame(),
            "export_exclusion_dates": [],
            "export_exclusion_details": [],
            "nb_imput_bruts_historique": 0,
            "imput_bruts_details": [],
        }

    csv_files_contrats = sorted(
        f
        for f in os.listdir(hist_path)
        if f.endswith(".csv") and ("selection_actif" in f or "Export_Contrats" in f)
    )

    frames: list[pd.DataFrame] = []
    nb_imput_hist = 0
    imput_details: list[pd.DataFrame] = []

    for csv_name in csv_files_contrats:
        file_path = hist_path / csv_name
        df_raw = _read_csv_auto(file_path)
        df_raw["Date export"] = _extract_export_date_from_filename(csv_name)
        df_clean, nb_imp, details_df = _clean_contracts_frame(
            df_raw,
            source_label="Historique",
            file_name=csv_name,
        )
        nb_imput_hist += nb_imp
        if details_df is not None:
            imput_details.append(details_df)
        if not df_clean.empty:
            frames.append(df_clean)

    df_contrat_agg = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    exports_resume, exports_details = detect_export_outliers(df_contrat_agg)
    dates_a_exclure = [d["date"] for d in exports_resume]

    if dates_a_exclure and not df_contrat_agg.empty:
        df_contrat_agg_filtered = df_contrat_agg[~df_contrat_agg["Date export"].isin(dates_a_exclure)].copy()
    else:
        df_contrat_agg_filtered = df_contrat_agg.copy()

    return {
        "df_contrat_agg": df_contrat_agg,
        "df_contrat_agg_filtered": df_contrat_agg_filtered,
        "export_exclusion_dates": exports_resume,
        "export_exclusion_details": exports_details,
        "nb_imput_bruts_historique": nb_imput_hist,
        "imput_bruts_details": imput_details,
    }


def filter_dataset_by_holders(
    dataset: dict[str, Any],
    selected_holders: list[str] | None = None,
) -> dict[str, Any]:
    """Filtre les DataFrames du dataset sur une liste de titulaires (ou tous si vide/None)."""
    df_contrats_raw = dataset.get("df_contrats_raw", pd.DataFrame())
    df_contrats_upd_raw = dataset.get("df_contrats_upd_raw", pd.DataFrame())
    df_allocations_raw = dataset.get("df_allocations_raw", pd.DataFrame())
    df_summary_raw = dataset.get("df_summary_allocations_raw", pd.DataFrame())
    df_agg_raw_all = dataset.get("df_contrat_agg_raw_all", dataset.get("df_contrat_agg", pd.DataFrame()))
    df_agg_filtered_all = dataset.get("df_contrat_agg_filtered_all", dataset.get("df_contrat_agg_filtered", pd.DataFrame()))

    all_holders = (
        sorted(df_contrats_raw["Titulaire(s)"].astype(str).unique().tolist())
        if not df_contrats_raw.empty and "Titulaire(s)" in df_contrats_raw.columns
        else []
    )
    effective_holders = [str(h) for h in (selected_holders or [])] or all_holders

    if not df_contrats_raw.empty and "Titulaire(s)" in df_contrats_raw.columns:
        mask_holders = df_contrats_raw["Titulaire(s)"].astype(str).isin(effective_holders)
        df_contrats_filtered = df_contrats_raw[mask_holders].copy()
    else:
        df_contrats_filtered = df_contrats_raw.copy()

    effective_contracts = (
        df_contrats_filtered["N° de contrat"].astype(str).unique().tolist()
        if not df_contrats_filtered.empty and "N° de contrat" in df_contrats_filtered.columns
        else []
    )
    contracts_set = set(effective_contracts)

    if not df_contrats_upd_raw.empty and "N° de contrat" in df_contrats_upd_raw.columns:
        df_contrats_upd_filtered = df_contrats_upd_raw[
            df_contrats_upd_raw["N° de contrat"].astype(str).isin(contracts_set)
        ].copy()
    else:
        df_contrats_upd_filtered = df_contrats_upd_raw.copy()

    if not df_allocations_raw.empty and "Numéro contrat" in df_allocations_raw.columns:
        df_allocations_filtered = df_allocations_raw[
            df_allocations_raw["Numéro contrat"].astype(str).isin(contracts_set)
        ].copy()
    else:
        df_allocations_filtered = df_allocations_raw.copy()

    if not df_summary_raw.empty and "Numéro contrat" in df_summary_raw.columns:
        df_summary_filtered = df_summary_raw[
            df_summary_raw["Numéro contrat"].astype(str).isin(contracts_set)
        ].copy()
    else:
        df_summary_filtered = df_summary_raw.copy()

    if not df_agg_filtered_all.empty and "N° de contrat" in df_agg_filtered_all.columns:
        df_agg_filtered = df_agg_filtered_all[
            df_agg_filtered_all["N° de contrat"].astype(str).isin(contracts_set)
        ].copy()
    else:
        df_agg_filtered = df_agg_filtered_all.copy()

    if not df_agg_raw_all.empty and "N° de contrat" in df_agg_raw_all.columns:
        df_agg_raw = df_agg_raw_all[
            df_agg_raw_all["N° de contrat"].astype(str).isin(contracts_set)
        ].copy()
    else:
        df_agg_raw = df_agg_raw_all.copy()

    return {
        **dataset,
        "all_holders": all_holders,
        "effective_holders": effective_holders,
        "effective_contracts": effective_contracts,
        "df_contrats": df_contrats_filtered,
        "df_contrats_upd": df_contrats_upd_filtered,
        "df_allocations": df_allocations_filtered,
        "df_summary_allocations": df_summary_filtered,
        "df_contrat_agg": df_agg_filtered,
        "df_contrat_agg_filtered": df_agg_filtered,
        "df_contrat_agg_raw": df_agg_raw,
    }


def load_suivi_dataset(
    demo_mode: bool = False,
    contrats_source: Any = None,
    allocations_source: Any = None,
    include_history: bool = True,
    selected_holders: list[str] | None = None,
) -> dict[str, Any]:
    """Charge l'ensemble des données Suivi AV/PER (courant, allocations, historique) en mode pur Python."""
    default_contrats_file, default_allocations_file = resolve_default_export_files(demo_mode=demo_mode)
    eff_contrats_src = contrats_source if contrats_source is not None else default_contrats_file
    eff_allocations_src = allocations_source if allocations_source is not None else default_allocations_file

    df_contrats_raw, nb_imput_courant, details_courant = load_contrats_df(eff_contrats_src)
    df_allocations_raw, df_summary_raw = load_allocations_df(eff_allocations_src)
    df_contrats_upd_raw = build_contrats_upd(df_contrats_raw, df_summary_raw)

    if include_history:
        hist = load_historical_contracts()
    else:
        hist = {
            "df_contrat_agg": pd.DataFrame(),
            "df_contrat_agg_filtered": pd.DataFrame(),
            "export_exclusion_dates": [],
            "export_exclusion_details": [],
            "nb_imput_bruts_historique": 0,
            "imput_bruts_details": [],
        }

    all_imput_details = details_courant + hist["imput_bruts_details"]
    dataset: dict[str, Any] = {
        "demo_mode": demo_mode,
        "contrats_file": str(eff_contrats_src) if isinstance(eff_contrats_src, (str, Path)) else None,
        "allocations_file": str(eff_allocations_src) if isinstance(eff_allocations_src, (str, Path)) else None,
        "df_contrats_raw": df_contrats_raw,
        "df_allocations_raw": df_allocations_raw,
        "df_summary_allocations_raw": df_summary_raw,
        "df_contrats_upd_raw": df_contrats_upd_raw,
        "df_portfolio": pd.DataFrame(),
        "df_contrat_agg_raw_all": hist["df_contrat_agg"],
        "df_contrat_agg_filtered_all": hist["df_contrat_agg_filtered"],
        "export_exclusion_dates": hist["export_exclusion_dates"],
        "export_exclusion_details": hist["export_exclusion_details"],
        "nb_imput_bruts_courant": nb_imput_courant,
        "nb_imput_bruts_historique": hist["nb_imput_bruts_historique"],
        "imput_bruts_details": all_imput_details,
    }
    return filter_dataset_by_holders(dataset, selected_holders=selected_holders)


def _format_candidates(df_subset: pd.DataFrame) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for _, row in df_subset.iterrows():
        val_raw = pd.to_numeric(row.get("Valorisation", 0.0), errors="coerce")
        candidates.append(
            {
                "client_name": str(row.get("Titulaire(s)", "")),
                "contrat_num": str(row.get("N° de contrat", "")),
                "enveloppe": str(row.get("Enveloppe", "")),
                "contrat": str(row.get("Contrat", "")),
                "partenaire": str(row.get("Partenaire", "")),
                "valorisation_brute": round(float(val_raw), 2) if pd.notna(val_raw) else 0.0,
            }
        )
    return candidates


def normalize_search_text(text: object) -> str:
    """Normalise un texte pour la recherche tolérante (sans accents, casse, tirets/apostrophes)."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    decomposed = unicodedata.normalize("NFD", raw)
    no_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[-'’]+", " ", no_marks)
    return " ".join(cleaned.casefold().split())


def resolve_contract_selection(
    dataset: dict[str, Any],
    client: str | None = None,
    contrat: str | None = None,
) -> dict[str, Any]:
    """Résout un contrat unique à partir de --client et/ou --contrat."""
    df_contrats = dataset.get("df_contrats", pd.DataFrame())
    df_allocations = dataset.get("df_allocations", pd.DataFrame())
    df_hist_all = dataset.get("df_contrat_agg_filtered", pd.DataFrame())

    if df_contrats.empty:
        raise ContractLookupError("Aucun contrat disponible dans les données chargées.")

    if not client and not contrat:
        raise ContractLookupError(
            "Veuillez préciser --client et/ou --contrat.",
            candidates=_format_candidates(df_contrats.head(20)),
        )

    work = df_contrats.copy()

    if client:
        client_norm = normalize_search_text(client)
        tokens = client_norm.split()
        holders_norm = work["Titulaire(s)"].apply(normalize_search_text)
        exact_mask = holders_norm == client_norm
        if exact_mask.any():
            work = work[exact_mask].copy()
        else:
            sub_mask = holders_norm.str.contains(re.escape(client_norm), na=False)
            if sub_mask.any():
                work = work[sub_mask].copy()
            elif tokens:
                tok_mask = holders_norm.apply(lambda h: all(tok in h for tok in tokens))
                work = work[tok_mask].copy()
            else:
                work = work.iloc[0:0].copy()
        if work.empty:
            raise ContractLookupError(f"Aucun client ne correspond à '{client}'.")

    if contrat:
        raw_q = str(contrat).strip()
        norm_q = str(normalize_contract_number(pd.Series([raw_q])).iloc[0])
        aliases_q = build_contract_aliases(raw_q) | build_contract_aliases(norm_q)

        def _match_contract(val: object) -> bool:
            s = str(val).strip()
            if s == raw_q or s == norm_q:
                return True
            return bool(aliases_q & build_contract_aliases(s))

        mask_ctr = work["N° de contrat"].apply(_match_contract)
        work = work[mask_ctr].copy()
        if work.empty:
            raise ContractLookupError(
                f"Aucun contrat ne correspond à '{contrat}'"
                + (f" pour le client '{client}'." if client else ".")
            )

    if len(work) > 1:
        candidates = _format_candidates(work)
        raise ContractLookupError(
            f"Plusieurs contrats ({len(work)}) correspondent à la recherche. Précisez --contrat.",
            candidates=candidates,
        )

    row = work.iloc[0]
    client_name = str(row.get("Titulaire(s)", ""))
    contrat_num = str(row.get("N° de contrat", ""))
    enveloppe = str(row.get("Enveloppe", "N/A"))
    contrat_label = str(row.get("Contrat", "N/A"))
    partenaire = str(row.get("Partenaire", "N/A"))
    is_per = "PER" in enveloppe.upper()

    df_contrat_selected = work.copy()
    if not df_allocations.empty and "Numéro contrat" in df_allocations.columns:
        df_allocations_client = df_allocations[df_allocations["Numéro contrat"].astype(str) == contrat_num].copy()
    else:
        df_allocations_client = pd.DataFrame()

    if not df_hist_all.empty and "N° de contrat" in df_hist_all.columns:
        df_hist_ctr = df_hist_all[df_hist_all["N° de contrat"].astype(str) == contrat_num].copy()
    else:
        df_hist_ctr = pd.DataFrame(columns=df_contrat_selected.columns)

    return {
        "client_name": client_name,
        "contrat_num": contrat_num,
        "enveloppe": enveloppe,
        "contrat_label": contrat_label,
        "partenaire": partenaire,
        "is_per": is_per,
        "df_contrat_selected": df_contrat_selected,
        "df_allocations_client": df_allocations_client,
        "df_hist_ctr": df_hist_ctr,
    }
