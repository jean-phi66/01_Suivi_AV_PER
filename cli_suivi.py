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
from data_loader import (
    ContractLookupError,
    load_suivi_dataset,
    resolve_contract_selection,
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
from proxeema_client import (
    authenticate_proxeema,
    fetch_and_save_proxeema_exports,
    fetch_and_save_quantalys_top10_csv,
    fetch_and_save_suravenir_details,
    fetch_and_save_suravenir_pdfs,
    load_proxeema_credentials,
    load_suravenir_credentials,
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
    return "Releve d'operations TRI"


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
        q = args.search.strip().lower()
        mask = (
            work["Titulaire(s)"].astype(str).str.lower().str.contains(re.escape(q), na=False)
            | work["N° de contrat"].astype(str).str.lower().str.contains(re.escape(q), na=False)
            | work["Contrat"].astype(str).str.lower().str.contains(re.escape(q), na=False)
        )
        work = work[mask].copy()

    if args.enveloppe:
        env_q = args.enveloppe.strip().lower()
        work = work[work["Enveloppe"].astype(str).str.lower().str.contains(re.escape(env_q), na=False)].copy()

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
            )
            zip_out = Path(args.zip_path).resolve()
            zip_out.parent.mkdir(parents=True, exist_ok=True)
            if res.get("zip_bytes"):
                zip_out.write_bytes(res["zip_bytes"])
            return {
                "clients": matched_holders,
                "artifacts": {"zip": str(zip_out)},
                "items": [
                    {k: v for k, v in it.items() if k != "pptx_bytes"}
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
            fname = f"Bilan_{sanitize_pptx_filename(sel['client_name'])}_{sanitize_pptx_filename(sel['contrat_num'])}_{date_tag}.pptx"
            out_path = out_dir / fname
            out_path.write_bytes(pptx_bytes)
            generated_files.append(
                {
                    "client_name": sel["client_name"],
                    "contrat_num": sel["contrat_num"],
                    "enveloppe": sel["enveloppe"],
                    "pptx": str(out_path),
                }
            )
        return {
            "clients": matched_holders,
            "artifacts": {"pptx_files": generated_files},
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

    if args.output_pptx:
        out_pptx = Path(args.output_pptx).resolve()
    else:
        out_dir = Path(args.output_dir or Path.cwd()).resolve()
        fname = f"Bilan_{sanitize_pptx_filename(selection['client_name'])}_{sanitize_pptx_filename(contrat_num)}_{date_tag}.pptx"
        out_pptx = out_dir / fname

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    out_pptx.write_bytes(pptx_bytes)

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

    class_slides_count = len(ctx.get("figures_by_class") or [])
    class_2ans_count = len(ctx.get("figures_by_class_2ans") or [])
    has_proj_8 = 1 if ctx.get("fig_projection_8ans") is not None else 0
    has_proj_2 = 1 if ctx.get("fig_projection_2ans") is not None else 0
    slide_count = 10 + class_slides_count + class_2ans_count + has_proj_8 + has_proj_2

    kpis = _build_numeric_kpis(
        selection["df_contrat_selected"],
        ctx["source_context"],
        ctx["kpis"],
    )

    return {
        "contract": _extract_contract_meta(selection, ctx["suravenir_details"]),
        "kpis": kpis,
        "slide_count": slide_count,
        "missing_funds_labels": ctx.get("missing_funds_labels", []),
        "latest_funds_file": ctx.get("latest_funds_file"),
        "artifacts": {"pptx": str(out_pptx)},
    }, charts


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


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--demo", action="store_true", help="Utilise les exports CSV de démonstration.")
    common.add_argument("--charts-dir", type=str, default=None, help="Dossier d'export des graphiques PNG.")
    common.add_argument("--output-json", type=str, default=None, help="Fichier de sortie JSON complet.")

    contract_sel = argparse.ArgumentParser(add_help=False)
    contract_sel.add_argument("--client", type=str, default=None, help="Nom (ou fragment) du titulaire.")
    contract_sel.add_argument("--contrat", type=str, default=None, help="Numéro du contrat (brut ou normalisé).")

    parser = argparse.ArgumentParser(
        description="CLI Suivi AV/PER — Analyses contrats clients, graphiques PNG et bilans PowerPoint."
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

    p_pptx = sub.add_parser("export-pptx", parents=[common, contract_sel], help="Génère le bilan PowerPoint complet (.pptx).")
    p_pptx.add_argument("--output-pptx", type=str, default=None, help="Chemin exact du fichier .pptx (contrat unique).")
    p_pptx.add_argument("--output-dir", type=str, default=None, help="Dossier de sortie pour le(s) .pptx.")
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

    return parser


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
    }

    try:
        with _capture_stdout():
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
        payload = _to_json_safe(
            {
                "status": "error",
                "command": args.command,
                "error_type": type(exc).__name__,
                "message": str(exc),
            }
        )
        exit_code = 1

    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output_json:
        out_json = Path(args.output_json).resolve()
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json_text, encoding="utf-8")

    print(json_text)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
