"""Conseiller IA 360° anonymisé (RGPD) : diagnostic contrat, allocation et proposition d'arbitrage.

Utilisé à la fois par :
- l'outil agrégé `suivi_analyse_360` de l'Assistant IA / MCP (`suivi_local_tools.py`) ;
- les pages Streamlit métier (`views/composition.py`, `views/perfo.py`, `views/arbitrage.py`).

Garanties RGPD & déterminisme :
- Aucun import de `streamlit` au niveau module (import paresseux dans les fonctions UI).
- Toutes les données envoyées à Gemini passent par `HybridPrivacyGateway` (`CLIENT_NNN`, `CTR_NNN`,
  masquage emails/IBAN/tél./NIR).
- Les propositions d'arbitrage sont contrôlées localement (ISIN connus, supports non fermés sur le contrat,
  normalisation exacte des réinvestissements à 100,00 %) et ne déclenchent jamais `--save`.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import pandas as pd

from config import FONDS_CATALOGUE_FILE, FONDS_ELIGIBILITE_CONTRATS_FILE
from data_loader import (
    load_suivi_dataset,
    normalize_contract_number,
    resolve_contract_selection,
    to_numeric_amount,
)
from fonds_modeles_utils import (
    enforce_eligibility_on_allocation_df,
    get_fund_contract_status,
    is_blocked_status_label,
    load_funds_eligibility,
    load_model_lists,
    normalize_weights_to_100,
)
from reporting_helpers import (
    build_kpi_overrides,
    extract_suravenir_adjustments,
    get_suravenir_details_for_contract,
    is_euro_fund_row,
    prepare_portfolio_lines_table,
    resolve_payment_source,
)

_JSON_ARB_BLOCK_RE = re.compile(r"```json_arbitrage\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_JSON_FALLBACK_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_ISIN_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}[0-9])\b")
_PLACEHOLDER_FUND_NAMES = {"-", "—", "n/a", "inconnu"}
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_AGY_MODEL_LINE_RE = re.compile(r"^([a-z0-9][a-z0-9._-]+)(?:\t+|\s{2,})(.+?)\s*$")
_RECOMMENDED_AGY_MODELS = (
    "gemini-4-neon-medium",
    "gemini-4-neon-high",
    "gemini-4-carbon-medium",
    "gemini-helium-medium",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-high",
)

_REINVEST_COLUMNS = [
    "Support",
    "Code ISIN",
    "Type",
    "Encours actuel (€)",
    "Réinvest (%)",
    "Statut",
]


def _get_st():
    import streamlit as st

    return st, st.session_state


def _norm_text(value: Any) -> str:
    raw = unicodedata.normalize("NFD", str(value or "").strip())
    no_marks = "".join(ch for ch in raw if unicodedata.category(ch) != "Mn")
    return " ".join(no_marks.casefold().split())


def _safe_float(val: Any) -> float | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    try:
        num = float(val)
        return None if pd.isna(num) else num
    except (TypeError, ValueError):
        return None


def _compute_sri_weighted(df_alloc_cli: pd.DataFrame) -> float | None:
    """Calcule le SRI moyen pondéré par l'encours sans importer Plotly (aligné sur analyse_SRI.py)."""
    if df_alloc_cli is None or df_alloc_cli.empty or "Encours en €" not in df_alloc_cli.columns:
        return None
    has_sri = "SRI" in df_alloc_cli.columns
    has_srri = "SRRI" in df_alloc_cli.columns
    if not has_sri and not has_srri:
        return None
    if has_sri and has_srri:
        sri_vals = pd.to_numeric(df_alloc_cli["SRI"], errors="coerce").combine_first(
            pd.to_numeric(df_alloc_cli["SRRI"], errors="coerce")
        )
    elif has_sri:
        sri_vals = pd.to_numeric(df_alloc_cli["SRI"], errors="coerce")
    else:
        sri_vals = pd.to_numeric(df_alloc_cli["SRRI"], errors="coerce")
    enc_vals = to_numeric_amount(df_alloc_cli["Encours en €"]).fillna(0.0)
    mask = sri_vals.notna() & (sri_vals >= 1) & (sri_vals <= 7) & (enc_vals > 0)
    if not mask.any():
        return None
    total_enc = float(enc_vals[mask].sum())
    if total_enc <= 0:
        return None
    return round(float((sri_vals[mask] * enc_vals[mask]).sum() / total_enc), 2)


def _extract_history_milestones(df_hist_ctr: pd.DataFrame | None, max_points: int = 12) -> list[dict[str, Any]]:
    """Extrait jusqu'à `max_points` points jalons de l'historique de valorisation du contrat."""
    if df_hist_ctr is None or df_hist_ctr.empty:
        return []
    date_col = next((c for c in ("Date de valorisation", "Date", "date") if c in df_hist_ctr.columns), None)
    val_col = next((c for c in ("Valorisation", "valorisation") if c in df_hist_ctr.columns), None)
    if not date_col or not val_col:
        return []
    work = df_hist_ctr.copy()
    work["_dt"] = pd.to_datetime(work[date_col], errors="coerce")
    work["_val"] = pd.to_numeric(work[val_col], errors="coerce")
    work = work.dropna(subset=["_dt", "_val"]).sort_values("_dt")
    if work.empty:
        return []

    n = len(work)
    if n > max_points:
        indices = sorted({round(i * (n - 1) / (max_points - 1)) for i in range(max_points)})
        work = work.iloc[indices]

    vers_col = next(
        (c for c in ("Versements cumulés bruts", "Versements bruts", "Total versements") if c in work.columns),
        None,
    )
    points: list[dict[str, Any]] = []
    for _, row in work.iterrows():
        entry: dict[str, Any] = {
            "date": row["_dt"].strftime("%Y-%m-%d"),
            "valorisation_eur": round(float(row["_val"]), 2),
        }
        if vers_col:
            v_num = _safe_float(row.get(vers_col))
            if v_num is not None:
                entry["versements_eur"] = round(v_num, 2)
        points.append(entry)
    return points


def _load_catalogue_index(path: Path = FONDS_CATALOGUE_FILE) -> dict[str, dict[str, str]]:
    idx: dict[str, dict[str, str]] = {}
    if not Path(path).is_file():
        return idx
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return idx
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            isin = str(item.get("Code ISIN") or item.get("isin") or "").strip().upper()
            nom = str(item.get("Nom") or item.get("nom") or "").strip()
            if isin:
                idx[isin] = {"nom": nom or isin, "isin": isin, "type": "OPC"}
    return idx


def _is_meaningful_fund_name(name: Any, isin: str) -> bool:
    """Retourne True si `name` est un vrai nom de fonds distinct du code ISIN."""
    clean_name = str(name or "").strip()
    if not clean_name:
        return False
    clean_isin = str(isin or "").strip().upper()
    if clean_isin and clean_name.casefold() == clean_isin.casefold():
        return False
    if clean_name.casefold() in _PLACEHOLDER_FUND_NAMES:
        return False
    return True


def _register_isin_name(registry: dict[str, str], isin: Any, name: Any) -> None:
    """Enregistre `ISIN -> Nom` si absent et si le nom est significatif."""
    isin_u = str(isin or "").strip().upper()
    if not isin_u or isin_u in registry:
        return
    if _is_meaningful_fund_name(name, isin_u):
        registry[isin_u] = str(name).strip()


def _build_isin_name_registry(
    *,
    lignes: list[dict[str, Any]] | None = None,
    df_allocations: pd.DataFrame | None = None,
    elig_data: dict[str, Any] | None = None,
    model_lists: list[dict[str, Any]] | None = None,
    catalogue_index: dict[str, dict[str, str]] | None = None,
) -> dict[str, str]:
    """Construit un registre `ISIN -> Nom lisible` selon un ordre de priorité déterministe."""
    registry: dict[str, str] = {}

    # 1. Lignes du contrat analysé
    for ln in lignes or []:
        if isinstance(ln, dict):
            _register_isin_name(registry, ln.get("isin"), ln.get("support") or ln.get("nom"))

    # 2. Catalogue local des fonds
    cat = catalogue_index if catalogue_index is not None else _load_catalogue_index()
    for isin_c, entry_c in cat.items():
        if isinstance(entry_c, dict):
            _register_isin_name(registry, isin_c, entry_c.get("nom"))

    # 3. Référentiel d'éligibilité des fonds par contrat
    if isinstance(elig_data, dict):
        fonds_elig = elig_data.get("fonds") or {}
        if isinstance(fonds_elig, dict):
            for isin_e, entry_e in fonds_elig.items():
                if isinstance(entry_e, dict):
                    _register_isin_name(registry, isin_e, entry_e.get("nom"))

    # 4. Portefeuille global (`df_allocations` tous contrats confondus)
    if (
        isinstance(df_allocations, pd.DataFrame)
        and not df_allocations.empty
        and "Code ISIN" in df_allocations.columns
        and "Support" in df_allocations.columns
    ):
        for isin_a, sup_a in zip(df_allocations["Code ISIN"], df_allocations["Support"]):
            if pd.isna(isin_a) or pd.isna(sup_a):
                continue
            _register_isin_name(registry, isin_a, sup_a)

    # 5. Listes de fonds types
    for ml in model_lists or []:
        if not isinstance(ml, dict):
            continue
        for f_item in ml.get("fonds") or []:
            if isinstance(f_item, dict):
                _register_isin_name(
                    registry,
                    f_item.get("Code ISIN") or f_item.get("isin"),
                    f_item.get("Nom") or f_item.get("nom") or f_item.get("support"),
                )

    return registry


def _enrich_markdown_with_fund_names(md_text: str, isin_names: dict[str, str]) -> str:
    """Remplace tout code ISIN isolé en Markdown par `Nom du fonds (ISIN)` sans doublon."""
    if not md_text or not isin_names:
        return str(md_text or "")

    out_lines: list[str] = []
    in_code_block = False
    for line in str(md_text).splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            out_lines.append(line)
            continue
        if in_code_block:
            out_lines.append(line)
            continue

        def _repl(match: re.Match[str], _line: str = line) -> str:
            isin = match.group(1)
            nom = isin_names.get(isin)
            if not nom or not _is_meaningful_fund_name(nom, isin):
                return match.group(0)
            before = _line[: match.start()]
            # Déjà entre parenthèses, ex. `(FR001400KAV4)` ou `(`FR001400KAV4`)`
            if re.search(r"\(\s*`?\s*$", before):
                return match.group(0)
            # Nom du fonds déjà présent sur la ligne avant l'ISIN (ex. tableau Markdown)
            norm_nom = _norm_text(nom)
            if norm_nom and norm_nom in _norm_text(before):
                return match.group(0)
            return f"{nom} ({isin})"

        out_lines.append(_ISIN_RE.sub(_repl, line))

    result = "\n".join(out_lines)
    if str(md_text).endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def _load_tri_safe(df_contrats: pd.DataFrame, contrat_num: str, demo_mode: bool) -> dict[str, Any] | None:
    try:
        from cli_suivi import _load_tri_for_contract

        return _load_tri_for_contract(df_contrats, contrat_num, demo_mode=demo_mode)
    except Exception:
        return None


def _status_label_from_elig(status: str | None) -> str:
    s = str(status or "").strip().lower()
    if s in {"ferme", "closed", "indisponible", "unavailable"}:
        return "ferme"
    if s in {"ouvert", "open", "disponible", "eligible"}:
        return "ouvert"
    return "non_verifie"


def _build_filtered_referentiel_cabinet(
    model_lists_raw: list[dict[str, Any]],
    *,
    contrat_nom: str,
    elig_data: dict[str, Any],
    isin_names: dict[str, str],
    operation: str = "arbitrage",
) -> dict[str, Any]:
    """Filtre et structure `referentiel_cabinet` pour l'opération et le contrat courants."""
    known_contracts = list((elig_data.get("contrats") or {}).keys())
    norm_cur = _norm_text(contrat_nom)
    cur_contract_tokens = {
        k: re.sub(r"[^a-z0-9]+", " ", _norm_text(k)).strip() for k in known_contracts
    }

    def _matched_contract(ml: dict[str, Any]) -> str | None:
        hay = re.sub(r"[^a-z0-9]+", " ", _norm_text(f"{ml.get('id', '')} {ml.get('nom', '')}")).strip()
        for label, nk in sorted(cur_contract_tokens.items(), key=lambda kv: len(kv[1]), reverse=True):
            if nk and nk in hay:
                return label
        return None

    norm_cur_key = re.sub(r"[^a-z0-9]+", " ", norm_cur).strip()
    dedicated_families: set[str] = set()
    for ml in model_lists_raw:
        mc = _matched_contract(ml)
        if mc and re.sub(r"[^a-z0-9]+", " ", _norm_text(mc)).strip() == norm_cur_key:
            parts = str(ml.get("id") or "").split("_")
            if len(parts) >= 2:
                dedicated_families.add("_".join(parts[:2]))

    listes_out: list[dict[str, Any]] = []
    synthese_classes_modeles: dict[str, dict[str, float]] = {}

    for ml in model_lists_raw:
        ops = list(ml.get("operations") or [])
        if operation and ops and operation not in ops:
            continue
        mc = _matched_contract(ml)
        if mc is not None and re.sub(r"[^a-z0-9]+", " ", _norm_text(mc)).strip() != norm_cur_key:
            continue
        ml_id = str(ml.get("id") or "")
        parts = ml_id.split("_")
        fam = "_".join(parts[:2]) if len(parts) >= 2 else ""
        # Exclure la liste générique si une variante dédiée au contrat courant existe
        if mc is None and fam in dedicated_families:
            continue

        fonds_raw = list(ml.get("fonds") or [])
        weights_raw: list[float] = []
        for fi in fonds_raw:
            pr = fi.get("Poids (%)") if fi.get("Poids (%)") is not None else fi.get("pourcentage")
            pv = _safe_float(pr)
            if pv is not None:
                weights_raw.append(pv)
        is_equiponderated_catalog = (
            len(fonds_raw) >= 15
            and len(weights_raw) >= len(fonds_raw) * 0.8
            and (max(weights_raw) - min(weights_raw)) <= 0.25
        )
        role = "univers_supports_contrat" if is_equiponderated_catalog else "allocation_modele"

        fonds_ok: list[dict[str, Any]] = []
        nb_exclus = 0
        class_totals: dict[str, float] = {}
        for f_item in fonds_raw:
            isin_f = str(f_item.get("Code ISIN") or f_item.get("isin") or "").strip().upper()
            if not isin_f:
                continue
            nom_f = str(f_item.get("Nom") or f_item.get("nom") or "").strip()
            if not _is_meaningful_fund_name(nom_f, isin_f):
                nom_f = isin_names.get(isin_f, isin_f)
            classe_f = str(f_item.get("Type") or f_item.get("type") or "Autre").strip()
            pct_raw = f_item.get("Poids (%)") if f_item.get("Poids (%)") is not None else f_item.get("pourcentage")
            pct_f = _safe_float(pct_raw)
            elig_raw = get_fund_contract_status(isin_f, contrat_nom, eligibility_data=elig_data)
            statut_f = _status_label_from_elig(elig_raw)
            if statut_f == "ferme":
                nb_exclus += 1
                continue
            entry: dict[str, Any] = {
                "isin": isin_f,
                "nom": nom_f,
                "classe": classe_f,
                "statut_eligibilite": statut_f,
            }
            if role == "allocation_modele":
                entry["poids_cible_pct"] = round(pct_f, 2) if pct_f is not None else None
                if pct_f is not None:
                    class_totals[classe_f] = round(class_totals.get(classe_f, 0.0) + pct_f, 2)
            fonds_ok.append(entry)

        if fonds_ok:
            item_out: dict[str, Any] = {
                "id": ml_id,
                "nom": str(ml.get("nom") or ""),
                "role": role,
                "description": str(ml.get("description") or "").strip(),
                "operations": ops,
                "fonds": fonds_ok,
                "nb_exclus_bloques": nb_exclus,
            }
            listes_out.append(item_out)
            if role == "allocation_modele" and class_totals:
                synthese_classes_modeles[item_out["nom"]] = class_totals

    listes_out.sort(key=lambda x: (0 if x["role"] == "allocation_modele" else 1, x["nom"].lower()))
    return {
        "contrat_filtre": contrat_nom,
        "nb_listes_compatibles": len(listes_out),
        "synthese_classes_modeles": synthese_classes_modeles,
        "listes_types": listes_out,
    }


def build_contract_360_dossier(
    *,
    client: str | None = None,
    contrat: str | None = None,
    demo_mode: bool = False,
    anonymize: bool = True,
    include_model_lists: bool = True,
    operation: str = "arbitrage",
    gateway: Any | None = None,
) -> dict[str, Any]:
    """Assemble un dossier 360° compact (évolution, allocation, SRI, listes types éligibles)."""
    gw = gateway
    if anonymize and gw is None:
        from hybrid_privacy_gateway import HybridPrivacyGateway

        gw = HybridPrivacyGateway(demo_mode=demo_mode)

    resolved_client = client
    resolved_contrat = contrat
    if gw is not None:
        if resolved_client:
            resolved_client = gw.vault.resolve_client_input(resolved_client)
        if resolved_contrat:
            resolved_contrat = gw.vault.resolve_contract_input(resolved_contrat)

    dataset = load_suivi_dataset(demo_mode=demo_mode, include_history=not demo_mode)
    selection = resolve_contract_selection(dataset, client=resolved_client, contrat=resolved_contrat)
    df_contrats = dataset["df_contrats"]
    df_sel = selection["df_contrat_selected"]
    df_alloc_cli = selection["df_allocations_client"]
    df_hist_ctr = selection.get("df_hist_ctr")
    contrat_num = str(selection["contrat_num"])
    contrat_nom = str(selection["contrat_label"] or "")
    real_client_name = str(selection["client_name"] or "")

    tri_analysis = _load_tri_safe(df_contrats, contrat_num, demo_mode=demo_mode)
    suravenir_details = None if demo_mode else get_suravenir_details_for_contract(contrat_num)
    source_context = resolve_payment_source(
        df_sel,
        tri_analysis,
        "Auto",
        suravenir_details=suravenir_details,
    )
    kpis_fmt = build_kpi_overrides(df_sel, source_context, suravenir_details=suravenir_details)
    adj = extract_suravenir_adjustments(suravenir_details)

    row_sel = df_sel.iloc[0] if not df_sel.empty else pd.Series(dtype=object)
    val_brute = float(kpis_fmt.get("valorisation_brute") or row_sel.get("Valorisation", 0.0) or 0.0)
    val_ajustee = float(kpis_fmt.get("valorisation_ajustee") or (val_brute + float(adj.get("net_adjustment") or 0.0)))
    gross_used = float(source_context.get("gross_used") or 0.0)
    net_used = float(source_context.get("net_used") or 0.0)
    fees_total = _safe_float(source_context.get("fees_total"))
    fees_rate = _safe_float(source_context.get("fees_rate"))
    tri_net = _safe_float(source_context.get("tri_net"))
    tri_brut = _safe_float(source_context.get("tri_brut"))

    d_ouv_raw = row_sel.get("Ouverture") if "Ouverture" in row_sel else None
    d_val_raw = row_sel.get("Date de valorisation") if "Date de valorisation" in row_sel else None
    d_ouv = pd.to_datetime(d_ouv_raw, errors="coerce")
    d_val = pd.to_datetime(d_val_raw, errors="coerce")
    tra_pct = None
    if val_ajustee > 0 and net_used > 0 and pd.notna(d_ouv) and pd.notna(d_val) and d_val > d_ouv:
        years = (d_val - d_ouv).days / 365.25
        if years > 0:
            tra_pct = round(((val_ajustee / net_used) ** (1.0 / years) - 1.0) * 100.0, 2)

    df_lines, _, _, meta_lines = prepare_portfolio_lines_table(
        df_alloc_cli,
        suravenir_details=suravenir_details,
    )
    elig_data = load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)

    total_enc = float(meta_lines.get("total_encours") or 0.0)
    repartition_classes: list[dict[str, Any]] = []
    lignes: list[dict[str, Any]] = []
    supports_fermes: list[str] = []
    poids_fonds_euros = 0.0
    max_weight = 0.0

    if not df_lines.empty:
        grp = (
            df_lines.groupby("Type (simplifié)", as_index=False)["Encours (€)"]
            .agg(["sum", "count"])
            .reset_index()
            .sort_values("sum", ascending=False)
        )
        for _, r in grp.iterrows():
            enc_c = float(r["sum"])
            pct_c = round((enc_c / total_enc * 100.0) if total_enc > 0 else 0.0, 2)
            repartition_classes.append(
                {
                    "classe": str(r["Type (simplifié)"]),
                    "encours_eur": round(enc_c, 2),
                    "poids_pct": pct_c,
                    "nb_supports": int(r["count"]),
                }
            )

        for _, r in df_lines.sort_values("Encours (€)", ascending=False).iterrows():
            sup_name = str(r.get("Support") or "").strip()
            isin = str(r.get("Code ISIN") or "").strip().upper()
            classe = str(r.get("Type (simplifié)") or r.get("Type") or "Autre").strip()
            enc = round(float(r.get("Encours (€)") or 0.0), 2)
            poids = round((enc / total_enc * 100.0) if total_enc > 0 else 0.0, 2)
            evol_num = _safe_float(r.get("Évolution (%)"))
            if poids > max_weight:
                max_weight = poids
            if is_euro_fund_row(classe, sup_name, isin):
                poids_fonds_euros += poids
            elig_raw = get_fund_contract_status(isin, contrat_nom, eligibility_data=elig_data) if isin else None
            statut_elig = _status_label_from_elig(elig_raw)
            if statut_elig == "ferme":
                supports_fermes.append(f"{sup_name} ({isin})" if isin else sup_name)
            lignes.append(
                {
                    "support": sup_name,
                    "isin": isin,
                    "classe": classe,
                    "encours_eur": enc,
                    "poids_pct": poids,
                    "evolution_pct": round(evol_num, 2) if evol_num is not None else None,
                    "statut_eligibilite": statut_elig,
                }
            )

    model_lists_raw = load_model_lists() if include_model_lists else []
    catalogue_idx = _load_catalogue_index()
    isin_names = _build_isin_name_registry(
        lignes=lignes,
        df_allocations=dataset.get("df_allocations"),
        elig_data=elig_data,
        model_lists=model_lists_raw,
        catalogue_index=catalogue_idx,
    )

    # Mettre à niveau tout nom de ligne réduit à un code ISIN nu
    rebuilt_fermes: list[str] = []
    for ln in lignes:
        isin_ln = str(ln.get("isin") or "").strip().upper()
        if isin_ln and not _is_meaningful_fund_name(ln.get("support"), isin_ln):
            if isin_ln in isin_names:
                ln["support"] = isin_names[isin_ln]
        if ln.get("statut_eligibilite") == "ferme":
            sup_ln = str(ln.get("support") or "").strip()
            rebuilt_fermes.append(f"{sup_ln} ({isin_ln})" if isin_ln else sup_ln)
    supports_fermes = rebuilt_fermes

    referentiel_cabinet: dict[str, Any] | None = None
    if include_model_lists:
        referentiel_cabinet = _build_filtered_referentiel_cabinet(
            model_lists_raw,
            contrat_nom=contrat_nom,
            elig_data=elig_data,
            isin_names=isin_names,
            operation=operation,
        )

    dossier: dict[str, Any] = {
        "contrat": {
            "client_name": real_client_name,
            "contrat_num": contrat_num,
            "enveloppe": str(selection["enveloppe"] or ""),
            "contrat": contrat_nom,
            "partenaire": str(selection["partenaire"] or ""),
            "date_ouverture": d_ouv.strftime("%Y-%m-%d") if pd.notna(d_ouv) else None,
            "date_valorisation": d_val.strftime("%Y-%m-%d") if pd.notna(d_val) else None,
        },
        "evolution_performance": {
            "source_effective": source_context.get("source_effective"),
            "valorisation_brute_eur": round(val_brute, 2),
            "valorisation_ajustee_eur": round(val_ajustee, 2),
            "versements_bruts_eur": round(gross_used, 2),
            "versements_nets_eur": round(net_used, 2),
            "frais_entree_eur": round(fees_total, 2) if fees_total is not None else None,
            "taux_frais_estime_pct": round(fees_rate * 100.0, 2) if fees_rate is not None else None,
            "plus_value_vs_brut_eur": round(val_ajustee - gross_used, 2) if gross_used > 0 else None,
            "var_vs_brut_pct": round((val_ajustee - gross_used) / gross_used * 100.0, 2) if gross_used > 0 else None,
            "plus_value_vs_net_eur": round(val_ajustee - net_used, 2) if net_used > 0 else None,
            "var_vs_net_pct": round((val_ajustee - net_used) / net_used * 100.0, 2) if net_used > 0 else None,
            "tra_pct": tra_pct,
            "tri_net_pct": round(tri_net * 100.0, 2) if tri_net is not None else None,
            "tri_brut_pct": round(tri_brut * 100.0, 2) if tri_brut is not None else None,
            "interets_fonds_euros_eur": round(float(adj.get("interets_fonds_euros") or 0.0), 2)
            if adj.get("has_suravenir_details")
            else None,
            "frais_gestion_uc_eur": round(float(adj.get("frais_gestion_uc") or 0.0), 2)
            if adj.get("has_suravenir_details")
            else None,
            "historique_valorisation": _extract_history_milestones(df_hist_ctr, max_points=12),
        },
        "allocation_actuelle": {
            "encours_total_eur": round(total_enc, 2),
            "plus_value_latente_pct": round(float(meta_lines.get("total_pct") or 0.0), 2),
            "sri_moyen": _compute_sri_weighted(df_alloc_cli),
            "repartition_classes": repartition_classes,
            "lignes": lignes,
            "indicateurs_risque": {
                "nb_supports": len(lignes),
                "poids_fonds_euros_pct": round(poids_fonds_euros, 2),
                "concentration_max_pct": round(max_weight, 2),
                "supports_fermes": supports_fermes,
            },
        },
    }
    if include_model_lists and referentiel_cabinet is not None:
        dossier["referentiel_cabinet"] = referentiel_cabinet

    if anonymize and gw is not None:
        dossier_out = gw.vault.anonymize_payload(dossier)
        # Défense en profondeur : repasser la représentation JSON pour attraper NIR/emails résiduels
        masked_json, _ = gw.pseudonymize_text(json.dumps(dossier_out, ensure_ascii=False))
        dossier_out = json.loads(masked_json)
    else:
        dossier_out = dossier

    return {
        "dossier": dossier_out,
        "anonymized": bool(anonymize),
        "meta": {
            "real_client_name": real_client_name,
            "real_contrat_num": contrat_num,
            "contrat_nom": contrat_nom,
            "enveloppe": str(selection["enveloppe"] or ""),
            "partenaire": str(selection["partenaire"] or ""),
            "isin_names": isin_names,
        },
    }


def _extract_arbitrage_json_block(text: str) -> tuple[dict[str, Any] | None, str]:
    """Extrait le bloc JSON structuré d'arbitrage et retourne `(obj, texte_sans_bloc)`."""
    raw = str(text or "")
    match = _JSON_ARB_BLOCK_RE.search(raw)
    if match:
        try:
            obj = json.loads(match.group(1))
            if isinstance(obj, dict):
                cleaned = (raw[: match.start()] + raw[match.end() :]).strip()
                return obj, cleaned
        except json.JSONDecodeError:
            pass

    for m in _JSON_FALLBACK_BLOCK_RE.finditer(raw):
        try:
            obj = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and ("desinvestissements" in obj or "reinvestissements" in obj):
            cleaned = (raw[: m.start()] + raw[m.end() :]).strip()
            return obj, cleaned
    return None, raw.strip()


def parse_and_validate_arbitrage_proposal(
    reply_text: str,
    dossier: dict[str, Any],
    *,
    contrat_nom: str = "",
    isin_names: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Valide localement la proposition d'arbitrage émise par Gemini (ISIN réels, fermetures, 100 %)."""
    raw_obj, _ = _extract_arbitrage_json_block(reply_text)
    if not isinstance(raw_obj, dict):
        return None

    alloc_lines = (dossier.get("allocation_actuelle") or {}).get("lignes") or []
    model_lists_dossier = (dossier.get("referentiel_cabinet") or {}).get("listes_types") or []
    elig_data = load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)
    catalogue_idx = _load_catalogue_index()

    resolved_names: dict[str, str] = {}
    for k_isin, v_nom in (isin_names or {}).items():
        _register_isin_name(resolved_names, k_isin, v_nom)
    for k_isin, v_nom in _build_isin_name_registry(
        lignes=alloc_lines,
        elig_data=elig_data,
        model_lists=model_lists_dossier,
        catalogue_index=catalogue_idx,
    ).items():
        _register_isin_name(resolved_names, k_isin, v_nom)

    held_by_isin: dict[str, dict[str, Any]] = {}
    held_by_name: dict[str, dict[str, Any]] = {}
    for ln in alloc_lines:
        isin = str(ln.get("isin") or "").strip().upper()
        nom = str(ln.get("support") or "").strip()
        if isin:
            held_by_isin[isin] = ln
        if nom:
            held_by_name[_norm_text(nom)] = ln

    # Référentiel autorisé pour le réinvestissement : supports contrat + listes types + catalogue
    allowed_funds: dict[str, dict[str, str]] = {}

    def _upsert_allowed(isin_val: str, nom_val: str, type_val: str) -> None:
        isin_u = str(isin_val or "").strip().upper()
        if not isin_u:
            return
        best_nom = resolved_names.get(isin_u) or (nom_val if _is_meaningful_fund_name(nom_val, isin_u) else isin_u)
        if isin_u not in allowed_funds:
            allowed_funds[isin_u] = {
                "nom": best_nom,
                "isin": isin_u,
                "type": str(type_val or "OPC").strip(),
            }
        elif not _is_meaningful_fund_name(allowed_funds[isin_u].get("nom"), isin_u) and _is_meaningful_fund_name(best_nom, isin_u):
            allowed_funds[isin_u]["nom"] = best_nom

    for ln in alloc_lines:
        _upsert_allowed(
            str(ln.get("isin") or ""),
            str(ln.get("support") or ""),
            str(ln.get("classe") or "OPC"),
        )
    for ml in model_lists_dossier:
        for f_item in ml.get("fonds") or []:
            _upsert_allowed(
                str(f_item.get("Code ISIN") or f_item.get("isin") or ""),
                str(f_item.get("Nom") or f_item.get("nom") or ""),
                str(f_item.get("Type") or f_item.get("type") or "OPC"),
            )
    for isin_c, cat_entry in catalogue_idx.items():
        _upsert_allowed(
            isin_c,
            str(cat_entry.get("nom") or ""),
            str(cat_entry.get("type") or "OPC"),
        )

    warnings: list[str] = []

    desinvest_valid: list[dict[str, Any]] = []
    seen_des: set[str] = set()
    for item in raw_obj.get("desinvestissements") or []:
        if not isinstance(item, dict):
            continue
        isin_in = str(item.get("isin") or "").strip().upper()
        nom_in = str(item.get("nom") or item.get("support") or "").strip()
        pct_in = _safe_float(item.get("pourcentage") or item.get("pct"))
        if pct_in is None or pct_in <= 0:
            continue
        pct_clamped = round(min(100.0, pct_in), 2)

        matched = held_by_isin.get(isin_in) if isin_in else None
        if matched is None and nom_in:
            matched = held_by_name.get(_norm_text(nom_in))
        if matched is None:
            warnings.append(f"Désinvestissement ignoré (support absent du contrat) : {nom_in or isin_in}.")
            continue
        key_id = str(matched.get("isin") or _norm_text(matched.get("support")))
        if key_id in seen_des:
            continue
        seen_des.add(key_id)
        isin_out = str(matched.get("isin") or "").strip().upper()
        nom_out = str(matched.get("support") or "").strip()
        if not _is_meaningful_fund_name(nom_out, isin_out):
            if isin_out in resolved_names:
                nom_out = resolved_names[isin_out]
            elif _is_meaningful_fund_name(nom_in, isin_out):
                nom_out = nom_in
            else:
                nom_out = nom_out or nom_in or isin_out
        desinvest_valid.append(
            {
                "isin": isin_out,
                "nom": nom_out,
                "type": str(matched.get("classe") or "OPC").strip(),
                "pourcentage": pct_clamped,
                "encours_eur": round(float(matched.get("encours_eur") or 0.0), 2),
                "justification": str(item.get("justification") or "").strip(),
            }
        )

    reinvest_valid: list[dict[str, Any]] = []
    seen_reinv: set[str] = set()
    for item in raw_obj.get("reinvestissements") or []:
        if not isinstance(item, dict):
            continue
        isin_in = str(item.get("isin") or "").strip().upper()
        nom_in = str(item.get("nom") or item.get("support") or "").strip()
        pct_in = _safe_float(item.get("pourcentage") or item.get("pct"))
        if pct_in is None or pct_in <= 0:
            continue
        if not isin_in or isin_in not in allowed_funds:
            warnings.append(f"Réinvestissement ignoré (ISIN inconnu du référentiel) : {nom_in or isin_in}.")
            continue
        if isin_in in seen_reinv:
            continue
        if contrat_nom:
            raw_elig = get_fund_contract_status(isin_in, contrat_nom, eligibility_data=elig_data)
            if raw_elig and is_blocked_status_label(raw_elig):
                warnings.append(
                    f"Réinvestissement exclu (support fermé/indisponible sur {contrat_nom}) : "
                    f"{allowed_funds[isin_in]['nom']} ({isin_in})."
                )
                continue
        seen_reinv.add(isin_in)
        meta_f = allowed_funds[isin_in]
        nom_final = str(meta_f.get("nom") or "").strip()
        if not _is_meaningful_fund_name(nom_final, isin_in):
            if isin_in in resolved_names:
                nom_final = resolved_names[isin_in]
            elif _is_meaningful_fund_name(nom_in, isin_in):
                nom_final = nom_in
            else:
                nom_final = isin_in
        reinvest_valid.append(
            {
                "isin": isin_in,
                "nom": nom_final,
                "type": meta_f.get("type") or "OPC",
                "pourcentage": round(pct_in, 2),
                "justification": str(item.get("justification") or "").strip(),
            }
        )

    if reinvest_valid:
        raw_sum = sum(r["pourcentage"] for r in reinvest_valid)
        norm_weights = normalize_weights_to_100([r["pourcentage"] for r in reinvest_valid])
        if abs(raw_sum - 100.0) > 0.05:
            warnings.append(
                f"Les poids de réinvestissement ({raw_sum:.2f} %) ont été renormalisés automatiquement à 100,00 %."
            )
        for r, nw in zip(reinvest_valid, norm_weights):
            r["pourcentage"] = nw

    if not desinvest_valid and not reinvest_valid:
        return None

    return {
        "profil_cible": str(raw_obj.get("profil_cible") or "").strip(),
        "synthese_arbitrage": str(raw_obj.get("synthese_arbitrage") or "").strip(),
        "desinvestissements": desinvest_valid,
        "reinvestissements": reinvest_valid,
        "warnings": warnings,
    }


def _resolve_agy_binary() -> str | None:
    """Retourne le chemin exécutable de la CLI Antigravity (`agy`), ou None si absente."""
    found = shutil.which("agy")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "agy"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def _clean_agy_env() -> dict[str, str]:
    """Retire les variables `ANTIGRAVITY_*` pour isoler totalement le processus `agy`."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("ANTIGRAVITY_")}


def _parse_json_from_cli_stdout(raw_stdout: str) -> dict[str, Any] | None:
    txt = str(raw_stdout or "").strip()
    if not txt:
        return None
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    for line in reversed(txt.splitlines()):
        cand = line.strip()
        if not cand.startswith("{"):
            continue
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def check_antigravity_cli_health(timeout: int = 20) -> dict[str, Any]:
    """Vérifie la disponibilité d'`agy` et liste les modèles accessibles dans un dossier temporaire vide."""
    agy_bin = _resolve_agy_binary()
    if not agy_bin:
        return {
            "ok": False,
            "binary": None,
            "models": [],
            "labels": {},
            "recommended": None,
            "error": "Binaire `agy` introuvable dans le PATH ou ~/.local/bin/agy.",
        }

    try:
        with tempfile.TemporaryDirectory(prefix="suivi_agy_models_") as tmp_dir:
            proc = subprocess.run(
                [agy_bin, "models"],
                cwd=tmp_dir,
                env=_clean_agy_env(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=int(timeout),
            )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "binary": agy_bin,
            "models": [],
            "labels": {},
            "recommended": None,
            "error": "Délai dépassé lors de l'appel à `agy models`.",
        }
    except OSError as exc:
        return {
            "ok": False,
            "binary": agy_bin,
            "models": [],
            "labels": {},
            "recommended": None,
            "error": f"Impossible d'exécuter `agy` : {exc}",
        }

    cleaned = _ANSI_ESCAPE_RE.sub("", str(proc.stdout or ""))
    models: list[str] = []
    labels: dict[str, str] = {}
    seen: set[str] = set()
    for part in re.split(r"[\r\n]+", cleaned):
        line = part.strip()
        if not line:
            continue
        m = _AGY_MODEL_LINE_RE.match(line)
        if not m:
            continue
        mid = m.group(1).strip()
        lbl = m.group(2).strip()
        if mid and mid not in seen:
            seen.add(mid)
            models.append(mid)
            labels[mid] = lbl

    if not models:
        err_detail = _ANSI_ESCAPE_RE.sub("", str(proc.stderr or "")).strip()
        if not err_detail:
            err_detail = f"Aucun modèle retourné par `agy models` (code {proc.returncode})."
        return {
            "ok": False,
            "binary": agy_bin,
            "models": [],
            "labels": {},
            "recommended": None,
            "error": err_detail,
        }

    recommended = next((m for m in _RECOMMENDED_AGY_MODELS if m in models), models[0])
    return {
        "ok": True,
        "binary": agy_bin,
        "models": models,
        "labels": labels,
        "recommended": recommended,
        "error": "",
    }


def _call_antigravity_cli(
    model: str,
    system_prompt: str,
    user_prompt: str,
    *,
    timeout: int = 180,
) -> dict[str, Any]:
    """Appelle `agy --print=...` en un seul tour dans un répertoire de travail temporaire vide et sandboxé."""
    agy_bin = _resolve_agy_binary()
    if not agy_bin:
        raise RuntimeError(
            "Binaire `agy` introuvable. Installez ou configurez Antigravity CLI puis lancez `agy` pour vous connecter."
        )

    combined_prompt = (
        "N'utilise AUCUN outil (ni lecture de fichiers, ni terminal, ni recherche web) : "
        "réponds directement en un seul tour uniquement à partir des consignes et du JSON anonymisé ci-dessous.\n\n"
        + str(system_prompt or "").strip()
        + "\n\n---\n\n"
        + str(user_prompt or "").strip()
    )

    try:
        with tempfile.TemporaryDirectory(prefix="suivi_agy_rgpd_") as tmp_dir:
            cmd = [
                agy_bin,
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--sandbox",
                "--print-timeout",
                f"{int(timeout)}s",
            ]
            if model and str(model).strip():
                cmd.extend(["--model", str(model).strip()])
            cmd.append(f"--print={combined_prompt}")
            proc = subprocess.run(
                cmd,
                cwd=tmp_dir,
                env=_clean_agy_env(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=int(timeout) + 15,
            )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Délai dépassé ({timeout} s) lors de l'appel à Antigravity CLI (`agy`).") from exc

    data = _parse_json_from_cli_stdout(proc.stdout)
    if proc.returncode != 0 or not isinstance(data, dict) or data.get("status") != "SUCCESS":
        err_msg = ""
        if isinstance(data, dict):
            err_msg = str(data.get("error") or "").strip()
        if not err_msg:
            err_msg = _ANSI_ESCAPE_RE.sub("", str(proc.stderr or proc.stdout or "")).strip()
        if not err_msg:
            err_msg = f"code retour {proc.returncode}"
        raise RuntimeError(
            f"Échec d'Antigravity CLI (`agy`) : {err_msg}. "
            "Vérifiez que `agy` est bien authentifié (lancez `agy` une fois dans un terminal si besoin)."
        )

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return {
        "content": str(data.get("response") or ""),
        "metrics": {
            "duration_seconds": data.get("duration_seconds"),
            "prompt_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "thinking_tokens": usage.get("thinking_tokens"),
        },
    }


def request_gemini_contract_analysis(
    dossier_result: dict[str, Any],
    *,
    mode: str = "analyse_et_arbitrage",
    profil_cible: str = "Équilibré",
    consigne: str = "",
    model: str = "gemini-2.5-flash",
    api_key: str | None = None,
    gateway: Any | None = None,
    engine: str = "gemini_api",
) -> dict[str, Any]:
    """Envoie le dossier 360° STRICTEMENT anonymisé à l'API Gemini ou Antigravity CLI (`agy`) et valide la proposition."""
    from hybrid_privacy_gateway import HybridPrivacyGateway

    engine_key = str(engine or "gemini_api").strip().lower()
    if engine_key not in {"gemini_api", "antigravity_cli"}:
        raise ValueError(f"Moteur IA inconnu : '{engine}'. Valeurs attendues : 'gemini_api' ou 'antigravity_cli'.")

    meta = dict(dossier_result.get("meta") or {})
    contrat_nom = str(meta.get("contrat_nom") or "")
    gw = gateway
    if gw is None:
        gw = HybridPrivacyGateway(demo_mode=False)

    raw_dossier = dossier_result.get("dossier") or {}
    if dossier_result.get("anonymized"):
        anon_dossier = raw_dossier
    else:
        anon_dossier = gw.vault.anonymize_payload(raw_dossier)

    # Défense en profondeur sur la chaîne JSON transmise
    dossier_json_str, _ = gw.pseudonymize_text(json.dumps(anon_dossier, ensure_ascii=False, indent=2))
    anon_dossier_checked = json.loads(dossier_json_str)

    resolved_key = ""
    if engine_key == "gemini_api":
        resolved_key = (api_key or "").strip()
        if not resolved_key:
            from gemini_secret import load_gemini_api_key

            resolved_key = str(load_gemini_api_key() or "").strip()
        if not resolved_key:
            raise ValueError(
                "Aucune clé API Gemini enregistrée dans le coffre chiffré local. "
                "Configurez-la dans Assistant IA → ⚙️ Paramètres → Moteur."
            )

    safe_consigne = ""
    if consigne and consigne.strip():
        safe_consigne, _ = gw.pseudonymize_text(consigne.strip())

    system_prompt = (
        "Tu es un ingénieur patrimonial CGP senior en France. "
        "Les données clients sont pseudonymisées (CLIENT_NNN, CTR_NNN) : réutilise exactement ces codes "
        "sans jamais demander ni deviner de données personnelles.\n"
        "Règles strictes :\n"
        "1. Zéro invention : utilise exclusivement les chiffres, performances, classes et ISIN présents dans le JSON fourni.\n"
        "2. Référentiel cabinet prioritaire :\n"
        "   - Compare `allocation_actuelle.repartition_classes` à `referentiel_cabinet.synthese_classes_modeles` "
        "(listes `role == 'allocation_modele'`) et chiffre les écarts en points de %.\n"
        "   - Pour tout réinvestissement, puise d'abord dans `role == 'allocation_modele'` (ex. XPRO 2026), "
        "puis dans `role == 'univers_supports_contrat'` (sélection Roadshow du contrat) pour compléter les poches "
        "absentes du modèle (ex. Actions en profil Dynamique). N'utilise jamais un support `statut_eligibilite == 'ferme'`.\n"
        "3. Arbitrage ciblé et réaliste : privilégie un rééquilibrage mesuré (supports fermés, en forte baisse ou redondants "
        "à alléger) plutôt qu'une liquidation totale des lignes gagnantes — sauf si la consigne le demande explicitement.\n"
        "4. Format des fonds : cite systématiquement chaque fonds par son nom complet suivi de son ISIN entre parenthèses "
        "(`Nom complet (ISIN)`), y compris dans le champ `nom` de `json_arbitrage`.\n"
        "5. Contrôle mathématique : chaque `pourcentage` de désinvestissement est entre 1 et 100 (% de la ligne vendue) "
        "et la somme exacte des `pourcentage` de `reinvestissements` vaut 100."
        + (
            f"\n6. CONTRAINTE IMPÉRATIVE DU CONSEILLER (PRIORITÉ ABSOLUE SUR TOUTE AUTRE RÈGLE) : « {safe_consigne} ». "
            "Respecte-la strictement dans le texte ET dans `json_arbitrage`. "
            "Aucune ligne de `desinvestissements` ou de `reinvestissements` ne doit la contredire — même pour un support en forte moins-value, "
            "en surpondération ou hors modèle."
            if safe_consigne
            else ""
        )
    )

    arbitrage_instruction = ""
    if mode == "analyse_et_arbitrage":
        check_c = (
            f"(c) 0 violation de la consigne « {safe_consigne} ».\n"
            if safe_consigne
            else "(c) cohérence avec le profil cible et l'équilibre du contrat.\n"
        )
        arbitrage_instruction = (
            f"\n3. **Proposition d'arbitrage ciblée & alignée sur le Référentiel Cabinet (profil cible : {profil_cible})** :\n"
            "   - Désinvestissements ciblés et motivés (% exact de chaque ligne vendue ; indique l'ordre de grandeur réinvesti).\n"
            "   - Réinvestissements issus en priorité des listes `allocation_modele` puis `univers_supports_contrat` (précise la liste cabinet source pour chaque support).\n"
            "   - Auto-vérification avant le JSON : (a) zéro ISIN fermé ou inventé, (b) somme des réinvestissements = 100 %, "
            + check_c
            + "   - Termine par un unique bloc exactement au format :\n"
            "```json_arbitrage\n"
            "{\n"
            f'  "profil_cible": "{profil_cible}",\n'
            '  "synthese_arbitrage": "Résumé en 1 phrase citant la référence cabinet utilisée",\n'
            '  "desinvestissements": [{"isin": "...", "nom": "Nom complet", "pourcentage": 50, "justification": "..."}],\n'
            '  "reinvestissements": [{"isin": "...", "nom": "Nom complet", "pourcentage": 50, "source_referentiel": "Nom de la liste", "justification": "..."}]\n'
            "}\n"
            "```\n"
        )

    _json_placeholder = "[... JSON anonymisé affiché dans le volet dédié ci-dessous ...]"
    _user_prompt_body_prefix = (
        f"Analyse ce dossier contrat Assurance-Vie / PER anonymisé (profil cible : **{profil_cible}**) en suivant exactement ce plan :\n"
        "1. **Évolution & performance** : valorisation brute/ajustée, versements bruts/nets, frais d'entrée, plus-values, TRA, TRI net/brut, dynamique des jalons historiques.\n"
        "2. **Diagnostic d'allocation & écart vs Référentiel Cabinet** : tableau comparant les classes actuelles à `referentiel_cabinet.synthese_classes_modeles` (écarts en pts), poids fonds €, SRI moyen, concentration, supports en baisse ou fermés.\n"
        + arbitrage_instruction
        + (f"\nConsigne spécifique du conseiller : {safe_consigne}\n" if safe_consigne else "")
    )
    _user_prompt_reminder = (
        f"\n\nCHECKLIST FINALE OBLIGATOIRE avant d'écrire `json_arbitrage` :\n"
        f"- Consigne conseiller PRIORITAIRE : « {safe_consigne} »\n"
        "- Vérifie la `classe` de CHAQUE ligne dans `desinvestissements` et `reinvestissements` : "
        "si la consigne interdit de sortir d'une classe, cette classe doit avoir **0 ligne** dans `desinvestissements`.\n"
        "- Préfère ne rien vendre de la classe protégée et alléger d'autres supports si nécessaire."
        if safe_consigne
        else "\n\nCHECKLIST FINALE : rééquilibrage ciblé, réinvestissements issus de `referentiel_cabinet`, nom complet + ISIN exact, somme = 100 %."
    )
    user_prompt = (
        _user_prompt_body_prefix
        + f"\nDonnées JSON anonymisées :\n```json\n{dossier_json_str}\n```"
        + _user_prompt_reminder
    )
    user_prompt_preview = (
        _user_prompt_body_prefix
        + f"\nDonnées JSON anonymisées :\n```json\n{_json_placeholder}\n```"
        + _user_prompt_reminder
    )

    if engine_key == "antigravity_cli":
        reply = _call_antigravity_cli(model, system_prompt, user_prompt)
    else:
        from local_llm_client import GEMINI_API_BASE_URL, _chat_gemini_hybrid

        reply = _chat_gemini_hybrid(
            GEMINI_API_BASE_URL,
            resolved_key,
            model,
            system_prompt,
            [{"role": "user", "parts": [{"text": user_prompt}]}],
            [],
            temperature=0.2,
            max_tokens=4096,
            stream=False,
        )
    isin_names: dict[str, str] = {}
    for k_isin, v_nom in (meta.get("isin_names") or {}).items():
        _register_isin_name(isin_names, k_isin, v_nom)
    for k_isin, v_nom in _build_isin_name_registry(
        lignes=(anon_dossier_checked.get("allocation_actuelle") or {}).get("lignes") or [],
        model_lists=(anon_dossier_checked.get("referentiel_cabinet") or {}).get("listes_types") or [],
    ).items():
        _register_isin_name(isin_names, k_isin, v_nom)

    raw_reply = str(reply.get("content") or "").strip()
    proposal = (
        parse_and_validate_arbitrage_proposal(
            raw_reply,
            anon_dossier_checked,
            contrat_nom=contrat_nom,
            isin_names=isin_names,
        )
        if mode == "analyse_et_arbitrage"
        else None
    )
    _, clean_md = _extract_arbitrage_json_block(raw_reply)
    display_md = gw.deanonymize_text(clean_md)
    display_md = _enrich_markdown_with_fund_names(display_md, isin_names)

    return {
        "markdown": display_md,
        "proposal": proposal,
        "anonymized_dossier": anon_dossier_checked,
        "consigne": safe_consigne,
        "system_prompt": system_prompt,
        "user_prompt_preview": user_prompt_preview,
        "engine": engine_key,
        "model": model,
        "metrics": reply.get("metrics") or {},
    }


def apply_proposal_to_arbitrage_state(
    ss: Any,
    contract_key: str,
    proposal: dict[str, Any],
    df_alloc_contract: pd.DataFrame,
    contrat_nom: str = "",
) -> tuple[bool, str]:
    """Injecte une proposition validée dans `arb_divest_tables` / `arb_reinvest_tables`."""
    if not isinstance(proposal, dict):
        return False, "Aucune proposition valide à appliquer."

    desinvest = list(proposal.get("desinvestissements") or [])
    reinvest = list(proposal.get("reinvestissements") or [])
    if not desinvest and not reinvest:
        return False, "La proposition ne contient aucune ligne d'arbitrage exploitable."

    # 1. Table de désinvestissement
    if contract_key in ss.get("arb_divest_tables", {}):
        df_div = ss["arb_divest_tables"][contract_key].copy()
        df_div["Désinvest (%)"] = 0.0
        des_by_isin = {str(d.get("isin") or "").strip().upper(): float(d.get("pourcentage") or 0.0) for d in desinvest if d.get("isin")}
        des_by_name = {_norm_text(d.get("nom")): float(d.get("pourcentage") or 0.0) for d in desinvest if d.get("nom")}

        for idx, row in df_div.iterrows():
            isin_r = str(row.get("Code ISIN") or "").strip().upper()
            nom_r = _norm_text(row.get("Support") or "")
            if isin_r in des_by_isin:
                df_div.at[idx, "Désinvest (%)"] = round(min(100.0, max(0.0, des_by_isin[isin_r])), 2)
            elif nom_r in des_by_name:
                df_div.at[idx, "Désinvest (%)"] = round(min(100.0, max(0.0, des_by_name[nom_r])), 2)

        df_div["Encours actuel (€)"] = pd.to_numeric(df_div["Encours actuel (€)"], errors="coerce").fillna(0.0)
        df_div["Montant désinvesti (€)"] = (
            df_div["Encours actuel (€)"] * df_div["Désinvest (%)"] / 100.0
        ).round(2)
        ss["arb_divest_tables"][contract_key] = df_div
        ss.setdefault("arb_div_ver", {})[contract_key] = ss.get("arb_div_ver", {}).get(contract_key, 0) + 1

    # 2. Table de réinvestissement
    if reinvest:
        enc_by_isin: dict[str, float] = {}
        if df_alloc_contract is not None and not df_alloc_contract.empty and "Code ISIN" in df_alloc_contract.columns:
            encs = to_numeric_amount(df_alloc_contract["Encours en €"]).fillna(0.0)
            for idx_a, row_a in df_alloc_contract.iterrows():
                k = str(row_a.get("Code ISIN") or "").strip().upper()
                if k:
                    enc_by_isin[k] = enc_by_isin.get(k, 0.0) + float(encs.loc[idx_a])

        reinv_rows = [
            {
                "Support": str(r.get("nom") or r.get("isin") or "").strip(),
                "Code ISIN": str(r.get("isin") or "").strip().upper(),
                "Type": str(r.get("type") or "OPC").strip(),
                "Encours actuel (€)": round(enc_by_isin.get(str(r.get("isin") or "").strip().upper(), 0.0), 2),
                "Réinvest (%)": round(float(r.get("pourcentage") or 0.0), 2),
                "Statut": "Proposition IA",
            }
            for r in reinvest
        ]
        df_reinv = pd.DataFrame(reinv_rows, columns=_REINVEST_COLUMNS)
        if contrat_nom:
            df_reinv, _, _ = enforce_eligibility_on_allocation_df(
                df_reinv,
                contrat_nom,
                pct_col="Réinvest (%)",
            )
        ss.setdefault("arb_reinvest_tables", {})[contract_key] = df_reinv
        ss.setdefault("arb_reinv_ver", {})[contract_key] = ss.get("arb_reinv_ver", {}).get(contract_key, 0) + 1

    return True, (
        f"Proposition IA appliquée : {len(desinvest)} ligne(s) de désinvestissement et "
        f"{len(reinvest)} ligne(s) de réinvestissement pré-remplies."
    )


def render_ai_contract_advisor_panel(
    *,
    client_name: str,
    contrat_num: str,
    contrat_nom: str,
    contract_key: str,
    demo_mode: bool = False,
    in_arbitrage_view: bool = False,
    df_alloc_contract: pd.DataFrame | None = None,
    as_expander: bool = True,
) -> None:
    """Affiche le panneau réutilisable d'analyse 360° & proposition d'arbitrage Gemini anonymisée."""
    st, ss = _get_st()
    from gemini_secret import load_gemini_api_key
    from hybrid_privacy_gateway import HybridPrivacyGateway

    wrapper = (
        st.expander("✨ Analyse IA & Proposition d'arbitrage (anonymisé — RGPD)", expanded=False)
        if as_expander
        else contextlib.nullcontext()
    )
    with wrapper:
        st.caption(
            "Les noms clients, numéros de contrat, emails, téléphones, IBAN et NIR sont remplacés localement "
            "par des pseudonymes (`CLIENT_NNN`, `CTR_NNN`) avant tout envoi au modèle cloud."
        )

        engine_lbl = st.radio(
            "Moteur IA",
            options=[
                "🌐 API Gemini (clé AI Studio)",
                "🚀 Antigravity CLI (agy — isolé RGPD)",
            ],
            horizontal=True,
            key=f"ai_adv_engine_{contract_key}",
        )
        engine_key = "antigravity_cli" if "Antigravity CLI" in engine_lbl else "gemini_api"
        engine_display = "Antigravity CLI (agy)" if engine_key == "antigravity_cli" else "Gemini"

        api_key = ""
        if engine_key == "gemini_api":
            api_key = str(load_gemini_api_key() or "").strip()
            if not api_key:
                st.info(
                    "Aucune clé API Gemini enregistrée dans le coffre chiffré local. "
                    "Renseignez-la dans **Assistant IA (RGPD) → ⚙️ Paramètres → Moteur**, "
                    "ou sélectionnez **Antigravity CLI (agy)**."
                )
                return
        else:
            st.caption(
                "Exécution isolée : `agy` est lancé dans un répertoire temporaire vide (`--sandbox`, "
                "`--disable-slash-commands`, variables `ANTIGRAVITY_*` retirées) — aucun accès à vos fichiers clients."
            )

        c1, c2, c3 = st.columns([1.4, 1.0, 1.0])
        with c1:
            mode_lbl = st.radio(
                "Type d'analyse",
                options=["Analyse + Proposition d'arbitrage", "Analyse évolution & allocation"],
                horizontal=True,
                key=f"ai_adv_mode_{contract_key}",
            )
        with c2:
            profil_cible = st.selectbox(
                "Profil cible",
                options=["Prudent", "Équilibré", "Dynamique", "Libre"],
                index=1,
                key=f"ai_adv_profil_{contract_key}",
                disabled=mode_lbl != "Analyse + Proposition d'arbitrage",
            )
        with c3:
            if engine_key == "antigravity_cli":
                agy_health = ss.get("_ai_advisor_agy_health")
                if not isinstance(agy_health, dict):
                    agy_health = check_antigravity_cli_health()
                    ss["_ai_advisor_agy_health"] = agy_health
                if not agy_health.get("ok"):
                    st.warning(str(agy_health.get("error") or "Antigravity CLI (`agy`) indisponible."))
                    if st.button("🔄 Réessayer agy", key=f"ai_adv_agy_retry_{contract_key}"):
                        ss["_ai_advisor_agy_health"] = check_antigravity_cli_health()
                        st.rerun()
                    return
                agy_models = list(agy_health.get("models") or [])
                agy_labels = dict(agy_health.get("labels") or {})
                agy_rec = str(agy_health.get("recommended") or (agy_models[0] if agy_models else ""))
                agy_idx = agy_models.index(agy_rec) if agy_rec in agy_models else 0
                c_a_sel, c_a_ref = st.columns([0.82, 0.18], vertical_alignment="bottom")
                with c_a_sel:
                    model_name = st.selectbox(
                        "Modèle Antigravity",
                        options=agy_models,
                        index=agy_idx,
                        format_func=lambda m: agy_labels.get(m, m),
                        key=f"ai_adv_agy_model_{contract_key}",
                    )
                with c_a_ref:
                    if st.button("🔄", key=f"ai_adv_agy_refresh_{contract_key}", help="Rafraîchir la liste des modèles `agy`"):
                        ss["_ai_advisor_agy_health"] = check_antigravity_cli_health()
                        st.rerun()
            else:
                cached_health = ss.get("_ai_advisor_gemini_health")
                if not isinstance(cached_health, dict):
                    from local_llm_client import check_gemini_hybrid_health

                    cached_health = check_gemini_hybrid_health(api_key=api_key)
                    ss["_ai_advisor_gemini_health"] = cached_health
                model_options = list(cached_health.get("models") or []) or ["gemini-2.5-flash", "gemini-2.5-pro"]
                rec_model = str(cached_health.get("recommended") or "gemini-2.5-flash")
                default_idx = model_options.index(rec_model) if rec_model in model_options else 0
                c_m_sel, c_m_ref, c_m_probe = st.columns([0.70, 0.15, 0.15], vertical_alignment="bottom")
                with c_m_sel:
                    model_name = st.selectbox(
                        "Modèle Gemini",
                        options=model_options,
                        index=default_idx,
                        key=f"ai_adv_model_{contract_key}",
                    )
                with c_m_ref:
                    if st.button("🔄", key=f"ai_adv_refresh_{contract_key}", help="Rafraîchir la liste des modèles Gemini compatibles"):
                        from local_llm_client import check_gemini_hybrid_health

                        fresh = check_gemini_hybrid_health(api_key=api_key)
                        ss["_ai_advisor_gemini_health"] = fresh
                        ss.pop("_assistant_probe_summary", None)
                        st.rerun()
                with c_m_probe:
                    if st.button("🧪", key=f"ai_adv_probe_{contract_key}", help="Vérifier l'accès (micro-ping 1 token) et masquer les modèles bloqués"):
                        from local_llm_client import probe_accessible_gemini_models

                        with st.spinner("Test d'accès..."):
                            probe = probe_accessible_gemini_models(model_options, api_key=api_key)
                        accessible = list(probe.get("accessible") or [])
                        if probe.get("ok") and accessible:
                            updated = dict(cached_health)
                            updated["models"] = accessible
                            updated["recommended"] = accessible[0]
                            ss["_ai_advisor_gemini_health"] = updated
                            if isinstance(ss.get("_assistant_health"), dict) and ss.get("_assistant_backend") == "gemini_hybrid":
                                ss["_assistant_health"] = {**ss["_assistant_health"], "models": accessible, "recommended": accessible[0]}
                            ss["_assistant_probe_summary"] = f"✅ {len(accessible)}/{int(probe.get('tested_count') or len(model_options))} modèles accessibles sur votre clé API."
                            st.rerun()
                        elif not probe.get("ok"):
                            st.error(str(probe.get("error") or "Erreur test d'accès."))
                        else:
                            st.warning("Aucun modèle accessible sur cette clé.")

        mode_key = "analyse_et_arbitrage" if mode_lbl == "Analyse + Proposition d'arbitrage" else "analyse_seule"
        with st.form(f"ai_adv_form_{contract_key}", border=False):
            consigne = st.text_input(
                "Consigne complémentaire (optionnel)",
                placeholder="Ex: réduire l'exposition obligataire, privilégier la liste type Xpro…",
                key=f"ai_adv_consigne_{contract_key}",
            )
            submitted = st.form_submit_button(
                "✨ Analyser ce contrat (anonymisé)",
                type="primary",
            )
        if submitted:
            with st.spinner(f"Préparation du dossier 360° anonymisé et analyse via {engine_display}..."):
                try:
                    gw = HybridPrivacyGateway(demo_mode=demo_mode)
                    dossier_res = build_contract_360_dossier(
                        client=client_name,
                        contrat=contrat_num,
                        demo_mode=demo_mode,
                        anonymize=True,
                        include_model_lists=True,
                        gateway=gw,
                    )
                    analysis = request_gemini_contract_analysis(
                        dossier_res,
                        mode=mode_key,
                        profil_cible=profil_cible,
                        consigne=consigne,
                        model=model_name,
                        api_key=api_key,
                        gateway=gw,
                        engine=engine_key,
                    )
                    ss.setdefault("ai_advisor_results", {})[contract_key] = analysis
                except Exception as exc:
                    st.error(f"Erreur lors de l'analyse ({engine_display}) : {exc}")

        result = (ss.get("ai_advisor_results") or {}).get(contract_key)
        if not isinstance(result, dict):
            return

        result_engine_lbl = (
            "Antigravity CLI (agy)"
            if result.get("engine") == "antigravity_cli"
            else "Gemini"
        )
        with st.expander(f"📝 Audit RGPD — Prompt envoyé à {result_engine_lbl} (hors JSON)", expanded=False):
            if result.get("consigne"):
                st.info(f"Consigne transmise : {result['consigne']}")
            st.markdown("**System prompt**")
            st.code(str(result.get("system_prompt") or ""), language="markdown")
            st.markdown("**Message utilisateur**")
            st.code(str(result.get("user_prompt_preview") or ""), language="markdown")

        with st.expander(f"🛡️ Audit RGPD — JSON anonymisé transmis à {result_engine_lbl}", expanded=False):
            st.json(result.get("anonymized_dossier") or {})

        st.markdown(str(result.get("markdown") or ""))

        proposal = result.get("proposal")
        if isinstance(proposal, dict):
            st.divider()
            st.markdown("#### Proposition d'arbitrage validée localement")
            if proposal.get("synthese_arbitrage"):
                st.caption(str(proposal["synthese_arbitrage"]))
            for warn in proposal.get("warnings") or []:
                st.warning(str(warn))

            p_col1, p_col2 = st.columns(2)
            _prop_col_labels = {"nom": "Support", "isin": "Code ISIN", "pourcentage": "Poids (%)"}
            with p_col1:
                st.markdown("**Désinvestissements**")
                des = proposal.get("desinvestissements") or []
                if des:
                    st.dataframe(
                        pd.DataFrame(des)[["nom", "isin", "pourcentage"]].rename(columns=_prop_col_labels),
                        hide_index=True,
                        use_container_width=True,
                    )
                else:
                    st.caption("Aucun désinvestissement retenu.")
            with p_col2:
                st.markdown("**Réinvestissements (normalisés à 100 %)**")
                reinv = proposal.get("reinvestissements") or []
                if reinv:
                    st.dataframe(
                        pd.DataFrame(reinv)[["nom", "isin", "pourcentage"]].rename(columns=_prop_col_labels),
                        hide_index=True,
                        use_container_width=True,
                    )
                else:
                    st.caption("Aucun réinvestissement retenu.")

            if in_arbitrage_view:
                if st.button(
                    "↪️ Appliquer dans les tableaux d'arbitrage",
                    type="primary",
                    key=f"ai_adv_apply_{contract_key}",
                ):
                    ok, msg = apply_proposal_to_arbitrage_state(
                        ss,
                        contract_key,
                        proposal,
                        df_alloc_contract if df_alloc_contract is not None else pd.DataFrame(),
                        contrat_nom=contrat_nom,
                    )
                    if ok:
                        st.success(msg)
                        st.rerun()
                    else:
                        st.error(msg)
            else:
                if st.button(
                    "↪️ Pré-remplir dans l'écran Arbitrage",
                    type="primary",
                    key=f"ai_adv_goto_arb_{contract_key}",
                ):
                    norm_ctr = str(normalize_contract_number(pd.Series([contrat_num])).iloc[0]).strip()
                    ss.setdefault("ai_pending_arbitrage_apply", {})[norm_ctr] = {
                        "proposal": proposal,
                        "contrat_nom": contrat_nom,
                    }
                    st.switch_page("views/arbitrage.py")
