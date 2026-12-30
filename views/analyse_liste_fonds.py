from __future__ import annotations

from datetime import datetime
import html as html_lib
import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from streamlit import session_state as ss

from analyse_liste_fonds_charts import build_fig_expositions_synthese, build_fig_sri_optimiz
from analyse_liste_fonds_utils import (
    compute_backtest,
    compute_correlation_analysis,
    compute_efficient_frontier,
    compute_marginal_contributions,
    compute_portfolio_exposures,
    compute_portfolio_optimiz_sri,
    enrich_funds_metadata,
    load_model_list_returns,
    slice_returns_window,
)
from fonds_modeles_utils import (
    ALL_OPERATION_KEYS,
    load_model_lists,
    save_model_lists,
    slugify_list_id,
)
from proxeema_client import (
    fetch_quantalys_model_list_history,
    load_proxeema_credentials,
)
from typage_fonds_utils import SIMPLIFIED_CATEGORIES

QUANTALYS_MAGENTA = "#c2185b"
CLASS_COLORS: dict[str, str] = {
    "Fonds euros": "#2b8a3e",
    "Obligataire": "#1971c2",
    "Actions": "#d9480f",
    "Allocation flexible": "#7048e8",
    "Immobilier": "#e67700",
    "Performance absolue": "#0c8599",
    "Private Equity": "#a61e4d",
    "Produit structuré": "#5c7cfa",
    "Portefeuille": "#f59f00",
}

QUANTALYS_HEATMAP_SCALE = [
    [0.0, "#000099"],
    [0.15, "#0033ff"],
    [0.30, "#00ccff"],
    [0.48, "#00cc66"],
    [0.55, "#66ff00"],
    [0.72, "#ffee00"],
    [0.86, "#ff6600"],
    [1.0, "#aa0000"],
]


def _fmt_pct(val: float | None, decimals: int = 2, signed: bool = False) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "—"
    fmt = f"{val:+.{decimals}f} %" if signed else f"{val:.{decimals}f} %"
    return fmt.replace(".", ",")


def _fmt_num(val: float | None, decimals: int = 2) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "—"
    return f"{val:.{decimals}f}".replace(".", ",")


def _short_label(name: str, max_len: int = 34) -> str:
    txt = str(name or "").strip()
    return txt if len(txt) <= max_len else txt[: max_len - 1] + "…"


def _corr_text_color(val: float) -> str:
    if np.isnan(val):
        return "#888888"
    if val < 0.60:
        return "#1f8b4c"
    if val <= 0.90:
        return "#e09100"
    return "#c0392b"


def _render_quantalys_corr_table_html(
    corr_df: pd.DataFrame,
    ordered_isins: list[str],
    names: dict[str, str],
    classes: dict[str, str],
    class_boundaries: list[tuple[str, int, int]],
    group_by_class: bool,
) -> str:
    """Construit la matrice de corrélation chiffrée HTML fidèle au style Quantalys."""
    boundary_ends = {end_idx for _, _, end_idx in class_boundaries[:-1]} if group_by_class else set()
    class_starts = {start_idx: cls_name for cls_name, start_idx, _ in class_boundaries} if group_by_class else {}

    headers = ["<th style='min-width:260px;text-align:left;padding:6px 8px;border-bottom:2px solid #cbd5e1;'>Support</th>"]
    for idx in range(len(ordered_isins)):
        b_right = "border-right:2px solid #475569;" if idx in boundary_ends else "border-right:1px solid #e2e8f0;"
        title_attr = html_lib.escape(f"{idx + 1}. {names.get(ordered_isins[idx], ordered_isins[idx])}")
        headers.append(
            f"<th title='{title_attr}' style='min-width:44px;text-align:center;padding:6px 4px;"
            f"border-bottom:2px solid #cbd5e1;{b_right}font-size:12px;'>{idx + 1}</th>"
        )

    rows_html: list[str] = []
    for r_idx, r_isin in enumerate(ordered_isins):
        if group_by_class and r_idx in class_starts:
            cls_label = html_lib.escape(class_starts[r_idx])
            cls_col = CLASS_COLORS.get(class_starts[r_idx], "#334155")
            rows_html.append(
                f"<tr style='background:#f8fafc;'>"
                f"<td colspan='{len(ordered_isins) + 1}' style='padding:5px 8px;font-weight:700;"
                f"font-size:12px;color:{cls_col};border-top:2px solid #64748b;border-bottom:1px solid #cbd5e1;'>"
                f"▪ {cls_label}</td></tr>"
            )

        b_bottom = "border-bottom:2px solid #475569;" if r_idx in boundary_ends else "border-bottom:1px solid #e2e8f0;"
        r_name = html_lib.escape(_short_label(names.get(r_isin, r_isin), 38))
        r_full = html_lib.escape(f"{names.get(r_isin, r_isin)} ({r_isin})")
        r_cls = html_lib.escape(classes.get(r_isin, ""))
        r_cls_col = CLASS_COLORS.get(classes.get(r_isin, ""), "#64748b")

        cells = [
            f"<td title='{r_full}' style='padding:5px 8px;{b_bottom}border-right:2px solid #cbd5e1;white-space:nowrap;'>"
            f"<span style='display:inline-block;width:20px;color:#334155;font-weight:600;font-size:12px;'>{r_idx + 1}</span>"
            f"<span style='color:{QUANTALYS_MAGENTA};font-weight:600;font-size:12px;'>{r_name}</span> "
            f"<span style='font-size:10px;color:{r_cls_col};border:1px solid {r_cls_col}40;"
            f"background:{r_cls_col}12;border-radius:8px;padding:1px 5px;'>{r_cls}</span>"
            f"</td>"
        ]
        for c_idx, c_isin in enumerate(ordered_isins):
            val = float(corr_df.loc[r_isin, c_isin])
            b_right = "border-right:2px solid #475569;" if c_idx in boundary_ends else "border-right:1px solid #f1f5f9;"
            if r_idx == c_idx:
                txt = "1,00"
                style = "color:#0f172a;font-weight:700;background:#f1f5f9;"
            elif np.isnan(val):
                txt = "—"
                style = "color:#94a3b8;"
            else:
                txt = f"{val:.2f}".replace(".", ",")
                col_hex = _corr_text_color(val)
                bg = "#fef2f2" if val > 0.90 else ("#fffbeb" if val >= 0.60 else "#f0fdf4")
                style = f"color:{col_hex};font-weight:600;background:{bg};"
            cells.append(
                f"<td style='text-align:center;padding:5px 4px;font-size:12px;{b_bottom}{b_right}{style}'>{txt}</td>"
            )
        rows_html.append("<tr>" + "".join(cells) + "</tr>")

    return (
        "<div style='overflow-x:auto;border:1px solid #e2e8f0;border-radius:8px;background:#ffffff;'>"
        "<table style='border-collapse:collapse;width:100%;font-family:sans-serif;'>"
        "<thead><tr style='background:#f8fafc;'>" + "".join(headers) + "</tr></thead>"
        "<tbody>" + "".join(rows_html) + "</tbody></table></div>"
    )


def _build_interactive_corr_heatmap(
    corr_matrix: pd.DataFrame,
    ordered_isins: list[str],
    c_names: dict[str, str],
    c_classes: dict[str, str],
    boundaries: list[tuple[str, int, int]],
    group_by_class: bool,
    sort_mode: str,
    show_values: bool = False,
    corr_range: tuple[float, float] = (-1.0, 1.0),
    hide_diagonal: bool = False,
) -> tuple[go.Figure, int, int]:
    """Construit la carte thermique 3 couches (fond neutre, heatmap filtrée, scatter cliquable)."""
    n = len(ordered_isins)
    short_labels = [
        f"{i + 1}. {_short_label(c_names[isin_u], 24)}"
        for i, isin_u in enumerate(ordered_isins)
    ]
    z_vals = corr_matrix.to_numpy(dtype="float64")
    c_min, c_max = float(corr_range[0]), float(corr_range[1])

    z_display = np.full_like(z_vals, np.nan, dtype="float64")
    colored_count = 0
    total_off_or_all = n * n - (n if hide_diagonal else 0)

    scatter_x: list[str] = []
    scatter_y: list[str] = []
    scatter_customdata: list[list[str]] = []
    scatter_text: list[str] = []
    scatter_text_colors: list[str] = []

    for ra, ia in enumerate(ordered_isins):
        y_lbl = short_labels[ra]
        for cb, ib in enumerate(ordered_isins):
            x_lbl = short_labels[cb]
            v = float(z_vals[ra, cb])
            is_diag = ra == cb
            in_range = (
                (not np.isnan(v))
                and (not (hide_diagonal and is_diag))
                and (c_min - 1e-9 <= v <= c_max + 1e-9)
            )
            if in_range:
                z_display[ra, cb] = v
                colored_count += 1

            v_str = f"{v:.2f}".replace(".", ",") if not np.isnan(v) else "—"
            hover_html = (
                f"<b>{html_lib.escape(c_names[ia])}</b> ({html_lib.escape(c_classes[ia])})<br>"
                f"vs <b>{html_lib.escape(c_names[ib])}</b> ({html_lib.escape(c_classes[ib])})<br>"
                f"Corrélation : <b>{v_str}</b>"
            )
            if not in_range and not np.isnan(v):
                hover_html += "<br><span style='color:#94a3b8'>(hors filtre couleur)</span>"
            hover_html += "<br><span style='color:#64748b'>Cliquer pour tracer l'évolution</span>"

            scatter_x.append(x_lbl)
            scatter_y.append(y_lbl)
            scatter_customdata.append([ia, ib, hover_html])
            scatter_text.append("" if (hide_diagonal and is_diag) else v_str)

            if not in_range or np.isnan(v):
                scatter_text_colors.append("#94a3b8")
            elif v >= 0.80 or v <= -0.55:
                scatter_text_colors.append("#ffffff")
            else:
                scatter_text_colors.append("#0f172a")

    fig_hm = go.Figure()
    # Couche 0 : fond gris neutre pour toutes les cases (visible lorsque z_display est NaN)
    fig_hm.add_trace(
        go.Heatmap(
            z=np.zeros_like(z_vals, dtype="float64"),
            x=short_labels,
            y=short_labels,
            zmin=0.0,
            zmax=1.0,
            xgap=2,
            ygap=2,
            colorscale=[[0.0, "#f1f5f9"], [1.0, "#f1f5f9"]],
            showscale=False,
            hoverinfo="skip",
        )
    )
    # Couche 1 : carte thermique colorée filtrée selon corr_range / hide_diagonal
    fig_hm.add_trace(
        go.Heatmap(
            z=z_display,
            x=short_labels,
            y=short_labels,
            zmin=-1.0,
            zmax=1.0,
            xgap=2,
            ygap=2,
            colorscale=QUANTALYS_HEATMAP_SCALE,
            hoverinfo="skip",
            colorbar=dict(
                title="Corrélation",
                tickvals=[-1.0, -0.5, 0.0, 0.5, 1.0],
                ticktext=["-1 (Faible)", "-0,5", "0", "0,5", "1 (Forte)"],
            ),
        )
    )
    # Couche 2 : marqueurs Scatter transparents (capture on_select + texte optionnel)
    marker_size = max(12, min(36, int(760 / max(n, 1))))
    font_size = max(7, min(11, int(280 / max(n, 1))))
    fig_hm.add_trace(
        go.Scatter(
            x=scatter_x,
            y=scatter_y,
            mode="markers+text" if show_values else "markers",
            text=scatter_text if show_values else None,
            textposition="middle center",
            textfont=dict(size=font_size, color=scatter_text_colors) if show_values else None,
            marker=dict(
                symbol="square",
                size=marker_size,
                color="rgba(0,0,0,0)",
            ),
            unselected=dict(marker=dict(opacity=1.0)),
            selected=dict(
                marker=dict(
                    opacity=1.0,
                    color="rgba(15,23,42,0.22)",
                )
            ),
            customdata=scatter_customdata,
            hovertemplate="%{customdata[2]}<extra></extra>",
            showlegend=False,
        )
    )

    if group_by_class and len(boundaries) > 1:
        for _, _, end_idx in boundaries[:-1]:
            pos = end_idx + 0.5
            fig_hm.add_shape(
                type="line", x0=-0.5, x1=n - 0.5, y0=pos, y1=pos,
                line=dict(color="#0f172a", width=2.2),
            )
            fig_hm.add_shape(
                type="line", x0=pos, x1=pos, y0=-0.5, y1=n - 0.5,
                line=dict(color="#0f172a", width=2.2),
            )

    subtitle_hm = (
        "Triés par volatilité (Moins volatil → Plus volatil)"
        if sort_mode == "volatility" and not group_by_class
        else ("Groupés par classe d'actif" if group_by_class else "Ordre de la liste")
    )
    fig_hm.update_layout(
        title=f"Corrélation visuelle — {subtitle_hm}",
        clickmode="event+select",
        showlegend=False,
        xaxis=dict(range=[-0.5, n - 0.5], showgrid=False, zeroline=False),
        yaxis=dict(range=[n - 0.5, -0.5], showgrid=False, zeroline=False),
        height=max(460, 42 * n + 150),
        margin=dict(l=20, r=20, t=50, b=40),
    )
    return fig_hm, colored_count, total_off_or_all


def _extract_clicked_isins_from_plotly_event(
    hm_event: Any,
    ordered_isins: list[str],
) -> tuple[list[str], tuple[tuple[int, str, str], ...] | None]:
    """Extrait les ISIN sélectionnés depuis un événement `st.plotly_chart(on_select='rerun')`."""
    if hm_event is None:
        return [], None
    selection = hm_event.get("selection") if isinstance(hm_event, dict) else getattr(hm_event, "selection", None)
    if selection is None:
        return [], None
    points = selection.get("points") if isinstance(selection, dict) else getattr(selection, "points", None)
    if not points:
        return [], None

    n = len(ordered_isins)
    ordered_unique: list[str] = []
    seen: set[str] = set()
    sig_parts: list[tuple[int, str, str]] = []

    for pt in points:
        if not isinstance(pt, dict):
            continue
        p_idx = pt.get("point_index")
        if p_idx is None:
            p_idx = pt.get("pointIndex")
        cd = pt.get("customdata")
        ia, ib = "", ""
        if isinstance(cd, (list, tuple)) and len(cd) >= 2:
            ia, ib = str(cd[0] or ""), str(cd[1] or "")
        elif isinstance(p_idx, int) and n > 0 and 0 <= p_idx < n * n:
            ia = ordered_isins[p_idx // n]
            ib = ordered_isins[p_idx % n]
        if not ia and not ib:
            continue
        sig_parts.append((int(p_idx) if isinstance(p_idx, int) else -1, ia, ib))
        for code in (ia, ib):
            if code in ordered_isins and code not in seen:
                seen.add(code)
                ordered_unique.append(code)

    if not ordered_unique:
        return [], None
    return ordered_unique, tuple(sorted(sig_parts))


def _compute_joint_evolution_data(
    returns_df: pd.DataFrame,
    selected_isins: list[str],
    c_names: dict[str, str],
    c_classes: dict[str, str],
    portfolio_series: pd.Series | None = None,
) -> dict[str, Any]:
    """Calcule les courbes Base 100 conjointes et le tableau comparatif de métriques."""
    valid_isins = [i for i in selected_isins if i in returns_df.columns]
    if not valid_isins or returns_df.empty:
        return {
            "wealth_df": pd.DataFrame(),
            "metrics_df": pd.DataFrame(),
            "corr_matrix": pd.DataFrame(),
            "avg_pair_corr": np.nan,
            "pair_corr": np.nan,
            "actual_years": 0.0,
        }

    sub = returns_df[valid_isins].dropna(how="any").sort_index()
    if sub.empty:
        return {
            "wealth_df": pd.DataFrame(),
            "metrics_df": pd.DataFrame(),
            "corr_matrix": pd.DataFrame(),
            "avg_pair_corr": np.nan,
            "pair_corr": np.nan,
            "actual_years": 0.0,
        }

    # Base 100 ancrée exactement à 100,00 au premier jour
    wealth_cols: dict[str, pd.Series] = {}
    for isin_u in valid_isins:
        cum = (1.0 + sub[isin_u].astype("float64")).cumprod()
        first_val = float(cum.iloc[0]) if len(cum) > 0 and float(cum.iloc[0]) != 0.0 else 1.0
        wealth_cols[isin_u] = (cum / first_val) * 100.0
    wealth_df = pd.DataFrame(wealth_cols, index=sub.index)

    if portfolio_series is not None and not portfolio_series.empty:
        p_aligned = portfolio_series.reindex(sub.index).dropna()
        if not p_aligned.empty and float(p_aligned.iloc[0]) != 0.0:
            wealth_df["__PORTFOLIO__"] = (p_aligned / float(p_aligned.iloc[0])) * 100.0

    days_span = max((sub.index[-1] - sub.index[0]).days, 1)
    actual_years = days_span / 365.25
    obs_per_year = max(len(sub) / max(actual_years, 1e-6), 1.0)
    corr_mat = sub.corr() if len(valid_isins) >= 2 else pd.DataFrame()
    ref_isin = valid_isins[0]

    metric_rows: list[dict[str, Any]] = []
    for isin_u in valid_isins:
        s_ret = sub[isin_u].astype("float64")
        s_w = wealth_df[isin_u].astype("float64")
        total_ret = (float(s_w.iloc[-1]) / float(s_w.iloc[0]) - 1.0) * 100.0 if len(s_w) > 1 else 0.0
        cagr = ((1.0 + total_ret / 100.0) ** (1.0 / actual_years) - 1.0) * 100.0 if actual_years >= 0.05 else np.nan
        ann_vol = float(s_ret.std(ddof=1)) * math.sqrt(obs_per_year) * 100.0 if len(s_ret) > 1 else np.nan
        running_max = s_w.cummax()
        max_dd = float(((s_w / running_max) - 1.0).min() * 100.0) if len(s_w) > 0 else np.nan
        corr_ref = (
            1.0
            if isin_u == ref_isin
            else (float(corr_mat.loc[isin_u, ref_isin]) if not corr_mat.empty else np.nan)
        )
        metric_rows.append(
            {
                "Support": c_names.get(isin_u, isin_u),
                "ISIN": isin_u,
                "Classe d'actif": c_classes.get(isin_u, ""),
                "Perf. cumulée (%)": total_ret,
                "Perf. annualisée (%)": cagr,
                "Volatilité ann. (%)": ann_vol,
                "Max Drawdown (%)": max_dd,
                "Corr. vs 1er fonds": corr_ref,
            }
        )

    avg_pair_corr = np.nan
    pair_corr = np.nan
    if len(valid_isins) >= 2 and not corr_mat.empty:
        vals = [
            float(corr_mat.iloc[i, j])
            for i in range(len(valid_isins))
            for j in range(i + 1, len(valid_isins))
            if not np.isnan(float(corr_mat.iloc[i, j]))
        ]
        if vals:
            avg_pair_corr = float(np.mean(vals))
            if len(valid_isins) == 2:
                pair_corr = vals[0]

    return {
        "wealth_df": wealth_df,
        "metrics_df": pd.DataFrame(metric_rows),
        "corr_matrix": corr_mat,
        "avg_pair_corr": avg_pair_corr,
        "pair_corr": pair_corr,
        "actual_years": actual_years,
    }


def _format_updated_at(iso_str: str | None) -> str:
    if not iso_str:
        return "inconnue"
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        return dt.strftime("%d/%m/%Y à %H:%M")
    except ValueError:
        return str(iso_str)


def _fmt_date(val: object) -> str:
    if val is None or pd.isna(val):
        return "—"
    try:
        return pd.Timestamp(val).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return "—"


# ---------------------------------------------------------------------------
# En-tête & sélection de la liste de fonds type
# ---------------------------------------------------------------------------
st.title("🧪 Analyse des listes de fonds types")
st.caption(
    "Backtest historique, matrice de corrélation (avec groupement et analyse intra-groupe par classe d'actif), "
    "indicateurs Quantalys et frontière efficiente de Markowitz à partir des valorisations Optimiz-Portfolio."
)

flash_msg = ss.pop("alf_flash_msg", None)
if flash_msg:
    st.success(str(flash_msg))

all_lists = load_model_lists()
if not all_lists:
    st.info(
        "Aucune liste de fonds type n'est encore enregistrée. "
        "Créez-en une dans **PARAMETRES → Listes de fonds types** pour lancer l'analyse."
    )
    st.stop()

list_options = {item["id"]: f"{item['nom']} ({len(item.get('fonds') or [])} fonds)" for item in all_lists}
list_by_id = {item["id"]: item for item in all_lists}

c_sel, c_btn = st.columns([3, 2], vertical_alignment="bottom")
with c_sel:
    selected_id = st.selectbox(
        "Liste de fonds type à analyser",
        options=list(list_options.keys()),
        format_func=lambda k: list_options[k],
        key="alf_selected_list_id",
    )

selected_list = list_by_id[selected_id]
raw_funds = enrich_funds_metadata(selected_list.get("fonds") or [])
if not raw_funds:
    st.warning("Cette liste ne contient aucun support.")
    st.stop()

with c_btn:
    if st.button(
        "🔄 Récupérer / actualiser les valorisations (Optimiz-Portfolio)",
        type="primary",
        use_container_width=True,
        key="alf_btn_fetch_quantalys",
    ):
        creds_p = load_proxeema_credentials()
        if not creds_p or not creds_p.get("username") or not creds_p.get("password"):
            st.error("Identifiants Proxeema / Quantalys requis (enregistrez-les dans « Import données »).")
        else:
            with st.status(
                f"Récupération des valorisations de « {selected_list['nom']} » sur Optimiz-Portfolio...",
                expanded=True,
            ) as status_box:
                def _on_progress(step: int, total: int, message: str) -> None:
                    status_box.write(f"Étape {step}/{total} — {message}")

                try:
                    fetch_res = fetch_quantalys_model_list_history(
                        username=creds_p["username"],
                        password=creds_p["password"],
                        funds=raw_funds,
                        list_id=selected_id,
                        list_name=selected_list["nom"],
                        progress_callback=_on_progress,
                    )
                    n_res = len(fetch_res.get("resolved_funds") or [])
                    n_unres = len(fetch_res.get("unresolved_funds") or [])
                    status_box.update(
                        label="Valorisations récupérées avec succès !",
                        state="complete",
                        expanded=False,
                    )
                    period_txt = (
                        f"Période : {fetch_res.get('min_date')} → {fetch_res.get('max_date')}"
                        if fetch_res.get("min_date") and fetch_res.get("max_date")
                        else "Aucune date disponible"
                    )
                    extra_warn = f" · {n_unres} support(s) non résolu(s)." if n_unres else ""
                    ss.pop(f"alf_weights_table_{selected_id}", None)
                    ss.pop(f"alf_weights_sig_{selected_id}", None)
                    ss[f"alf_editor_ver_{selected_id}"] = int(ss.get(f"alf_editor_ver_{selected_id}", 0)) + 1
                    ss["alf_flash_msg"] = (
                        f"{n_res} support(s) récupéré(s) depuis Optimiz-Portfolio. {period_txt}{extra_warn}"
                    )
                    st.rerun()
                except Exception as exc:
                    status_box.update(
                        label="Échec de la récupération Optimiz-Portfolio",
                        state="error",
                        expanded=True,
                    )
                    st.error(f"Erreur : {exc}")

if selected_list.get("description"):
    st.caption(f"Description : {selected_list['description']}")

# ---------------------------------------------------------------------------
# Paramètres d'analyse
# ---------------------------------------------------------------------------
c_p1, c_p2, c_p3, c_p4 = st.columns(4)
with c_p1:
    horizon = st.selectbox(
        "Horizon d'analyse",
        options=["1 an", "3 ans", "5 ans", "Max commun", "Personnalisé"],
        index=1,
        key="alf_horizon",
    )
with c_p2:
    freq_label = st.selectbox(
        "Fréquence des rendements",
        options=["Journalière (jours ouvrés)", "Hebdomadaire (vendredi)"],
        index=0,
        key="alf_frequency",
    )
    frequency = "daily_bdays" if freq_label.startswith("Journalière") else "weekly"
with c_p3:
    rebal_label = st.selectbox(
        "Rééquilibrage du backtest",
        options=["Mensuel", "Annuel", "Buy & Hold", "Quotidien (poids constants)"],
        index=0,
        key="alf_rebalance",
    )
    rebalance_map = {
        "Mensuel": "monthly",
        "Annuel": "annual",
        "Buy & Hold": "buy_and_hold",
        "Quotidien (poids constants)": "daily",
    }
    rebalance = rebalance_map[rebal_label]
with c_p4:
    rf_pct = st.number_input(
        "Taux sans risque (% / an)",
        min_value=0.0,
        max_value=10.0,
        value=0.0,
        step=0.25,
        format="%.2f",
        key="alf_rf_pct",
    )
    rf_annual = rf_pct / 100.0

custom_start_ts: pd.Timestamp | None = None
custom_end_ts: pd.Timestamp | None = None
if horizon == "Personnalisé":
    cd1, cd2 = st.columns(2)
    with cd1:
        d_start = st.date_input("Date de début", value=pd.Timestamp.today() - pd.DateOffset(years=2), key="alf_start_dt")
        custom_start_ts = pd.Timestamp(d_start)
    with cd2:
        d_end = st.date_input("Date de fin", value=pd.Timestamp.today(), key="alf_end_dt")
        custom_end_ts = pd.Timestamp(d_end)

# ---------------------------------------------------------------------------
# Chargement des données (cache local liste type ou fallback export global)
# ---------------------------------------------------------------------------
all_isins = [f["Code ISIN"] for f in raw_funds if f["Code ISIN"]]
loaded = load_model_list_returns(selected_id, all_isins, frequency=frequency)
returns_df: pd.DataFrame = loaded["returns_df"]
coverage_df: pd.DataFrame = loaded["coverage"]
meta = loaded["meta"]
source = loaded["source"]

if source == "cache_liste" and meta:
    st.caption(
        f"Source : cache Optimiz-Portfolio de la liste · mis à jour le **{_format_updated_at(meta.get('updated_at'))}** "
        f"({meta.get('min_date') or '—'} → {meta.get('max_date') or '—'})"
    )
elif source == "cache_liste+global" and meta:
    st.caption(
        f"Source : cache liste ({_format_updated_at(meta.get('updated_at'))}) + complément export global existant. "
        "Cliquez sur **Actualiser** pour interroger Optimiz-Portfolio."
    )
elif source == "export_global":
    st.info(
        "Aperçu chargé depuis l'export global existant (`Export_Top_10_test.csv`) — "
        "cliquez sur **🔄 Récupérer / actualiser les valorisations (Optimiz-Portfolio)** "
        "pour récupérer l'historique complet de tous les fonds de cette liste."
    )
else:
    st.warning(
        "Aucune valorisation historique trouvée localement pour cette liste. "
        "Cliquez sur **🔄 Récupérer / actualiser les valorisations (Optimiz-Portfolio)** pour lancer le téléchargement."
    )
    st.stop()

if meta and (meta.get("unresolved_funds") or []):
    unres_names = ", ".join(
        str(u.get("support") or u.get("code_isin") or "?") for u in (meta.get("unresolved_funds") or [])
    )
    st.warning(f"Supports non résolus dans Quantalys lors du dernier téléchargement : {unres_names}")

# ---------------------------------------------------------------------------
# Éditeur des pondérations testées & couverture historique
# ---------------------------------------------------------------------------
cov_by_isin = {
    row["Code ISIN"]: row for _, row in coverage_df.iterrows()
} if not coverage_df.empty else {}

state_key_df = f"alf_weights_table_{selected_id}"
sig_key = f"alf_weights_sig_{selected_id}"
editor_ver_key = f"alf_editor_ver_{selected_id}"
available_sig = (
    source,
    str((meta or {}).get("updated_at") or ""),
    tuple(f["Code ISIN"] for f in raw_funds),
    tuple(
        sorted(
            i
            for i, r in cov_by_isin.items()
            if pd.notna(r.get("n_obs")) and int(r.get("n_obs")) >= 20
        )
    ),
)
if (
    state_key_df not in ss
    or len(ss[state_key_df]) != len(raw_funds)
    or ss.get(sig_key) != available_sig
):
    init_rows = []
    for f in raw_funds:
        isin_u = f["Code ISIN"]
        cov_r = cov_by_isin.get(isin_u, {})
        has_data = bool(pd.notna(cov_r.get("n_obs")) and int(cov_r.get("n_obs")) >= 20)
        init_rows.append(
            {
                "Actif": has_data,
                "Nom": f["Nom"],
                "Code ISIN": isin_u,
                "Classe d'actif": f["Classe d'actif"],
                "Poids (%)": float(f["Poids (%)"]),
            }
        )
    ss[state_key_df] = pd.DataFrame(init_rows)
    ss[sig_key] = available_sig
    ss[editor_ver_key] = int(ss.get(editor_ver_key, 0)) + 1

with st.expander("⚙️ Pondérations testées & couverture historique des supports", expanded=False):
    b_rst, b_eq, b_exc = st.columns(3)
    with b_rst:
        if st.button("✅ Tout sélectionner & réinitialiser poids", use_container_width=True, key="alf_btn_reset_w"):
            rows_rst = []
            for f in raw_funds:
                cov_r = cov_by_isin.get(f["Code ISIN"], {})
                has_data = bool(pd.notna(cov_r.get("n_obs")) and int(cov_r.get("n_obs")) >= 20)
                rows_rst.append(
                    {
                        "Actif": has_data,
                        "Nom": f["Nom"],
                        "Code ISIN": f["Code ISIN"],
                        "Classe d'actif": f["Classe d'actif"],
                        "Poids (%)": float(f["Poids (%)"]),
                    }
                )
            ss[state_key_df] = pd.DataFrame(rows_rst)
            ss[editor_ver_key] = int(ss.get(editor_ver_key, 0)) + 1
            st.rerun()
    with b_eq:
        if st.button("⚖️ Équipondérer les actifs", use_container_width=True, key="alf_btn_eq_w"):
            df_cur = ss[state_key_df].copy()
            n_act = int(df_cur["Actif"].sum())
            if n_act > 0:
                eq_val = round(100.0 / n_act, 2)
                df_cur["Poids (%)"] = [eq_val if a else 0.0 for a in df_cur["Actif"]]
                ss[state_key_df] = df_cur
                ss[editor_ver_key] = int(ss.get(editor_ver_key, 0)) + 1
                st.rerun()
    with b_exc:
        horizon_yrs_map = {"1 an": 1.0, "3 ans": 3.0, "5 ans": 5.0}
        target_yrs = horizon_yrs_map.get(horizon)
        if st.button(
            "🧹 Exclure les supports < horizon",
            use_container_width=True,
            disabled=target_yrs is None,
            key="alf_btn_excl_short",
        ):
            df_cur = ss[state_key_df].copy()
            new_act = []
            for _, row in df_cur.iterrows():
                cov_r = cov_by_isin.get(row["Code ISIN"], {})
                yrs_span = float(cov_r.get("years_span") or 0.0)
                has_data = bool(pd.notna(cov_r.get("n_obs")) and int(cov_r.get("n_obs")) >= 20)
                new_act.append(bool(has_data and yrs_span >= (target_yrs - 0.15)))
            if any(new_act):
                df_cur["Actif"] = new_act
                ss[state_key_df] = df_cur
                ss[editor_ver_key] = int(ss.get(editor_ver_key, 0)) + 1
                st.rerun()
            else:
                st.warning(f"Aucun support ne couvre l'horizon {horizon}.")

    editor_df = ss[state_key_df].copy()
    editor_df["Début"] = [_fmt_date(cov_by_isin.get(i, {}).get("first_date")) for i in editor_df["Code ISIN"]]
    editor_df["Fin"] = [_fmt_date(cov_by_isin.get(i, {}).get("last_date")) for i in editor_df["Code ISIN"]]
    editor_df["Nb obs."] = [
        int(cov_by_isin.get(i, {}).get("n_obs"))
        if pd.notna(cov_by_isin.get(i, {}).get("n_obs"))
        else 0
        for i in editor_df["Code ISIN"]
    ]
    editor_df["Statut"] = [str(cov_by_isin.get(i, {}).get("status") or "Absent") for i in editor_df["Code ISIN"]]

    edited = st.data_editor(
        editor_df,
        hide_index=True,
        use_container_width=True,
        disabled=["Nom", "Code ISIN", "Classe d'actif", "Début", "Fin", "Nb obs.", "Statut"],
        column_config={
            "Actif": st.column_config.CheckboxColumn("Actif", width="small"),
            "Poids (%)": st.column_config.NumberColumn("Poids (%)", min_value=0.0, max_value=100.0, step=0.5, format="%.2f"),
            "Nb obs.": st.column_config.NumberColumn("Nb obs.", format="%d"),
        },
        key=f"alf_editor_{selected_id}_{ss.get(editor_ver_key, 0)}",
    )
    ss[state_key_df] = edited[["Actif", "Nom", "Code ISIN", "Classe d'actif", "Poids (%)"]].copy()

# Préparation des séries alignées selon les supports cochés
active_rows = ss[state_key_df]
requested_isins = [
    str(r["Code ISIN"]).strip().upper()
    for _, r in active_rows.iterrows()
    if bool(r["Actif"])
]
weights_by_isin = {
    str(r["Code ISIN"]).strip().upper(): float(r["Poids (%)"] or 0.0)
    for _, r in active_rows.iterrows()
    if bool(r["Actif"])
}
name_by_isin = {f["Code ISIN"]: f["Nom"] for f in raw_funds}

win = slice_returns_window(
    returns_df,
    requested_isins,
    horizon=horizon,
    start_date=custom_start_ts,
    end_date=custom_end_ts,
)
aligned_df: pd.DataFrame = win["aligned_df"]
active_isins: list[str] = win["active_isins"]
excluded_isins: list[str] = win["excluded_isins"]
limiting_funds: list[str] = win["limiting_funds"]

if excluded_isins:
    ex_labels = ", ".join(f"{name_by_isin.get(i, i)} ({i})" for i in excluded_isins)
    st.warning(f"Supports exclus de l'analyse (historique absent ou insuffisant) : {ex_labels}")

if aligned_df.empty or len(active_isins) < 1:
    st.error("Impossible de lancer l'analyse : aucune période commune suffisante pour les supports sélectionnés.")
    st.stop()

if win["shorter_than_requested"] and limiting_funds:
    lim_labels = ", ".join(f"{name_by_isin.get(i, i)} ({i})" for i in limiting_funds)
    st.info(
        f"Période commune effective : **{_fmt_date(win['start_date'])} → {_fmt_date(win['end_date'])}** "
        f"({win['actual_years']:.2f} an(s), {len(aligned_df)} observations), "
        f"limitée par l'historique plus récent de : **{lim_labels}**. "
        "Vous pouvez les décocher dans l'expander ci-dessus pour analyser un historique plus long."
    )
else:
    st.caption(
        f"Période commune analysée : **{_fmt_date(win['start_date'])} → {_fmt_date(win['end_date'])}** "
        f"({win['actual_years']:.2f} an(s) · {len(aligned_df)} observations · {len(active_isins)} support(s) actif(s))."
    )

# ---------------------------------------------------------------------------
# Calculs principaux
# ---------------------------------------------------------------------------
backtest = compute_backtest(
    aligned_df,
    raw_funds,
    weights_by_isin,
    rebalance=rebalance,
    rf_annual=rf_annual,
)
optimiz_sri_res = compute_portfolio_optimiz_sri(
    returns_df,
    active_isins,
    weights_by_isin,
    raw_funds,
    rebalance=rebalance,
)
exposures_res = compute_portfolio_exposures(active_isins, weights_by_isin)
if backtest["used_equal_weight"]:
    st.info("La somme des poids actifs étant nulle, une **équipondération** automatique a été appliquée.")

# ---------------------------------------------------------------------------
# Onglets d'analyse
# ---------------------------------------------------------------------------
tab_bt, tab_exp, tab_corr, tab_ind, tab_ef = st.tabs(
    [
        "📈 Backtest & Performance",
        "🌍 Expositions & SRI",
        "🔗 Corrélations & Classes d'actifs",
        "📊 Indicateurs & Contribution",
        "🎯 Frontière efficiente",
    ]
)

# ==================== ONGLET 1 : BACKTEST & PERFORMANCE ====================
with tab_bt:
    pm = backtest["portfolio_metrics"]
    k1, k2, k3, k4, k5, k6, k7 = st.columns(7)
    k1.metric("Perf. cumulée", _fmt_pct(pm["total_return"] * 100.0, signed=True))
    k2.metric("Perf. annualisée", _fmt_pct(pm["cagr"] * 100.0, signed=True))
    k3.metric("Volatilité ann.", _fmt_pct(pm["volatility"] * 100.0))
    k4.metric("Ratio de Sharpe", _fmt_num(pm["sharpe"]))
    k5.metric("Max Drawdown", _fmt_pct(pm["max_drawdown"] * 100.0))
    k6.metric("Ratio de Calmar", _fmt_num(pm["calmar"]))
    sri_v = optimiz_sri_res.get("sri_optimiz")
    k7.metric(
        "SRI Optimiz",
        f"{sri_v} / 7" if sri_v is not None else "—",
        help=f"Volatilité hebdo 5 ans : {_fmt_pct(optimiz_sri_res.get('vol_weekly_5y_pct'))}",
    )

    show_indiv = st.checkbox("Afficher les fonds individuels sur la courbe Base 100", value=True, key="alf_bt_show_indiv")

    wealth_df: pd.DataFrame = backtest["wealth_base100"]
    fig_bt = go.Figure()
    if show_indiv:
        for col in wealth_df.columns:
            if col == "Portefeuille":
                continue
            fig_bt.add_trace(
                go.Scatter(
                    x=wealth_df.index,
                    y=wealth_df[col],
                    mode="lines",
                    name=_short_label(col, 32),
                    line=dict(width=1.4),
                    opacity=0.65,
                    hovertemplate="%{fullData.name}<br>%{x|%d/%m/%Y} : <b>%{y:.2f}</b><extra></extra>",
                )
            )
    fig_bt.add_trace(
        go.Scatter(
            x=wealth_df.index,
            y=wealth_df["Portefeuille"],
            mode="lines",
            name="Portefeuille (liste pondérée)",
            line=dict(color=QUANTALYS_MAGENTA, width=3.2),
            hovertemplate="Portefeuille<br>%{x|%d/%m/%Y} : <b>%{y:.2f}</b><extra></extra>",
        )
    )
    fig_bt.update_layout(
        title="Performance backtestée (Base 100)",
        yaxis_title="Base 100",
        xaxis_title="",
        hovermode="x unified",
        height=440,
        margin=dict(l=20, r=20, t=50, b=30),
        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5),
    )
    st.plotly_chart(fig_bt, use_container_width=True)

    dd_df: pd.DataFrame = backtest["drawdown_df"]
    fig_dd = go.Figure()
    fig_dd.add_trace(
        go.Scatter(
            x=dd_df.index,
            y=dd_df["Portefeuille"],
            mode="lines",
            fill="tozeroy",
            name="Drawdown portefeuille",
            line=dict(color="#c0392b", width=1.6),
            fillcolor="rgba(192, 57, 43, 0.18)",
            hovertemplate="%{x|%d/%m/%Y} : <b>%{y:.2f} %</b><extra></extra>",
        )
    )
    fig_dd.update_layout(
        title="Drawdown historique du portefeuille (%)",
        yaxis_title="Drawdown (%)",
        height=240,
        margin=dict(l=20, r=20, t=45, b=25),
    )
    st.plotly_chart(fig_dd, use_container_width=True)

    st.subheader("Performances par année civile (%)")
    cal_df: pd.DataFrame = backtest["calendar_returns_df"]
    if not cal_df.empty:
        def _style_cal(val: object) -> str:
            try:
                v = float(val)
            except (TypeError, ValueError):
                return ""
            if np.isnan(v):
                return ""
            if v > 0:
                return "color: #1f8b4c; font-weight: 600;"
            if v < 0:
                return "color: #c0392b; font-weight: 600;"
            return "color: #475569;"

        st.dataframe(
            cal_df.style.format("{:+.2f} %", na_rep="—").map(_style_cal),
            use_container_width=True,
        )

    st.subheader("Indicateurs détaillés par support")
    fm_df: pd.DataFrame = backtest["funds_metrics_df"]
    fmt_map = {
        "Poids (%)": "{:.2f} %",
        "Perf. cumulée (%)": "{:+.2f} %",
        "Perf. annualisée (%)": "{:+.2f} %",
        "Volatilité (%)": "{:.2f} %",
        "Ratio de Sharpe": "{:.2f}",
        "Ratio de Sortino": "{:.2f}",
        "Max Drawdown (%)": "{:.2f} %",
        "Ratio de Calmar": "{:.2f}",
        "Meilleur mois (%)": "{:+.2f} %",
        "Pire mois (%)": "{:+.2f} %",
        "Mois positifs (%)": "{:.1f} %",
    }
    st.dataframe(
        fm_df.style.format(fmt_map, na_rep="—"),
        hide_index=True,
        use_container_width=True,
    )

# ==================== ONGLET 2 : CORRÉLATIONS & CLASSES D'ACTIFS ====================
with tab_corr:
    if len(active_isins) < 2:
        st.info("Sélectionnez au moins 2 supports actifs pour calculer les corrélations.")
    else:
        cc1, cc2 = st.columns([1, 2])
        with cc1:
            group_by_class = st.checkbox(
                "Grouper par classe d'actif",
                value=True,
                key="alf_corr_group_class",
            )
        with cc2:
            sort_choice = st.selectbox(
                "Ordre des supports",
                options=[
                    "Par classe d'actif",
                    "Par volatilité croissante (Moins → Plus volatil)",
                    "Ordre de la liste",
                ],
                index=0,
                key="alf_corr_sort_mode",
            )
            sort_mode_map = {
                "Par classe d'actif": "asset_class",
                "Par volatilité croissante (Moins → Plus volatil)": "volatility",
                "Ordre de la liste": "list_order",
            }
            sort_mode = sort_mode_map[sort_choice]

        meta_by_isin_corr = {f["Code ISIN"]: f["Classe d'actif"] for f in raw_funds}
        class_rank = {c: idx for idx, c in enumerate(SIMPLIFIED_CATEGORIES)}
        available_classes = sorted(
            {meta_by_isin_corr.get(i, "Allocation flexible") for i in active_isins},
            key=lambda c: (class_rank.get(c, 99), c),
        )
        cls_sig = "_".join(available_classes)
        selected_corr_classes = st.multiselect(
            "Classes d'actifs à inclure dans la matrice",
            options=available_classes,
            default=available_classes,
            help="Retirez une ou plusieurs classes d'actifs pour filtrer la matrice de corrélation globale, la carte thermique et les paires.",
            key=f"alf_corr_classes_{selected_id}_{cls_sig}",
        )
        corr_isins = [
            i for i in active_isins if meta_by_isin_corr.get(i, "Allocation flexible") in selected_corr_classes
        ]
        if len(selected_corr_classes) < len(available_classes):
            st.caption(
                f"Filtre actif : {len(corr_isins)}/{len(active_isins)} support(s) "
                f"dans {len(selected_corr_classes)} classe(s) d'actifs."
            )

        st.markdown(
            "<div style='padding:8px 14px;border-radius:6px;background:#f8fafc;border:1px solid #e2e8f0;"
            "font-size:13px;margin-bottom:10px;text-align:center;'>"
            "<span style='color:#1f8b4c;font-weight:700;'>Vert</span> : Bon potentiel de diversification (corrélation &lt; 0,60)"
            "&nbsp;&nbsp;|&nbsp;&nbsp;"
            "<span style='color:#e09100;font-weight:700;'>Orange</span> : Potentiel moyen (0,60 à 0,90)"
            "&nbsp;&nbsp;|&nbsp;&nbsp;"
            "<span style='color:#c0392b;font-weight:700;'>Rouge</span> : Mauvais potentiel / redondance (&gt; 0,90)"
            "</div>",
            unsafe_allow_html=True,
        )

        if len(corr_isins) < 2:
            st.info("Sélectionnez suffisamment de classes d'actifs pour disposer d'au moins 2 supports.")
        else:
            corr_res = compute_correlation_analysis(
                aligned_df[corr_isins],
                raw_funds,
                weights_by_isin,
                sort_mode=sort_mode,
                group_by_class=group_by_class,
            )
            ordered_isins = corr_res["ordered_isins"]
            corr_matrix: pd.DataFrame = corr_res["corr_matrix"]
            c_names: dict[str, str] = corr_res["names"]
            c_classes: dict[str, str] = corr_res["classes"]
            boundaries = corr_res["class_boundaries"]

            st.subheader("1. Corrélation des fonds entre eux")
            table_html = _render_quantalys_corr_table_html(
                corr_matrix,
                ordered_isins,
                c_names,
                c_classes,
                boundaries,
                group_by_class=group_by_class,
            )
            st.markdown(table_html, unsafe_allow_html=True)

            st.markdown("")
            st.subheader("2. Carte thermique des corrélations")

            hm_c1, hm_c2, hm_c3 = st.columns([1.3, 1.3, 2.4])
            with hm_c1:
                show_hm_values = st.checkbox(
                    "Afficher les valeurs dans les cases",
                    value=(len(ordered_isins) <= 20),
                    key=f"alf_hm_vals_{selected_id}",
                )
            with hm_c2:
                hide_hm_diag = st.checkbox(
                    "Masquer la diagonale (1,00)",
                    value=False,
                    key=f"alf_hm_hide_diag_{selected_id}",
                )
            with hm_c3:
                hm_corr_range = st.slider(
                    "Filtre couleur — plage de corrélation affichée",
                    min_value=-1.0,
                    max_value=1.0,
                    value=(-1.0, 1.0),
                    step=0.05,
                    key=f"alf_hm_range_{selected_id}",
                )

            fig_hm, colored_cells, total_cells = _build_interactive_corr_heatmap(
                corr_matrix=corr_matrix,
                ordered_isins=ordered_isins,
                c_names=c_names,
                c_classes=c_classes,
                boundaries=boundaries,
                group_by_class=group_by_class,
                sort_mode=sort_mode,
                show_values=show_hm_values,
                corr_range=hm_corr_range,
                hide_diagonal=hide_hm_diag,
            )

            hint_parts = [
                "Cliquez sur une case (ou Maj+clic / sélection rectangulaire) pour tracer l'évolution conjointe des fonds ci-dessous."
            ]
            if hm_corr_range != (-1.0, 1.0) or hide_hm_diag:
                hint_parts.append(
                    f"**{colored_cells}/{total_cells}** case(s) colorée(s) dans [{hm_corr_range[0]:.2f} ; {hm_corr_range[1]:.2f}]"
                    + (" (diagonale masquée)." if hide_hm_diag else ".")
                )
            st.caption(" · ".join(hint_parts))

            hm_ver_key = f"alf_corr_hm_ver_{selected_id}"
            hm_ver = int(ss.get(hm_ver_key, 0))
            hm_event = st.plotly_chart(
                fig_hm,
                use_container_width=True,
                key=f"alf_corr_hm_{selected_id}_{len(ordered_isins)}_{hm_ver}",
                on_select="rerun",
                selection_mode=("points", "box"),
            )

            # ---- Comparateur : Évolution conjointe des fonds sélectionnés ----
            cmp_key = f"alf_corr_cmp_isins_{selected_id}"
            last_sig_key = f"alf_corr_cmp_last_sig_{selected_id}"
            accum_key = f"alf_corr_cmp_accum_{selected_id}"
            maxhist_key = f"alf_corr_cmp_maxhist_{selected_id}"
            show_ptf_key = f"alf_corr_cmp_ptf_{selected_id}"

            cur_cmp = [i for i in (ss.get(cmp_key) or []) if i in ordered_isins]
            clicked_isins, click_sig = _extract_clicked_isins_from_plotly_event(hm_event, ordered_isins)
            if click_sig is not None and click_sig != ss.get(last_sig_key):
                ss[last_sig_key] = click_sig
                if ss.get(accum_key, False):
                    merged = list(cur_cmp)
                    for ci in clicked_isins:
                        if ci not in merged:
                            merged.append(ci)
                    cur_cmp = merged
                else:
                    cur_cmp = list(clicked_isins)
            ss[cmp_key] = cur_cmp

            st.markdown("##### Évolution conjointe des supports sélectionnés")
            cmp_row1, cmp_row2, cmp_row3, cmp_row4, cmp_row5 = st.columns([3.4, 1.0, 1.25, 1.25, 0.7], vertical_alignment="bottom")
            with cmp_row1:
                cmp_isins = st.multiselect(
                    "Supports à comparer (clic sur la matrice ou ajout manuel)",
                    options=ordered_isins,
                    format_func=lambda i: f"{c_names[i]} ({c_classes[i]})",
                    key=cmp_key,
                )
            with cmp_row2:
                st.checkbox(
                    "Cumuler les clics",
                    value=False,
                    help="Ajoute les nouveaux clics à la sélection actuelle au lieu de la remplacer.",
                    key=accum_key,
                )
            with cmp_row3:
                use_max_hist = st.checkbox(
                    "Historique max commun",
                    value=False,
                    help="Étend la période à l'historique commun maximal des seuls fonds sélectionnés.",
                    key=maxhist_key,
                )
            with cmp_row4:
                show_ptf_cmp = st.checkbox(
                    "Afficher le portefeuille",
                    value=False,
                    help="Superpose la courbe Base 100 du portefeuille sur la même période.",
                    key=show_ptf_key,
                )
            with cmp_row5:
                def _clear_corr_cmp(
                    _cmp_k: str = cmp_key,
                    _sig_k: str = last_sig_key,
                    _ver_k: str = hm_ver_key,
                ) -> None:
                    ss[_cmp_k] = []
                    ss[_sig_k] = None
                    ss[_ver_k] = int(ss.get(_ver_k, 0)) + 1

                st.button(
                    "Effacer",
                    key=f"alf_corr_cmp_clear_{selected_id}",
                    use_container_width=True,
                    on_click=_clear_corr_cmp,
                )

            if cmp_isins:
                if use_max_hist:
                    cmp_win = slice_returns_window(returns_df, cmp_isins, horizon="Max commun")
                    cmp_returns_src = cmp_win["aligned_df"]
                else:
                    cmp_returns_src = aligned_df[cmp_isins]

                ptf_series = None
                if show_ptf_cmp and "Portefeuille" in backtest["wealth_base100"].columns:
                    ptf_series = backtest["wealth_base100"]["Portefeuille"]

                joint = _compute_joint_evolution_data(
                    cmp_returns_src,
                    cmp_isins,
                    c_names,
                    c_classes,
                    portfolio_series=ptf_series,
                )
                j_wealth: pd.DataFrame = joint["wealth_df"]
                j_metrics: pd.DataFrame = joint["metrics_df"]

                if j_wealth.empty:
                    st.info("Pas assez d'observations communes pour tracer ces supports.")
                else:
                    dt_deb = _fmt_date(j_wealth.index[0])
                    dt_fin = _fmt_date(j_wealth.index[-1])
                    banner_parts = [f"Période : **{dt_deb} → {dt_fin}** ({joint['actual_years']:.2f} an(s), {len(j_wealth)} obs.)"]
                    if len(cmp_isins) == 2 and not np.isnan(joint["pair_corr"]):
                        pc = float(joint["pair_corr"])
                        pc_col = _corr_text_color(pc)
                        banner_parts.append(
                            f"Corrélation de la paire : <span style='color:{pc_col};font-weight:700;'>{pc:.2f}</span>".replace(".", ",")
                        )
                    elif len(cmp_isins) >= 3 and not np.isnan(joint["avg_pair_corr"]):
                        ac = float(joint["avg_pair_corr"])
                        ac_col = _corr_text_color(ac)
                        banner_parts.append(
                            f"Corrélation moyenne ({len(cmp_isins)} fonds) : <span style='color:{ac_col};font-weight:700;'>{ac:.2f}</span>".replace(".", ",")
                        )
                    st.markdown(" &nbsp;|&nbsp; ".join(banner_parts), unsafe_allow_html=True)

                    compare_palette = [
                        "#0f3246", "#c2185b", "#0c8599", "#e67700", "#2b8a3e",
                        "#7048e8", "#d9480f", "#1971c2", "#a61e4d", "#5c7cfa",
                    ]
                    fig_joint = go.Figure()
                    for idx_c, col_k in enumerate(j_wealth.columns):
                        if col_k == "__PORTFOLIO__":
                            fig_joint.add_trace(
                                go.Scatter(
                                    x=j_wealth.index,
                                    y=j_wealth[col_k],
                                    mode="lines",
                                    name="Portefeuille (liste pondérée)",
                                    line=dict(color=QUANTALYS_MAGENTA, width=2.8, dash="dash"),
                                    hovertemplate="%{fullData.name}<br>%{x|%d/%m/%Y} : <b>%{y:.2f}</b><extra></extra>",
                                )
                            )
                        else:
                            fig_joint.add_trace(
                                go.Scatter(
                                    x=j_wealth.index,
                                    y=j_wealth[col_k],
                                    mode="lines",
                                    name=_short_label(c_names.get(col_k, col_k), 34),
                                    line=dict(color=compare_palette[idx_c % len(compare_palette)], width=2.2),
                                    hovertemplate="%{fullData.name}<br>%{x|%d/%m/%Y} : <b>%{y:.2f}</b><extra></extra>",
                                )
                            )
                    fig_joint.update_layout(
                        title="Évolution conjointe en Base 100",
                        yaxis_title="Base 100",
                        xaxis_title="",
                        hovermode="x unified",
                        height=380,
                        margin=dict(l=20, r=20, t=45, b=30),
                        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5),
                    )
                    st.plotly_chart(fig_joint, use_container_width=True, key=f"alf_corr_joint_{selected_id}_{hm_ver}")

                    st.dataframe(
                        j_metrics.style.format(
                            {
                                "Perf. cumulée (%)": "{:+.2f} %",
                                "Perf. annualisée (%)": "{:+.2f} %",
                                "Volatilité ann. (%)": "{:.2f} %",
                                "Max Drawdown (%)": "{:.2f} %",
                                "Corr. vs 1er fonds": "{:.2f}",
                            },
                            na_rep="—",
                        ),
                        hide_index=True,
                        use_container_width=True,
                    )

                    if len(cmp_isins) >= 3 and not joint["corr_matrix"].empty:
                        mini_html = _render_quantalys_corr_table_html(
                            joint["corr_matrix"],
                            list(joint["corr_matrix"].columns),
                            c_names,
                            c_classes,
                            [("Sélection", 0, len(joint["corr_matrix"].columns) - 1)],
                            group_by_class=False,
                        )
                        with st.expander("Voir la matrice de corrélation de la sélection", expanded=False):
                            st.markdown(mini_html, unsafe_allow_html=True)
            else:
                st.caption("Aucun support sélectionné pour le moment — cliquez sur une case de la carte thermique ci-dessus.")

            st.subheader("3. Analyse intra-groupe par classe d'actif")
            intra_df: pd.DataFrame = corr_res["intragroup_summary_df"]
            st.dataframe(
                intra_df.style.format(
                    {
                        "Poids cumulé (%)": "{:.2f} %",
                        "Corr. moyenne intra-groupe": "{:.2f}",
                        "Corr. min": "{:.2f}",
                        "Corr. max": "{:.2f}",
                    },
                    na_rep="—",
                ),
                hide_index=True,
                use_container_width=True,
            )

            # Focus interactif intra-groupe
            multi_classes = [
                cls_name for cls_name, mat in corr_res["intragroup_matrices"].items() if len(mat) >= 2
            ]
            if multi_classes:
                focus_cls = st.selectbox(
                    "Analyser en détail la corrélation intra-groupe d'une classe d'actif",
                    options=multi_classes,
                    key="alf_corr_focus_class",
                )
                sub_mat: pd.DataFrame = corr_res["intragroup_matrices"][focus_cls]
                sub_isins = list(sub_mat.columns)
                sub_html = _render_quantalys_corr_table_html(
                    sub_mat,
                    sub_isins,
                    c_names,
                    c_classes,
                    [(focus_cls, 0, len(sub_isins) - 1)],
                    group_by_class=False,
                )
                st.markdown(sub_html, unsafe_allow_html=True)

                cls_pairs = corr_res["pairs_df"]
                cls_pairs = cls_pairs[
                    (cls_pairs["Même classe"]) & (cls_pairs["Classe 1"] == focus_cls)
                ]
                if not cls_pairs.empty:
                    st.caption(f"Détail des paires intra-groupe ({focus_cls})")
                    st.dataframe(
                        cls_pairs[["Fonds 1", "Fonds 2", "Corrélation", "Niveau"]].style.format(
                            {"Corrélation": "{:.2f}"}
                        ),
                        hide_index=True,
                        use_container_width=True,
                    )
            else:
                st.info("Aucune classe d'actif ne contient 2 supports ou plus : pas de paire intra-groupe à analyser.")

            # Alertes paires fortement corrélées
            st.subheader("4. Paires les plus corrélées (détection de redondance)")
            seuil_red = st.slider(
                "Seuil d'alerte de corrélation",
                min_value=0.0,
                max_value=0.98,
                value=0.80,
                step=0.05,
                key="alf_corr_threshold",
            )
            pairs_df: pd.DataFrame = corr_res["pairs_df"]
            if not pairs_df.empty:
                hi_pairs = pairs_df[pairs_df["Corrélation"] >= seuil_red].copy()
                if hi_pairs.empty:
                    st.success(f"Aucune paire ne présente une corrélation ≥ {seuil_red:.2f}.")
                else:
                    hi_pairs["Type de paire"] = np.where(hi_pairs["Même classe"], "Intra-groupe", "Inter-classes")
                    st.dataframe(
                        hi_pairs[
                            ["Fonds 1", "Classe 1", "Fonds 2", "Classe 2", "Type de paire", "Corrélation", "Niveau"]
                        ].style.format({"Corrélation": "{:.2f}"}),
                        hide_index=True,
                        use_container_width=True,
                    )

            # Matrice inter-classes d'actifs
            inter_corr: pd.DataFrame = corr_res["intergroup_corr_df"]
            if len(inter_corr) >= 2:
                st.subheader("5. Corrélation inter-classes d'actifs")
                inter_z = inter_corr.to_numpy(dtype="float64")
                inter_text = [[f"{v:.2f}".replace(".", ",") if not np.isnan(v) else "—" for v in row] for row in inter_z]
                fig_inter = go.Figure(
                    data=go.Heatmap(
                        z=inter_z,
                        x=list(inter_corr.columns),
                        y=list(inter_corr.index),
                        zmin=-1.0,
                        zmax=1.0,
                        xgap=3,
                        ygap=3,
                        colorscale=QUANTALYS_HEATMAP_SCALE,
                        text=inter_text,
                        texttemplate="%{text}",
                        hovertemplate="%{y} vs %{x} : <b>%{z:.2f}</b><extra></extra>",
                    )
                )
                fig_inter.update_layout(
                    height=max(340, 56 * len(inter_corr) + 120),
                    yaxis=dict(autorange="reversed"),
                    margin=dict(l=20, r=20, t=30, b=30),
                )
                st.plotly_chart(fig_inter, use_container_width=True)

# ==================== ONGLET 3 : INDICATEURS & CONTRIBUTION ====================
with tab_ind:
    st.subheader("1. Indicateurs comparatifs des supports")
    fm_df = backtest["funds_metrics_df"]
    numeric_indicators = [
        "Perf. annualisée (%)",
        "Volatilité (%)",
        "Perf. cumulée (%)",
        "Ratio de Sharpe",
        "Ratio de Sortino",
        "Max Drawdown (%)",
        "Ratio de Calmar",
        "Mois positifs (%)",
    ]
    ci1, ci2, ci3 = st.columns([2, 2, 1.5])
    with ci1:
        y_ind = st.selectbox("Ordonnée :", options=numeric_indicators, index=0, key="alf_sc_y")
    with ci2:
        x_ind = st.selectbox("Abscisse :", options=numeric_indicators, index=1, key="alf_sc_x")
    with ci3:
        size_mode = st.radio(
            "Taille des points :",
            options=["Fixe", "Proportionnelle"],
            horizontal=True,
            key="alf_sc_size",
        )

    fig_sc = go.Figure()
    funds_only = fm_df[fm_df["Classe d'actif"] != "Portefeuille"].copy()
    for cls_name, grp in funds_only.groupby("Classe d'actif"):
        if size_mode == "Proportionnelle":
            sizes = [max(10.0, min(42.0, 8.0 + float(w) * 0.85)) for w in grp["Poids (%)"]]
        else:
            sizes = [12] * len(grp)
        fig_sc.add_trace(
            go.Scatter(
                x=grp[x_ind],
                y=grp[y_ind],
                mode="markers",
                name=cls_name,
                marker=dict(
                    size=sizes,
                    color=CLASS_COLORS.get(cls_name, "#64748b"),
                    line=dict(color="white", width=1.2),
                ),
                customdata=np.stack(
                    [grp["Support"], grp["Code ISIN"], grp["Poids (%)"]], axis=-1
                ),
                hovertemplate=(
                    "<b>%{customdata[0]}</b> (%{customdata[1]})<br>"
                    f"{x_ind} : %{{x:.2f}}<br>"
                    f"{y_ind} : %{{y:.2f}}<br>"
                    "Poids : %{customdata[2]:.2f} %<extra></extra>"
                ),
            )
        )

    port_row = fm_df[fm_df["Classe d'actif"] == "Portefeuille"]
    if not port_row.empty:
        pr = port_row.iloc[0]
        fig_sc.add_trace(
            go.Scatter(
                x=[pr[x_ind]],
                y=[pr[y_ind]],
                mode="markers",
                name="Portefeuille",
                marker=dict(
                    size=17,
                    color="#f59f00",
                    symbol="diamond",
                    line=dict(color="#1e293b", width=1.6),
                ),
                hovertemplate=(
                    "<b>Portefeuille (liste pondérée)</b><br>"
                    f"{x_ind} : %{{x:.2f}}<br>"
                    f"{y_ind} : %{{y:.2f}}<extra></extra>"
                ),
            )
        )
    fig_sc.update_layout(
        xaxis_title=x_ind,
        yaxis_title=y_ind,
        height=470,
        margin=dict(l=30, r=20, t=30, b=40),
        xaxis=dict(showgrid=True, zeroline=True, linecolor=QUANTALYS_MAGENTA, mirror=True),
        yaxis=dict(showgrid=True, zeroline=True, linecolor=QUANTALYS_MAGENTA, mirror=True),
        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5),
    )
    st.plotly_chart(fig_sc, use_container_width=True)

    st.subheader("2. Contribution marginale au risque et à la performance")
    st.caption(
        "Pour chaque support investi, mesure l'impact de sa présence sur la performance annualisée et la volatilité "
        "du portefeuille (comparaison avec le portefeuille sans ce support renormalisé à 100 %). "
        "Les supports à 0 % sont testés via une poche sonde de 10 %."
    )
    if len(active_isins) < 2:
        st.info("Sélectionnez au moins 2 supports pour analyser la contribution marginale.")
    else:
        mc_df = compute_marginal_contributions(
            aligned_df,
            raw_funds,
            weights_by_isin,
            rebalance=rebalance,
        )
        max_abs_x = max(float(mc_df["Delta Risque (pts)"].abs().max()), 0.5) * 1.25
        max_abs_y = max(float(mc_df["Delta Perf. (pts)"].abs().max()), 0.5) * 1.25

        fig_q = go.Figure()
        # 4 zones Quantalys (haut-gauche vert, haut-droite jaune, bas-gauche jaune, bas-droite rouge)
        fig_q.add_shape(type="rect", x0=-max_abs_x, x1=0, y0=0, y1=max_abs_y,
                        fillcolor="rgba(46, 160, 67, 0.08)", line=dict(color="rgba(46, 160, 67, 0.65)", width=2), layer="below")
        fig_q.add_shape(type="rect", x0=0, x1=max_abs_x, y0=0, y1=max_abs_y,
                        fillcolor="rgba(230, 180, 34, 0.08)", line=dict(color="rgba(230, 180, 34, 0.65)", width=2), layer="below")
        fig_q.add_shape(type="rect", x0=-max_abs_x, x1=0, y0=-max_abs_y, y1=0,
                        fillcolor="rgba(230, 180, 34, 0.08)", line=dict(color="rgba(230, 180, 34, 0.65)", width=2), layer="below")
        fig_q.add_shape(type="rect", x0=0, x1=max_abs_x, y0=-max_abs_y, y1=0,
                        fillcolor="rgba(207, 34, 46, 0.08)", line=dict(color="rgba(207, 34, 46, 0.65)", width=2), layer="below")

        for zone_name, grp in mc_df.groupby("Zone"):
            z_col = (
                "#1f8b4c" if zone_name.startswith("Optimale")
                else ("#c0392b" if zone_name.startswith("Sous-optimale") else "#d49b00")
            )
            fig_q.add_trace(
                go.Scatter(
                    x=grp["Delta Risque (pts)"],
                    y=grp["Delta Perf. (pts)"],
                    mode="markers+text",
                    name=zone_name,
                    text=[_short_label(s, 18) for s in grp["Support"]],
                    textposition="top center",
                    textfont=dict(size=10),
                    marker=dict(size=13, color=z_col, line=dict(color="white", width=1.2)),
                    customdata=np.stack(
                        [grp["Support"], grp["Classe d'actif"], grp["Poids (%)"], grp["Mode"]], axis=-1
                    ),
                    hovertemplate=(
                        "<b>%{customdata[0]}</b> (%{customdata[1]})<br>"
                        "Poids : %{customdata[2]:.2f} % · %{customdata[3]}<br>"
                        "Δ Risque : %{x:+.2f} pts<br>"
                        "Δ Performance : %{y:+.2f} pts<extra></extra>"
                    ),
                )
            )

        fig_q.add_hline(y=0, line=dict(color="#64748b", width=1.6))
        fig_q.add_vline(x=0, line=dict(color="#64748b", width=1.6))
        fig_q.add_annotation(x=0, y=max_abs_y * 1.04, text="<b>Augmente la performance</b>", showarrow=False,
                             font=dict(color=QUANTALYS_MAGENTA, size=12))
        fig_q.add_annotation(x=0, y=-max_abs_y * 1.04, text="<b>Diminue la performance</b>", showarrow=False,
                             font=dict(color=QUANTALYS_MAGENTA, size=12))
        fig_q.add_annotation(x=-max_abs_x * 0.80, y=max_abs_y * 0.90, text="Diminue le risque", showarrow=False,
                             font=dict(color="#1f8b4c", size=11))
        fig_q.add_annotation(x=max_abs_x * 0.80, y=max_abs_y * 0.90, text="Augmente le risque", showarrow=False,
                             font=dict(color="#c0392b", size=11))
        fig_q.update_layout(
            xaxis=dict(range=[-max_abs_x, max_abs_x], title="Impact sur la volatilité annualisée (pts de %)"),
            yaxis=dict(range=[-max_abs_y * 1.12, max_abs_y * 1.12], title="Impact sur la perf. annualisée (pts de %)"),
            height=480,
            margin=dict(l=30, r=20, t=30, b=40),
            legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5),
        )
        st.plotly_chart(fig_q, use_container_width=True)

        st.dataframe(
            mc_df.style.format(
                {
                    "Poids (%)": "{:.2f} %",
                    "Delta Perf. (pts)": "{:+.2f}",
                    "Delta Risque (pts)": "{:+.2f}",
                }
            ),
            hide_index=True,
            use_container_width=True,
        )

# ==================== ONGLET 4 : FRONTIÈRE EFFICIENTE ====================
with tab_ef:
    if len(active_isins) < 2 or len(aligned_df) < 5:
        st.info("Sélectionnez au moins 2 supports avec 5 observations communes pour calculer la frontière efficiente.")
    else:
        min_cap_pct = int(math.ceil(100.0 / len(active_isins)))
        ce1, ce2, ce3 = st.columns([2, 1.5, 1.5], vertical_alignment="bottom")
        with ce1:
            max_w_pct = st.slider(
                "Poids maximum par fonds (%)",
                min_value=min_cap_pct,
                max_value=100,
                value=100,
                step=5 if min_cap_pct < 95 else 1,
                key="alf_ef_max_w",
            )
        with ce2:
            n_ef_pts = st.slider(
                "Points sur la frontière",
                min_value=11,
                max_value=41,
                value=25,
                step=2,
                key="alf_ef_n_pts",
            )
        with ce3:
            show_ef_funds = st.checkbox("Afficher les fonds seuls", value=True, key="alf_ef_show_funds")

        ef = compute_efficient_frontier(
            aligned_df,
            raw_funds,
            weights_by_isin,
            rf_annual=rf_annual,
            max_weight=max_w_pct / 100.0,
            n_points=n_ef_pts,
        )
        points = ef["points"]
        min_vol_pt = ef["min_vol"]
        max_sharpe_pt = ef["max_sharpe"]
        cur_pt = ef["current"]
        same_vol_pt = ef["same_vol"]

        # Bandeau récapitulatif style Quantalys
        gain_same_vol = same_vol_pt["expected_return_pct"] - cur_pt["expected_return_pct"]
        st.info(
            f"🟡 **Portefeuille actuel** : rendement attendu **{cur_pt['expected_return_pct']:.2f} %** · "
            f"volatilité **{cur_pt['volatility_pct']:.2f} %** · Sharpe **{cur_pt['sharpe']:.2f}**  \n"
            f"⚖️ À volatilité équivalente (**{same_vol_pt['volatility_pct']:.2f} %**), la frontière atteint "
            f"**{same_vol_pt['expected_return_pct']:.2f} %** (**{gain_same_vol:+.2f} pts/an**)  \n"
            f"⭐ **Max Sharpe** : rendement **{max_sharpe_pt['expected_return_pct']:.2f} %** · "
            f"volatilité **{max_sharpe_pt['volatility_pct']:.2f} %** · Sharpe **{max_sharpe_pt['sharpe']:.2f}**"
        )

        fig_ef = go.Figure()
        fig_ef.add_trace(
            go.Scatter(
                x=[p["volatility_pct"] for p in points],
                y=[p["expected_return_pct"] for p in points],
                mode="lines+markers",
                name="Frontière efficiente",
                line=dict(color="#9ca3af", width=2.5),
                marker=dict(size=9, color="#9ca3af", line=dict(color="#4b5563", width=1.2)),
                text=[f"{p['label']} (Sharpe {p['sharpe']:.2f})" for p in points],
                hovertemplate=(
                    "<b>%{text}</b><br>"
                    "Volatilité attendue : %{x:.2f} %<br>"
                    "Rendement attendu : %{y:.2f} %<extra></extra>"
                ),
            )
        )
        if show_ef_funds:
            fp = ef["funds_points"]
            fig_ef.add_trace(
                go.Scatter(
                    x=[f["volatility_pct"] for f in fp],
                    y=[f["expected_return_pct"] for f in fp],
                    mode="markers+text",
                    name="Fonds individuels",
                    text=[_short_label(f["Support"], 16) for f in fp],
                    textposition="top center",
                    textfont=dict(size=9, color="#475569"),
                    marker=dict(
                        size=9,
                        color=[CLASS_COLORS.get(f["Classe d'actif"], "#64748b") for f in fp],
                        opacity=0.85,
                    ),
                    hovertemplate=(
                        "<b>%{text}</b><br>"
                        "Volatilité : %{x:.2f} %<br>"
                        "Rendement : %{y:.2f} %<extra></extra>"
                    ),
                )
            )
        fig_ef.add_trace(
            go.Scatter(
                x=[min_vol_pt["volatility_pct"]],
                y=[min_vol_pt["expected_return_pct"]],
                mode="markers",
                name="Min. Volatilité",
                marker=dict(size=14, color="#1f8b4c", symbol="diamond", line=dict(color="white", width=1.4)),
                hovertemplate=(
                    "<b>Min. Volatilité</b><br>"
                    "Volatilité : %{x:.2f} %<br>Rendement : %{y:.2f} %<extra></extra>"
                ),
            )
        )
        fig_ef.add_trace(
            go.Scatter(
                x=[max_sharpe_pt["volatility_pct"]],
                y=[max_sharpe_pt["expected_return_pct"]],
                mode="markers",
                name="Max Sharpe",
                marker=dict(size=16, color="#1d4ed8", symbol="star", line=dict(color="white", width=1.2)),
                hovertemplate=(
                    "<b>Max Sharpe</b><br>"
                    "Volatilité : %{x:.2f} %<br>Rendement : %{y:.2f} %<extra></extra>"
                ),
            )
        )
        fig_ef.add_trace(
            go.Scatter(
                x=[cur_pt["volatility_pct"]],
                y=[cur_pt["expected_return_pct"]],
                mode="markers",
                name="Portefeuille actuel",
                marker=dict(size=15, color="#f5c542", symbol="circle", line=dict(color="#b45309", width=2)),
                hovertemplate=(
                    "<b>Portefeuille actuel</b><br>"
                    "Volatilité : %{x:.2f} %<br>Rendement : %{y:.2f} %<extra></extra>"
                ),
            )
        )
        fig_ef.update_layout(
            title="Rendement / Risque attendu (Frontière efficiente de Markowitz)",
            xaxis_title="Volatilité (%)",
            yaxis_title="Performance (%)",
            height=460,
            margin=dict(l=30, r=20, t=50, b=40),
            xaxis=dict(showgrid=True, linecolor=QUANTALYS_MAGENTA, mirror=True, rangemode="tozero"),
            yaxis=dict(showgrid=True, linecolor=QUANTALYS_MAGENTA, mirror=True),
            legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5),
        )
        st.plotly_chart(fig_ef, use_container_width=True)

        # Inspecteur des pondérations (%) permettant d'atteindre chaque point
        st.subheader("Composition (%) permettant d'atteindre la frontière")
        sel_mode_key = f"alf_ef_sel_mode_{selected_id}"
        sel_idx_key = f"alf_ef_sel_idx_{selected_id}"
        if sel_mode_key not in ss:
            ss[sel_mode_key] = "max_sharpe"
        if sel_idx_key not in ss:
            ss[sel_idx_key] = int(max_sharpe_pt["index"])

        qb1, qb2, qb3, qb4 = st.columns(4)
        with qb1:
            if st.button("🛡️ Min. Volatilité", use_container_width=True, key="alf_ef_btn_gmv"):
                ss[sel_mode_key] = "point"
                ss[sel_idx_key] = 0
                st.rerun()
        with qb2:
            if st.button("⭐ Max Sharpe (tangent)", use_container_width=True, key="alf_ef_btn_ms"):
                ss[sel_mode_key] = "max_sharpe"
                ss[sel_idx_key] = int(max_sharpe_pt["index"])
                st.rerun()
        with qb3:
            if st.button("⚖️ Même volatilité que l'actuel", use_container_width=True, key="alf_ef_btn_sv"):
                ss[sel_mode_key] = "point"
                ss[sel_idx_key] = int(same_vol_pt["index"])
                st.rerun()
        with qb4:
            if st.button("🚀 Rendement max", use_container_width=True, key="alf_ef_btn_max"):
                ss[sel_mode_key] = "point"
                ss[sel_idx_key] = len(points) - 1
                st.rerun()

        slider_val = st.slider(
            "Ou choisir un point précis sur la frontière (de Min. Volatilité à Rendement max)",
            min_value=1,
            max_value=len(points),
            value=min(max(int(ss[sel_idx_key]) + 1, 1), len(points)),
            key=f"alf_ef_slider_{selected_id}",
        )
        if slider_val - 1 != int(ss[sel_idx_key]):
            ss[sel_mode_key] = "point"
            ss[sel_idx_key] = slider_val - 1

        if ss[sel_mode_key] == "max_sharpe":
            chosen_pt = max_sharpe_pt
        else:
            chosen_idx = min(max(int(ss[sel_idx_key]), 0), len(points) - 1)
            chosen_pt = points[chosen_idx]

        ek1, ek2, ek3 = st.columns(3)
        ek1.metric(
            f"Rendement attendu ({chosen_pt['label']})",
            f"{chosen_pt['expected_return_pct']:.2f} %",
            delta=f"{chosen_pt['expected_return_pct'] - cur_pt['expected_return_pct']:+.2f} pts vs actuel",
        )
        ek2.metric(
            "Volatilité attendue",
            f"{chosen_pt['volatility_pct']:.2f} %",
            delta=f"{chosen_pt['volatility_pct'] - cur_pt['volatility_pct']:+.2f} pts vs actuel",
            delta_color="inverse",
        )
        ek3.metric(
            "Ratio de Sharpe",
            f"{chosen_pt['sharpe']:.2f}",
            delta=f"{chosen_pt['sharpe'] - cur_pt['sharpe']:+.2f} vs actuel",
        )

        # Tableau comparatif des poids (%)
        meta_by_isin = {f["Code ISIN"]: f for f in raw_funds}
        comp_rows = []
        for isin_u in active_isins:
            m = meta_by_isin.get(isin_u, {})
            w_act = float(cur_pt["weights_pct"].get(isin_u, 0.0))
            w_opt = float(chosen_pt["weights_pct"].get(isin_u, 0.0))
            comp_rows.append(
                {
                    "Support": m.get("Nom", isin_u),
                    "Code ISIN": isin_u,
                    "Classe d'actif": m.get("Classe d'actif", "Allocation flexible"),
                    "Poids actuel (%)": w_act,
                    "Poids frontière (%)": w_opt,
                    "Écart (pts)": w_opt - w_act,
                }
            )
        comp_df = pd.DataFrame(comp_rows).sort_values("Poids frontière (%)", ascending=False).reset_index(drop=True)
        st.dataframe(
            comp_df.style.format(
                {
                    "Poids actuel (%)": "{:.2f} %",
                    "Poids frontière (%)": "{:.2f} %",
                    "Écart (pts)": "{:+.2f}",
                }
            ),
            hide_index=True,
            use_container_width=True,
        )

        # Donut classe d'actif + Aires empilées le long de la frontière
        cd_left, cd_right = st.columns([1, 1.6])
        with cd_left:
            cw_map = chosen_pt.get("class_weights_pct") or {}
            fig_donut = go.Figure(
                data=go.Pie(
                    labels=list(cw_map.keys()),
                    values=list(cw_map.values()),
                    hole=0.48,
                    marker=dict(colors=[CLASS_COLORS.get(k, "#64748b") for k in cw_map.keys()]),
                    texttemplate="%{percent:.1%}",
                    hovertemplate="<b>%{label}</b> : %{value:.2f} %<extra></extra>",
                )
            )
            fig_donut.update_layout(
                title=f"Classes d'actifs — {chosen_pt['label']}",
                height=360,
                margin=dict(l=10, r=10, t=45, b=20),
                legend=dict(orientation="h", yanchor="top", y=-0.05, xanchor="center", x=0.5),
            )
            st.plotly_chart(fig_donut, use_container_width=True)

        with cd_right:
            x_vols = [p["volatility_pct"] for p in points]
            fig_area = go.Figure()
            for isin_u in active_isins:
                nom_s = _short_label(meta_by_isin.get(isin_u, {}).get("Nom", isin_u), 24)
                y_w = [float(p["weights_pct"].get(isin_u, 0.0)) for p in points]
                if max(y_w) < 0.05:
                    continue
                fig_area.add_trace(
                    go.Scatter(
                        x=x_vols,
                        y=y_w,
                        mode="lines",
                        stackgroup="one",
                        name=nom_s,
                        hovertemplate=f"<b>{html_lib.escape(nom_s)}</b><br>Vol : %{{x:.2f}} % · Poids : %{{y:.2f}} %<extra></extra>",
                    )
                )
            fig_area.update_layout(
                title="Évolution des pondérations (%) le long de la frontière",
                xaxis_title="Volatilité attendue (%)",
                yaxis_title="Poids (%)",
                yaxis=dict(range=[0, 100]),
                height=360,
                margin=dict(l=20, r=20, t=45, b=35),
                legend=dict(orientation="h", yanchor="top", y=-0.22, xanchor="center", x=0.5, font=dict(size=10)),
            )
            st.plotly_chart(fig_area, use_container_width=True)

        with st.expander("📋 Tableau complet de tous les points de la frontière (% par fonds)", expanded=False):
            wt_df: pd.DataFrame = ef["weights_table_df"]
            st.dataframe(wt_df, hide_index=True, use_container_width=True)
            csv_bytes = wt_df.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
            st.download_button(
                "📥 Télécharger le tableau (CSV)",
                data=csv_bytes,
                file_name=f"frontiere_efficiente_{slugify_list_id(selected_id)}.csv",
                mime="text/csv",
                key="alf_ef_dl_csv",
            )

        # Sauvegarde directe comme nouvelle liste de fonds type
        st.markdown("---")
        st.subheader("💾 Enregistrer cette allocation comme nouvelle liste de fonds type")
        cs1, cs2 = st.columns([3, 1.5], vertical_alignment="bottom")
        default_new_name = f"{selected_list['nom']} — {chosen_pt['label']}"
        with cs1:
            new_list_name = st.text_input(
                "Nom de la nouvelle liste",
                value=default_new_name,
                key=f"alf_save_name_{selected_id}_{chosen_pt['label']}",
            )
        with cs2:
            if st.button("Enregistrer la liste", type="primary", use_container_width=True, key="alf_btn_save_opt"):
                clean_new_name = str(new_list_name or "").strip()
                if not clean_new_name:
                    st.error("Veuillez saisir un nom pour la nouvelle liste.")
                else:
                    new_funds = []
                    for isin_u in active_isins:
                        w_opt = float(chosen_pt["weights_pct"].get(isin_u, 0.0))
                        if w_opt <= 0.0:
                            continue
                        m = meta_by_isin.get(isin_u, {})
                        new_funds.append(
                            {
                                "Nom": str(m.get("Nom") or isin_u),
                                "Code ISIN": isin_u,
                                "Type": str(m.get("Type") or "OPC"),
                                "Poids (%)": round(w_opt, 2),
                            }
                        )
                    existing_lists = load_model_lists()
                    base_slug = slugify_list_id(clean_new_name)
                    existing_ids = {l["id"] for l in existing_lists}
                    new_id = base_slug
                    suffix = 2
                    while new_id in existing_ids:
                        new_id = f"{base_slug}-{suffix}"
                        suffix += 1
                    existing_lists.append(
                        {
                            "id": new_id,
                            "nom": clean_new_name,
                            "description": (
                                f"Générée depuis la frontière efficiente de « {selected_list['nom']} » "
                                f"({chosen_pt['label']} · horizon {horizon} · "
                                f"rendement attendu {chosen_pt['expected_return_pct']:.2f} %, "
                                f"volatilité {chosen_pt['volatility_pct']:.2f} %, "
                                f"Sharpe {chosen_pt['sharpe']:.2f})."
                            ),
                            "operations": list(selected_list.get("operations") or ALL_OPERATION_KEYS),
                            "fonds": new_funds,
                        }
                    )
                    save_model_lists(existing_lists)
                    ss["alf_flash_msg"] = f"Nouvelle liste « {clean_new_name} » enregistrée ({len(new_funds)} fonds)."
                    st.rerun()

# ==================== ONGLET EXPOSITIONS & SRI OPTIMIZ ====================
with tab_exp:
    ce_info, ce_btn = st.columns([2.8, 1.4], vertical_alignment="center")
    with ce_info:
        exp_cov = exposures_res.get("funds_with_exposures", 0)
        exp_tot = exposures_res.get("funds_total", 0)
        frais_w = exposures_res.get("frais_courants_priips_ponderes_pct")
        exp_upd = str(exposures_res.get("updated_at") or "").replace("T", " ")[:16] or "jamais"
        st.caption(
            f"Source : **Quantalys Optimiz-Portfolio** · **{exp_cov} / {exp_tot}** supports synchronisés (MAJ : `{exp_upd}`)"
            + (f" · Frais courants PRIIPs pondérés : **{_fmt_pct(frais_w)}**" if frais_w is not None else "")
        )
    with ce_btn:
        if st.button("🔄 Synchroniser depuis Optimiz", use_container_width=True, key="alf_sync_exposures_btn"):
            from proxeema_client import sync_fund_exposures_from_quantalys

            creds = load_proxeema_credentials()
            if not creds or not creds.get("username") or not creds.get("password"):
                st.error("Identifiants Proxeema/Quantalys introuvables (page Import données).")
            else:
                with st.spinner("Extraction des expositions et SRI DIC depuis Optimiz-Portfolio…"):
                    try:
                        sync_fund_exposures_from_quantalys(creds["username"], creds["password"], raw_funds)
                        st.success("Expositions synchronisées.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Erreur synchro : {exc}")

    mini_dossier = {"optimiz_sri": optimiz_sri_res, "exposures": exposures_res}
    fig_sri = build_fig_sri_optimiz(mini_dossier)
    if fig_sri is not None:
        st.plotly_chart(fig_sri, use_container_width=True)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("SRI Optimiz", f"{optimiz_sri_res.get('sri_optimiz')} / 7")
        m2.metric("Volatilité hebdo (5 ans)", _fmt_pct(optimiz_sri_res.get("vol_weekly_5y_pct")))
        m3.metric("Moy. pond. SRI fonds", _fmt_num(optimiz_sri_res.get("sri_weighted_avg")))
        div_eff = optimiz_sri_res.get("diversification_effect")
        m4.metric("Effet diversification", _fmt_num(div_eff))
        if optimiz_sri_res.get("per_fund_sri"):
            with st.expander("Détail SRI par support (DIC vs VL 5 ans hebdo)", expanded=False):
                st.dataframe(pd.DataFrame(optimiz_sri_res["per_fund_sri"]), hide_index=True, use_container_width=True)
    else:
        st.info("Historique hebdomadaire insuffisant pour calculer le SRI Optimiz.")

    fig_exp_synth = build_fig_expositions_synthese(mini_dossier)
    if fig_exp_synth is not None:
        st.plotly_chart(fig_exp_synth, use_container_width=True)
    else:
        st.info("Cliquez sur **Synchroniser depuis Optimiz** pour extraire les expositions (géographie, devises, secteurs, notations, durées, Top 10).")

    dims_detail = exposures_res.get("dimensions") or {}
    if dims_detail:
        st.markdown("##### Détail par dimension")
        dim_cols = st.columns(2)
        for idx_d, (dk, dv) in enumerate(dims_detail.items()):
            with dim_cols[idx_d % 2]:
                st.markdown(f"**{dv.get('label', dk)}** *(couv. {_fmt_num(dv.get('covered_weight_pct'), 1)} %)*")
                wc = dv.get("weights_covered_pct") or {}
                st.dataframe(
                    pd.DataFrame([{"Catégorie": k, "Poids couvert (%)": v} for k, v in wc.items()]),
                    hide_index=True,
                    use_container_width=True,
                )
    if exposures_res.get("top_holdings"):
        st.markdown("##### Top 10 lignes sous-jacentes agrégées")
        st.dataframe(pd.DataFrame(exposures_res["top_holdings"]), hide_index=True, use_container_width=True)
