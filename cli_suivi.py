#!/usr/bin/env python3
"""
Interface CLI modulaire pour l'application Suivi AV/PER (périmètre suivi contrat client).
Exécute les calculs de performance, TRI, composition, SRI, projection et génération
de rapports PowerPoint (.pptx) + graphiques PNG hors interface Streamlit.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analyse_SRI import generate_fig_SRI
from config import (
    ANONYMIZE_VAULT_FILE,
    BASE_EXPORTS_PATH,
    FONDS_CATALOGUE_FILE,
    FONDS_ELIGIBILITE_CONTRATS_FILE,
    LISTES_FONDS_TYPES_FILE,
    PRIVACY_CONFIG_FILE,
)
from privacy_utils import (
    AnonymizerVault,
    AnonymizingStream,
    is_anonymize_enabled,
    load_privacy_config,
    save_privacy_config,
)
from data_loader import (
    ContractLookupError,
    load_suivi_dataset,
    normalize_search_text,
    resolve_contract_selection,
    to_numeric_amount,
)
from pptx_report_generator import (
    build_batch_pptx_targets,
    build_contract_pptx_context,
    convert_figure_to_png_bytes,
    generate_batch_contract_pptx,
    generate_contract_pptx,
    prepare_operations_tables,
    sanitize_pptx_filename,
)
from fonds_modeles_utils import (
    ALL_OPERATION_KEYS,
    OPERATION_TYPES,
    collect_distinct_contracts_from_df,
    collect_model_lists_funds,
    filter_model_lists_for_operation,
    get_fund_contract_status,
    load_funds_eligibility,
    load_model_lists,
    model_list_total_weight,
    normalize_weights_to_100,
    save_funds_eligibility,
    save_model_lists,
    slugify_list_id,
)
from proxeema_client import (
    ApicilOtpRequiredError,
    OriadysApiError,
    authenticate_proxeema,
    check_quantalys_funds_contract_eligibility,
    create_suravenir_eform_envelope,
    fetch_and_save_apicil_operations,
    fetch_and_save_proxeema_exports,
    fetch_and_save_quantalys_top10_csv,
    fetch_and_save_suravenir_details,
    fetch_and_save_suravenir_pdfs,
    fetch_apicil_arbitrage_context,
    fetch_apicil_vp_context,
    fetch_suravenir_arbitrage_context,
    fetch_suravenir_eform_context,
    fetch_suravenir_eform_followups,
    fetch_suravenir_eform_motifs,
    fetch_suravenir_ve_context,
    fetch_suravenir_vp_context,
    import_quantalys_contract_allocation,
    load_apicil_credentials,
    load_proxeema_credentials,
    load_suravenir_credentials,
    prepare_and_save_apicil_arbitrage_draft,
    prepare_and_save_apicil_vp_draft,
    prepare_and_save_suravenir_arbitrage_draft,
    prepare_and_save_suravenir_versement_draft,
    prepare_and_save_suravenir_vp_draft,
    project_arbitrage_annexe,
    project_versement_complementaire_annexe,
    push_quantalys_model_allocation,
    resend_apicil_otp,
    search_quantalys_funds,
    suspend_apicil_vp_draft,
    suspend_suravenir_vp_draft,
)
from projection_helpers import (
    build_projection_breakdown_figure,
    build_projection_fee_comparison_figure,
    build_projection_stacked_area_figure,
    build_projection_trajectory_figure,
    calculate_contract_projection,
    detect_default_monthly_contribution,
    detect_initial_contribution,
    generate_projection_pptx,
)
from reporting_helpers import (
    build_allocation_waterfall_figure,
    build_composition_figures,
    build_contract_and_class_fund_figures,
    build_contract_waterfall_figure,
    build_evolution_figure,
    build_kpi_overrides,
    build_tri_figure,
    build_tri_history,
    extract_suravenir_adjustments,
    get_suravenir_details_for_contract,
    load_latest_fund_perf_file,
    load_suravenir_contract_details,
    prepare_portfolio_lines_table,
    resolve_payment_source,
)
from tri_integration import load_tri_analyses, match_tri_analyses_to_contracts


@contextlib.contextmanager
def _capture_stdout():
    """Redirige stdout temporairement pour garantir un JSON propre sur stdout."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        yield buffer


def _to_json_safe(obj: Any) -> Any:
    """Convertit récursivement les types pandas/numpy/datetime en types sérialisables JSON."""
    if obj is None:
        return None
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, (int, str)):
        return obj
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else round(obj, 6)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        val = float(obj)
        return None if (math.isnan(val) or math.isinf(val)) else round(val, 6)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, pd.Timestamp):
        return None if pd.isna(obj) else obj.strftime("%Y-%m-%d")
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.strftime("%Y-%m-%d")
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (set, tuple, list)):
        return [_to_json_safe(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): _to_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, pd.DataFrame):
        return [_to_json_safe(row) for row in obj.to_dict(orient="records")]
    if isinstance(obj, pd.Series):
        return [_to_json_safe(v) for v in obj.tolist()]
    try:
        if pd.isna(obj):
            return None
    except (TypeError, ValueError):
        pass
    return str(obj)


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "")).strip("_").lower()
    return cleaned or "item"


def _save_chart_png(
    fig: Any,
    charts_dir: Path | None,
    filename: str,
    width_px: int = 1200,
    height_px: int = 640,
    scale: int = 2,
    legend_bottom: bool = False,
) -> str | None:
    """Exporte une figure Plotly en PNG via convert_figure_to_png_bytes (compatible chemins avec espaces)."""
    if fig is None or charts_dir is None:
        return None
    png_bytes = convert_figure_to_png_bytes(
        fig,
        width_px=width_px,
        height_px=height_px,
        scale=scale,
        legend_bottom=legend_bottom,
    )
    if not png_bytes:
        return None
    charts_dir.mkdir(parents=True, exist_ok=True)
    out_path = (charts_dir / filename).resolve()
    out_path.write_bytes(png_bytes)
    return str(out_path)


def _resolve_source_label(source_arg: str) -> str:
    if source_arg == "csv":
        return "CSV contrats"
    return "Relevés d'opérations"


def _load_tri_map(df_contrats: pd.DataFrame, demo_mode: bool = False) -> dict[str, dict[str, Any]]:
    """Charge et apparie les relevés PDF TRI aux contrats (ignoré en mode démo)."""
    if demo_mode or df_contrats.empty:
        return {}
    cols = [c for c in ["N° de contrat", "Titulaire(s)", "Enveloppe", "Partenaire"] if c in df_contrats.columns]
    if "N° de contrat" not in cols:
        return {}
    analyses = load_tri_analyses()
    if not analyses:
        return {}
    _, tri_map = match_tri_analyses_to_contracts(analyses, df_contrats[cols].drop_duplicates().copy())
    return tri_map


def _load_tri_for_contract(
    df_contrats: pd.DataFrame,
    contrat_num: str,
    demo_mode: bool = False,
) -> dict[str, Any] | None:
    return _load_tri_map(df_contrats, demo_mode=demo_mode).get(str(contrat_num))


def _extract_contract_meta(
    selection: dict[str, Any],
    suravenir_details: dict[str, Any] | None,
) -> dict[str, Any]:
    df_sel = selection["df_contrat_selected"]
    row = df_sel.iloc[0] if not df_sel.empty else pd.Series(dtype=object)
    adj = extract_suravenir_adjustments(suravenir_details)
    val_brute = float(row.get("Valorisation", 0.0) or 0.0)
    val_ajustee = val_brute + float(adj["net_adjustment"])

    def _clean_opt_str(val: object) -> str | None:
        if val is None or pd.isna(val):
            return None
        s = str(val).strip()
        return None if s in ("", "nan", "None", "Non disponible") else s

    montant_vp_raw = pd.to_numeric(row.get("Montant VP"), errors="coerce") if "Montant VP" in row else float("nan")

    return {
        "client_name": selection["client_name"],
        "contrat_num": selection["contrat_num"],
        "enveloppe": selection["enveloppe"],
        "contrat": selection["contrat_label"],
        "partenaire": selection["partenaire"],
        "is_per": selection["is_per"],
        "ouverture": row.get("Ouverture"),
        "date_valorisation": row.get("Date de valorisation"),
        "valorisation_brute": round(val_brute, 2),
        "valorisation_ajustee": round(val_ajustee, 2),
        "suravenir_adjustments": adj,
        "vp": _clean_opt_str(row.get("VP")),
        "montant_vp": round(float(montant_vp_raw), 2) if pd.notna(montant_vp_raw) else None,
        "periodicite_vp": _clean_opt_str(row.get("Periodicité VP")),
        "email": _clean_opt_str(row.get("Email titulaire(s)")),
    }


def _build_numeric_kpis(
    df_contrat_selected: pd.DataFrame,
    source_context: dict[str, Any],
    kpis_formatted: dict[str, Any],
) -> dict[str, Any]:
    val_brute = float(kpis_formatted.get("valorisation_brute") or 0.0)
    val_ajustee = float(kpis_formatted.get("valorisation_ajustee") or 0.0)
    gross_used = float(source_context.get("gross_used") or 0.0)
    net_used = float(source_context.get("net_used") or 0.0)
    fees_total = source_context.get("fees_total")
    fees_rate = source_context.get("fees_rate")
    tri_net = source_context.get("tri_net")
    tri_brut = source_context.get("tri_brut")

    tra_pct = None
    if not df_contrat_selected.empty and val_ajustee > 0 and net_used > 0:
        d_ouv = pd.to_datetime(df_contrat_selected.get("Ouverture", pd.Series([None])).iloc[0], errors="coerce")
        d_val = pd.to_datetime(df_contrat_selected.get("Date de valorisation", pd.Series([None])).iloc[0], errors="coerce")
        if pd.notna(d_ouv) and pd.notna(d_val) and d_val > d_ouv:
            years = (d_val - d_ouv).days / 365.25
            if years > 0:
                tra_pct = ((val_ajustee / net_used) ** (1.0 / years) - 1.0) * 100.0

    pv_vs_brut = (val_ajustee - gross_used) if gross_used > 0 else None
    var_vs_brut_pct = ((val_ajustee - gross_used) / gross_used * 100.0) if gross_used > 0 else None
    pv_vs_net = (val_ajustee - net_used) if net_used > 0 else None
    var_vs_net_pct = ((val_ajustee - net_used) / net_used * 100.0) if net_used > 0 else None

    ecart_csv_pdf = None
    gross_pdf = source_context.get("gross_pdf")
    net_pdf = source_context.get("net_pdf")
    if gross_pdf is not None and net_pdf is not None:
        gross_csv = float(source_context.get("gross_csv") or 0.0)
        net_csv = float(source_context.get("net_csv") or 0.0)
        ecart_csv_pdf = {
            "ecart_brut": round(float(gross_pdf) - gross_csv, 2),
            "ecart_net": round(float(net_pdf) - net_csv, 2),
        }

    return {
        "source_requested": source_context.get("source_requested"),
        "source_effective": source_context.get("source_effective"),
        "fallback_to_csv": bool(source_context.get("fallback_to_csv")),
        "valorisation_brute": round(val_brute, 2),
        "valorisation_ajustee": round(val_ajustee, 2),
        "versements_bruts": round(gross_used, 2),
        "versements_nets": round(net_used, 2),
        "frais_entree": round(float(fees_total), 2) if fees_total is not None else None,
        "taux_frais_pct": round(float(fees_rate) * 100.0, 4) if fees_rate is not None else None,
        "plus_value_vs_brut": round(pv_vs_brut, 2) if pv_vs_brut is not None else None,
        "var_vs_brut_pct": round(var_vs_brut_pct, 4) if var_vs_brut_pct is not None else None,
        "plus_value_vs_net": round(pv_vs_net, 2) if pv_vs_net is not None else None,
        "var_vs_net_pct": round(var_vs_net_pct, 4) if var_vs_net_pct is not None else None,
        "tra_pct": round(tra_pct, 4) if tra_pct is not None else None,
        "tri_net_pct": round(float(tri_net) * 100.0, 4) if tri_net is not None and not pd.isna(tri_net) else None,
        "tri_brut_pct": round(float(tri_brut) * 100.0, 4) if tri_brut is not None and not pd.isna(tri_brut) else None,
        "ecart_csv_pdf": ecart_csv_pdf,
        "formatted": kpis_formatted,
    }


def _compute_sri_summary(df_allocations_client: pd.DataFrame) -> tuple[float | None, list[dict[str, Any]], Any, Any]:
    df_sri, fig_dist_sri, fig_sri_contrat = generate_fig_SRI(df_allocations_client)
    sri_moyen = None
    distribution: list[dict[str, Any]] = []
    if df_sri is not None and not df_sri.empty:
        sri_moyen = round(float((df_sri["SRI"] * df_sri["ratio SRI"]).sum()), 2)
        for _, r in df_sri.sort_values("SRI").iterrows():
            distribution.append(
                {
                    "sri": int(r["SRI"]),
                    "encours": round(float(r["Encours en €"]), 2),
                    "poids_pct": round(float(r["ratio SRI"]) * 100.0, 2),
                }
            )
    return sri_moyen, distribution, fig_dist_sri, fig_sri_contrat


def _parse_date_arg(val: str | None) -> datetime.date | None:
    if not val:
        return None
    return datetime.date.fromisoformat(val)


def _handle_clients(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    df_contrats = dataset["df_contrats"]
    tri_map = _load_tri_map(df_contrats, demo_mode=args.demo)
    suravenir_map = {} if args.demo else load_suravenir_contract_details()

    work = df_contrats.copy()
    if args.search:
        tokens = normalize_search_text(args.search).split()
        if tokens:
            haystack = (
                work["Titulaire(s)"].astype(str)
                + " "
                + work["N° de contrat"].astype(str)
                + " "
                + work["Contrat"].astype(str)
            ).apply(normalize_search_text)
            mask = haystack.apply(lambda h: all(tok in h for tok in tokens))
            work = work[mask].copy()

    if args.enveloppe:
        env_q = normalize_search_text(args.enveloppe)
        if env_q:
            mask_env = work["Enveloppe"].apply(normalize_search_text).str.contains(re.escape(env_q), na=False)
            work = work[mask_env].copy()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for _, row in work.sort_values(["Titulaire(s)", "N° de contrat"]).iterrows():
        client_name = str(row.get("Titulaire(s)", ""))
        contrat_num = str(row.get("N° de contrat", ""))
        val_brute = float(pd.to_numeric(row.get("Valorisation", 0.0), errors="coerce") or 0.0)
        surav_det = None if args.demo else get_suravenir_details_for_contract(contrat_num, suravenir_map)
        adj = extract_suravenir_adjustments(surav_det)
        val_ajustee = val_brute + float(adj["net_adjustment"])

        grouped.setdefault(client_name, []).append(
            {
                "contrat_num": contrat_num,
                "enveloppe": str(row.get("Enveloppe", "N/A")),
                "contrat": str(row.get("Contrat", "N/A")),
                "partenaire": str(row.get("Partenaire", "N/A")),
                "is_per": "PER" in str(row.get("Enveloppe", "")).upper(),
                "valorisation_brute": round(val_brute, 2),
                "valorisation_ajustee": round(val_ajustee, 2),
                "has_suravenir_details": bool(adj["has_suravenir_details"]),
                "date_valorisation": row.get("Date de valorisation"),
                "ouverture": row.get("Ouverture"),
                "has_tri_pdf": contrat_num in tri_map,
            }
        )

    clients_list = []
    total_contrats = 0
    for client_name in sorted(grouped.keys()):
        ctrs = grouped[client_name]
        total_contrats += len(ctrs)
        clients_list.append(
            {
                "client_name": client_name,
                "nb_contrats": len(ctrs),
                "valorisation_totale_ajustee": round(sum(c["valorisation_ajustee"] for c in ctrs), 2),
                "contrats": ctrs,
            }
        )

    return {
        "nb_clients": len(clients_list),
        "nb_contrats": total_contrats,
        "clients": clients_list,
    }, {}


def _resolve_ir_params(args: argparse.Namespace, is_per: bool) -> tuple[bool, float]:
    if getattr(args, "no_ir", False) or not is_per:
        return False, 0.0
    ir_pct = float(args.ir_pct) if getattr(args, "ir_pct", None) is not None else 30.0
    return True, ir_pct / 100.0


def _handle_summary(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=not args.demo)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    df_contrats = dataset["df_contrats"]
    df_allocations = dataset["df_allocations"]
    df_sel = selection["df_contrat_selected"]
    df_alloc_cli = selection["df_allocations_client"]
    df_hist_ctr = selection["df_hist_ctr"]
    contrat_num = selection["contrat_num"]

    tri_analysis = _load_tri_for_contract(df_contrats, contrat_num, demo_mode=args.demo)
    suravenir_details = None if args.demo else get_suravenir_details_for_contract(contrat_num)
    source_context = resolve_payment_source(
        df_sel,
        tri_analysis,
        _resolve_source_label(args.source),
        suravenir_details=suravenir_details,
    )
    kpis_fmt = build_kpi_overrides(df_sel, source_context, suravenir_details=suravenir_details)
    kpis = _build_numeric_kpis(df_sel, source_context, kpis_fmt)

    df_lines, _, _, meta_lines = prepare_portfolio_lines_table(
        df_alloc_cli,
        suravenir_details=suravenir_details,
    )
    _, _, _, ops_meta = (None, None, None, None)
    _, _, ops_meta = prepare_operations_tables(tri_analysis)
    sri_moyen, _, _, _ = _compute_sri_summary(df_alloc_cli)

    par_classe = []
    if not df_lines.empty:
        total_enc = float(meta_lines.get("total_encours") or 0.0)
        grp = (
            df_lines.groupby("Type (simplifié)", as_index=False)["Encours (€)"]
            .agg(["sum", "count"])
            .reset_index()
            .sort_values("sum", ascending=False)
        )
        for _, r in grp.iterrows():
            enc = float(r["sum"])
            par_classe.append(
                {
                    "type_simplifie": str(r["Type (simplifié)"]),
                    "encours": round(enc, 2),
                    "poids_pct": round((enc / total_enc * 100.0) if total_enc > 0 else 0.0, 2),
                    "nb_supports": int(r["count"]),
                }
            )

    charts: dict[str, str] = {}
    if args.charts_dir:
        charts_dir = Path(args.charts_dir)
        add_ir, ir_num = _resolve_ir_params(args, selection["is_per"])
        _, _, fig_typo_simpl, _ = build_composition_figures(df_alloc_cli)
        fig_evol = build_evolution_figure(
            df_historical_for_contract=df_hist_ctr,
            df_current_for_contract=df_sel,
            contrat_num=contrat_num,
            tri_analysis=tri_analysis,
            source_context=source_context,
            add_reduction_ir=add_ir,
            ir_num=ir_num,
        )
        fig_wf_ctr = build_contract_waterfall_figure(
            df_contrats_all=df_contrats,
            df_allocations_all=df_allocations,
            df_contrat_selected=df_sel,
            contrat_num=contrat_num,
            source_context=source_context,
            add_reduction_ir=add_ir,
            ir_num=ir_num,
            suravenir_details=suravenir_details,
        )
        fig_wf_alloc = build_allocation_waterfall_figure(
            df_allocations_all=df_allocations,
            contrat_num=contrat_num,
            suravenir_details=suravenir_details,
        )
        for key, fig, kw in [
            ("composition_typologie_simplifiee", fig_typo_simpl, {"width_px": 900, "height_px": 620, "legend_bottom": True}),
            ("evolution_vl", fig_evol, {"width_px": 1200, "height_px": 620, "legend_bottom": True}),
            ("waterfall_contrat", fig_wf_ctr, {"width_px": 1150, "height_px": 620}),
            ("waterfall_allocation", fig_wf_alloc, {"width_px": 1200, "height_px": 640}),
        ]:
            saved = _save_chart_png(fig, charts_dir, f"{key}.png", **kw)
            if saved:
                charts[key] = saved

    return {
        "contract": _extract_contract_meta(selection, suravenir_details),
        "kpis": kpis,
        "composition_summary": {
            "n_supports": int(meta_lines.get("n_supports", 0)),
            "total_encours": round(float(meta_lines.get("total_encours", 0.0)), 2),
            "plus_value_latente_pct": round(float(meta_lines.get("total_pct", 0.0)), 2),
            "sri_moyen": sri_moyen,
            "par_classe_simplifiee": par_classe,
        },
        "operations_summary": ops_meta,
    }, charts


def _handle_perfo(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=not args.demo)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    df_contrats = dataset["df_contrats"]
    df_allocations = dataset["df_allocations"]
    df_sel = selection["df_contrat_selected"]
    df_alloc_cli = selection["df_allocations_client"]
    df_hist_ctr = selection["df_hist_ctr"]
    contrat_num = selection["contrat_num"]

    tri_analysis = _load_tri_for_contract(df_contrats, contrat_num, demo_mode=args.demo)
    suravenir_details = None if args.demo else get_suravenir_details_for_contract(contrat_num)
    source_context = resolve_payment_source(
        df_sel,
        tri_analysis,
        _resolve_source_label(args.source),
        suravenir_details=suravenir_details,
    )
    kpis_fmt = build_kpi_overrides(df_sel, source_context, suravenir_details=suravenir_details)
    kpis = _build_numeric_kpis(df_sel, source_context, kpis_fmt)

    df_versements, df_arbitrages, ops_meta = prepare_operations_tables(tri_analysis)
    tri_history_df = build_tri_history(df_hist_ctr, df_sel, tri_analysis)

    tri_history_summary: dict[str, Any] = {"nb_points": 0}
    if tri_history_df is not None and not tri_history_df.empty:
        tri_sorted = tri_history_df.sort_values("Date de valorisation")
        tri_history_summary = {
            "nb_points": len(tri_sorted),
            "date_debut": tri_sorted["Date de valorisation"].iloc[0],
            "date_fin": tri_sorted["Date de valorisation"].iloc[-1],
            "tri_net_dernier_pct": round(float(tri_sorted["TRI net"].iloc[-1]) * 100.0, 4),
            "tri_brut_dernier_pct": round(float(tri_sorted["TRI brut"].iloc[-1]) * 100.0, 4),
            "tri_net_min_pct": round(float(tri_sorted["TRI net"].min()) * 100.0, 4),
            "tri_net_max_pct": round(float(tri_sorted["TRI net"].max()) * 100.0, 4),
        }
        if args.include_tri_history:
            tri_history_summary["points"] = [
                {
                    "date": r["Date de valorisation"],
                    "valorisation": round(float(r["Valorisation"]), 2),
                    "tri_net_pct": round(float(r["TRI net"]) * 100.0, 4),
                    "tri_brut_pct": round(float(r["TRI brut"]) * 100.0, 4),
                }
                for _, r in tri_sorted.iterrows()
            ]

    df_perfs, latest_funds_file = load_latest_fund_perf_file()
    eff_start = _parse_date_arg(args.date_debut)
    eff_end = _parse_date_arg(args.date_fin)
    fund_bundle: dict[str, Any] = {}
    fund_perf_items: list[dict[str, Any]] = []

    if not df_perfs.empty and not df_alloc_cli.empty:
        min_d = df_perfs["Date"].min().date()
        max_d = df_perfs["Date"].max().date()
        if eff_end is None or eff_end > max_d:
            eff_end = max_d
        if eff_start is None:
            eff_start = max((df_perfs["Date"].max() - pd.DateOffset(years=1)).date(), min_d)
        elif eff_start < min_d:
            eff_start = min_d

        if eff_start < eff_end:
            fund_bundle = build_contract_and_class_fund_figures(
                df_perfs=df_perfs,
                df_alloc_ctr=df_alloc_cli,
                contrat_num=contrat_num,
                date_debut=eff_start,
                date_fin=eff_end,
                tri_analysis=tri_analysis,
                show_versements=not args.no_versements,
                show_arbitrages=not args.no_arbitrages,
            )
            df_perf_ctr = fund_bundle.get("df_perf_ctr", pd.DataFrame())
            if isinstance(df_perf_ctr, pd.DataFrame) and not df_perf_ctr.empty:
                for fund_name, grp in df_perf_ctr.groupby("Nom_fonds"):
                    g_sorted = grp.sort_values("Date")
                    end_base100 = float(g_sorted["Performance_base_100"].iloc[-1])
                    fund_perf_items.append(
                        {
                            "nom_fonds": str(fund_name),
                            "type_simplifie": str(g_sorted["Type simplifié"].iloc[0]) if "Type simplifié" in g_sorted.columns else None,
                            "perf_periode_pct": round(end_base100 - 100.0, 2),
                            "base_100_fin": round(end_base100, 2),
                        }
                    )
                fund_perf_items.sort(key=lambda x: x["perf_periode_pct"], reverse=True)

    charts: dict[str, str] = {}
    if args.charts_dir:
        charts_dir = Path(args.charts_dir)
        add_ir, ir_num = _resolve_ir_params(args, selection["is_per"])
        show_v = not args.no_versements
        show_a = not args.no_arbitrages

        fig_evol = build_evolution_figure(
            df_historical_for_contract=df_hist_ctr,
            df_current_for_contract=df_sel,
            contrat_num=contrat_num,
            tri_analysis=tri_analysis,
            source_context=source_context,
            add_reduction_ir=add_ir,
            ir_num=ir_num,
            include_versements=show_v,
            include_arbitrages=show_a,
        )
        fig_tri = build_tri_figure(
            df_historical_for_contract=df_hist_ctr,
            df_current_for_contract=df_sel,
            contrat_num=contrat_num,
            tri_analysis=tri_analysis,
            tri_history=tri_history_df,
            include_versements=show_v,
            include_arbitrages=show_a,
        )
        fig_wf_ctr = build_contract_waterfall_figure(
            df_contrats_all=df_contrats,
            df_allocations_all=df_allocations,
            df_contrat_selected=df_sel,
            contrat_num=contrat_num,
            source_context=source_context,
            add_reduction_ir=add_ir,
            ir_num=ir_num,
            suravenir_details=suravenir_details,
        )
        fig_wf_alloc = build_allocation_waterfall_figure(
            df_allocations_all=df_allocations,
            contrat_num=contrat_num,
            suravenir_details=suravenir_details,
        )

        for key, fig, kw in [
            ("evolution_vl", fig_evol, {"width_px": 1200, "height_px": 620, "legend_bottom": True}),
            ("evolution_tri", fig_tri, {"width_px": 1200, "height_px": 560, "legend_bottom": True}),
            ("waterfall_contrat", fig_wf_ctr, {"width_px": 1150, "height_px": 620}),
            ("waterfall_allocation", fig_wf_alloc, {"width_px": 1200, "height_px": 640}),
            ("fonds_tous", fund_bundle.get("fig_all_funds"), {"width_px": 1200, "height_px": 620, "legend_bottom": True}),
        ]:
            saved = _save_chart_png(fig, charts_dir, f"{key}.png", **kw)
            if saved:
                charts[key] = saved

        for asset_class, fig_cls in fund_bundle.get("figures_by_class") or []:
            key = f"fonds_classe_{_slugify(asset_class)}"
            saved = _save_chart_png(
                fig_cls,
                charts_dir,
                f"{key}.png",
                width_px=1200,
                height_px=580,
                legend_bottom=True,
            )
            if saved:
                charts[key] = saved

    return {
        "contract": _extract_contract_meta(selection, suravenir_details),
        "kpis": kpis,
        "operations": {
            "meta": ops_meta,
            "versements": df_versements,
            "arbitrages": df_arbitrages,
        },
        "tri_history": tri_history_summary,
        "funds_perf": {
            "latest_funds_file": latest_funds_file,
            "date_debut": eff_start,
            "date_fin": eff_end,
            "missing_funds_labels": fund_bundle.get("missing_labels", []),
            "performances": fund_perf_items,
        },
    }, charts


def _handle_composition(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    df_alloc_cli = selection["df_allocations_client"]
    contrat_num = selection["contrat_num"]
    suravenir_details = None if args.demo else get_suravenir_details_for_contract(contrat_num)

    df_alloc_work, fig_typo, fig_typo_simpl, fig_supports = build_composition_figures(df_alloc_cli)
    df_lines, _, _, meta_lines = prepare_portfolio_lines_table(
        df_alloc_cli,
        suravenir_details=suravenir_details,
    )
    sri_moyen, sri_distrib, fig_dist_sri, fig_sri_ctr = _compute_sri_summary(df_alloc_cli)

    total_encours = float(meta_lines.get("total_encours") or 0.0)
    by_simplified_type: list[dict[str, Any]] = []
    lines_list: list[dict[str, Any]] = []

    if not df_lines.empty:
        grp_s = (
            df_lines.groupby("Type (simplifié)", as_index=False)["Encours (€)"]
            .agg(["sum", "count"])
            .reset_index()
            .sort_values("sum", ascending=False)
        )
        for _, r in grp_s.iterrows():
            enc = float(r["sum"])
            by_simplified_type.append(
                {
                    "type_simplifie": str(r["Type (simplifié)"]),
                    "encours": round(enc, 2),
                    "poids_pct": round((enc / total_encours * 100.0) if total_encours > 0 else 0.0, 2),
                    "nb_supports": int(r["count"]),
                }
            )
        for _, r in df_lines.iterrows():
            enc = float(r["Encours (€)"])
            lines_list.append(
                {
                    "type_simplifie": str(r["Type (simplifié)"]),
                    "support": str(r["Nom du support"]),
                    "isin": str(r["Code ISIN"]),
                    "encours": round(enc, 2),
                    "poids_pct": round((enc / total_encours * 100.0) if total_encours > 0 else 0.0, 2),
                    "evolution_pct": round(float(r["Évolution (%)"]), 2),
                }
            )

    by_type: list[dict[str, Any]] = []
    if not df_alloc_work.empty and "Type" in df_alloc_work.columns and "Encours en €" in df_alloc_work.columns:
        tot_raw = float(df_alloc_work["Encours en €"].sum())
        grp_t = (
            df_alloc_work.groupby("Type", as_index=False)["Encours en €"]
            .agg(["sum", "count"])
            .reset_index()
            .sort_values("sum", ascending=False)
        )
        for _, r in grp_t.iterrows():
            enc = float(r["sum"])
            by_type.append(
                {
                    "type": str(r["Type"]),
                    "encours": round(enc, 2),
                    "poids_pct": round((enc / tot_raw * 100.0) if tot_raw > 0 else 0.0, 2),
                    "nb_supports": int(r["count"]),
                }
            )

    charts: dict[str, str] = {}
    if args.charts_dir:
        charts_dir = Path(args.charts_dir)
        for key, fig, kw in [
            ("composition_typologie", fig_typo, {"width_px": 900, "height_px": 620, "legend_bottom": True}),
            ("composition_typologie_simplifiee", fig_typo_simpl, {"width_px": 900, "height_px": 620, "legend_bottom": True}),
            ("composition_supports", fig_supports, {"width_px": 1000, "height_px": 680, "legend_bottom": True}),
            ("sri_contrat", fig_sri_ctr, {"width_px": 950, "height_px": 420}),
            ("sri_distribution", fig_dist_sri, {"width_px": 950, "height_px": 500}),
        ]:
            saved = _save_chart_png(fig, charts_dir, f"{key}.png", **kw)
            if saved:
                charts[key] = saved

    return {
        "contract": _extract_contract_meta(selection, suravenir_details),
        "meta": meta_lines,
        "by_simplified_type": by_simplified_type,
        "by_type": by_type,
        "lines": lines_list,
        "sri": {
            "sri_moyen": sri_moyen,
            "distribution": sri_distrib,
        },
    }, charts


def _handle_projection(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=not args.demo)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    df_contrats = dataset["df_contrats"]
    df_sel = selection["df_contrat_selected"]
    df_hist_ctr = selection["df_hist_ctr"]
    contrat_num = selection["contrat_num"]
    is_per = selection["is_per"]

    tri_analysis = _load_tri_for_contract(df_contrats, contrat_num, demo_mode=args.demo)
    suravenir_details = None if args.demo else get_suravenir_details_for_contract(contrat_num)
    meta_contract = _extract_contract_meta(selection, suravenir_details)

    current_val = float(meta_contract["valorisation_ajustee"])
    date_val_raw = df_sel["Date de valorisation"].iloc[0] if "Date de valorisation" in df_sel.columns else None
    current_dt = pd.to_datetime(date_val_raw).date() if pd.notna(date_val_raw) else datetime.date.today()

    init_info = detect_initial_contribution(df_sel, tri_analysis, df_hist_ctr)
    vp_auto = detect_default_monthly_contribution(tri_analysis, df_sel)
    eff_monthly = float(args.monthly) if args.monthly is not None else float(vp_auto)
    eff_tmi = float(args.tmi) if args.tmi is not None else (30.0 if is_per else 0.0)

    scenarios = {
        "Prudent": float(args.rate_prudent) / 100.0,
        "Équilibré": float(args.rate_equilibre) / 100.0,
        "Dynamique": float(args.rate_dynamique) / 100.0,
    }
    hist_movements = tri_analysis.get("movements") if (tri_analysis and isinstance(tri_analysis.get("movements"), pd.DataFrame)) else None

    proj_data = calculate_contract_projection(
        current_valuation=current_val,
        current_date=current_dt,
        initial_amount=init_info["initial_amount_net"],
        initial_amount_gross=init_info["initial_amount_gross"],
        initial_date=init_info["initial_date"],
        years=args.years,
        monthly_contribution=eff_monthly,
        annual_contribution=float(args.annual),
        contribution_fee_pct=float(args.contrib_fee),
        contract_fee_pct=float(args.contract_fee),
        fund_fee_pct=float(args.fund_fee),
        scenarios=scenarios,
        is_per=is_per,
        tmi_pct=eff_tmi,
        historical_movements=hist_movements,
        future_anchor_mode=args.anchor,
    )

    need_charts = bool(args.charts_dir or args.output_pptx)
    fig_trajectory = None
    fig_breakdown = None
    fig_stacked = None
    fig_fees = None
    charts: dict[str, str] = {}

    if need_charts:
        filter_anom = not args.no_filter_anomalies
        fig_trajectory = build_projection_trajectory_figure(
            projection_data=proj_data,
            historical_df=df_hist_ctr,
            contrat_num=contrat_num,
            client_name=selection["client_name"],
            future_anchor_mode=args.anchor,
            filter_early_anomalies=filter_anom,
            anomaly_min_ratio=0.95,
            filter_transient_dips=filter_anom,
            height=620,
        )
        fig_breakdown = build_projection_breakdown_figure(proj_data, height=480)
        fig_stacked = build_projection_stacked_area_figure(proj_data, scenario_name="Équilibré", height=480)
        fig_fees = build_projection_fee_comparison_figure(proj_data, height=460)

    if args.charts_dir:
        charts_dir = Path(args.charts_dir)
        for key, fig, kw in [
            ("projection_trajectoire", fig_trajectory, {"width_px": 1250, "height_px": 640, "legend_bottom": True}),
            ("projection_decomposition", fig_breakdown, {"width_px": 1100, "height_px": 540, "legend_bottom": True}),
            ("projection_aires", fig_stacked, {"width_px": 1100, "height_px": 540, "legend_bottom": True}),
            ("projection_frais", fig_fees, {"width_px": 1100, "height_px": 520, "legend_bottom": True}),
        ]:
            saved = _save_chart_png(fig, charts_dir, f"{key}.png", **kw)
            if saved:
                charts[key] = saved

    artifacts: dict[str, Any] = {}
    if args.output_pptx:
        pptx_bytes = generate_projection_pptx(
            projection_data=proj_data,
            client_name=selection["client_name"],
            contrat_num=contrat_num,
            enveloppe=selection["enveloppe"],
            partenaire=selection["partenaire"],
            fig_trajectory=fig_trajectory,
            fig_breakdown=fig_breakdown,
            fig_stacked=fig_stacked,
        )
        out_pptx = Path(args.output_pptx).resolve()
        out_pptx.parent.mkdir(parents=True, exist_ok=True)
        out_pptx.write_bytes(pptx_bytes)
        artifacts["pptx"] = str(out_pptx)

    yearly_df = proj_data["yearly_df"].copy()
    milestones = []
    for _, r in yearly_df.iterrows():
        item: dict[str, Any] = {
            "annee": float(r["Annee"]),
            "date": r["Date"],
            "versements_cumules": round(float(r["Versements_cumules"]), 2),
        }
        for s_name in scenarios:
            col_val = f"Val_{s_name}" if args.anchor == "origin" else f"ValReanchored_{s_name}"
            item[f"val_{_slugify(s_name)}"] = round(float(r[col_val]), 2)
            item[f"frais_{_slugify(s_name)}"] = round(float(r[f"FraisGestion_{s_name}"]), 2)
        milestones.append(item)

    return {
        "contract": meta_contract,
        "parameters": {
            "years": args.years,
            "monthly_contribution": eff_monthly,
            "vp_auto_detected": vp_auto,
            "annual_contribution": float(args.annual),
            "contract_fee_pct": float(args.contract_fee),
            "fund_fee_pct": float(args.fund_fee),
            "contribution_fee_pct": float(args.contrib_fee),
            "tmi_pct": eff_tmi,
            "anchor_mode": args.anchor,
            "scenarios_gross_pct": {k: round(v * 100.0, 2) for k, v in scenarios.items()},
        },
        "initial_contribution": init_info,
        "summary_by_scenario": proj_data["summary"],
        "yearly_milestones": milestones,
        "artifacts": artifacts,
    }, charts


def _handle_export_pptx(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=not args.demo)
    df_contrats = dataset["df_contrats"]
    df_allocations = dataset["df_allocations"]
    df_contrat_agg = dataset["df_contrat_agg_filtered"]

    eff_start = _parse_date_arg(args.date_debut)
    eff_end = _parse_date_arg(args.date_fin)
    show_v = not args.no_versements
    show_a = not args.no_arbitrages
    pref_source = _resolve_source_label(args.source)
    date_tag = datetime.date.today().strftime("%Y%m%d")

    if args.format:
        fmt = str(args.format).strip().lower()
    elif args.output_pptx and args.output_pdf:
        fmt = "both"
    elif args.output_pdf:
        fmt = "pdf"
    else:
        fmt = "pptx"

    from report_generator import count_pdf_pages, generate_contract_pdf_from_context

    if args.all_contracts:
        if not args.client:
            raise ContractLookupError("L'option --all-contracts nécessite --client.")
        q = args.client.strip().lower()
        holders = df_contrats["Titulaire(s)"].dropna().astype(str).unique().tolist()
        exact_h = [h for h in holders if h.strip().lower() == q]
        matched_holders = exact_h if exact_h else [h for h in holders if q in h.lower()]
        if not matched_holders:
            raise ContractLookupError(f"Aucun client ne correspond à '{args.client}'.")

        tri_map = _load_tri_map(df_contrats, demo_mode=args.demo)
        if args.zip_path:
            res = generate_batch_contract_pptx(
                selected_clients=matched_holders,
                df_contrats_all=df_contrats,
                df_allocations_all=df_allocations,
                df_contrat_agg=df_contrat_agg,
                tri_contracts_map=tri_map,
                preferred_source=pref_source,
                date_debut=eff_start,
                date_fin=eff_end,
                show_versements=show_v,
                show_arbitrages=show_a,
                auto_extract_tri=False,
                output_format=fmt,
            )
            zip_out = Path(args.zip_path).resolve()
            zip_out.parent.mkdir(parents=True, exist_ok=True)
            if res.get("zip_bytes"):
                zip_out.write_bytes(res["zip_bytes"])
            return {
                "clients": matched_holders,
                "format": fmt,
                "artifacts": {"zip": str(zip_out)},
                "items": [
                    {k: v for k, v in it.items() if k not in ("data", "pptx_bytes")}
                    for it in res.get("items", [])
                ],
                "errors": res.get("errors", []),
            }, {}

        out_dir = Path(args.output_dir or Path.cwd()).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        targets = build_batch_pptx_targets(matched_holders, df_contrats)
        generated_files: list[dict[str, Any]] = []
        for t in targets:
            sel = resolve_contract_selection(dataset, client=t["client_name"], contrat=t["contrat_num"])
            tri_a = tri_map.get(t["contrat_num"])
            surav_det = None if args.demo else get_suravenir_details_for_contract(t["contrat_num"])
            ctx = build_contract_pptx_context(
                client_name=sel["client_name"],
                contrat_num=sel["contrat_num"],
                df_contrats_all=df_contrats,
                df_allocations_all=df_allocations,
                df_contrat_selected=sel["df_contrat_selected"],
                df_allocations_client=sel["df_allocations_client"],
                df_contrat_agg=df_contrat_agg,
                tri_analysis=tri_a,
                preferred_source=pref_source,
                date_debut=eff_start,
                date_fin=eff_end,
                show_versements=show_v,
                show_arbitrages=show_a,
                auto_extract_tri=False,
                monthly_contribution=args.monthly,
                suravenir_details=surav_det,
            )
            entry: dict[str, Any] = {
                "client_name": sel["client_name"],
                "contrat_num": sel["contrat_num"],
                "enveloppe": sel["enveloppe"],
            }
            stem = f"Bilan_{sanitize_pptx_filename(sel['client_name'])}_{sanitize_pptx_filename(sel['contrat_num'])}_{date_tag}"
            if fmt in ("pptx", "both"):
                pptx_bytes = generate_contract_pptx(
                    client_name=sel["client_name"],
                    contrat_num=sel["contrat_num"],
                    df_contrat_sel=sel["df_contrat_selected"],
                    fig_typologie_simplifiee=ctx["fig_typologie_simplifiee"],
                    fig_supports=ctx["fig_supports"],
                    fig_waterfall_contract=ctx["fig_waterfall_contract"],
                    fig_waterfall_allocation=ctx["fig_waterfall_allocation"],
                    fig_all_funds=ctx["fig_all_funds"],
                    figures_by_class=ctx["figures_by_class"],
                    fig_evol=ctx["fig_evol"],
                    fig_projection_8ans=ctx["fig_projection_8ans"],
                    fig_projection_2ans=ctx["fig_projection_2ans"],
                    figures_by_class_2ans=ctx["figures_by_class_2ans"],
                    df_allocations_client=ctx["df_allocations_client"],
                    kpis=ctx["kpis"],
                    is_per=ctx["is_per"],
                    tri_analysis=ctx["tri_analysis"],
                    auto_extract_tri=False,
                    suravenir_details=ctx["suravenir_details"],
                )
                out_pptx = out_dir / f"{stem}.pptx"
                out_pptx.write_bytes(pptx_bytes)
                entry["pptx"] = str(out_pptx)
            if fmt in ("pdf", "both"):
                pdf_bytes = generate_contract_pdf_from_context(ctx, sel["df_contrat_selected"])
                out_pdf = out_dir / f"{stem}.pdf"
                out_pdf.write_bytes(pdf_bytes)
                entry["pdf"] = str(out_pdf)
                entry["pdf_page_count"] = count_pdf_pages(pdf_bytes)
            generated_files.append(entry)
        return {
            "clients": matched_holders,
            "format": fmt,
            "artifacts": {"files": generated_files},
            "nb_exported": len(generated_files),
        }, {}

    # Export contrat unique
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    contrat_num = selection["contrat_num"]
    tri_analysis = _load_tri_for_contract(df_contrats, contrat_num, demo_mode=args.demo)
    suravenir_details = None if args.demo else get_suravenir_details_for_contract(contrat_num)

    ctx = build_contract_pptx_context(
        client_name=selection["client_name"],
        contrat_num=contrat_num,
        df_contrats_all=df_contrats,
        df_allocations_all=df_allocations,
        df_contrat_selected=selection["df_contrat_selected"],
        df_allocations_client=selection["df_allocations_client"],
        df_contrat_agg=df_contrat_agg,
        tri_analysis=tri_analysis,
        preferred_source=pref_source,
        date_debut=eff_start,
        date_fin=eff_end,
        show_versements=show_v,
        show_arbitrages=show_a,
        auto_extract_tri=False,
        monthly_contribution=args.monthly,
        suravenir_details=suravenir_details,
    )
    artifacts_single: dict[str, Any] = {}
    out_dir_single = Path(args.output_dir or Path.cwd()).resolve()
    stem_single = f"Bilan_{sanitize_pptx_filename(selection['client_name'])}_{sanitize_pptx_filename(contrat_num)}_{date_tag}"
    slide_count: int | None = None
    pdf_page_count: int | None = None

    if fmt in ("pptx", "both"):
        pptx_bytes = generate_contract_pptx(
            client_name=selection["client_name"],
            contrat_num=contrat_num,
            df_contrat_sel=selection["df_contrat_selected"],
            fig_typologie_simplifiee=ctx["fig_typologie_simplifiee"],
            fig_supports=ctx["fig_supports"],
            fig_waterfall_contract=ctx["fig_waterfall_contract"],
            fig_waterfall_allocation=ctx["fig_waterfall_allocation"],
            fig_all_funds=ctx["fig_all_funds"],
            figures_by_class=ctx["figures_by_class"],
            fig_evol=ctx["fig_evol"],
            fig_projection_8ans=ctx["fig_projection_8ans"],
            fig_projection_2ans=ctx["fig_projection_2ans"],
            figures_by_class_2ans=ctx["figures_by_class_2ans"],
            df_allocations_client=ctx["df_allocations_client"],
            kpis=ctx["kpis"],
            is_per=ctx["is_per"],
            tri_analysis=ctx["tri_analysis"],
            auto_extract_tri=False,
            suravenir_details=ctx["suravenir_details"],
        )
        out_pptx = Path(args.output_pptx).resolve() if args.output_pptx else (out_dir_single / f"{stem_single}.pptx")
        out_pptx.parent.mkdir(parents=True, exist_ok=True)
        out_pptx.write_bytes(pptx_bytes)
        artifacts_single["pptx"] = str(out_pptx)
        class_slides_count = len(ctx.get("figures_by_class") or [])
        class_2ans_count = len(ctx.get("figures_by_class_2ans") or [])
        has_proj_8 = 1 if ctx.get("fig_projection_8ans") is not None else 0
        has_proj_2 = 1 if ctx.get("fig_projection_2ans") is not None else 0
        slide_count = 10 + class_slides_count + class_2ans_count + has_proj_8 + has_proj_2

    if fmt in ("pdf", "both"):
        pdf_bytes = generate_contract_pdf_from_context(ctx, selection["df_contrat_selected"])
        out_pdf = Path(args.output_pdf).resolve() if args.output_pdf else (out_dir_single / f"{stem_single}.pdf")
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        out_pdf.write_bytes(pdf_bytes)
        artifacts_single["pdf"] = str(out_pdf)
        pdf_page_count = count_pdf_pages(pdf_bytes)

    charts: dict[str, str] = {}
    if args.charts_dir:
        charts_dir = Path(args.charts_dir)
        for key, fig, kw in [
            ("composition_typologie_simplifiee", ctx.get("fig_typologie_simplifiee"), {"width_px": 900, "height_px": 620, "legend_bottom": True}),
            ("composition_supports", ctx.get("fig_supports"), {"width_px": 1000, "height_px": 680, "legend_bottom": True}),
            ("evolution_vl", ctx.get("fig_evol"), {"width_px": 1200, "height_px": 620, "legend_bottom": True}),
            ("waterfall_contrat", ctx.get("fig_waterfall_contract"), {"width_px": 1150, "height_px": 620}),
            ("waterfall_allocation", ctx.get("fig_waterfall_allocation"), {"width_px": 1200, "height_px": 640}),
            ("projection_2ans", ctx.get("fig_projection_2ans"), {"width_px": 1200, "height_px": 620, "legend_bottom": True}),
            ("projection_8ans", ctx.get("fig_projection_8ans"), {"width_px": 1200, "height_px": 620, "legend_bottom": True}),
        ]:
            saved = _save_chart_png(fig, charts_dir, f"{key}.png", **kw)
            if saved:
                charts[key] = saved

    kpis = _build_numeric_kpis(
        selection["df_contrat_selected"],
        ctx["source_context"],
        ctx["kpis"],
    )

    payload_single: dict[str, Any] = {
        "contract": _extract_contract_meta(selection, ctx["suravenir_details"]),
        "format": fmt,
        "kpis": kpis,
        "missing_funds_labels": ctx.get("missing_funds_labels", []),
        "latest_funds_file": ctx.get("latest_funds_file"),
        "artifacts": artifacts_single,
    }
    if slide_count is not None:
        payload_single["slide_count"] = slide_count
    if pdf_page_count is not None:
        payload_single["pdf_page_count"] = pdf_page_count
    return payload_single, charts


def _handle_sync(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Synchronise les exports Proxeema, PDF/détails Suravenir et historique fonds Quantalys."""
    has_explicit_target = any(
        [args.all, args.proxeema, args.suravenir, args.suravenir_details, args.fonds]
    )
    use_all = args.all or not has_explicit_target
    do_proxeema = use_all or args.proxeema
    do_suravenir_pdf = use_all or args.suravenir
    do_suravenir_details = (not do_suravenir_pdf) and args.suravenir_details
    do_fonds = use_all or args.fonds
    archive_previous = not args.no_archive

    prox_creds = load_proxeema_credentials()
    if not prox_creds.get("username") or not prox_creds.get("password"):
        raise RuntimeError(
            "Identifiants Proxeema absents du coffre ~/.01_suivi_av_per/proxeema_credentials.enc"
        )

    surav_creds = {"username": "", "password": ""}
    if do_suravenir_pdf or do_suravenir_details:
        surav_creds = load_suravenir_credentials()
        if not surav_creds.get("username") or not surav_creds.get("password"):
            raise RuntimeError(
                "Identifiants Suravenir absents du coffre ~/.01_suivi_av_per/suravenir_credentials.enc"
            )

    prox_token: str | None = None
    if do_proxeema or do_suravenir_pdf or do_suravenir_details:
        print("[proxeema] Authentification...", file=sys.stderr, flush=True)
        prox_token = authenticate_proxeema(prox_creds["username"], prox_creds["password"])
        print("[proxeema] Authentification OK", file=sys.stderr, flush=True)

    results: dict[str, Any] = {}

    if do_proxeema and prox_token is not None:
        try:
            print("[proxeema] Export Contrats & Supports...", file=sys.stderr, flush=True)
            res_p = fetch_and_save_proxeema_exports(prox_token, archive_previous=archive_previous)
            results["proxeema"] = {
                "status": "ok",
                "contrats_path": str(res_p["contrats_path"]),
                "contrats_size": res_p["contrats_size"],
                "supports_path": str(res_p["supports_path"]),
                "supports_size": res_p["supports_size"],
            }
            print("[proxeema] Export terminé", file=sys.stderr, flush=True)
        except Exception as exc:
            results["proxeema"] = {"status": "error", "error": str(exc)}

    if do_suravenir_pdf and prox_token is not None:
        try:
            def _on_surav_progress(idx: int, total: int, num_contrat: str, _titulaire: str) -> None:
                print(f"[suravenir] {idx}/{total} {num_contrat}", file=sys.stderr, flush=True)

            res_s = fetch_and_save_suravenir_pdfs(
                proxeema_token=prox_token,
                suravenir_username=surav_creds["username"],
                suravenir_password=surav_creds["password"],
                complete_situation=True,
                archive_previous=archive_previous,
                progress_callback=_on_surav_progress,
                fetch_details=True,
            )
            results["suravenir"] = {
                "status": "ok" if not res_s.get("errors") else "partial",
                "total": res_s.get("total", 0),
                "downloaded_count": len(res_s.get("downloaded") or []),
                "errors_count": len(res_s.get("errors") or []),
                "errors": res_s.get("errors") or [],
                "details_count": res_s.get("details_count", 0),
                "details_path": str(res_s["details_path"]) if res_s.get("details_path") else None,
                "details_errors": res_s.get("details_errors") or [],
                "pdf_dir": str(res_s["pdf_dir"]) if res_s.get("pdf_dir") else None,
            }
        except Exception as exc:
            results["suravenir"] = {"status": "error", "error": str(exc)}
    elif do_suravenir_details and prox_token is not None:
        try:
            def _on_surav_det_progress(idx: int, total: int, num_contrat: str, _titulaire: str) -> None:
                print(f"[suravenir-details] {idx}/{total} {num_contrat}", file=sys.stderr, flush=True)

            res_sd = fetch_and_save_suravenir_details(
                proxeema_token=prox_token,
                suravenir_username=surav_creds["username"],
                suravenir_password=surav_creds["password"],
                progress_callback=_on_surav_det_progress,
            )
            results["suravenir_details"] = {
                "status": "ok" if not res_sd.get("errors") else "partial",
                "total": res_sd.get("total", 0),
                "details_count": len(res_sd.get("details") or []),
                "errors_count": len(res_sd.get("errors") or []),
                "errors": res_sd.get("errors") or [],
                "details_path": str(res_sd["details_path"]) if res_sd.get("details_path") else None,
            }
        except Exception as exc:
            results["suravenir_details"] = {"status": "error", "error": str(exc)}

    if do_fonds:
        try:
            def _on_fonds_progress(step: int, total_steps: int, msg: str) -> None:
                print(f"[fonds] {step}/{total_steps} {msg}", file=sys.stderr, flush=True)

            res_f = fetch_and_save_quantalys_top10_csv(
                username=prox_creds["username"],
                password=prox_creds["password"],
                allocation_name=args.allocation_name,
                include_structured=args.include_structured,
                include_model_lists=not getattr(args, "no_model_lists", False),
                archive_previous=archive_previous,
                progress_callback=_on_fonds_progress,
            )
            results["fonds"] = {
                "status": "ok",
                "file_path": str(res_f["file_path"]),
                "size_bytes": res_f["size_bytes"],
                "line_count": res_f["line_count"],
                "allocation_name": res_f["allocation_name"],
                "allocation_id": res_f["allocation_id"],
                "source_supports_file": str(res_f["source_supports_file"]),
                "include_model_lists": res_f.get("include_model_lists", True),
                "model_lists_added_count": res_f.get("model_lists_added_count", 0),
                "unique_products_count": res_f["unique_products_count"],
                "resolved_count": len(res_f.get("resolved_funds") or []),
                "unresolved_count": len(res_f.get("unresolved_funds") or []),
                "unresolved_funds": res_f.get("unresolved_funds") or [],
                "min_portfolio_date": res_f.get("min_portfolio_date"),
                "max_portfolio_date": res_f.get("max_portfolio_date"),
            }
        except Exception as exc:
            results["fonds"] = {"status": "error", "error": str(exc)}

    return results, {}


# =============================================================================
# Opérations : Versements complémentaires, Arbitrages et Recherche de supports
# =============================================================================


def _resolve_full_contract_ref(selection: dict[str, Any]) -> str:
    """Retourne l'identifiant complet du contrat (ex: '9E 269197960') si disponible."""
    df_sel = selection.get("df_contrat_selected")
    if isinstance(df_sel, pd.DataFrame) and not df_sel.empty and "Identifiant du contrat" in df_sel.columns:
        raw_id = str(df_sel["Identifiant du contrat"].iloc[0] or "").strip()
        if raw_id and raw_id.lower() not in ("nan", "none"):
            return raw_id
    return str(selection.get("contrat_num") or "").strip()


def _load_catalogue_funds() -> list[dict[str, str]]:
    """Charge le catalogue des supports configuré dans `defaults/fonds_catalogue.json`."""
    cat_path = FONDS_CATALOGUE_FILE
    if not cat_path.exists():
        return []
    try:
        data = json.loads(cat_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [
                {
                    "nom": str(item.get("Nom", "")).strip(),
                    "isin": str(item.get("Code ISIN", "")).strip().upper(),
                }
                for item in data
                if item.get("Nom") or item.get("Code ISIN")
            ]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _infer_support_type(isin: str, nom: str, current_type: str = "") -> str:
    """Déduit un libellé de type raisonnable lorsque celui-ci n'est pas fourni."""
    clean = str(current_type or "").strip()
    if clean:
        return clean
    isin_u = str(isin or "").strip().upper()
    nom_l = str(nom or "").strip().lower()
    if isin_u in {"QUA000001322", "VIE00000CESR", "SUR000004095"} or "fonds euro" in nom_l or "actif général" in nom_l or "actif general" in nom_l:
        return "Support en euro"
    return "OPC"


def _build_fund_metadata_index(
    df_alloc_contract: pd.DataFrame,
    df_alloc_all: pd.DataFrame,
) -> dict[str, dict[str, str]]:
    """Indexe `{ISIN -> {nom, type}}` par priorité : contrat -> portefeuille global -> catalogue."""
    index: dict[str, dict[str, str]] = {}

    for item in _load_catalogue_funds():
        isin_u = item["isin"]
        if isin_u:
            index[isin_u] = {
                "nom": item["nom"] or isin_u,
                "type": _infer_support_type(isin_u, item["nom"]),
            }

    for df_src in (df_alloc_all, df_alloc_contract):
        if not isinstance(df_src, pd.DataFrame) or df_src.empty or "Code ISIN" not in df_src.columns:
            continue
        for _, row in df_src.iterrows():
            isin_u = str(row.get("Code ISIN") or "").strip().upper()
            if not isin_u:
                continue
            nom = str(row.get("Support") or "").strip()
            typ = str(row.get("Type") or "").strip()
            index[isin_u] = {
                "nom": nom or index.get(isin_u, {}).get("nom") or isin_u,
                "type": _infer_support_type(isin_u, nom, typ or index.get(isin_u, {}).get("type", "")),
            }
    return index


def _extract_contract_allocation_rows(df_alloc_contract: pd.DataFrame) -> list[dict[str, Any]]:
    """Retourne les lignes actuelles du contrat normalisées avec encours et poids."""
    if not isinstance(df_alloc_contract, pd.DataFrame) or df_alloc_contract.empty:
        return []
    work = df_alloc_contract.copy()
    work["Encours_num"] = to_numeric_amount(work["Encours en €"]).fillna(0.0)
    total_enc = float(work[work["Encours_num"] > 0]["Encours_num"].sum())
    rows: list[dict[str, Any]] = []
    for _, row in work.sort_values("Encours_num", ascending=False).iterrows():
        enc = float(row.get("Encours_num") or 0.0)
        rows.append(
            {
                "support": str(row.get("Support") or "").strip(),
                "isin": str(row.get("Code ISIN") or "").strip().upper(),
                "type": str(row.get("Type") or "").strip(),
                "encours": round(enc, 2),
                "poids_pct": round((enc / total_enc * 100.0) if total_enc > 0 and enc > 0 else 0.0, 2),
            }
        )
    return rows


def _parse_fund_alloc_args(
    spec_list: list[str] | None,
    json_arg: str | None,
    fund_index: dict[str, dict[str, str]],
    flag_name: str,
) -> list[dict[str, Any]]:
    """
    Parse les spécifications CLI (`ISIN=PCT`, `ISIN:PCT`, `ISIN=PCT:Libellé`)
    et/ou `--...-json` (`[{...}]` ou `@fichier.json`).
    """
    parsed: list[dict[str, Any]] = []

    if json_arg:
        raw_text = json_arg.strip()
        if raw_text.startswith("@"):
            json_path = Path(raw_text[1:]).expanduser()
            if not json_path.exists():
                raise ValueError(f"Fichier JSON introuvable pour {flag_name} : {json_path}")
            raw_text = json_path.read_text(encoding="utf-8")
        try:
            loaded = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON invalide pour {flag_name} : {exc}") from exc
        if not isinstance(loaded, list):
            raise ValueError(f"Le contenu JSON de {flag_name} doit être une liste d'objets.")
        for item in loaded:
            if not isinstance(item, dict):
                raise ValueError(f"Élément invalide dans {flag_name} : attendu un objet JSON.")
            isin_u = str(item.get("isin") or item.get("code_isin") or item.get("Code ISIN") or "").strip().upper()
            pct_raw = item.get("pourcentage", item.get("pct"))
            try:
                pct_val = float(str(pct_raw).replace(",", "."))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Pourcentage invalide dans {flag_name} pour '{isin_u or item}': {pct_raw}") from exc
            if pct_val <= 0:
                raise ValueError(f"Le pourcentage dans {flag_name} pour '{isin_u}' doit être > 0 (reçu {pct_val}).")
            meta = fund_index.get(isin_u, {})
            nom = str(item.get("nom") or item.get("support") or meta.get("nom") or isin_u).strip()
            typ = _infer_support_type(isin_u, nom, str(item.get("type") or meta.get("type") or ""))
            parsed.append({"isin": isin_u, "nom": nom, "type": typ, "pourcentage": round(pct_val, 4)})

    for spec in (spec_list or []):
        raw = str(spec or "").strip()
        if not raw:
            continue
        if "=" in raw:
            isin_part, rest = raw.split("=", 1)
            if ":" in rest:
                pct_part, label_part = rest.split(":", 1)
            else:
                pct_part, label_part = rest, ""
        elif ":" in raw:
            parts = raw.split(":", 2)
            isin_part = parts[0]
            pct_part = parts[1] if len(parts) > 1 else ""
            label_part = parts[2] if len(parts) > 2 else ""
        else:
            raise ValueError(
                f"Format invalide pour {flag_name} '{raw}'. Format attendu : ISIN=PCT (ex: QUA000001322=50)."
            )

        isin_u = isin_part.strip().upper()
        if not isin_u:
            raise ValueError(f"Code ISIN vide dans {flag_name} '{raw}'.")
        try:
            pct_val = float(pct_part.strip().rstrip("%").replace(",", "."))
        except ValueError as exc:
            raise ValueError(f"Pourcentage invalide dans {flag_name} '{raw}'.") from exc
        if pct_val <= 0:
            raise ValueError(f"Le pourcentage dans {flag_name} pour '{isin_u}' doit être > 0 (reçu {pct_val}).")

        meta = fund_index.get(isin_u, {})
        nom = label_part.strip() or meta.get("nom") or isin_u
        typ = _infer_support_type(isin_u, nom, meta.get("type", ""))
        parsed.append({"isin": isin_u, "nom": nom, "type": typ, "pourcentage": round(pct_val, 4)})

    return parsed


def _build_prorata_alloc(df_alloc_contract: pd.DataFrame) -> list[dict[str, Any]]:
    """Construit une allocation normalisée à 100 % au prorata des encours positifs du contrat."""
    rows = [r for r in _extract_contract_allocation_rows(df_alloc_contract) if r["encours"] > 0 and r["isin"]]
    if not rows:
        raise ValueError("Aucun support avec un encours positif et un code ISIN pour calculer le prorata.")
    total_enc = sum(r["encours"] for r in rows)
    scaled = [round(r["encours"] / total_enc * 100.0, 2) for r in rows]
    diff = round(100.0 - sum(scaled), 2)
    if diff != 0.0:
        idx_max = max(range(len(scaled)), key=lambda i: scaled[i])
        scaled[idx_max] = round(scaled[idx_max] + diff, 2)
    return [
        {
            "isin": r["isin"],
            "nom": r["support"] or r["isin"],
            "type": _infer_support_type(r["isin"], r["support"], r["type"]),
            "pourcentage": pct,
        }
        for r, pct in zip(rows, scaled)
        if pct > 0
    ]


def _build_divest_all_alloc(df_alloc_contract: pd.DataFrame) -> list[dict[str, Any]]:
    """Construit une liste de désinvestissement à 100 % sur tous les supports à encours positif."""
    rows = [r for r in _extract_contract_allocation_rows(df_alloc_contract) if r["encours"] > 0 and r["isin"]]
    if not rows:
        raise ValueError("Aucun support avec un encours positif à désinvestir sur ce contrat.")
    return [
        {
            "isin": r["isin"],
            "nom": r["support"] or r["isin"],
            "type": _infer_support_type(r["isin"], r["support"], r["type"]),
            "pourcentage": 100.0,
        }
        for r in rows
    ]


def _build_optional_fund_metadata_index(demo: bool = False) -> dict[str, dict[str, str]]:
    """Indexe `{ISIN -> {nom, type}}` sans échouer si le dossier d'exports CSV est vide."""
    df_alloc_all = pd.DataFrame()
    try:
        dataset = load_suivi_dataset(demo_mode=demo, include_history=False)
        df_alloc_all = dataset.get("df_allocations", pd.DataFrame())
    except Exception:
        df_alloc_all = pd.DataFrame()
    return _build_fund_metadata_index(pd.DataFrame(), df_alloc_all)


def _find_model_list_by_query(
    query: str,
    lists: list[dict[str, Any]] | None = None,
    operation_key: str | None = None,
) -> dict[str, Any]:
    """Recherche une liste de fonds type par `id` ou `nom` (exact puis partiel insensible à la casse)."""
    q = str(query or "").strip()
    if not q:
        raise ValueError("Identifiant ou nom de liste de fonds type requis.")
    all_lists = lists if lists is not None else load_model_lists(LISTES_FONDS_TYPES_FILE)
    pool = filter_model_lists_for_operation(all_lists, operation_key) if operation_key else all_lists
    if not pool:
        if operation_key and all_lists:
            op_label = OPERATION_TYPES.get(operation_key, operation_key)
            raise ValueError(f"Aucune liste de fonds type associée à l'opération '{op_label}'.")
        raise ValueError("Aucune liste de fonds type enregistrée.")

    q_low = q.lower()
    exact = [
        item
        for item in pool
        if str(item.get("id") or "").strip().lower() == q_low
        or str(item.get("nom") or "").strip().lower() == q_low
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        names = ", ".join(f"{x.get('nom')} (id={x.get('id')})" for x in exact)
        raise ValueError(f"Plusieurs listes correspondent exactement à '{q}' : {names}. Utilisez son `id`.")

    partial = [
        item
        for item in pool
        if q_low in str(item.get("id") or "").strip().lower()
        or q_low in str(item.get("nom") or "").strip().lower()
    ]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        names = ", ".join(f"{x.get('nom')} (id={x.get('id')})" for x in partial)
        raise ValueError(f"Plusieurs listes correspondent à '{q}' : {names}. Précisez le nom complet ou son `id`.")

    available = ", ".join(f"{x.get('nom')} (id={x.get('id')})" for x in pool)
    raise ValueError(f"Liste de fonds type '{q}' introuvable. Disponibles : {available}")


def _parse_operation_keys_arg(ops_args: list[str] | None) -> list[str]:
    """Parse une liste d'opérations autorisées (séparées par virgules ou répétables, ou 'all')."""
    if not ops_args:
        return list(ALL_OPERATION_KEYS)
    tokens: list[str] = []
    for raw in ops_args:
        for part in str(raw or "").split(","):
            tok = part.strip().lower()
            if tok:
                tokens.append(tok)
    if not tokens:
        return list(ALL_OPERATION_KEYS)
    if any(tok in {"all", "toutes", "tous", "*"} for tok in tokens):
        return list(ALL_OPERATION_KEYS)
    invalid = [tok for tok in tokens if tok not in OPERATION_TYPES]
    if invalid:
        valid_str = ", ".join(ALL_OPERATION_KEYS)
        raise ValueError(f"Opération(s) invalide(s) : {', '.join(invalid)}. Valeurs autorisées : {valid_str}, all.")
    ordered: list[str] = []
    for tok in tokens:
        if tok not in ordered:
            ordered.append(tok)
    return ordered


def _parse_model_list_funds_args(
    spec_list: list[str] | None,
    json_arg: str | None,
    fund_index: dict[str, dict[str, str]],
    flag_name: str,
) -> list[dict[str, Any]]:
    """Parse `--fonds` / `--add-fonds` (`ISIN`, `ISIN=PCT`, `ISIN:PCT`, `ISIN=PCT:Libellé`) et/ou `--fonds-json`."""
    parsed: list[dict[str, Any]] = []

    if json_arg:
        raw_text = json_arg.strip()
        if raw_text.startswith("@"):
            json_path = Path(raw_text[1:]).expanduser()
            if not json_path.exists():
                raise ValueError(f"Fichier JSON introuvable pour {flag_name} : {json_path}")
            raw_text = json_path.read_text(encoding="utf-8")
        try:
            loaded = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON invalide pour {flag_name} : {exc}") from exc
        if not isinstance(loaded, list):
            raise ValueError(f"Le contenu JSON de {flag_name} doit être une liste d'objets.")
        for item in loaded:
            if not isinstance(item, dict):
                raise ValueError(f"Élément invalide dans {flag_name} : attendu un objet JSON.")
            isin_u = str(item.get("Code ISIN") or item.get("isin") or item.get("code_isin") or "").strip().upper()
            pct_raw = item.get("Poids (%)")
            if pct_raw is None:
                pct_raw = item.get("poids_pct", item.get("pourcentage", item.get("pct", item.get("poids", 0.0))))
            try:
                pct_val = round(float(str(pct_raw).replace(",", ".")), 2)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Poids invalide dans {flag_name} pour '{isin_u or item}': {pct_raw}") from exc
            if pct_val < 0:
                raise ValueError(f"Le poids dans {flag_name} pour '{isin_u}' ne peut pas être négatif ({pct_val}).")
            meta = fund_index.get(isin_u, {})
            nom = str(item.get("Nom") or item.get("nom") or item.get("support") or meta.get("nom") or isin_u).strip()
            typ = _infer_support_type(isin_u, nom, str(item.get("Type") or item.get("type") or meta.get("type") or ""))
            if not isin_u:
                raise ValueError(f"Code ISIN manquant dans {flag_name}.")
            parsed.append({"Nom": nom, "Code ISIN": isin_u, "Type": typ, "Poids (%)": pct_val})

    for spec in (spec_list or []):
        raw = str(spec or "").strip()
        if not raw:
            continue
        custom_nom = ""
        pct_val = 0.0
        if "=" in raw:
            isin_part, rest = raw.split("=", 1)
            if ":" in rest:
                pct_part, custom_nom = rest.split(":", 1)
            else:
                pct_part = rest
            try:
                pct_val = round(float(pct_part.strip().replace(",", ".")), 2)
            except ValueError as exc:
                raise ValueError(f"Spécification invalide dans {flag_name} ('{raw}'). Poids attendu.") from exc
        elif ":" in raw:
            parts = raw.split(":", 2)
            isin_part = parts[0]
            try:
                pct_val = round(float(parts[1].strip().replace(",", ".")), 2)
            except ValueError as exc:
                raise ValueError(f"Spécification invalide dans {flag_name} ('{raw}').") from exc
            if len(parts) == 3:
                custom_nom = parts[2]
        else:
            isin_part = raw

        isin_u = isin_part.strip().upper()
        if not isin_u:
            raise ValueError(f"Code ISIN manquant dans {flag_name} ('{raw}').")
        if pct_val < 0:
            raise ValueError(f"Le poids dans {flag_name} pour '{isin_u}' ne peut pas être négatif ({pct_val}).")
        meta = fund_index.get(isin_u, {})
        nom = custom_nom.strip() or meta.get("nom") or isin_u
        typ = _infer_support_type(isin_u, nom, meta.get("type") or "")
        parsed.append({"Nom": nom, "Code ISIN": isin_u, "Type": typ, "Poids (%)": pct_val})

    return parsed


def _get_model_fund_weight(entry: dict[str, Any]) -> float:
    raw = entry.get("Poids (%)")
    if raw is None:
        raw = entry.get("poids_pct", entry.get("pourcentage", entry.get("poids", 0.0)))
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _resolve_model_list_alloc(
    liste_query: str,
    operation_key: str,
    fund_index: dict[str, dict[str, str]],
    equal_weight: bool = False,
    contrat_label: str = "",
    skip_blocked: bool = False,
    eligibility_data: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Convertit une liste de fonds type en allocation `[{isin, nom, type, pourcentage}]` pour une opération."""
    selected = _find_model_list_by_query(liste_query, operation_key=operation_key)
    raw_funds = [
        f
        for f in (selected.get("fonds") or [])
        if str(f.get("Code ISIN") or f.get("isin") or "").strip()
    ]
    if not raw_funds:
        raise ValueError(f"La liste '{selected.get('nom')}' ne contient aucun support.")

    blocked_items: list[dict[str, str]] = []
    if contrat_label:
        elig = (
            eligibility_data
            if isinstance(eligibility_data, dict)
            else load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)
        )
        allowed_funds: list[dict[str, Any]] = []
        for f in raw_funds:
            isin_u = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
            nom_f = str(f.get("Nom") or f.get("nom") or fund_index.get(isin_u, {}).get("nom") or isin_u).strip()
            st_val = get_fund_contract_status(isin_u, contrat_label, eligibility_data=elig)
            if st_val in ("ferme", "indisponible"):
                blocked_items.append({"isin": isin_u, "nom": nom_f, "statut": st_val})
            else:
                allowed_funds.append(f)

        if blocked_items:
            details = ", ".join(f"{b['nom']} ({b['isin']}) [{b['statut']}]" for b in blocked_items)
            if not skip_blocked:
                raise ValueError(
                    f"Support(s) fermé(s) ou indisponible(s) sur le contrat '{contrat_label}' "
                    f"dans la liste '{selected.get('nom')}' : {details}. "
                    "Ajoutez --skip-blocked pour les exclure et renormaliser les supports ouverts à 100 %."
                )
            if not allowed_funds:
                raise ValueError(
                    f"Aucun support ouvert sur le contrat '{contrat_label}' dans la liste '{selected.get('nom')}'."
                )
            raw_funds = allowed_funds

    if equal_weight:
        weights = normalize_weights_to_100([1.0] * len(raw_funds))
    else:
        positive = [(f, _get_model_fund_weight(f)) for f in raw_funds if _get_model_fund_weight(f) > 0]
        if not positive:
            weights = normalize_weights_to_100([1.0] * len(raw_funds))
        else:
            raw_funds = [f for f, _ in positive]
            weights = [w for _, w in positive]
            if abs(sum(weights) - 100.0) > 0.05:
                weights = normalize_weights_to_100(weights)

    alloc: list[dict[str, Any]] = []
    for f, pct in zip(raw_funds, weights):
        isin_u = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
        meta = fund_index.get(isin_u, {})
        nom = str(f.get("Nom") or f.get("nom") or meta.get("nom") or isin_u).strip()
        typ = _infer_support_type(isin_u, nom, str(f.get("Type") or f.get("type") or meta.get("type") or ""))
        alloc.append(
            {
                "isin": isin_u,
                "nom": nom,
                "type": typ,
                "pourcentage": round(float(pct), 2),
            }
        )
    meta_info: dict[str, Any] = {
        "id": selected.get("id"),
        "nom": selected.get("nom"),
        "description": selected.get("description", ""),
        "equipondere": bool(equal_weight),
    }
    if blocked_items:
        meta_info["supports_bloques_exclus"] = blocked_items
    return alloc, meta_info


def _handle_listes_fonds(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Gère le CRUD et la vérification d'éligibilité des listes de fonds types (`LISTES_FONDS_TYPES_FILE`)."""
    action = args.action
    all_lists = load_model_lists(LISTES_FONDS_TYPES_FILE)

    if action == "eligibility":
        elig_data = load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)
        query = args.id or args.nom
        fonds_map = elig_data.get("fonds") or {}
        if query:
            item = _find_model_list_by_query(query, lists=all_lists)
            target_isins = {
                str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
                for f in (item.get("fonds") or [])
            } - {""}
            fonds_map = {k: v for k, v in fonds_map.items() if k in target_isins}

        anomalies = [
            {
                "isin": isin,
                "nom": (meta or {}).get("nom", isin),
                "contrat": ctr,
                "statut": st_val,
            }
            for isin, meta in fonds_map.items()
            for ctr, st_val in ((meta or {}).get("statuts") or {}).items()
            if st_val in ("ferme", "indisponible")
        ]
        return {
            "action": "eligibility",
            "path": str(FONDS_ELIGIBILITE_CONTRATS_FILE),
            "updated_at": elig_data.get("updated_at", ""),
            "contrats": elig_data.get("contrats") or {},
            "fonds": fonds_map,
            "anomalies": anomalies,
        }, {}

    if action == "check-eligibility":
        if args.demo:
            raise ValueError("--action check-eligibility est indisponible en mode --demo.")
        pu, pp = _require_proxeema_creds()
        dataset = load_suivi_dataset(demo_mode=False, include_history=False)
        contracts = collect_distinct_contracts_from_df(dataset.get("df_contrats", pd.DataFrame()))
        if not contracts:
            raise ValueError("Aucun contrat trouvé dans les exports CSV locaux pour vérifier l'éligibilité.")

        query = args.id or args.nom
        target_lists = [_find_model_list_by_query(query, lists=all_lists)] if query else all_lists
        funds = collect_model_lists_funds(target_lists)
        if not funds:
            raise ValueError("Aucun support avec code ISIN dans les listes ciblées.")

        existing_elig = load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)

        def _on_elig_progress(step: int, total: int, msg: str) -> None:
            print(f"[quantalys-elig] {step}/{total} {msg}", file=sys.stderr, flush=True)

        res = check_quantalys_funds_contract_eligibility(
            username=pu,
            password=pp,
            funds=funds,
            contracts=contracts,
            existing_data=existing_elig,
            force_resolve_contracts=bool(args.force_resolve_contracts),
            progress_callback=_on_elig_progress,
        )
        if not args.no_save:
            save_funds_eligibility(res, FONDS_ELIGIBILITE_CONTRATS_FILE)
        return {
            "action": "check-eligibility",
            "path": str(FONDS_ELIGIBILITE_CONTRATS_FILE),
            "saved": not bool(args.no_save),
            **res,
        }, {}

    if action == "push-quantalys":
        if args.demo:
            raise ValueError("--action push-quantalys est indisponible en mode --demo.")
        pu, pp = _require_proxeema_creds()
        liste_id: str | None = None
        liste_nom: str | None = None
        if args.fonds or args.fonds_json:
            fund_index = _build_optional_fund_metadata_index(demo=False)
            funds = _parse_model_list_funds_args(args.fonds, args.fonds_json, fund_index, "--fonds")
            alloc_name = str(args.allocation_name or args.nom or "").strip()
            if not alloc_name:
                raise ValueError(
                    "Précisez --allocation-name ou --nom pour nommer l'allocation modèle sur Optimiz-Portfolio."
                )
        else:
            query = args.id or args.nom
            if not query:
                raise ValueError(
                    "Précisez --id / --nom d'une liste enregistrée, ou fournissez des supports via --fonds / --fonds-json."
                )
            item = _find_model_list_by_query(query, lists=all_lists)
            liste_id = str(item.get("id") or "")
            liste_nom = str(item.get("nom") or "")
            funds = list(item.get("fonds") or [])
            alloc_name = str(args.allocation_name or liste_nom).strip()

        elig_data = load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)
        contrat_nom_quantalys = ""
        if args.id_contrat is not None and int(args.id_contrat) > 0:
            for k_ctr, c_meta in (elig_data.get("contrats") or {}).items():
                try:
                    if int((c_meta or {}).get("id_contrat") or 0) == int(args.id_contrat):
                        contrat_nom_quantalys = str((c_meta or {}).get("nom_contrat_quantalys") or k_ctr).strip()
                        break
                except (TypeError, ValueError):
                    continue

        excluded_blocked_funds: list[dict[str, str]] = []
        if args.skip_blocked:
            if args.id_contrat is None or int(args.id_contrat) <= 0:
                raise ValueError("--skip-blocked nécessite --id-contrat (> 0) pour filtrer les supports disponibles.")
            filtered_funds: list[dict[str, Any]] = []
            for f in funds:
                isin_u = str(f.get("Code ISIN") or f.get("isin") or f.get("code_isin") or "").strip().upper()
                nom_f = str(f.get("Nom") or f.get("nom") or f.get("support") or isin_u).strip()
                st_val = get_fund_contract_status(isin_u, eligibility_data=elig_data, id_contrat=int(args.id_contrat))
                if st_val in ("ferme", "indisponible"):
                    excluded_blocked_funds.append({"isin": isin_u, "nom": nom_f, "statut": st_val})
                else:
                    filtered_funds.append(f)
            if not filtered_funds:
                raise ValueError(
                    f"Aucun support ouvert sur le contrat id={args.id_contrat} ({contrat_nom_quantalys or 'inconnu'})."
                )
            funds = filtered_funds

        def _on_push_progress(step: int, total: int, msg: str) -> None:
            print(f"[quantalys-push] {step}/{total} {msg}", file=sys.stderr, flush=True)

        res = push_quantalys_model_allocation(
            username=pu,
            password=pp,
            allocation_name=alloc_name,
            funds=funds,
            equal_weight=bool(args.equiponderer),
            id_contrat=args.id_contrat,
            contrat_name=contrat_nom_quantalys,
            progress_callback=_on_push_progress,
        )
        return {
            "action": "push-quantalys",
            "liste_id": liste_id,
            "liste_nom": liste_nom,
            "contrat_nom": contrat_nom_quantalys or None,
            "excluded_blocked_count": len(excluded_blocked_funds),
            "excluded_blocked_funds": excluded_blocked_funds,
            **res,
        }, {}

    if action == "list":
        filtered = (
            filter_model_lists_for_operation(all_lists, args.operation)
            if args.operation
            else all_lists
        )
        summaries = [
            {
                "id": item.get("id"),
                "nom": item.get("nom"),
                "description": item.get("description", ""),
                "operations": item.get("operations", []),
                "nb_fonds": len(item.get("fonds") or []),
                "poids_total_pct": model_list_total_weight(item),
                "fonds": item.get("fonds") or [],
            }
            for item in filtered
        ]
        return {
            "action": "list",
            "path": str(LISTES_FONDS_TYPES_FILE),
            "operation_filter": args.operation,
            "count": len(summaries),
            "listes": summaries,
            "operation_types_disponibles": OPERATION_TYPES,
        }, {}

    if action == "show":
        query = args.id or args.nom
        if not query:
            raise ValueError("Précisez --id ou --nom pour afficher une liste.")
        item = _find_model_list_by_query(query, lists=all_lists)
        elig_data = load_funds_eligibility(FONDS_ELIGIBILITE_CONTRATS_FILE)
        fonds_map = elig_data.get("fonds") or {}
        elig_par_fonds = {
            str(f.get("Code ISIN") or f.get("isin") or "").strip().upper(): (
                (fonds_map.get(str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()) or {}).get("statuts") or {}
            )
            for f in (item.get("fonds") or [])
            if str(f.get("Code ISIN") or f.get("isin") or "").strip()
        }
        return {
            "action": "show",
            "path": str(LISTES_FONDS_TYPES_FILE),
            "poids_total_pct": model_list_total_weight(item),
            "liste": item,
            "eligibilite_updated_at": elig_data.get("updated_at", ""),
            "eligibilite_par_fonds": elig_par_fonds,
        }, {}

    if action == "delete":
        query = args.id or args.nom
        if not query:
            raise ValueError("Précisez --id ou --nom pour supprimer une liste.")
        target = _find_model_list_by_query(query, lists=all_lists)
        target_id = str(target.get("id") or "")
        remaining = [x for x in all_lists if str(x.get("id") or "") != target_id]
        save_model_lists(remaining, LISTES_FONDS_TYPES_FILE)
        return {
            "action": "delete",
            "path": str(LISTES_FONDS_TYPES_FILE),
            "deleted": target,
            "remaining_count": len(remaining),
        }, {}

    if action == "save":
        existing: dict[str, Any] | None = None
        existing_idx: int | None = None
        lookup_keys = [k for k in (args.id, args.nom) if k]
        for key in lookup_keys:
            k_low = str(key).strip().lower()
            for idx, item in enumerate(all_lists):
                if (
                    str(item.get("id") or "").strip().lower() == k_low
                    or str(item.get("nom") or "").strip().lower() == k_low
                ):
                    existing = item
                    existing_idx = idx
                    break
            if existing is not None:
                break

        if existing is None and not args.nom:
            raise ValueError("Pour créer une nouvelle liste, précisez --nom.")

        fund_index = _build_optional_fund_metadata_index(demo=args.demo)

        if args.fonds or args.fonds_json:
            fonds = _parse_model_list_funds_args(args.fonds, args.fonds_json, fund_index, "--fonds")
        elif existing is not None:
            fonds = [dict(f) for f in (existing.get("fonds") or [])]
        else:
            fonds = []

        if args.add_fonds:
            add_items = _parse_model_list_funds_args(args.add_fonds, None, fund_index, "--add-fonds")
            by_isin = {
                str(f.get("Code ISIN") or f.get("isin") or "").strip().upper(): idx
                for idx, f in enumerate(fonds)
            }
            for item in add_items:
                isin_u = item["Code ISIN"]
                if isin_u in by_isin:
                    fonds[by_isin[isin_u]] = item
                else:
                    by_isin[isin_u] = len(fonds)
                    fonds.append(item)

        if args.remove_isin:
            rm_set = {str(x or "").strip().upper() for x in args.remove_isin if str(x or "").strip()}
            fonds = [
                f
                for f in fonds
                if str(f.get("Code ISIN") or f.get("isin") or "").strip().upper() not in rm_set
            ]

        if not fonds:
            raise ValueError("La liste doit contenir au moins un support (--fonds, --fonds-json ou --add-fonds).")

        # Déduplication par ISIN en conservant la dernière saisie
        dedup: list[dict[str, Any]] = []
        seen: dict[str, int] = {}
        for f in fonds:
            isin_u = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
            meta = fund_index.get(isin_u, {})
            nom = str(f.get("Nom") or f.get("nom") or meta.get("nom") or isin_u).strip()
            typ = _infer_support_type(isin_u, nom, str(f.get("Type") or f.get("type") or meta.get("type") or ""))
            cleaned = {
                "Nom": nom,
                "Code ISIN": isin_u,
                "Type": typ,
                "Poids (%)": round(_get_model_fund_weight(f), 2),
            }
            if isin_u in seen:
                dedup[seen[isin_u]] = cleaned
            else:
                seen[isin_u] = len(dedup)
                dedup.append(cleaned)
        fonds = dedup

        if args.equiponderer:
            norm_w = normalize_weights_to_100([1.0] * len(fonds))
            for f, w in zip(fonds, norm_w):
                f["Poids (%)"] = w
        elif args.normaliser:
            raw_w = [float(f.get("Poids (%)") or 0.0) for f in fonds]
            if sum(raw_w) <= 0:
                norm_w = normalize_weights_to_100([1.0] * len(fonds))
            else:
                norm_w = normalize_weights_to_100(raw_w)
            for f, w in zip(fonds, norm_w):
                f["Poids (%)"] = w

        total_w = round(sum(float(f.get("Poids (%)") or 0.0) for f in fonds), 2)
        if abs(total_w - 100.0) > 0.05:
            raise ValueError(
                f"La somme des poids de la liste doit être égale à 100 % (actuellement {total_w:.2f} %). "
                "Précisez ISIN=PCT ou utilisez --equiponderer / --normaliser."
            )

        new_nom = str(args.nom or (existing.get("nom") if existing else "")).strip()
        new_desc = (
            str(args.description).strip()
            if args.description is not None
            else str((existing or {}).get("description") or "").strip()
        )
        if args.operations:
            new_ops = _parse_operation_keys_arg(args.operations)
        elif existing is not None:
            new_ops = list(existing.get("operations") or ALL_OPERATION_KEYS)
        else:
            new_ops = list(ALL_OPERATION_KEYS)

        existing_ids = {
            str(x.get("id") or "")
            for idx, x in enumerate(all_lists)
            if idx != existing_idx and str(x.get("id") or "")
        }
        if existing is not None and not args.id:
            target_id = str(existing.get("id") or slugify_list_id(new_nom, existing_ids))
        elif args.id:
            target_id = str(args.id).strip()
            if target_id in existing_ids:
                raise ValueError(f"L'identifiant '{target_id}' est déjà utilisé par une autre liste.")
        else:
            target_id = slugify_list_id(new_nom, existing_ids)

        saved_entry = {
            "id": target_id,
            "nom": new_nom,
            "description": new_desc,
            "operations": new_ops,
            "fonds": fonds,
        }

        updated_lists = [dict(x) for x in all_lists]
        if existing_idx is not None:
            updated_lists[existing_idx] = saved_entry
            mode = "updated"
        else:
            updated_lists.append(saved_entry)
            mode = "created"

        persisted = save_model_lists(updated_lists, LISTES_FONDS_TYPES_FILE)
        final_entry = next((x for x in persisted if x.get("id") == target_id), saved_entry)
        return {
            "action": "save",
            "mode": mode,
            "path": str(LISTES_FONDS_TYPES_FILE),
            "poids_total_pct": model_list_total_weight(final_entry),
            "liste": final_entry,
        }, {}

    raise ValueError(f"Action inconnue : {action}")


def _resolve_local_sim_key(by_isin: dict[str, dict[str, Any]], fund: dict[str, Any]) -> str:
    """Résout la clé locale existante (y compris alias fonds euros QUA000001322 <-> VIE00000CESR/SUR000004095)."""
    key = fund["isin"] or fund["nom"]
    if key in by_isin:
        return key
    isin_u = str(fund.get("isin") or "").strip().upper()
    typ_l = str(fund.get("type") or "").strip().lower()
    if isin_u in {"QUA000001322", "VIE00000CESR", "SUR000004095"} or "euro" in typ_l:
        for k, row in by_isin.items():
            r_isin = str(row.get("isin") or "").strip().upper()
            r_typ = str(row.get("type") or "").strip().lower()
            if r_isin in {"QUA000001322", "VIE00000CESR", "SUR000004095"} or "euro" in r_typ:
                return k
    return key


def _simulate_versement_local(
    df_alloc_contract: pd.DataFrame,
    montant_brut: float,
    taux_frais: float,
    alloc: list[dict[str, Any]],
) -> dict[str, Any]:
    """Calcule la projection locale Avant / Après d'un versement complémentaire."""
    gross = round(float(montant_brut), 2)
    fee_rate = round(float(taux_frais), 2)
    if gross <= 0:
        raise ValueError("Le montant brut (--montant) doit être strictement positif.")
    if fee_rate < 0 or fee_rate >= 100:
        raise ValueError("Le taux de frais (--frais) doit être compris entre 0 et 100 %.")
    total_pct = round(sum(float(f["pourcentage"]) for f in alloc), 4)
    if abs(total_pct - 100.0) > 0.05:
        raise ValueError(f"La somme des pourcentages du versement doit valoir 100 % (actuellement {total_pct:.2f} %).")

    montant_net = round(gross * (1.0 - fee_rate / 100.0), 2)
    montant_frais = round(gross - montant_net, 2)

    cur_rows = _extract_contract_allocation_rows(df_alloc_contract)
    by_isin: dict[str, dict[str, Any]] = {}
    for r in cur_rows:
        key = r["isin"] or r["support"]
        if key in by_isin:
            by_isin[key]["encours_avant"] = round(by_isin[key]["encours_avant"] + r["encours"], 2)
        else:
            by_isin[key] = {
                "support": r["support"],
                "isin": r["isin"],
                "type": r["type"],
                "encours_avant": r["encours"],
                "versement_pct": 0.0,
                "versement_net": 0.0,
            }

    for f in alloc:
        key = _resolve_local_sim_key(by_isin, f)
        pct = float(f["pourcentage"])
        add_net = round(montant_net * pct / 100.0, 2)
        if key in by_isin:
            by_isin[key]["versement_pct"] = round(by_isin[key]["versement_pct"] + pct, 2)
            by_isin[key]["versement_net"] = round(by_isin[key]["versement_net"] + add_net, 2)
        else:
            by_isin[key] = {
                "support": f["nom"],
                "isin": f["isin"],
                "type": f["type"],
                "encours_avant": 0.0,
                "versement_pct": round(pct, 2),
                "versement_net": add_net,
            }

    tot_avant = round(sum(v["encours_avant"] for v in by_isin.values()), 2)
    lines = []
    for item in by_isin.values():
        enc_ap = round(item["encours_avant"] + item["versement_net"], 2)
        item["encours_apres"] = enc_ap
        item["poids_avant_pct"] = round((item["encours_avant"] / tot_avant * 100.0) if tot_avant > 0 else 0.0, 2)
        lines.append(item)
    tot_apres = round(sum(v["encours_apres"] for v in lines), 2)
    for item in lines:
        item["poids_apres_pct"] = round((item["encours_apres"] / tot_apres * 100.0) if tot_apres > 0 else 0.0, 2)
    lines.sort(key=lambda x: x["encours_apres"], reverse=True)

    return {
        "montant_brut": gross,
        "taux_frais_pct": fee_rate,
        "montant_frais": montant_frais,
        "montant_net": montant_net,
        "encours_avant": tot_avant,
        "encours_apres": tot_apres,
        "total_pct": round(total_pct, 2),
        "lines": lines,
    }


def _simulate_arbitrage_local(
    df_alloc_contract: pd.DataFrame,
    desinvest: list[dict[str, Any]],
    reinvest: list[dict[str, Any]],
) -> dict[str, Any]:
    """Calcule la simulation locale Avant / Après d'un arbitrage."""
    if not desinvest:
        raise ValueError("Aucun support à désinvestir n'a été spécifié (--desinvest / --desinvest-json / --desinvest-all).")
    if not reinvest:
        raise ValueError("Aucun support à réinvestir n'a été spécifié (--reinvest / --reinvest-json).")

    for f_out in desinvest:
        if float(f_out["pourcentage"]) > 100.0 + 1e-6:
            raise ValueError(f"Désinvestissement > 100 % pour '{f_out['isin']}'.")
    total_reinv_pct = round(sum(float(f["pourcentage"]) for f in reinvest), 4)
    if abs(total_reinv_pct - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de réinvestissement doit valoir 100 % (actuellement {total_reinv_pct:.2f} %)."
        )

    cur_rows = _extract_contract_allocation_rows(df_alloc_contract)
    by_isin: dict[str, dict[str, Any]] = {}
    for r in cur_rows:
        key = r["isin"] or r["support"]
        if key in by_isin:
            by_isin[key]["encours_avant"] = round(by_isin[key]["encours_avant"] + r["encours"], 2)
        else:
            by_isin[key] = {
                "support": r["support"],
                "isin": r["isin"],
                "type": r["type"],
                "encours_avant": r["encours"],
                "desinvest_pct": 0.0,
                "montant_desinvesti": 0.0,
                "reinvest_pct": 0.0,
                "montant_reinvesti": 0.0,
            }

    for f_out in desinvest:
        key = _resolve_local_sim_key(by_isin, f_out)
        if key not in by_isin:
            by_isin[key] = {
                "support": f_out["nom"],
                "isin": f_out["isin"],
                "type": f_out["type"],
                "encours_avant": 0.0,
                "desinvest_pct": 0.0,
                "montant_desinvesti": 0.0,
                "reinvest_pct": 0.0,
                "montant_reinvesti": 0.0,
            }
        pct = min(100.0, round(by_isin[key]["desinvest_pct"] + float(f_out["pourcentage"]), 2))
        by_isin[key]["desinvest_pct"] = pct
        by_isin[key]["montant_desinvesti"] = round(by_isin[key]["encours_avant"] * pct / 100.0, 2)

    montant_arbitre = round(sum(v["montant_desinvesti"] for v in by_isin.values()), 2)

    for f_in in reinvest:
        key = _resolve_local_sim_key(by_isin, f_in)
        pct = float(f_in["pourcentage"])
        add_eur = round(montant_arbitre * pct / 100.0, 2)
        if key in by_isin:
            by_isin[key]["reinvest_pct"] = round(by_isin[key]["reinvest_pct"] + pct, 2)
            by_isin[key]["montant_reinvesti"] = round(by_isin[key]["montant_reinvesti"] + add_eur, 2)
        else:
            by_isin[key] = {
                "support": f_in["nom"],
                "isin": f_in["isin"],
                "type": f_in["type"],
                "encours_avant": 0.0,
                "desinvest_pct": 0.0,
                "montant_desinvesti": 0.0,
                "reinvest_pct": round(pct, 2),
                "montant_reinvesti": add_eur,
            }

    tot_avant = round(sum(v["encours_avant"] for v in by_isin.values()), 2)
    lines = []
    for item in by_isin.values():
        enc_ap = round(max(0.0, item["encours_avant"] - item["montant_desinvesti"]) + item["montant_reinvesti"], 2)
        item["encours_apres"] = enc_ap
        item["poids_avant_pct"] = round((item["encours_avant"] / tot_avant * 100.0) if tot_avant > 0 else 0.0, 2)
        lines.append(item)
    tot_apres = round(sum(v["encours_apres"] for v in lines), 2)
    for item in lines:
        item["poids_apres_pct"] = round((item["encours_apres"] / tot_apres * 100.0) if tot_apres > 0 else 0.0, 2)
    lines.sort(key=lambda x: x["encours_apres"], reverse=True)

    return {
        "montant_arbitre_estime": montant_arbitre,
        "total_reinvest_pct": round(total_reinv_pct, 2),
        "encours_avant": tot_avant,
        "encours_apres": tot_apres,
        "lines": lines,
    }


def _require_proxeema_creds() -> tuple[str, str]:
    creds = load_proxeema_credentials()
    if not creds.get("username") or not creds.get("password"):
        raise RuntimeError(
            "Identifiants Proxeema/Quantalys absents du coffre ~/.01_suivi_av_per/proxeema_credentials.enc"
        )
    return creds["username"], creds["password"]


def _require_suravenir_creds() -> tuple[str, str]:
    creds = load_suravenir_credentials()
    if not creds.get("username") or not creds.get("password"):
        raise RuntimeError(
            "Identifiants Suravenir Oriadys absents du coffre ~/.01_suivi_av_per/suravenir_credentials.enc"
        )
    return creds["username"], creds["password"]


def _require_apicil_creds() -> tuple[str, str]:
    creds = load_apicil_credentials()
    if not creds.get("username") or not creds.get("password"):
        raise RuntimeError(
            "Identifiants APICIL absents du coffre ~/.01_suivi_av_per/apicil_credentials.enc"
        )
    return creds["username"], creds["password"]


def _strip_binary_fields(result: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in result.items()
        if k not in ("pdf_bytes", "edition_pdf_bytes", "bulletin_pdf_bytes", "_session", "_raw_ibans")
    }


def _resolve_pdf_output_path(path_arg: str, default_dir: Path, default_filename: str) -> Path:
    if path_arg.strip().lower() == "auto":
        return (default_dir / default_filename).resolve()
    p = Path(path_arg).expanduser().resolve()
    if p.exists() and p.is_dir():
        return p / default_filename
    return p


def _handle_versement_context(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()

    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "local_allocation": _extract_contract_allocation_rows(selection["df_allocations_client"]),
    }

    fetch_sura = (args.suravenir or is_suravenir) and not args.no_suravenir and not args.demo
    if fetch_sura:
        if not is_suravenir:
            raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : impossible de lire Oriadys.")
        su_user, su_pass = _require_suravenir_creds()
        print(f"[suravenir] Lecture contexte VE pour {full_ref}...", file=sys.stderr, flush=True)
        out["suravenir_context"] = fetch_suravenir_ve_context(su_user, su_pass, full_ref)

    if args.quantalys:
        if args.demo:
            raise ValueError("--quantalys indisponible en mode --demo.")
        pu, pp = _require_proxeema_creds()
        print(f"[quantalys] Lecture allocation pour {full_ref}...", file=sys.stderr, flush=True)
        out["quantalys_context"] = import_quantalys_contract_allocation(pu, pp, full_ref)

    return out, {}


def _handle_versement(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    df_alloc_cli = selection["df_allocations_client"]
    df_alloc_all = dataset["df_allocations"]
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()
    is_apicil = "APICIL" in selection["partenaire"].upper()

    fund_index = _build_fund_metadata_index(df_alloc_cli, df_alloc_all)
    model_meta: dict[str, Any] | None = None
    if args.prorata:
        if args.alloc or args.alloc_json or args.liste_type:
            raise ValueError("Ne combinez pas --prorata avec --alloc, --alloc-json ou --liste-type.")
        alloc = _build_prorata_alloc(df_alloc_cli)
    elif args.liste_type:
        if args.alloc or args.alloc_json:
            raise ValueError("Ne combinez pas --liste-type avec --alloc ou --alloc-json.")
        alloc, model_meta = _resolve_model_list_alloc(
            args.liste_type,
            "versement_complementaire",
            fund_index,
            equal_weight=bool(args.equiponderer),
            contrat_label=selection["contrat_label"],
            skip_blocked=bool(args.skip_blocked),
        )
    else:
        alloc = _parse_fund_alloc_args(args.alloc, args.alloc_json, fund_index, "--alloc")
        if not alloc:
            raise ValueError(
                "Précisez la répartition du versement avec --alloc ISIN=PCT, --alloc-json, --prorata ou --liste-type."
            )

    if args.attach_annexe and not args.annexe_pdf:
        raise ValueError("L'option --attach-annexe nécessite --annexe-pdf pour générer l'annexe PDF à joindre.")

    local_sim = _simulate_versement_local(df_alloc_cli, args.montant, args.frais, alloc)
    artifacts: dict[str, Any] = {}
    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "repartition_demandee": alloc,
        "local_simulation": local_sim,
    }
    if model_meta is not None:
        out["liste_type_utilisee"] = model_meta

    annexe_bytes: bytes | None = None
    annexe_filename: str | None = None
    if args.annexe_pdf:
        if args.demo:
            raise ValueError("--annexe-pdf (Quantalys) indisponible en mode --demo.")
        pu, pp = _require_proxeema_creds()
        titulaire = (args.titulaire or selection["client_name"]).strip()

        def _on_q_progress(step: int, total: int, msg: str) -> None:
            print(f"[quantalys] {step}/{total} {msg}", file=sys.stderr, flush=True)

        q_res = project_versement_complementaire_annexe(
            username=pu,
            password=pp,
            numero_contrat=full_ref,
            titulaire=titulaire,
            montant_brut=float(args.montant),
            taux_frais=float(args.frais),
            repartition_fonds=alloc,
            cotitulaire=args.cotitulaire or "",
            cleanup_projection=not args.keep_projection,
            progress_callback=_on_q_progress,
        )
        annexe_bytes = q_res.get("pdf_bytes")
        annexe_filename = q_res.get("filename") or f"Annexe_Fiche_Conseil_{_slugify(full_ref)}.pdf"
        if annexe_bytes:
            annexe_path = _resolve_pdf_output_path(
                args.annexe_pdf,
                Path(BASE_EXPORTS_PATH) / "05_Annexes_Fiche_Conseil",
                annexe_filename,
            )
            annexe_path.parent.mkdir(parents=True, exist_ok=True)
            annexe_path.write_bytes(annexe_bytes)
            artifacts["annexe_pdf"] = str(annexe_path)
            artifacts["annexe_pdf_size_bytes"] = len(annexe_bytes)
        out["quantalys"] = _strip_binary_fields(q_res)

    run_suravenir = bool(args.suravenir or args.save)
    if run_suravenir:
        if args.demo:
            raise ValueError("Les appels Oriadys Suravenir sont indisponibles en mode --demo.")
        if not is_suravenir:
            raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : opération Oriadys impossible.")
        su_user, su_pass = _require_suravenir_creds()
        dry_run = not bool(args.save)

        attachments: list[dict[str, Any]] = []
        if not dry_run:
            if args.attach_annexe and annexe_bytes and annexe_filename:
                attachments.append(
                    {"filename": annexe_filename, "content": annexe_bytes, "piece_type": "DIVERS"}
                )
            if args.attach_origine:
                orig_path = Path(args.attach_origine).expanduser().resolve()
                if not orig_path.exists():
                    raise ValueError(f"Fichier justificatif d'origine des fonds introuvable : {orig_path}")
                attachments.append(
                    {
                        "filename": orig_path.name,
                        "content": orig_path.read_bytes(),
                        "piece_type": "ORIGINE_FONDS",
                    }
                )

        per_ded_arg: bool | None = None
        if args.per_deductible:
            per_ded_arg = True
        elif args.no_per_deductible:
            per_ded_arg = False

        def _on_s_progress(step: int, total: int, msg: str) -> None:
            print(f"[suravenir] {step}/{total} {msg}", file=sys.stderr, flush=True)

        sura_res = prepare_and_save_suravenir_versement_draft(
            username=su_user,
            password=su_pass,
            contract_reference=full_ref,
            montant_brut=float(args.montant),
            taux_frais=float(args.frais),
            repartition_fonds=alloc,
            code_motif_versement=args.motif,
            iban_id=args.iban_id,
            per_deductible=per_ded_arg,
            per_code_regime_fiscal=args.per_regime,
            attachments=attachments or None,
            dry_run=dry_run,
            progress_callback=_on_s_progress,
        )
        recap_bytes = sura_res.get("edition_pdf_bytes")
        if args.save_recap_pdf and recap_bytes:
            recap_name = sura_res.get("edition_pdf_filename") or f"Recapitulatif_VE_Suravenir_{_slugify(full_ref)}.pdf"
            recap_path = _resolve_pdf_output_path(args.save_recap_pdf, Path.cwd(), recap_name)
            recap_path.parent.mkdir(parents=True, exist_ok=True)
            recap_path.write_bytes(recap_bytes)
            artifacts["suravenir_recap_pdf"] = str(recap_path)
            artifacts["suravenir_recap_pdf_size_bytes"] = len(recap_bytes)

        sura_clean = _strip_binary_fields(sura_res)
        if isinstance(sura_clean.get("save_payload_preview"), dict):
            prev = json.loads(json.dumps(sura_clean["save_payload_preview"]))
            if isinstance(prev.get("versement"), dict) and isinstance(prev["versement"].get("iban"), dict):
                prev["versement"]["iban"]["numeroBban"] = "***MASKED***"
            sura_clean["save_payload_preview"] = prev
        out["suravenir"] = sura_clean

    out["artifacts"] = artifacts
    return out, {}


def _handle_versement_programme_context(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()
    is_apicil = "APICIL" in selection["partenaire"].upper()

    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "local_allocation": _extract_contract_allocation_rows(selection["df_allocations_client"]),
    }

    fetch_sura = (args.suravenir or is_suravenir) and not args.no_suravenir and not args.demo
    fetch_ap = (args.apicil or is_apicil) and not args.no_apicil and not args.demo
    if fetch_sura:
        if not is_suravenir:
            raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : impossible de lire Oriadys.")
        su_user, su_pass = _require_suravenir_creds()
        print(f"[suravenir] Lecture contexte VP pour {full_ref}...", file=sys.stderr, flush=True)
        out["suravenir_context"] = fetch_suravenir_vp_context(su_user, su_pass, full_ref)
    if fetch_ap:
        if not is_apicil:
            raise ValueError(f"Contrat non APICIL ({selection['partenaire']}) : impossible de lire APICIL Hub.")
        ap_user, ap_pass = _require_apicil_creds()
        print(f"[apicil] Lecture contexte VP pour {full_ref}...", file=sys.stderr, flush=True)
        ap_ctx = fetch_apicil_vp_context(ap_user, ap_pass, full_ref, otp=args.otp)
        out["apicil_context"] = _strip_binary_fields(ap_ctx)

    return out, {}


def _handle_versement_programme(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    df_alloc_cli = selection["df_allocations_client"]
    df_alloc_all = dataset["df_allocations"]
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()
    is_apicil = "APICIL" in selection["partenaire"].upper()
    run_suravenir = bool(args.suravenir or (args.save and is_suravenir))
    run_apicil = bool(args.apicil or (args.save and is_apicil))

    artifacts: dict[str, Any] = {}
    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "operation": "versement_programme",
    }

    if args.suspend:
        out["action"] = "suspend"
        if run_suravenir:
            if args.demo:
                raise ValueError("Les appels Oriadys Suravenir sont indisponibles en mode --demo.")
            if not is_suravenir:
                raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : opération Oriadys impossible.")
            su_user, su_pass = _require_suravenir_creds()
            dry_run = not bool(args.save)
            print(f"[suravenir] Suspension du versement programmé pour {full_ref}...", file=sys.stderr, flush=True)
            sura_res = suspend_suravenir_vp_draft(
                username=su_user,
                password=su_pass,
                contract_reference=full_ref,
                dry_run=dry_run,
            )
            sura_clean = _strip_binary_fields(sura_res)
            if isinstance(sura_clean.get("save_payload_preview"), dict):
                prev = json.loads(json.dumps(sura_clean["save_payload_preview"]))
                if (
                    isinstance(prev.get("versementProgramme"), dict)
                    and isinstance(prev["versementProgramme"].get("iban"), dict)
                ):
                    prev["versementProgramme"]["iban"]["numeroBban"] = "***MASKED***"
                sura_clean["save_payload_preview"] = prev
            out["suravenir"] = sura_clean
        if run_apicil:
            if args.demo:
                raise ValueError("Les appels APICIL Hub sont indisponibles en mode --demo.")
            if not is_apicil:
                raise ValueError(f"Contrat non APICIL ({selection['partenaire']}) : opération APICIL impossible.")
            ap_user, ap_pass = _require_apicil_creds()
            dry_run = not bool(args.save)
            print(f"[apicil] Suspension du versement programmé pour {full_ref}...", file=sys.stderr, flush=True)
            ap_susp = suspend_apicil_vp_draft(
                apicil_username=ap_user,
                apicil_password=ap_pass,
                contrat_id=full_ref,
                type_signature=args.type_signature,
                dry_run=dry_run,
                otp=args.otp,
            )
            bul_bytes = ap_susp.get("bulletin_pdf_bytes")
            if args.save_recap_pdf and bul_bytes:
                bul_name = ap_susp.get("bulletin_pdf_filename") or f"Bulletin_Suspension_VP_APICIL_{_slugify(full_ref)}.pdf"
                bul_path = _resolve_pdf_output_path(args.save_recap_pdf, Path.cwd(), bul_name)
                bul_path.parent.mkdir(parents=True, exist_ok=True)
                bul_path.write_bytes(bul_bytes)
                artifacts["apicil_bulletin_pdf"] = str(bul_path)
                artifacts["apicil_bulletin_pdf_size_bytes"] = len(bul_bytes)
            out["apicil"] = _strip_binary_fields(ap_susp)
        if not run_suravenir and not run_apicil:
            out["local_simulation"] = {
                "statut": "SUSPENDU (simulation locale)",
                "note": "Ajoutez --suravenir / --apicil (contrôle dry-run) ou --save (enregistrement en attente).",
            }
        out["artifacts"] = artifacts
        return out, {}

    if args.montant is None or float(args.montant) <= 0:
        raise ValueError("Précisez --montant (> 0) pour mettre en place/modifier un versement programmé, ou --suspend.")

    fund_index = _build_fund_metadata_index(df_alloc_cli, df_alloc_all)
    model_meta: dict[str, Any] | None = None
    if args.prorata:
        if args.alloc or args.alloc_json or args.liste_type:
            raise ValueError("Ne combinez pas --prorata avec --alloc, --alloc-json ou --liste-type.")
        alloc = _build_prorata_alloc(df_alloc_cli)
    elif args.liste_type:
        if args.alloc or args.alloc_json:
            raise ValueError("Ne combinez pas --liste-type avec --alloc ou --alloc-json.")
        alloc, model_meta = _resolve_model_list_alloc(
            args.liste_type,
            "versement_programme",
            fund_index,
            equal_weight=bool(args.equiponderer),
            contrat_label=selection["contrat_label"],
            skip_blocked=bool(args.skip_blocked),
        )
    else:
        alloc = _parse_fund_alloc_args(args.alloc, args.alloc_json, fund_index, "--alloc")
        if not alloc:
            raise ValueError(
                "Précisez la répartition du versement programmé avec --alloc ISIN=PCT, --alloc-json, --prorata ou --liste-type."
            )

    periodicite = str(args.periodicite or "mensuelle").strip().lower()
    freq_map = {"mensuelle": 12, "trimestrielle": 4, "semestrielle": 2, "annuelle": 1}
    if periodicite not in freq_map:
        raise ValueError(f"Périodicité invalide : {periodicite}.")
    nb_ech_an = freq_map[periodicite]
    montant_annuel_brut = round(float(args.montant) * nb_ech_an, 2)

    if args.date_effet:
        date_effet = str(args.date_effet).strip()
    else:
        today = datetime.date.today()
        date_effet = (today.replace(day=1) + datetime.timedelta(days=32)).replace(day=10).isoformat()

    local_sim = _simulate_versement_local(df_alloc_cli, args.montant, args.frais, alloc)
    out.update(
        {
            "action": "setup_or_update",
            "periodicite": periodicite,
            "date_effet_prochain_versement": date_effet,
            "nb_echeances_par_an": nb_ech_an,
            "montant_annuel_brut": montant_annuel_brut,
            "ajustement_vp": bool(args.ajustement),
            "repartition_demandee": alloc,
            "local_simulation": local_sim,
        }
    )
    if model_meta is not None:
        out["liste_type_utilisee"] = model_meta

    if run_suravenir:
        if args.demo:
            raise ValueError("Les appels Oriadys Suravenir sont indisponibles en mode --demo.")
        if not is_suravenir:
            raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : opération Oriadys impossible.")
        su_user, su_pass = _require_suravenir_creds()
        dry_run = not bool(args.save)

        attachments: list[dict[str, Any]] = []
        if not dry_run:
            if args.attach_origine:
                orig_path = Path(args.attach_origine).expanduser().resolve()
                if not orig_path.exists():
                    raise ValueError(f"Fichier justificatif d'origine des fonds introuvable : {orig_path}")
                attachments.append(
                    {
                        "filename": orig_path.name,
                        "content": orig_path.read_bytes(),
                        "piece_type": "ORIGINE_FONDS",
                    }
                )
            for divers_spec in (args.attach_divers or []):
                div_path = Path(divers_spec).expanduser().resolve()
                if not div_path.exists():
                    raise ValueError(f"Pièce jointe DIVERS introuvable : {div_path}")
                attachments.append(
                    {
                        "filename": div_path.name,
                        "content": div_path.read_bytes(),
                        "piece_type": "DIVERS",
                    }
                )

        per_ded_arg: bool | None = None
        if args.per_deductible:
            per_ded_arg = True
        elif args.no_per_deductible:
            per_ded_arg = False

        def _on_s_progress(step: int, total: int, msg: str) -> None:
            print(f"[suravenir-vp] {step}/{total} {msg}", file=sys.stderr, flush=True)

        sura_res = prepare_and_save_suravenir_vp_draft(
            username=su_user,
            password=su_pass,
            contract_reference=full_ref,
            periodicite_versement=periodicite.upper(),
            date_effet_prochain_versement=date_effet,
            montant_brut=float(args.montant),
            taux_frais=float(args.frais),
            repartition_fonds=alloc,
            iban_id=args.iban_id,
            ajustement_vp=bool(args.ajustement),
            per_deductible=per_ded_arg,
            per_code_regime_fiscal=args.per_regime,
            attachments=attachments or None,
            dry_run=dry_run,
            progress_callback=_on_s_progress,
        )
        recap_bytes = sura_res.get("edition_pdf_bytes")
        if args.save_recap_pdf and recap_bytes:
            recap_name = sura_res.get("edition_pdf_filename") or f"Recapitulatif_VP_Suravenir_{_slugify(full_ref)}.pdf"
            recap_path = _resolve_pdf_output_path(args.save_recap_pdf, Path.cwd(), recap_name)
            recap_path.parent.mkdir(parents=True, exist_ok=True)
            recap_path.write_bytes(recap_bytes)
            artifacts["suravenir_recap_pdf"] = str(recap_path)
            artifacts["suravenir_recap_pdf_size_bytes"] = len(recap_bytes)

        sura_clean = _strip_binary_fields(sura_res)
        if isinstance(sura_clean.get("save_payload_preview"), dict):
            prev = json.loads(json.dumps(sura_clean["save_payload_preview"]))
            if (
                isinstance(prev.get("versementProgramme"), dict)
                and isinstance(prev["versementProgramme"].get("iban"), dict)
            ):
                prev["versementProgramme"]["iban"]["numeroBban"] = "***MASKED***"
            sura_clean["save_payload_preview"] = prev
        out["suravenir"] = sura_clean

    if run_apicil:
        if args.demo:
            raise ValueError("Les appels APICIL Hub sont indisponibles en mode --demo.")
        if not is_apicil:
            raise ValueError(f"Contrat non APICIL ({selection['partenaire']}) : opération APICIL impossible.")
        ap_user, ap_pass = _require_apicil_creds()
        dry_run = not bool(args.save)
        per_ded_ap: bool | None = None
        if args.per_deductible:
            per_ded_ap = True
        elif args.no_per_deductible:
            per_ded_ap = False

        def _on_ap_vp_progress(step: int, total: int, msg: str) -> None:
            print(f"[apicil-vp] {step}/{total} {msg}", file=sys.stderr, flush=True)

        ap_res = prepare_and_save_apicil_vp_draft(
            apicil_username=ap_user,
            apicil_password=ap_pass,
            contrat_id=full_ref,
            periodicite_versement=periodicite.upper(),
            montant_brut=float(args.montant),
            repartition_fonds=alloc,
            quantieme=(int(args.quantieme) if args.quantieme is not None else None),
            taux_frais=float(args.frais),
            origine_fonds_key=args.origine_fonds,
            per_deductible=per_ded_ap,
            per_type_deductibilite=args.per_regime or "1",
            type_signature=args.type_signature,
            dry_run=dry_run,
            otp=args.otp,
            progress_callback=_on_ap_vp_progress,
        )
        bul_bytes = ap_res.get("bulletin_pdf_bytes")
        if args.save_recap_pdf and bul_bytes:
            bul_name = ap_res.get("bulletin_pdf_filename") or f"Bulletin_VP_APICIL_{_slugify(full_ref)}.pdf"
            bul_path = _resolve_pdf_output_path(args.save_recap_pdf, Path.cwd(), bul_name)
            bul_path.parent.mkdir(parents=True, exist_ok=True)
            bul_path.write_bytes(bul_bytes)
            artifacts["apicil_bulletin_pdf"] = str(bul_path)
            artifacts["apicil_bulletin_pdf_size_bytes"] = len(bul_bytes)
        out["apicil"] = _strip_binary_fields(ap_res)

    if args.fiche_conseil_pdf:
        from fiche_conseil_vp_ui import generate_fiche_conseil_vp_pdf

        eff_per_ded_fiche = True
        if args.no_per_deductible:
            eff_per_ded_fiche = False
        elif args.per_deductible:
            eff_per_ded_fiche = True
        ctr_row_dict = selection["df_contrat_selected"].iloc[0].to_dict() if not selection["df_contrat_selected"].empty else {}
        ctr_row_dict.setdefault("Titulaire(s)", selection["client_name"])
        ctr_row_dict.setdefault("N° de contrat", selection["contrat_num"])
        ctr_row_dict.setdefault("Enveloppe", selection["enveloppe"])
        ctr_row_dict.setdefault("Contrat", selection["contrat_label"])
        ctr_row_dict.setdefault("Partenaire", selection["partenaire"])
        fiche_res = generate_fiche_conseil_vp_pdf(
            contract_info=ctr_row_dict,
            repartition_payload=alloc,
            periodicite_code=periodicite.upper(),
            montant_brut=float(args.montant),
            operation_type=str(args.fiche_mode or "mise_en_place"),
            profile=str(args.fiche_profil or "equilibre"),
            horizon=str(args.fiche_horizon or "> 8 ans"),
            objectives=args.fiche_objectifs,
            remarque_objectifs=str(args.fiche_remarque or ""),
            cosouscripteur=str(args.fiche_cosouscripteur or ""),
            per_deductible=eff_per_ded_fiche,
        )
        fiche_path = _resolve_pdf_output_path(args.fiche_conseil_pdf, Path.cwd(), fiche_res["filename"])
        fiche_path.parent.mkdir(parents=True, exist_ok=True)
        fiche_path.write_bytes(fiche_res["pdf_bytes"])
        artifacts["fiche_conseil_vp_pdf"] = str(fiche_path)
        artifacts["fiche_conseil_vp_pdf_size_bytes"] = len(fiche_res["pdf_bytes"])
        artifacts["fiche_conseil_vp_envelope"] = fiche_res["envelope"]

    out["artifacts"] = artifacts
    return out, {}


def _handle_arbitrage_context(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()
    is_apicil = "APICIL" in selection["partenaire"].upper()

    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "local_allocation": _extract_contract_allocation_rows(selection["df_allocations_client"]),
    }

    if is_suravenir and not args.no_suravenir and not args.demo:
        su_user, su_pass = _require_suravenir_creds()
        print(f"[suravenir] Lecture contexte arbitrage pour {full_ref}...", file=sys.stderr, flush=True)
        out["suravenir_context"] = fetch_suravenir_arbitrage_context(su_user, su_pass, full_ref)
    elif is_apicil and not args.no_apicil and not args.demo:
        ap_user, ap_pass = _require_apicil_creds()
        print(f"[apicil] Lecture contexte arbitrage pour {full_ref}...", file=sys.stderr, flush=True)
        ap_ctx = fetch_apicil_arbitrage_context(ap_user, ap_pass, full_ref, otp=args.otp)
        out["apicil_context"] = _strip_binary_fields(ap_ctx)

    return out, {}


def _handle_arbitrage(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    df_alloc_cli = selection["df_allocations_client"]
    df_alloc_all = dataset["df_allocations"]
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()
    is_apicil = "APICIL" in selection["partenaire"].upper()

    fund_index = _build_fund_metadata_index(df_alloc_cli, df_alloc_all)
    if args.desinvest_all:
        if args.desinvest or args.desinvest_json:
            raise ValueError("Ne combinez pas --desinvest-all avec --desinvest ou --desinvest-json.")
        desinvest = _build_divest_all_alloc(df_alloc_cli)
    else:
        desinvest = _parse_fund_alloc_args(args.desinvest, args.desinvest_json, fund_index, "--desinvest")

    model_meta: dict[str, Any] | None = None
    if args.liste_type:
        if args.reinvest or args.reinvest_json:
            raise ValueError("Ne combinez pas --liste-type avec --reinvest ou --reinvest-json.")
        reinvest, model_meta = _resolve_model_list_alloc(
            args.liste_type,
            "arbitrage",
            fund_index,
            equal_weight=bool(args.equiponderer),
            contrat_label=selection["contrat_label"],
            skip_blocked=bool(args.skip_blocked),
        )
    else:
        reinvest = _parse_fund_alloc_args(args.reinvest, args.reinvest_json, fund_index, "--reinvest")
    local_sim = _simulate_arbitrage_local(df_alloc_cli, desinvest, reinvest)
    artifacts: dict[str, Any] = {}

    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "desinvestissement_demande": desinvest,
        "reinvestissement_demande": reinvest,
        "local_simulation": local_sim,
    }
    if model_meta is not None:
        out["liste_type_utilisee"] = model_meta

    if args.fiche_conseil_pdf:
        from fiche_conseil_arbitrage_ui import generate_fiche_conseil_arbitrage_pdf

        titulaire_fc = (args.titulaire or selection["client_name"]).strip()
        parsed_objectifs: list[str] = []
        for raw_obj in args.objectifs or []:
            for part in str(raw_obj).split(","):
                if part.strip():
                    parsed_objectifs.append(part.strip())

        fc_res = generate_fiche_conseil_arbitrage_pdf(
            titulaire=titulaire_fc,
            contrat_num=selection["contrat_num"],
            enveloppe=selection["enveloppe"],
            contrat_label=selection["contrat_label"],
            partenaire=selection["partenaire"],
            desinvest=desinvest,
            reinvest=reinvest,
            profil=args.profil,
            arbitrage_mode=args.arbitrage_mode,
            objectifs=parsed_objectifs or None,
            horizon=args.horizon,
        )
        fc_bytes = fc_res["pdf_bytes"]
        fc_path = _resolve_pdf_output_path(
            args.fiche_conseil_pdf,
            Path(BASE_EXPORTS_PATH) / "05_Annexes_Fiche_Conseil",
            fc_res["filename"],
        )
        fc_path.parent.mkdir(parents=True, exist_ok=True)
        fc_path.write_bytes(fc_bytes)
        artifacts["fiche_conseil_pdf"] = str(fc_path)
        artifacts["fiche_conseil_pdf_size_bytes"] = len(fc_bytes)
        artifacts["fiche_conseil_pdf_pages"] = fc_res["pages"]
        out["fiche_conseil"] = {
            k: v for k, v in fc_res.items() if k != "pdf_bytes"
        }

    if args.annexe_pdf:
        if args.demo:
            raise ValueError("--annexe-pdf (Quantalys) indisponible en mode --demo.")
        pu, pp = _require_proxeema_creds()
        titulaire = (args.titulaire or selection["client_name"]).strip()

        def _on_q_arb_progress(step: int, total: int, msg: str) -> None:
            print(f"[quantalys-arb] {step}/{total} {msg}", file=sys.stderr, flush=True)

        q_res = project_arbitrage_annexe(
            username=pu,
            password=pp,
            numero_contrat=full_ref,
            titulaire=titulaire,
            desinvestissements=desinvest,
            reinvestissements=reinvest,
            cotitulaire=args.cotitulaire or "",
            cleanup_projection=not args.keep_projection,
            progress_callback=_on_q_arb_progress,
        )
        annexe_bytes = q_res.get("pdf_bytes")
        annexe_filename = q_res.get("filename") or f"Annexe_Fiche_Conseil_Arbitrage_{_slugify(full_ref)}.pdf"
        if annexe_bytes:
            annexe_path = _resolve_pdf_output_path(
                args.annexe_pdf,
                Path(BASE_EXPORTS_PATH) / "05_Annexes_Fiche_Conseil",
                annexe_filename,
            )
            annexe_path.parent.mkdir(parents=True, exist_ok=True)
            annexe_path.write_bytes(annexe_bytes)
            artifacts["annexe_pdf"] = str(annexe_path)
            artifacts["annexe_pdf_size_bytes"] = len(annexe_bytes)
            try:
                import PyPDF2

                artifacts["annexe_pdf_pages"] = len(PyPDF2.PdfReader(io.BytesIO(annexe_bytes)).pages)
            except Exception:
                pass
        out["quantalys"] = _strip_binary_fields(q_res)

    run_apicil = bool(args.apicil or (args.save and is_apicil))
    run_suravenir = bool(args.suravenir or (args.save and is_suravenir))
    if run_suravenir:
        if args.demo:
            raise ValueError("Les appels Oriadys Suravenir sont indisponibles en mode --demo.")
        if not is_suravenir:
            raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : arbitrage Oriadys impossible.")
        su_user, su_pass = _require_suravenir_creds()
        dry_run = not bool(args.save)

        def _on_arb_progress(step: int, total: int, msg: str) -> None:
            print(f"[suravenir-arb] {step}/{total} {msg}", file=sys.stderr, flush=True)

        sura_res = prepare_and_save_suravenir_arbitrage_draft(
            username=su_user,
            password=su_pass,
            contract_reference=full_ref,
            supports_desinvestissement=desinvest,
            supports_reinvestissement=reinvest,
            arbitrage_gratuit=bool(args.gratuit),
            dry_run=dry_run,
            progress_callback=_on_arb_progress,
        )
        recap_bytes = sura_res.get("edition_pdf_bytes")
        if args.save_recap_pdf and recap_bytes:
            recap_name = sura_res.get("edition_pdf_filename") or f"Recapitulatif_Arbitrage_Suravenir_{_slugify(full_ref)}.pdf"
            recap_path = _resolve_pdf_output_path(args.save_recap_pdf, Path.cwd(), recap_name)
            recap_path.parent.mkdir(parents=True, exist_ok=True)
            recap_path.write_bytes(recap_bytes)
            artifacts["suravenir_recap_pdf"] = str(recap_path)
            artifacts["suravenir_recap_pdf_size_bytes"] = len(recap_bytes)

        out["suravenir"] = _strip_binary_fields(sura_res)

    if run_apicil:
        if args.demo:
            raise ValueError("Les appels APICIL Hub sont indisponibles en mode --demo.")
        if not is_apicil:
            raise ValueError(f"Contrat non APICIL ({selection['partenaire']}) : arbitrage APICIL impossible.")
        ap_user, ap_pass = _require_apicil_creds()
        dry_run = not bool(args.save)

        def _on_ap_arb_progress(step: int, total: int, msg: str) -> None:
            print(f"[apicil-arb] {step}/{total} {msg}", file=sys.stderr, flush=True)

        ap_res = prepare_and_save_apicil_arbitrage_draft(
            apicil_username=ap_user,
            apicil_password=ap_pass,
            contrat_id=full_ref,
            supports_desinvestissement=desinvest,
            supports_reinvestissement=reinvest,
            code_fiscal=args.code_fiscal,
            taux_arbitrage=args.taux_arbitrage,
            type_signature=args.type_signature,
            dry_run=dry_run,
            otp=args.otp,
            progress_callback=_on_ap_arb_progress,
        )
        bul_bytes = ap_res.get("bulletin_pdf_bytes")
        if args.save_recap_pdf and bul_bytes:
            bul_name = ap_res.get("bulletin_pdf_filename") or f"Bulletin_Arbitrage_APICIL_{_slugify(full_ref)}.pdf"
            bul_path = _resolve_pdf_output_path(args.save_recap_pdf, Path.cwd(), bul_name)
            bul_path.parent.mkdir(parents=True, exist_ok=True)
            bul_path.write_bytes(bul_bytes)
            artifacts["apicil_bulletin_pdf"] = str(bul_path)
            artifacts["apicil_bulletin_pdf_size_bytes"] = len(bul_bytes)

        out["apicil"] = _strip_binary_fields(ap_res)

    out["artifacts"] = artifacts
    return out, {}


def _handle_sync_apicil(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Synchronise l'historique des versements, frais et mouvements de tous les contrats APICIL."""
    ap_creds = load_apicil_credentials()
    if not ap_creds.get("username") or not ap_creds.get("password"):
        raise RuntimeError(
            "Identifiants APICIL absents du coffre ~/.01_suivi_av_per/apicil_credentials.enc"
        )

    if args.resend_otp:
        print("[apicil] Renvoi du code de sécurité 2FA...", file=sys.stderr, flush=True)
        resend_res = resend_apicil_otp(ap_creds["username"], ap_creds["password"])
        return {"resent": True, "response": resend_res}, {}

    remember_device = not bool(args.no_remember)

    def _on_ap_progress(idx: int, total: int, cid: str, titulaire: str) -> None:
        print(f"[apicil] {idx}/{total} {cid} ({titulaire})", file=sys.stderr, flush=True)

    res = fetch_and_save_apicil_operations(
        apicil_username=ap_creds["username"],
        apicil_password=ap_creds["password"],
        otp=args.otp,
        remember_device=remember_device,
        progress_callback=_on_ap_progress,
    )
    return {
        "total": res.get("total", 0),
        "synced_count": len(res.get("synced") or []),
        "errors_count": len(res.get("errors") or []),
        "trusted_device_saved": bool(res.get("trusted_device_saved")),
        "operations_path": str(res["operations_path"]) if res.get("operations_path") else None,
        "synced": res.get("synced") or [],
        "errors": res.get("errors") or [],
    }, {}


def _simulate_arbitrage_progressif_local(
    df_alloc_contract: pd.DataFrame,
    source_query: str | None,
    reinvest: list[dict[str, Any]],
    montant_echeance: float,
    nb_echeances: int,
    periodicite: str,
) -> dict[str, Any]:
    """Calcule la simulation locale d'un arbitrage progressif."""
    cur_rows = _extract_contract_allocation_rows(df_alloc_contract)
    if not cur_rows:
        raise ValueError("Ce contrat ne contient aucune ligne valorisée.")

    src_row = None
    if source_query:
        q_up = source_query.strip().upper()
        for r in cur_rows:
            if (r.get("isin") or "").upper() == q_up or q_up in (r.get("support") or "").upper():
                src_row = r
                break
        if src_row is None:
            raise ValueError(f"Support source '{source_query}' introuvable sur ce contrat.")
    else:
        for r in cur_rows:
            if "euro" in (r.get("type") or "").lower() or "monet" in (r.get("type") or "").lower():
                src_row = r
                break
        if src_row is None:
            src_row = max(cur_rows, key=lambda x: x["encours"])

    if not reinvest:
        raise ValueError("Spécifiez au moins un support cible via --reinvest ISIN=PCT ou --reinvest-json.")
    total_reinv_pct = round(sum(float(f["pourcentage"]) for f in reinvest), 4)
    if abs(total_reinv_pct - 100.0) > 0.05:
        raise ValueError(f"La somme des pourcentages cibles doit valoir 100 % (actuellement {total_reinv_pct:.2f} %).")

    amt_ech = round(float(montant_echeance), 2)
    nb_ech = int(nb_echeances)
    if amt_ech <= 0 or nb_ech < 2:
        raise ValueError("--montant-echeance doit être > 0 et --nb-echeances >= 2.")

    src_encours = float(src_row["encours"])
    total_prog = round(min(amt_ech * nb_ech, src_encours), 2)
    total_pct_src = round((total_prog / src_encours * 100.0) if src_encours > 0 else 0.0, 2)
    if total_pct_src <= 0:
        raise ValueError("L'encours du support source est nul.")

    desinvest = [
        {
            "nom": src_row["support"],
            "isin": src_row["isin"],
            "type": src_row["type"],
            "pourcentage": min(100.0, total_pct_src),
        }
    ]
    sim_alloc = _simulate_arbitrage_local(df_alloc_contract, desinvest, reinvest)
    return {
        "source": src_row,
        "periodicite": periodicite,
        "montant_echeance": amt_ech,
        "nb_echeances": nb_ech,
        "montant_total_programme": round(amt_ech * nb_ech, 2),
        "montant_total_effectif": total_prog,
        "pct_source_arbitre": min(100.0, total_pct_src),
        "allocation_apres": sim_alloc,
    }


def _handle_arbitrage_progressif(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Simule un arbitrage progressif et prépare/crée le Formulaire E-Signature Suravenir (IPRO1)."""
    dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
    selection = resolve_contract_selection(dataset, client=args.client, contrat=args.contrat)
    full_ref = _resolve_full_contract_ref(selection)
    df_alloc_cli = selection["df_allocations_client"]
    df_alloc_all = dataset["df_allocations"]
    is_suravenir = "SURAVENIR" in selection["partenaire"].upper()
    is_apicil = "APICIL" in selection["partenaire"].upper()

    out: dict[str, Any] = {
        "contract": {
            "client_name": selection["client_name"],
            "contrat_num": selection["contrat_num"],
            "full_contract_ref": full_ref,
            "enveloppe": selection["enveloppe"],
            "contrat": selection["contrat_label"],
            "partenaire": selection["partenaire"],
            "is_per": selection["is_per"],
        },
        "motif_code": "IPRO1",
    }

    if args.liste_type:
        if args.reinvest or args.reinvest_json:
            raise ValueError("Ne combinez pas --liste-type avec --reinvest ou --reinvest-json.")
        fund_index = _build_fund_metadata_index(df_alloc_cli, df_alloc_all)
        reinvest, model_meta = _resolve_model_list_alloc(
            args.liste_type,
            "dynamisation_progressive",
            fund_index,
            equal_weight=bool(args.equiponderer),
            contrat_label=selection["contrat_label"],
            skip_blocked=bool(args.skip_blocked),
        )
        out["liste_type_utilisee"] = model_meta
        out["reinvestissement_demande"] = reinvest
        out["local_simulation"] = _simulate_arbitrage_progressif_local(
            df_alloc_cli,
            source_query=args.source,
            reinvest=reinvest,
            montant_echeance=args.montant_echeance,
            nb_echeances=args.nb_echeances,
            periodicite=args.periodicite,
        )
    elif args.reinvest or args.reinvest_json:
        fund_index = _build_fund_metadata_index(df_alloc_cli, df_alloc_all)
        reinvest = _parse_fund_alloc_args(None, args.reinvest_json, fund_index, "--reinvest") if args.reinvest_json and not args.reinvest else _parse_fund_alloc_args(args.reinvest, args.reinvest_json, fund_index, "--reinvest")
        out["reinvestissement_demande"] = reinvest
        out["local_simulation"] = _simulate_arbitrage_progressif_local(
            df_alloc_cli,
            source_query=args.source,
            reinvest=reinvest,
            montant_echeance=args.montant_echeance,
            nb_echeances=args.nb_echeances,
            periodicite=args.periodicite,
        )

    run_eform = bool(args.eform or args.create)
    if run_eform or args.followups:
        if args.demo:
            raise ValueError("Les appels Oriadys Suravenir sont indisponibles en mode --demo.")
        if not is_suravenir:
            raise ValueError(f"Contrat non Suravenir ({selection['partenaire']}) : Formulaire E-Signature impossible.")
        su_user, su_pass = _require_suravenir_creds()

        if run_eform:
            dry_run = not bool(args.create)

            def _on_ef_progress(step: int, total: int, msg: str) -> None:
                print(f"[suravenir-eform] {step}/{total} {msg}", file=sys.stderr, flush=True)

            out["eform"] = create_suravenir_eform_envelope(
                username=su_user,
                password=su_pass,
                contract_reference=full_ref,
                motif_code="IPRO1",
                dry_run=dry_run,
                progress_callback=_on_ef_progress,
            )

        if args.followups:
            out["followups"] = fetch_suravenir_eform_followups(
                username=su_user,
                password=su_pass,
                form_type="SE",
                contract_reference=full_ref,
            )

    return out, {}


def _handle_search_funds(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    query = str(args.query or "").strip()
    if not query:
        raise ValueError("La requête --query est requise.")
    q_low = query.lower()
    limit = max(1, int(args.limit or 25))
    source = args.source

    out: dict[str, Any] = {"query": query, "source": source}

    if source in ("local", "catalogue", "all"):
        cat_hits = [
            it
            for it in _load_catalogue_funds()
            if q_low in it["nom"].lower() or q_low in it["isin"].lower()
        ][:limit]
        out["catalogue"] = cat_hits

    if source in ("local", "portfolio", "all"):
        dataset = load_suivi_dataset(demo_mode=args.demo, include_history=False)
        df_alloc = dataset["df_allocations"]
        port_hits: list[dict[str, str]] = []
        if not df_alloc.empty:
            sub = df_alloc[["Support", "Code ISIN", "Type"]].dropna(subset=["Support"]).drop_duplicates()
            mask = (
                sub["Support"].astype(str).str.lower().str.contains(re.escape(q_low), na=False)
                | sub["Code ISIN"].astype(str).str.lower().str.contains(re.escape(q_low), na=False)
            )
            for _, row in sub[mask].sort_values("Support").head(limit).iterrows():
                port_hits.append(
                    {
                        "nom": str(row["Support"]).strip(),
                        "isin": str(row["Code ISIN"]).strip().upper(),
                        "type": str(row["Type"]).strip(),
                    }
                )
        out["portfolio"] = port_hits

    if source in ("quantalys", "all"):
        if args.demo:
            raise ValueError("La recherche Quantalys en direct est indisponible en mode --demo.")
        pu, pp = _require_proxeema_creds()
        print(f"[quantalys] Recherche '{query}'...", file=sys.stderr, flush=True)
        out["quantalys"] = search_quantalys_funds(
            pu,
            pp,
            query,
            id_contrat=args.id_contrat,
            limit=limit,
        )

    return out, {}


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--demo", action="store_true", help="Utilise les exports CSV de démonstration.")
    common.add_argument("--charts-dir", type=str, default=None, help="Dossier d'export des graphiques PNG.")
    common.add_argument("--output-json", type=str, default=None, help="Fichier de sortie JSON complet.")
    anon_group = common.add_mutually_exclusive_group()
    anon_group.add_argument(
        "--anonymize",
        action="store_true",
        help="Pseudonymise toutes les données personnelles en sortie (CLIENT_NNN, CTR_NNN, masquage emails/IBAN/tél/adresses).",
    )
    anon_group.add_argument(
        "--no-anonymize",
        action="store_true",
        help="Désactive la pseudonymisation (usage terminal local uniquement).",
    )

    contract_sel = argparse.ArgumentParser(add_help=False)
    contract_sel.add_argument("--client", type=str, default=None, help="Nom (ou fragment) du titulaire.")
    contract_sel.add_argument("--contrat", type=str, default=None, help="Numéro du contrat (brut ou normalisé).")

    parser = argparse.ArgumentParser(
        description=(
            "CLI Suivi AV/PER — Analyses contrats clients, graphiques PNG, bilans PowerPoint, "
            "versements complémentaires et arbitrages (Quantalys & Suravenir)."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_clients = sub.add_parser("clients", parents=[common], help="Lister/rechercher les clients et leurs contrats.")
    p_clients.add_argument("--search", type=str, default=None, help="Filtre sur nom client, n° ou libellé contrat.")
    p_clients.add_argument("--enveloppe", type=str, default=None, help="Filtre sur l'enveloppe (ex: PER, Assurance).")

    p_summary = sub.add_parser("summary", parents=[common, contract_sel], help="Synthèse KPI, allocation et opérations.")
    p_summary.add_argument("--source", choices=["auto", "csv", "tri"], default="auto", help="Source des versements.")
    p_summary.add_argument("--ir-pct", type=float, default=None, help="TMI (%) pour l'avantage fiscal PER (défaut: 30).")
    p_summary.add_argument("--no-ir", action="store_true", help="Désactive l'avantage fiscal PER sur les graphiques.")

    p_perfo = sub.add_parser("perfo", parents=[common, contract_sel], help="Performance détaillée, TRI, opérations et fonds.")
    p_perfo.add_argument("--source", choices=["auto", "csv", "tri"], default="auto", help="Source des versements.")
    p_perfo.add_argument("--ir-pct", type=float, default=None, help="TMI (%) pour l'avantage fiscal PER (défaut: 30).")
    p_perfo.add_argument("--no-ir", action="store_true", help="Désactive l'avantage fiscal PER.")
    p_perfo.add_argument("--date-debut", type=str, default=None, help="Date début base 100 fonds (YYYY-MM-DD).")
    p_perfo.add_argument("--date-fin", type=str, default=None, help="Date fin base 100 fonds (YYYY-MM-DD).")
    p_perfo.add_argument("--no-versements", action="store_true", help="Masque les marqueurs de versements.")
    p_perfo.add_argument("--no-arbitrages", action="store_true", help="Masque les marqueurs d'arbitrages.")
    p_perfo.add_argument("--include-tri-history", action="store_true", help="Inclut toute la série temporelle du TRI.")

    sub.add_parser("composition", parents=[common, contract_sel], help="Composition par classe, supports et SRI.")

    p_proj = sub.add_parser("projection", parents=[common, contract_sel], help="Projection long terme du contrat et PPTX.")
    p_proj.add_argument("--years", type=int, default=8, help="Horizon de projection en années (défaut: 8).")
    p_proj.add_argument("--monthly", type=float, default=None, help="Versement mensuel (€). Défaut: VP détecté.")
    p_proj.add_argument("--annual", type=float, default=0.0, help="Versement annuel complémentaire (€).")
    p_proj.add_argument("--contract-fee", type=float, default=1.0, help="Frais de gestion contrat (%%/an, défaut: 1.0).")
    p_proj.add_argument("--fund-fee", type=float, default=0.0, help="Frais supports additionnels (%%/an, défaut: 0.0).")
    p_proj.add_argument("--contrib-fee", type=float, default=0.0, help="Frais sur versements futurs (%%, défaut: 0.0).")
    p_proj.add_argument("--rate-prudent", type=float, default=2.5, help="Rendement brut Prudent (%%, défaut: 2.5).")
    p_proj.add_argument("--rate-equilibre", type=float, default=5.0, help="Rendement brut Équilibré (%%, défaut: 5.0).")
    p_proj.add_argument("--rate-dynamique", type=float, default=6.0, help="Rendement brut Dynamique (%%, défaut: 6.0).")
    p_proj.add_argument("--tmi", type=float, default=None, help="TMI PER (%%, défaut: 30 si PER sinon 0).")
    p_proj.add_argument("--anchor", choices=["origin", "reanchored_today"], default="origin", help="Ancrage trajectoire.")
    p_proj.add_argument("--no-filter-anomalies", action="store_true", help="Désactive le filtrage des anomalies.")
    p_proj.add_argument("--output-pptx", type=str, default=None, help="Chemin du PowerPoint de projection à générer.")

    p_pptx = sub.add_parser("export-pptx", parents=[common, contract_sel], help="Génère le bilan PowerPoint (.pptx) et/ou le rapport PDF A4 portrait (.pdf).")
    p_pptx.add_argument("--format", choices=["pptx", "pdf", "both"], default=None, help="Format d'export (défaut: pptx, ou pdf si --output-pdf est seul fourni).")
    p_pptx.add_argument("--output-pptx", type=str, default=None, help="Chemin exact du fichier .pptx (contrat unique).")
    p_pptx.add_argument("--output-pdf", type=str, default=None, help="Chemin exact du rapport .pdf A4 portrait (contrat unique).")
    p_pptx.add_argument("--output-dir", type=str, default=None, help="Dossier de sortie pour le(s) fichier(s).")
    p_pptx.add_argument("--zip-path", type=str, default=None, help="Chemin d'archive .zip (avec --all-contracts).")
    p_pptx.add_argument("--all-contracts", action="store_true", help="Exporte tous les contrats du client.")
    p_pptx.add_argument("--source", choices=["auto", "csv", "tri"], default="auto", help="Source des versements.")
    p_pptx.add_argument("--date-debut", type=str, default=None, help="Date début base 100 fonds (YYYY-MM-DD).")
    p_pptx.add_argument("--date-fin", type=str, default=None, help="Date fin base 100 fonds (YYYY-MM-DD).")
    p_pptx.add_argument("--monthly", type=float, default=None, help="Override VP mensuel (€) pour les slides projection.")
    p_pptx.add_argument("--no-versements", action="store_true", help="Masque les marqueurs de versements.")
    p_pptx.add_argument("--no-arbitrages", action="store_true", help="Masque les marqueurs d'arbitrages.")

    p_sync = sub.add_parser("sync", parents=[common], help="Met à jour Proxeema, Suravenir (PDF + détails) et fonds Quantalys.")
    p_sync.add_argument("--all", action="store_true", help="Synchronise Proxeema, Suravenir PDF + détails et fonds Quantalys.")
    p_sync.add_argument("--proxeema", action="store_true", help="Synchronise uniquement les CSV Proxeema.")
    p_sync.add_argument("--suravenir", action="store_true", help="Synchronise les PDF et détails Suravenir.")
    p_sync.add_argument("--suravenir-details", action="store_true", help="Synchronise uniquement les détails Suravenir (sans PDF).")
    p_sync.add_argument("--fonds", action="store_true", help="Synchronise l'historique des fonds Quantalys.")
    p_sync.add_argument("--no-archive", action="store_true", help="Ne pas archiver les fichiers précédents dans old/.")
    p_sync.add_argument("--allocation-name", type=str, default="Top 10 test", help="Nom de l'allocation Optimiz-Portfolio.")
    p_sync.add_argument("--include-structured", action="store_true", help="Inclut les produits structurés dans Quantalys.")
    p_sync.add_argument("--no-model-lists", action="store_true", help="Exclut les fonds issus des listes de fonds types.")

    p_sync_ap = sub.add_parser(
        "sync-apicil",
        parents=[common],
        help="Synchronise l'historique des versements, frais et mouvements APICIL dans apicil_operations.json.",
    )
    p_sync_ap.add_argument("--otp", type=str, default=None, help="Code de sécurité 2FA APICIL reçu par email/SMS.")
    p_sync_ap.add_argument("--no-remember", action="store_true", help="Ne pas mémoriser l'appareil de confiance (90 j).")
    p_sync_ap.add_argument("--resend-otp", action="store_true", help="Renvoie uniquement un code de sécurité 2FA APICIL.")

    p_vctx = sub.add_parser(
        "versement-context",
        parents=[common, contract_sel],
        help="Charge le contexte d'un versement complémentaire (local, Suravenir IBAN/motifs, Quantalys).",
    )
    p_vctx.add_argument("--quantalys", action="store_true", help="Charge aussi l'allocation depuis Optimiz-Portfolio.")
    p_vctx.add_argument("--suravenir", action="store_true", help="Force la lecture du contexte Oriadys Suravenir.")
    p_vctx.add_argument("--no-suravenir", action="store_true", help="Ne pas interroger Oriadys Suravenir.")

    p_vc = sub.add_parser(
        "versement",
        parents=[common, contract_sel],
        help="Simule un versement complémentaire, génère l'Annexe Quantalys PDF et prépare/sauvegarde sur Suravenir.",
    )
    p_vc.add_argument("--montant", type=float, required=True, help="Montant brut du versement (€).")
    p_vc.add_argument("--frais", type=float, default=0.0, help="Taux de frais d'entrée (%%, défaut: 0.0).")
    p_vc.add_argument(
        "--alloc",
        action="append",
        default=None,
        help="Répartition par support au format ISIN=PCT (ex: --alloc QUA000001322=50). Répétable.",
    )
    p_vc.add_argument("--alloc-json", type=str, default=None, help="Répartition JSON ou @fichier.json.")
    p_vc.add_argument("--prorata", action="store_true", help="Ventile au prorata des encours actuels du contrat.")
    p_vc.add_argument("--liste-type", type=str, default=None, help="Nom ou ID d'une liste de fonds type enregistrée.")
    p_vc.add_argument("--equiponderer", action="store_true", help="Équipondère les supports de --liste-type à 100 %%.")
    p_vc.add_argument("--skip-blocked", action="store_true", help="Exclut automatiquement les supports fermés/indisponibles de --liste-type et renormalise.")
    p_vc.add_argument("--annexe-pdf", type=str, default=None, help="Chemin du PDF Annexe Quantalys à générer (ou 'auto').")
    p_vc.add_argument("--titulaire", type=str, default=None, help="Nom du titulaire pour l'Annexe Quantalys.")
    p_vc.add_argument("--cotitulaire", type=str, default="", help="Co-titulaire éventuel pour l'Annexe.")
    p_vc.add_argument("--keep-projection", action="store_true", help="Conserve la projection temporaire dans Optimiz-Portfolio.")
    p_vc.add_argument("--suravenir", action="store_true", help="Contrôle l'opération sur Oriadys Suravenir (dry-run par défaut).")
    p_vc.add_argument(
        "--save",
        action="store_true",
        help="Enregistre réellement en attente sur Suravenir (MISE_EN_ATTENTE, jamais envoyé au client).",
    )
    p_vc.add_argument("--motif", type=str, default="22", help="Code motif versement Suravenir (défaut: 22).")
    p_vc.add_argument("--iban-id", type=str, default=None, help="idIban Suravenir à utiliser.")
    per_grp = p_vc.add_mutually_exclusive_group()
    per_grp.add_argument("--per-deductible", action="store_true", help="Force déductibilité PER = True.")
    per_grp.add_argument("--no-per-deductible", action="store_true", help="Force déductibilité PER = False.")
    p_vc.add_argument("--per-regime", type=str, default=None, help="Code régime fiscal PER (ex: 1, 2, 3).")
    p_vc.add_argument("--attach-annexe", action="store_true", help="Joint l'Annexe Quantalys PDF lors du --save Suravenir.")
    p_vc.add_argument("--attach-origine", type=str, default=None, help="Chemin PDF justificatif d'origine des fonds.")
    p_vc.add_argument("--save-recap-pdf", type=str, default=None, help="Chemin où enregistrer le récapitulatif PDF Suravenir (ou 'auto').")

    p_vpctx = sub.add_parser(
        "versement-programme-context",
        parents=[common, contract_sel],
        help="Charge le contexte de versement programmé (allocation locale et paramétrage Suravenir ou APICIL).",
    )
    p_vpctx.add_argument("--suravenir", action="store_true", help="Force l'interrogation Oriadys Suravenir.")
    p_vpctx.add_argument("--no-suravenir", action="store_true", help="Ne pas interroger Oriadys Suravenir.")
    p_vpctx.add_argument("--apicil", action="store_true", help="Force l'interrogation APICIL Hub.")
    p_vpctx.add_argument("--no-apicil", action="store_true", help="Ne pas interroger APICIL Hub.")
    p_vpctx.add_argument("--otp", type=str, default=None, help="Code de sécurité 2FA APICIL si demandé.")

    p_vp = sub.add_parser(
        "versement-programme",
        parents=[common, contract_sel],
        help="Simule et prépare/sauvegarde ou suspend un versement programmé sur Suravenir ou APICIL (jamais envoyé au client).",
    )
    p_vp.add_argument("--montant", type=float, default=None, help="Montant brut par échéance (€). Requis sauf --suspend.")
    p_vp.add_argument("--frais", type=float, default=0.0, help="Taux de frais d'entrée (%%, défaut: 0.0).")
    p_vp.add_argument(
        "--periodicite",
        choices=["mensuelle", "trimestrielle", "semestrielle", "annuelle"],
        default="mensuelle",
        help="Périodicité des prélèvements (défaut: mensuelle).",
    )
    p_vp.add_argument(
        "--date-effet",
        type=str,
        default=None,
        help="Date d'effet du prochain prélèvement (YYYY-MM-DD ou JJ/MM/AAAA, défaut: 10 du mois suivant).",
    )
    p_vp.add_argument(
        "--ajustement",
        action="store_true",
        help="Demande un ajustement automatique en cas d'écart sur le minimum par support.",
    )
    p_vp.add_argument(
        "--suspend",
        action="store_true",
        help="Suspend le versement programmé existant sur le contrat (au lieu de le mettre en place/modifier).",
    )
    p_vp.add_argument(
        "--alloc",
        action="append",
        default=None,
        help="Répartition par support au format ISIN=PCT (ex: --alloc QUA000001322=50). Répétable.",
    )
    p_vp.add_argument("--alloc-json", type=str, default=None, help="Répartition JSON ou @fichier.json.")
    p_vp.add_argument("--prorata", action="store_true", help="Ventile au prorata des encours actuels du contrat.")
    p_vp.add_argument("--liste-type", type=str, default=None, help="Nom ou ID d'une liste de fonds type enregistrée.")
    p_vp.add_argument("--equiponderer", action="store_true", help="Équipondère les supports de --liste-type à 100 %%.")
    p_vp.add_argument("--skip-blocked", action="store_true", help="Exclut automatiquement les supports fermés/indisponibles de --liste-type et renormalise.")
    p_vp.add_argument("--suravenir", action="store_true", help="Contrôle l'opération sur Oriadys Suravenir (dry-run par défaut).")
    p_vp.add_argument("--apicil", action="store_true", help="Contrôle l'opération sur APICIL Hub (dry-run par défaut).")
    p_vp.add_argument("--quantieme", type=int, default=None, help="Jour de prélèvement APICIL (1 à 28 ; omis = hérite du VP actif).")
    p_vp.add_argument("--fiche-conseil-pdf", type=str, default=None, help="Chemin de la Fiche Conseil VP PDF à générer (ou 'auto').")
    p_vp.add_argument("--fiche-mode", choices=["mise_en_place", "modification"], default="mise_en_place", help="Nature de l'opération sur la Fiche Conseil VP.")
    p_vp.add_argument("--fiche-profil", type=str, default="equilibre", help="Profil de risque (securise, prudent, equilibre, dynamique).")
    p_vp.add_argument("--fiche-horizon", type=str, default="> 8 ans", help="Horizon de placement (< 2 ans, 2-5 ans, 5-8 ans, > 8 ans, retraite).")
    p_vp.add_argument("--fiche-objectifs", action="append", default=None, help="Objectif(s) client à cocher sur la Fiche Conseil VP (répétable ou séparés par des virgules).")
    p_vp.add_argument("--fiche-remarque", type=str, default="", help="Précisions complémentaires sur les objectifs (page 2 AV).")
    p_vp.add_argument("--fiche-cosouscripteur", type=str, default="", help="Nom et prénom du co-souscripteur éventuel.")
    p_vp.add_argument("--origine-fonds", type=str, default="ofRevenusPro", help="Clé origine des fonds APICIL (défaut: ofRevenusPro).")
    p_vp.add_argument(
        "--type-signature",
        choices=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"],
        default="ELECTRONIQUE",
        help="Mode de signature APICIL (défaut: ELECTRONIQUE).",
    )
    p_vp.add_argument("--otp", type=str, default=None, help="Code de sécurité 2FA APICIL si demandé.")
    p_vp.add_argument(
        "--save",
        action="store_true",
        help="Enregistre réellement en attente sur Suravenir ou APICIL (jamais envoyé au client).",
    )
    p_vp.add_argument("--iban-id", type=str, default=None, help="idIban Suravenir à utiliser.")
    vp_per_grp = p_vp.add_mutually_exclusive_group()
    vp_per_grp.add_argument("--per-deductible", action="store_true", help="Force déductibilité PER = True.")
    vp_per_grp.add_argument("--no-per-deductible", action="store_true", help="Force déductibilité PER = False.")
    p_vp.add_argument("--per-regime", type=str, default=None, help="Code régime fiscal PER (ex: 1, 2, 3).")
    p_vp.add_argument("--attach-origine", type=str, default=None, help="Chemin PDF justificatif d'origine des fonds.")
    p_vp.add_argument(
        "--attach-divers",
        action="append",
        default=None,
        help="Chemin d'une pièce jointe DIVERS lors du --save Suravenir. Répétable.",
    )
    p_vp.add_argument("--save-recap-pdf", type=str, default=None, help="Chemin où enregistrer le récapitulatif PDF Suravenir (ou 'auto').")

    p_actx = sub.add_parser(
        "arbitrage-context",
        parents=[common, contract_sel],
        help="Charge le contexte d'arbitrage (allocation locale et soldes/éligibilité Suravenir ou APICIL).",
    )
    p_actx.add_argument("--no-suravenir", action="store_true", help="Ne pas interroger Oriadys Suravenir.")
    p_actx.add_argument("--no-apicil", action="store_true", help="Ne pas interroger APICIL Hub.")
    p_actx.add_argument("--otp", type=str, default=None, help="Code de sécurité 2FA APICIL si demandé.")

    p_arb = sub.add_parser(
        "arbitrage",
        parents=[common, contract_sel],
        help="Simule un arbitrage et contrôle/sauvegarde en attente sur Suravenir ou APICIL (jamais envoyé au client).",
    )
    p_arb.add_argument(
        "--desinvest",
        action="append",
        default=None,
        help="Support à désinvestir au format ISIN=PCT (0-100 %% de la ligne). Répétable.",
    )
    p_arb.add_argument("--desinvest-json", type=str, default=None, help="Désinvestissement JSON ou @fichier.json.")
    p_arb.add_argument("--desinvest-all", action="store_true", help="Désinvestit 100 %% de chaque ligne du contrat.")
    p_arb.add_argument(
        "--reinvest",
        action="append",
        default=None,
        help="Support à réinvestir au format ISIN=PCT (somme = 100 %%). Répétable.",
    )
    p_arb.add_argument("--reinvest-json", type=str, default=None, help="Réinvestissement JSON ou @fichier.json.")
    p_arb.add_argument("--liste-type", type=str, default=None, help="Nom ou ID d'une liste de fonds type enregistrée pour le réinvestissement.")
    p_arb.add_argument("--equiponderer", action="store_true", help="Équipondère les supports de --liste-type à 100 %%.")
    p_arb.add_argument("--skip-blocked", action="store_true", help="Exclut automatiquement les supports fermés/indisponibles de --liste-type et renormalise.")
    p_arb.add_argument("--annexe-pdf", type=str, default=None, help="Chemin du PDF Annexe Quantalys à générer (ou 'auto').")
    p_arb.add_argument("--fiche-conseil-pdf", type=str, default=None, help="Chemin du PDF Fiche Conseil Arbitrage (PER/AV) à générer (ou 'auto').")
    p_arb.add_argument(
        "--profil",
        choices=["Securise", "Prudent", "Equilibre", "Dynamique"],
        default="Equilibre",
        help="Profil de risque retenu pour la Fiche Conseil Arbitrage (défaut: Equilibre).",
    )
    p_arb.add_argument(
        "--arbitrage-mode",
        choices=["Arbitrage libre", "Fin gestion pilotee", "Dynamisation progressive", "Versements programmes"],
        default="Arbitrage libre",
        help="Contexte rédactionnel pour la Fiche Conseil PER.",
    )
    p_arb.add_argument(
        "--objectifs",
        action="append",
        default=None,
        help="Objectif(s) client à cocher sur la Fiche Conseil (répétable ou séparés par virgules).",
    )
    p_arb.add_argument(
        "--horizon",
        type=str,
        default=None,
        help="Horizon de placement pour la Fiche Conseil AV (défaut: > 8 ans).",
    )
    p_arb.add_argument("--titulaire", type=str, default=None, help="Nom du titulaire pour l'Annexe Quantalys.")
    p_arb.add_argument("--cotitulaire", type=str, default="", help="Co-titulaire éventuel pour l'Annexe.")
    p_arb.add_argument("--keep-projection", action="store_true", help="Conserve la projection temporaire dans Optimiz-Portfolio.")
    p_arb.add_argument("--suravenir", action="store_true", help="Contrôle l'arbitrage sur Oriadys Suravenir (dry-run par défaut).")
    p_arb.add_argument("--apicil", action="store_true", help="Contrôle l'arbitrage sur APICIL Hub (dry-run par défaut).")
    p_arb.add_argument("--code-fiscal", type=str, default=None, help="Compartiment fiscal APICIL PERIN (ex: VLIB).")
    p_arb.add_argument("--taux-arbitrage", type=float, default=None, help="Taux de frais d'arbitrage APICIL (%%).")
    p_arb.add_argument(
        "--type-signature",
        choices=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"],
        default="ELECTRONIQUE",
        help="Mode de signature APICIL (défaut: ELECTRONIQUE).",
    )
    p_arb.add_argument("--otp", type=str, default=None, help="Code de sécurité 2FA APICIL si demandé.")
    p_arb.add_argument(
        "--save",
        action="store_true",
        help="Enregistre réellement l'arbitrage en attente sur Suravenir ou APICIL (jamais envoyé au client).",
    )
    p_arb.add_argument("--gratuit", action="store_true", help="Applique la dérogation arbitrage gratuit Suravenir (frais à 0 €).")
    p_arb.add_argument("--save-recap-pdf", type=str, default=None, help="Chemin où enregistrer le récapitulatif / bulletin PDF (ou 'auto').")

    p_aprog = sub.add_parser(
        "arbitrage-progressif",
        parents=[common, contract_sel],
        help="Simule un arbitrage progressif et prépare/génère le Formulaire E-Signature Suravenir (IPRO1).",
    )
    p_aprog.add_argument("--source", type=str, default=None, help="Support source (ISIN ou nom). Défaut: fonds euros / monétaire.")
    p_aprog.add_argument("--montant-echeance", type=float, default=500.0, help="Montant arbitré par échéance (€, défaut: 500).")
    p_aprog.add_argument("--nb-echeances", type=int, default=12, help="Nombre d'échéances (défaut: 12).")
    p_aprog.add_argument(
        "--periodicite",
        choices=["mensuelle", "trimestrielle", "semestrielle", "annuelle"],
        default="mensuelle",
        help="Périodicité du programme (défaut: mensuelle).",
    )
    p_aprog.add_argument(
        "--reinvest",
        action="append",
        default=None,
        help="Support cible au format ISIN=PCT (somme = 100 %%). Répétable.",
    )
    p_aprog.add_argument("--reinvest-json", type=str, default=None, help="Réinvestissement JSON ou @fichier.json.")
    p_aprog.add_argument("--liste-type", type=str, default=None, help="Nom ou ID d'une liste de fonds type enregistrée pour le réinvestissement.")
    p_aprog.add_argument("--equiponderer", action="store_true", help="Équipondère les supports de --liste-type à 100 %%.")
    p_aprog.add_argument("--skip-blocked", action="store_true", help="Exclut automatiquement les supports fermés/indisponibles de --liste-type et renormalise.")
    p_aprog.add_argument("--eform", action="store_true", help="Vérifie l'éligibilité E-Formulaire Suravenir (dry-run par défaut).")
    p_aprog.add_argument(
        "--create",
        action="store_true",
        help="Génère réellement l'enveloppe DocuSign IPRO1 sur Oriadys Formulaire E-Signature.",
    )
    p_aprog.add_argument("--followups", action="store_true", help="Liste les demandes E-Formulaire Suravenir du contrat.")

    p_sf = sub.add_parser(
        "search-funds",
        parents=[common],
        help="Recherche des supports par nom ou ISIN (catalogue, portefeuille local ou Quantalys en direct).",
    )
    p_sf.add_argument("--query", type=str, required=True, help="Nom de fonds ou code ISIN.")
    p_sf.add_argument(
        "--source",
        choices=["local", "catalogue", "portfolio", "quantalys", "all"],
        default="local",
        help="Source de recherche (défaut: local = catalogue + portefeuille).",
    )
    p_sf.add_argument("--id-contrat", type=int, default=None, help="ID contrat Quantalys pour filtrer sur le bassin.")
    p_sf.add_argument("--limit", type=int, default=25, help="Nombre maximal de résultats par source (défaut: 25).")

    p_lf = sub.add_parser(
        "listes-fonds",
        parents=[common],
        help="Gère les listes de fonds types enregistrées et vérifie leur disponibilité sur Optimiz-Portfolio.",
    )
    p_lf.add_argument(
        "--action",
        choices=["list", "show", "save", "delete", "eligibility", "check-eligibility", "push-quantalys"],
        default="list",
        help="Action à exécuter (défaut: list).",
    )
    p_lf.add_argument("--id", type=str, default=None, help="Identifiant technique (slug) de la liste.")
    p_lf.add_argument("--nom", type=str, default=None, help="Nom affiché de la liste.")
    p_lf.add_argument("--description", type=str, default=None, help="Description / note de la liste.")
    p_lf.add_argument(
        "--operation",
        choices=list(ALL_OPERATION_KEYS),
        default=None,
        help="Filtre par type d'opération pour --action list.",
    )
    p_lf.add_argument(
        "--operations",
        action="append",
        default=None,
        help="Opérations compatibles (virgules ou répétable : arbitrage,versement_complementaire,versement_programme,dynamisation_progressive ou all).",
    )
    p_lf.add_argument(
        "--fonds",
        action="append",
        default=None,
        help="Support à définir (remplace les supports existants) au format ISIN ou ISIN=PCT. Répétable.",
    )
    p_lf.add_argument("--fonds-json", type=str, default=None, help="Supports JSON ou @fichier.json (remplace les existants).")
    p_lf.add_argument(
        "--add-fonds",
        action="append",
        default=None,
        help="Ajoute ou met à jour un support dans la liste au format ISIN ou ISIN=PCT. Répétable.",
    )
    p_lf.add_argument(
        "--remove-isin",
        action="append",
        default=None,
        help="Retire un support de la liste par son code ISIN. Répétable.",
    )
    p_lf.add_argument("--equiponderer", action="store_true", help="Équipondère les supports de la liste à 100 %%.")
    p_lf.add_argument("--normaliser", action="store_true", help="Normalise les poids existants pour atteindre 100 %%.")
    p_lf.add_argument(
        "--force-resolve-contracts",
        action="store_true",
        help="Re-résout les ID contrats sur Optimiz-Portfolio lors de --action check-eligibility.",
    )
    p_lf.add_argument(
        "--no-save",
        action="store_true",
        help="Pour --action check-eligibility, n'enregistre pas les résultats dans fonds_eligibilite_contrats.json.",
    )
    p_lf.add_argument(
        "--allocation-name",
        type=str,
        default=None,
        help="Nom de l'allocation modèle sur Optimiz-Portfolio pour --action push-quantalys (défaut: nom de la liste).",
    )
    p_lf.add_argument(
        "--id-contrat",
        type=int,
        default=None,
        help="ID contrat Quantalys optionnel pour --action push-quantalys (défaut: -1 = tous contrats).",
    )
    p_lf.add_argument(
        "--skip-blocked",
        action="store_true",
        help="Pour --action push-quantalys avec --id-contrat, exclut automatiquement les supports fermés/indisponibles sur ce contrat.",
    )

    p_al = sub.add_parser(
        "analyse-liste",
        parents=[common],
        help="Analyse quantitative d'une ou plusieurs listes de fonds types (VL, backtest, corrélations, marginales, Markowitz) + graphiques PNG.",
    )
    p_al.add_argument("--liste", action="append", default=[], help="ID ou nom de liste type (répétable).")
    p_al.add_argument("--isin", action="append", default=[], help="Code ISIN explicite (répétable).")
    p_al.add_argument(
        "--alloc",
        action="append",
        default=[],
        help="Pondération personnalisée ISIN=PCT (répétable) pour simuler/backtester une allocation proposée.",
    )
    p_al.add_argument(
        "--scenario-label",
        type=str,
        default="",
        help="Libellé de scénario affiché sur les graphiques (ex: 'Allocation proposée').",
    )
    p_al.add_argument("--horizon", choices=["1 an", "3 ans", "5 ans", "Max"], default="3 ans", help="Horizon temporel commun.")
    p_al.add_argument("--frequency", choices=["daily_bdays", "weekly"], default="daily_bdays", help="Fréquence des rendements.")
    p_al.add_argument("--rebalance", choices=["monthly", "annual", "buy_and_hold", "daily"], default="monthly", help="Mode de rééquilibrage.")
    p_al.add_argument("--rf-annual-pct", type=float, default=0.0, help="Taux sans risque annuel en %% (défaut 0.0).")
    p_al.add_argument("--max-weight-pct", type=float, default=100.0, help="Plafond de poids Markowitz en %% (défaut 100.0).")
    p_al.add_argument("--no-vl-series", action="store_true", help="Ne pas inclure les trajectoires mensuelles Base 100.")
    p_al.add_argument("--no-correlations", action="store_true", help="Désactiver l'analyse des corrélations.")
    p_al.add_argument("--no-marginal", action="store_true", help="Désactiver les contributions marginales.")
    p_al.add_argument("--no-frontier", action="store_true", help="Désactiver la frontière efficiente Markowitz.")
    p_al.add_argument("--no-eligibility", action="store_true", help="Désactiver l'éligibilité contrats.")
    p_al.add_argument("--no-sri", action="store_true", help="Désactiver le calcul du SRI Optimiz.")
    p_al.add_argument("--no-exposures", action="store_true", help="Désactiver l'agrégation des expositions Optimiz.")

    p_exp = sub.add_parser(
        "expositions-fonds",
        parents=[common],
        help="Synchronise ou consulte les expositions (géo, devises, secteurs, notations, durées, Top 10, SRI DIC, frais PRIIPs) depuis Optimiz-Portfolio.",
    )
    p_exp.add_argument("--action", choices=["show", "sync"], default="show", help="show (cache local) ou sync (Optimiz-Portfolio).")
    p_exp.add_argument("--liste", action="append", default=[], help="ID ou nom de liste type (répétable).")
    p_exp.add_argument("--isin", action="append", default=[], help="Code ISIN explicite (répétable).")

    p_df = sub.add_parser(
        "docs-fonds",
        parents=[common],
        help="Lister ou lire les documents fonds archivés (Reporting / DIC / Prospectus / TermSheet / SFDR).",
    )
    p_df.add_argument("--action", choices=["list", "read"], default="list", help="Action à effectuer.")
    p_df.add_argument("--liste", type=str, default=None, help="Filtrer par ID ou nom de liste type.")
    p_df.add_argument("--isin", type=str, default=None, help="Filtrer/cibler par code ISIN.")
    p_df.add_argument(
        "--doc-type",
        choices=["all", "reporting", "dic", "prospectus", "termsheet", "sfdr"],
        default="all",
        help="Type de document.",
    )
    p_df.add_argument("--latest-only", action="store_true", help="Ne retourner que la dernière version par (fonds, type).")
    p_df.add_argument("--doc-id", type=str, default=None, help="Identifiant exact du document à lire (action read).")
    p_df.add_argument("--version-index", type=int, default=0, help="0 = dernière version, 1 = précédente, etc.")
    p_df.add_argument("--page-start", type=int, default=1, help="Première page à lire (1-indexé).")
    p_df.add_argument("--page-end", type=int, default=None, help="Dernière page incluse (optionnel).")
    p_df.add_argument("--max-chars", type=int, default=14000, help="Limite de caractères retournés (max 24000).")

    p_priv = sub.add_parser(
        "privacy",
        parents=[common],
        help="Gère la confidentialité et le coffre local de pseudonymisation (CLIENT_NNN / CTR_NNN).",
    )
    priv_act = p_priv.add_mutually_exclusive_group()
    priv_act.add_argument("--status", action="store_true", help="Affiche l'état de confidentialité (sans données réelles).")
    priv_act.add_argument("--enable", action="store_true", help="Active l'anonymisation CLI par défaut.")
    priv_act.add_argument("--disable", action="store_true", help="Désactive l'anonymisation CLI par défaut.")
    priv_act.add_argument("--init", action="store_true", help="Initialise ou met à jour le coffre depuis le dernier export Proxeema.")
    priv_act.add_argument(
        "--lookup",
        type=str,
        default=None,
        help="Recherche la correspondance réel <-> pseudonyme (nécessite explicitement --no-anonymize).",
    )
    priv_act.add_argument(
        "--export-table",
        type=str,
        default=None,
        help="Exporte localement la table de correspondance CSV (sans afficher les noms réels).",
    )

    return parser


def _handle_analyse_liste(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Exécute l'analyse quantitative de liste(s) type(s) et exporte les graphiques PNG si --charts-dir est fourni."""
    from analyse_liste_fonds_utils import build_quant_analysis_dossier_for_llm

    want_charts = bool(args.charts_dir)
    res = build_quant_analysis_dossier_for_llm(
        liste_types=args.liste or None,
        isins=args.isin or None,
        alloc=args.alloc or None,
        scenario_label=str(args.scenario_label or "").strip(),
        horizon=args.horizon,
        frequency=args.frequency,
        rebalance=args.rebalance,
        rf_annual=float(args.rf_annual_pct or 0.0) / 100.0,
        max_weight=min(max(float(args.max_weight_pct or 100.0) / 100.0, 0.10), 1.0),
        include_vl_series=not bool(args.no_vl_series),
        include_correlations=not bool(args.no_correlations),
        include_marginal=not bool(args.no_marginal),
        include_frontier=not bool(args.no_frontier),
        include_eligibility=not bool(args.no_eligibility),
        include_docs_inventory=True,
        include_sri=not bool(args.no_sri),
        include_exposures=not bool(args.no_exposures),
        return_raw_objects=want_charts,
    )
    if want_charts:
        from analyse_liste_fonds_charts import export_analysis_charts_png

        dossier, raw_bundle = res
        charts = export_analysis_charts_png(dossier, raw_bundle, Path(args.charts_dir))
        if charts:
            dossier["charts_generated"] = list(charts.keys())
        return dossier, charts
    return res, {}


def _handle_docs_fonds(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Liste ou lit les documents PDF archivés (Reporting, DIC, Prospectus, TermSheet, SFDR)."""
    from fonds_documents_utils import (
        DOC_TYPES,
        load_documents_index,
        query_archived_documents,
        read_archived_document_text,
    )

    if args.action == "read":
        dt = "reporting" if args.doc_type == "all" else args.doc_type
        doc_data = read_archived_document_text(
            doc_id=args.doc_id or None,
            isin=args.isin or None,
            doc_type=dt,
            version_index=int(args.version_index or 0),
            page_start=int(args.page_start or 1),
            page_end=int(args.page_end) if args.page_end is not None else None,
            max_chars=min(max(1000, int(args.max_chars or 14000)), 24000),
        )
        return doc_data, {}

    idx_meta = load_documents_index()
    docs = query_archived_documents(
        liste_type=args.liste or None,
        isin=args.isin or None,
        doc_type=None if args.doc_type == "all" else args.doc_type,
        latest_only=bool(args.latest_only),
    )
    rows = [
        {
            "doc_id": d.get("doc_id"),
            "isin": d.get("isin"),
            "fund_name": d.get("fund_name"),
            "doc_type": d.get("doc_type"),
            "doc_type_label": DOC_TYPES.get(str(d.get("doc_type") or ""), str(d.get("doc_type") or "")),
            "doc_date": d.get("doc_date"),
            "downloaded_at": d.get("downloaded_at"),
            "source": d.get("source"),
            "pages": d.get("pages"),
            "text_chars": d.get("text_chars"),
            "listes": d.get("listes") or [],
        }
        for d in docs
        if d.get("exists_on_disk", True)
    ]
    return {
        "last_sync_at": idx_meta.get("last_sync_at"),
        "count": len(rows),
        "documents": rows,
    }, {}


def _handle_expositions_fonds(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Consulte ou synchronise les expositions Optimiz-Portfolio (géo, devises, secteurs, SRI DIC, frais PRIIPs)."""
    from analyse_liste_fonds_utils import load_funds_exposures_cache
    from fonds_modeles_utils import load_model_lists
    from proxeema_client import load_proxeema_credentials, sync_fund_exposures_from_quantalys

    target_funds: list[dict[str, Any]] = []
    seen: set[str] = set()
    all_lists = load_model_lists()
    for q in args.liste or []:
        q_cf = str(q).strip().casefold()
        for ml in all_lists:
            if (
                str(ml.get("id") or "").strip().casefold() == q_cf
                or str(ml.get("nom") or "").strip().casefold() == q_cf
                or q_cf in str(ml.get("nom") or "").strip().casefold()
            ):
                for f in ml.get("fonds") or []:
                    iu = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
                    if iu and iu not in seen:
                        seen.add(iu)
                        target_funds.append(
                            {
                                "Code ISIN": iu,
                                "Nom": str(f.get("Nom") or f.get("Support") or iu).strip(),
                                "Type": str(f.get("Type") or "OPC").strip(),
                            }
                        )
    for raw_isin in args.isin or []:
        iu = str(raw_isin).strip().upper()
        if iu and iu not in seen:
            seen.add(iu)
            target_funds.append({"Code ISIN": iu, "Nom": iu, "Type": "OPC"})

    if args.action == "sync":
        creds = load_proxeema_credentials()
        if not creds or not creds.get("username") or not creds.get("password"):
            raise RuntimeError("Identifiants Proxeema / Quantalys introuvables.")
        if not target_funds:
            for ml in all_lists:
                for f in ml.get("fonds") or []:
                    iu = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
                    if iu and iu not in seen:
                        seen.add(iu)
                        target_funds.append(
                            {
                                "Code ISIN": iu,
                                "Nom": str(f.get("Nom") or f.get("Support") or iu).strip(),
                                "Type": str(f.get("Type") or "OPC").strip(),
                            }
                        )
        res = sync_fund_exposures_from_quantalys(creds["username"], creds["password"], target_funds)
        return res, {}

    cache = load_funds_exposures_cache()
    fonds_map = cache.get("fonds") or {}
    if target_funds:
        filter_set = {f["Code ISIN"] for f in target_funds}
        fonds_map = {k: v for k, v in fonds_map.items() if k in filter_set}
    return {
        "updated_at": cache.get("updated_at"),
        "count": len(fonds_map),
        "fonds": fonds_map,
    }, {}


def _handle_privacy(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, str]]:
    """Gère la configuration et le coffre local de pseudonymisation CLI."""
    demo = bool(getattr(args, "demo", False))
    vault_path = ANONYMIZE_VAULT_FILE
    cfg_path = PRIVACY_CONFIG_FILE

    if args.enable:
        cfg = save_privacy_config({"anonymize_cli_by_default": True}, cfg_path)
        vault = AnonymizerVault(vault_path=vault_path, persist=not demo)
        return {
            "action": "enable",
            "config_path": str(cfg_path),
            "anonymize_cli_by_default": bool(cfg["anonymize_cli_by_default"]),
            "vault_path": str(vault_path),
            "clients_count": vault.clients_count,
            "contracts_count": vault.contracts_count,
        }, {}

    if args.disable:
        cfg = save_privacy_config({"anonymize_cli_by_default": False}, cfg_path)
        return {
            "action": "disable",
            "config_path": str(cfg_path),
            "anonymize_cli_by_default": bool(cfg["anonymize_cli_by_default"]),
        }, {}

    if args.init:
        vault = AnonymizerVault(vault_path=vault_path, persist=not demo)
        stats = vault.sync_from_exports(demo=demo)
        return {
            "action": "init",
            "vault_path": str(vault_path),
            "persisted": not demo,
            "added_clients": stats["added_clients"],
            "added_contracts": stats["added_contracts"],
            "clients_count": vault.clients_count,
            "contracts_count": vault.contracts_count,
        }, {}

    if args.lookup is not None:
        if not getattr(args, "no_anonymize", False):
            raise ValueError(
                "Par sécurité, --lookup nécessite explicitement --no-anonymize "
                "(à exécuter uniquement dans votre terminal local)."
            )
        vault = AnonymizerVault(vault_path=vault_path, persist=not demo)
        if demo or (vault.clients_count == 0 and vault.contracts_count == 0):
            try:
                vault.sync_from_exports(demo=demo)
            except Exception:
                pass
        matches = vault.lookup(args.lookup)
        return {
            "action": "lookup",
            "query": args.lookup,
            "count": len(matches),
            "matches": matches,
        }, {}

    if args.export_table:
        dataset = load_suivi_dataset(demo_mode=demo, include_history=False)
        df_c = dataset.get("df_contrats_raw")
        if df_c is None or df_c.empty:
            df_c = dataset.get("df_contrats", pd.DataFrame())
        vault = AnonymizerVault(vault_path=vault_path, persist=not demo)
        res = vault.export_mapping_csv(Path(args.export_table), df_c)
        return {"action": "export_table", **res}, {}

    # --status (comportement par défaut)
    cfg = load_privacy_config(cfg_path)
    vault = AnonymizerVault(vault_path=vault_path, persist=True)
    return {
        "action": "status",
        "config_path": str(cfg_path),
        "anonymize_cli_by_default": bool(cfg.get("anonymize_cli_by_default", False)),
        "effective_anonymize_now": is_anonymize_enabled(
            True if getattr(args, "anonymize", False) else (False if getattr(args, "no_anonymize", False) else None),
            cfg_path,
        ),
        "vault_path": str(vault_path),
        "vault_exists": vault_path.is_file(),
        "clients_count": vault.clients_count,
        "contracts_count": vault.contracts_count,
    }, {}


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()

    handlers = {
        "clients": _handle_clients,
        "summary": _handle_summary,
        "perfo": _handle_perfo,
        "composition": _handle_composition,
        "projection": _handle_projection,
        "export-pptx": _handle_export_pptx,
        "sync": _handle_sync,
        "sync-apicil": _handle_sync_apicil,
        "versement-context": _handle_versement_context,
        "versement": _handle_versement,
        "versement-programme-context": _handle_versement_programme_context,
        "versement-programme": _handle_versement_programme,
        "arbitrage-context": _handle_arbitrage_context,
        "arbitrage": _handle_arbitrage,
        "arbitrage-progressif": _handle_arbitrage_progressif,
        "search-funds": _handle_search_funds,
        "listes-fonds": _handle_listes_fonds,
        "analyse-liste": _handle_analyse_liste,
        "docs-fonds": _handle_docs_fonds,
        "expositions-fonds": _handle_expositions_fonds,
        "privacy": _handle_privacy,
    }

    cli_flag = (
        True
        if getattr(args, "anonymize", False)
        else (False if getattr(args, "no_anonymize", False) else None)
    )
    anonymize_active = is_anonymize_enabled(cli_flag)

    vault: AnonymizerVault | None = None
    if args.command != "privacy":
        vault = AnonymizerVault(persist=not bool(args.demo))
        try:
            vault.sync_from_exports(demo=bool(args.demo))
        except Exception:
            # Permet d'exécuter `sync` même avant le premier export CSV local
            pass

        # Résolution transparente des pseudonymes CLIENT_NNN / CTR_NNN en entrée
        try:
            if hasattr(args, "client") and args.client:
                args.client = vault.resolve_client_input(args.client)
            if hasattr(args, "contrat") and args.contrat:
                args.contrat = vault.resolve_contract_input(args.contrat)
            if hasattr(args, "search") and args.search:
                args.search = vault.resolve_search_input(args.search)
            if hasattr(args, "titulaire") and args.titulaire:
                args.titulaire = vault.resolve_client_input(args.titulaire)
            if hasattr(args, "cotitulaire") and args.cotitulaire:
                args.cotitulaire = vault.resolve_client_input(args.cotitulaire)
        except Exception as exc:
            err_payload: dict[str, Any] = {
                "status": "error",
                "command": args.command,
                "error_type": type(exc).__name__,
                "message": str(exc),
            }
            payload = _to_json_safe(err_payload)
            if anonymize_active and vault is not None:
                payload = vault.anonymize_payload(payload)
                payload["anonymized"] = True
            else:
                payload["anonymized"] = False
            json_text = json.dumps(payload, ensure_ascii=False, indent=2)
            print(json_text)
            return 1

    try:
        stderr_ctx = (
            contextlib.redirect_stderr(AnonymizingStream(sys.stderr, vault))
            if (anonymize_active and vault is not None)
            else contextlib.nullcontext()
        )
        with _capture_stdout(), stderr_ctx:
            data, charts = handlers[args.command](args)
        payload = _to_json_safe(
            {
                "status": "ok",
                "command": args.command,
                "demo_mode": bool(args.demo),
                "data": data,
                "charts": charts,
            }
        )
        exit_code = 0
    except ApicilOtpRequiredError as exc:
        payload = _to_json_safe(
            {
                "status": "otp_required",
                "command": args.command,
                "error_type": "apicil_otp_required",
                "contact": exc.contact,
                "type_contact": exc.type_contact,
                "period_days": exc.period_days,
                "message": exc.message,
                "hint": "Relancez avec --otp <CODE>",
            }
        )
        exit_code = 2
    except ContractLookupError as exc:
        payload = _to_json_safe(
            {
                "status": "error",
                "command": args.command,
                "error_type": "contract_lookup",
                "message": str(exc),
                "candidates": exc.candidates,
            }
        )
        exit_code = 1
    except Exception as exc:
        err_payload = {
            "status": "error",
            "command": args.command,
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        dbg = getattr(exc, "debug_info", None)
        if isinstance(dbg, dict) and dbg:
            err_payload["debug_info"] = dbg
        payload = _to_json_safe(err_payload)
        exit_code = 1

    if args.command == "privacy":
        # `privacy` ne révèle jamais de données nominatives sauf `--lookup --no-anonymize`
        payload["anonymized"] = not bool(getattr(args, "no_anonymize", False) and getattr(args, "lookup", None))
    elif anonymize_active and vault is not None:
        payload = vault.anonymize_payload(payload)
        payload["anonymized"] = True
    else:
        payload["anonymized"] = False

    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output_json:
        out_json = Path(args.output_json).resolve()
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json_text, encoding="utf-8")

    print(json_text)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
