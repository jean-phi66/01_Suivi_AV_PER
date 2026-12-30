"""Générateur de graphiques Plotly & export PNG pour l'analyse des listes de fonds types.

Réutilisable sur les 3 surfaces :
- CLI (`cli_suivi.py analyse-liste --charts-dir ...`)
- Assistant IA / AGY (`suivi_analyse_liste_fonds` avec `generate_charts=true`)
- Interface Streamlit (`views/analyse_ia_fonds.py`)

Utilise exclusivement Plotly + Kaleido (`pptx_report_generator.convert_figure_to_png_bytes`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go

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

LINE_PALETTE: list[str] = [
    "#1971c2",
    "#d9480f",
    "#2b8a3e",
    "#7048e8",
    "#0c8599",
    "#a61e4d",
    "#e67700",
    "#5c7cfa",
    "#495057",
    "#12b886",
    "#c2255c",
    "#364fc7",
]

QUANTALYS_HEATMAP_SCALE: list[list[Any]] = [
    [0.0, "#000099"],
    [0.15, "#0033ff"],
    [0.30, "#00ccff"],
    [0.48, "#00cc66"],
    [0.55, "#66ff00"],
    [0.72, "#ffee00"],
    [0.86, "#ff6600"],
    [1.0, "#aa0000"],
]


def _short_label(name: Any, max_len: int = 28) -> str:
    txt = str(name or "").strip()
    return txt if len(txt) <= max_len else txt[: max_len - 1] + "…"


def _fmt_pct(val: float | None, decimals: int = 1, signed: bool = True) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "—"
    fmt = f"{float(val):+.{decimals}f} %" if signed else f"{float(val):.{decimals}f} %"
    return fmt.replace(".", ",")


def _window_subtitle(dossier: dict[str, Any]) -> str:
    win = dossier.get("window") or {}
    sd = win.get("start_date")
    ed = win.get("end_date")
    if sd and ed:
        return f"{sd} → {ed}"
    return ""


def build_fig_evolution_vl(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None,
) -> go.Figure | None:
    """Courbes d'évolution des VL en Base 100 (portefeuille pondéré + supports actifs)."""
    bt_raw = (raw_bundle or {}).get("backtest_raw")
    if not isinstance(bt_raw, dict):
        return None
    wealth_df = bt_raw.get("wealth_base100")
    if not isinstance(wealth_df, pd.DataFrame) or wealth_df.empty:
        return None

    fig = go.Figure()
    color_idx = 0
    for col in wealth_df.columns:
        series = wealth_df[col].dropna()
        if series.empty:
            continue
        final_ret = float(series.iloc[-1]) - 100.0
        if col == "Portefeuille":
            fig.add_trace(
                go.Scatter(
                    x=series.index,
                    y=series.values,
                    mode="lines",
                    name=f"Portefeuille ({_fmt_pct(final_ret)})",
                    line=dict(color="#f59f00", width=3.2),
                    hovertemplate="<b>Portefeuille</b><br>%{x|%d/%m/%Y} : %{y:.2f}<extra></extra>",
                )
            )
        else:
            col_hex = LINE_PALETTE[color_idx % len(LINE_PALETTE)]
            color_idx += 1
            fig.add_trace(
                go.Scatter(
                    x=series.index,
                    y=series.values,
                    mode="lines",
                    name=f"{_short_label(col, 26)} ({_fmt_pct(final_ret)})",
                    line=dict(color=col_hex, width=1.8),
                    opacity=0.88,
                    hovertemplate=f"<b>{_short_label(col, 36)}</b><br>%{{x|%d/%m/%Y}} : %{{y:.2f}}<extra></extra>",
                )
            )

    fig.add_hline(y=100.0, line_dash="dot", line_color="#94a3b8", line_width=1.2)
    sub = _window_subtitle(dossier)
    title = f"Évolution des VL (Base 100){f' — {sub}' if sub else ''}"
    fig.update_layout(
        title=dict(text=title, x=0.02, font=dict(size=16, color="#0f172a")),
        template="plotly_white",
        yaxis_title="Base 100",
        xaxis_title="",
        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5, font=dict(size=11)),
        margin=dict(l=60, r=28, t=58, b=105),
        hovermode="x unified",
    )
    return fig


def build_fig_drawdown(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None,
) -> go.Figure | None:
    """Courbes de drawdowns (recul depuis le plus haut historique)."""
    bt_raw = (raw_bundle or {}).get("backtest_raw")
    if not isinstance(bt_raw, dict):
        return None
    dd_df = bt_raw.get("drawdown_df")
    if not isinstance(dd_df, pd.DataFrame) or dd_df.empty:
        return None

    fig = go.Figure()
    color_idx = 0
    for col in dd_df.columns:
        series = dd_df[col].dropna()
        if series.empty:
            continue
        min_dd = float(series.min())
        if col == "Portefeuille":
            fig.add_trace(
                go.Scatter(
                    x=series.index,
                    y=series.values,
                    mode="lines",
                    name=f"Portefeuille (max {_fmt_pct(min_dd)})",
                    line=dict(color="#c92a2a", width=2.6),
                    fill="tozeroy",
                    fillcolor="rgba(220, 38, 38, 0.14)",
                    hovertemplate="<b>Portefeuille</b><br>%{x|%d/%m/%Y} : %{y:.2f} %<extra></extra>",
                )
            )
        else:
            col_hex = LINE_PALETTE[color_idx % len(LINE_PALETTE)]
            color_idx += 1
            fig.add_trace(
                go.Scatter(
                    x=series.index,
                    y=series.values,
                    mode="lines",
                    name=f"{_short_label(col, 24)} (max {_fmt_pct(min_dd)})",
                    line=dict(color=col_hex, width=1.4),
                    opacity=0.68,
                    hovertemplate=f"<b>{_short_label(col, 34)}</b><br>%{{x|%d/%m/%Y}} : %{{y:.2f}} %<extra></extra>",
                )
            )

    fig.add_hline(y=0.0, line_color="#475569", line_width=1.0)
    sub = _window_subtitle(dossier)
    title = f"Drawdowns — pertes depuis le plus haut{f' ({sub})' if sub else ''}"
    fig.update_layout(
        title=dict(text=title, x=0.02, font=dict(size=16, color="#0f172a")),
        template="plotly_white",
        yaxis_title="Drawdown (%)",
        xaxis_title="",
        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5, font=dict(size=11)),
        margin=dict(l=60, r=28, t=58, b=105),
        hovermode="x unified",
    )
    return fig


def build_fig_performances_glissantes(dossier: dict[str, Any]) -> go.Figure | None:
    """Barres groupées des performances glissantes (1M, 3M, YTD, 1A, 3A) pour tous les supports avec VL."""
    funds = [f for f in (dossier.get("per_fund_vl") or []) if isinstance(f, dict) and (f.get("n_obs") or 0) > 0]
    if not funds:
        return None

    horizon_defs = [
        ("1M", "perf_1m_pct", "#64748b"),
        ("3M", "perf_3m_pct", "#0ea5e9"),
        ("YTD", "perf_ytd_pct", "#1971c2"),
        ("1A", "perf_1y_pct", "#2b8a3e"),
        ("3A", "perf_3y_pct", "#d9480f"),
    ]
    active_horizons = [
        (lbl, key, color)
        for lbl, key, color in horizon_defs
        if any(f.get(key) is not None for f in funds)
    ]
    if not active_horizons:
        return None

    x_labels = [_short_label(f.get("nom") or f.get("isin"), 22) for f in funds]
    fig = go.Figure()
    for lbl, key, color in active_horizons:
        y_vals = [float(f[key]) if f.get(key) is not None else np.nan for f in funds]
        text_vals = [f"{v:+.1f}%".replace(".", ",") if not np.isnan(v) else "" for v in y_vals]
        fig.add_trace(
            go.Bar(
                name=lbl,
                x=x_labels,
                y=y_vals,
                marker_color=color,
                text=text_vals,
                textposition="outside",
                textfont=dict(size=9),
                hovertemplate=f"<b>%{{x}}</b> — {lbl} : %{{y:+.2f}} %<extra></extra>",
            )
        )

    fig.add_hline(y=0.0, line_color="#475569", line_width=1.0)
    fig.update_layout(
        title=dict(text="Performances glissantes comparées par support (%)", x=0.02, font=dict(size=16, color="#0f172a")),
        template="plotly_white",
        barmode="group",
        yaxis_title="Performance (%)",
        xaxis_tickangle=-20 if len(funds) > 4 else 0,
        legend=dict(orientation="h", yanchor="top", y=-0.20, xanchor="center", x=0.5, font=dict(size=11)),
        margin=dict(l=60, r=28, t=58, b=110),
    )
    return fig


def build_fig_correlation_heatmap(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None,
) -> go.Figure | None:
    """Heatmap annotée de la matrice de corrélation (palette Quantalys -1 à +1)."""
    corr_raw = (raw_bundle or {}).get("corr_raw")
    if not isinstance(corr_raw, dict):
        return None
    corr_df = corr_raw.get("corr_matrix")
    ordered_isins = list(corr_raw.get("ordered_isins") or [])
    names = dict(corr_raw.get("names") or {})
    if not isinstance(corr_df, pd.DataFrame) or corr_df.empty or len(ordered_isins) < 2:
        return None

    labels = [f"{i + 1}. {_short_label(names.get(isin_u, isin_u), 24)}" for i, isin_u in enumerate(ordered_isins)]
    z = corr_df.loc[ordered_isins, ordered_isins].to_numpy(dtype="float64")
    text_mat = [
        [("" if np.isnan(val) else f"{val:.2f}".replace(".", ",")) for val in row]
        for row in z
    ]

    fig = go.Figure(
        data=go.Heatmap(
            z=z,
            x=labels,
            y=labels,
            zmin=-1.0,
            zmax=1.0,
            colorscale=QUANTALYS_HEATMAP_SCALE,
            xgap=2,
            ygap=2,
            colorbar=dict(
                title="Corr.",
                tickvals=[-1.0, -0.5, 0.0, 0.5, 1.0],
                ticktext=["-1", "-0,5", "0", "0,5", "1"],
            ),
            hovertemplate="<b>%{y}</b><br>vs <b>%{x}</b><br>Corrélation : %{z:.2f}<extra></extra>",
        )
    )

    n = len(ordered_isins)
    font_size = max(9, min(13, int(130 / max(n, 1))))
    annotations = []
    for r in range(n):
        for c in range(n):
            v = z[r, c]
            if np.isnan(v):
                continue
            txt_color = "#ffffff" if (v >= 0.78 or v <= -0.50) else "#0f172a"
            annotations.append(
                dict(
                    x=labels[c],
                    y=labels[r],
                    text=text_mat[r][c],
                    showarrow=False,
                    font=dict(color=txt_color, size=font_size, family="Arial, sans-serif"),
                )
            )

    sub = _window_subtitle(dossier)
    fig.update_layout(
        title=dict(
            text=f"Matrice de corrélation des supports{f' ({sub})' if sub else ''}",
            x=0.02,
            font=dict(size=16, color="#0f172a"),
        ),
        template="plotly_white",
        xaxis=dict(tickangle=-32, side="bottom"),
        yaxis=dict(autorange="reversed"),
        annotations=annotations,
        margin=dict(l=210, r=70, t=58, b=145),
    )
    return fig


def build_fig_marginal_contributions(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None,
) -> go.Figure | None:
    """Quadrant 4 zones des contributions marginales (Delta Risque en X, Delta Perf en Y)."""
    mdf = (raw_bundle or {}).get("marginal_df")
    if not isinstance(mdf, pd.DataFrame) or mdf.empty or len(mdf) < 2:
        return None

    x_vals = pd.to_numeric(mdf["Delta Risque (pts)"], errors="coerce")
    y_vals = pd.to_numeric(mdf["Delta Perf. (pts)"], errors="coerce")
    if x_vals.dropna().empty or y_vals.dropna().empty:
        return None

    x_pad = max(float(x_vals.abs().max()) * 1.28, 0.5)
    y_pad = max(float(y_vals.abs().max()) * 1.28, 0.5)

    fig = go.Figure()
    # 4 zones colorées
    quads = [
        (-x_pad, 0.0, 0.0, y_pad, "rgba(43, 138, 62, 0.09)", "Optimale<br>(+Perf / −Risque)", -x_pad * 0.5, y_pad * 0.86, "#2b8a3e"),
        (0.0, x_pad, 0.0, y_pad, "rgba(25, 113, 194, 0.08)", "Moteur<br>(+Perf / +Risque)", x_pad * 0.5, y_pad * 0.86, "#1971c2"),
        (-x_pad, 0.0, -y_pad, 0.0, "rgba(230, 119, 0, 0.08)", "Amortisseur<br>(−Perf / −Risque)", -x_pad * 0.5, -y_pad * 0.86, "#d9480f"),
        (0.0, x_pad, -y_pad, 0.0, "rgba(201, 42, 42, 0.09)", "Sous-optimale<br>(−Perf / +Risque)", x_pad * 0.5, -y_pad * 0.86, "#c92a2a"),
    ]
    for x0, x1, y0, y1, fill, lbl, lx, ly, lcol in quads:
        fig.add_shape(type="rect", x0=x0, x1=x1, y0=y0, y1=y1, fillcolor=fill, line=dict(width=0), layer="below")
        fig.add_annotation(x=lx, y=ly, text=lbl, showarrow=False, font=dict(size=10, color=lcol), opacity=0.88)

    fig.add_vline(x=0.0, line_color="#475569", line_width=1.2, line_dash="dash")
    fig.add_hline(y=0.0, line_color="#475569", line_width=1.2, line_dash="dash")

    for cls_name, grp in mdf.groupby("Classe d'actif"):
        color = CLASS_COLORS.get(str(cls_name), "#495057")
        sizes = np.clip(pd.to_numeric(grp["Poids (%)"], errors="coerce").fillna(10.0).to_numpy() * 0.7 + 12.0, 12.0, 32.0)
        fig.add_trace(
            go.Scatter(
                x=grp["Delta Risque (pts)"],
                y=grp["Delta Perf. (pts)"],
                mode="markers+text",
                name=str(cls_name),
                text=[_short_label(s, 20) for s in grp["Support"]],
                textposition="top center",
                textfont=dict(size=10, color="#0f172a"),
                marker=dict(size=sizes, color=color, line=dict(color="#ffffff", width=1.4), opacity=0.92),
                hovertemplate=(
                    "<b>%{text}</b><br>"
                    "Δ Risque : %{x:+.2f} pts<br>"
                    "Δ Perf. : %{y:+.2f} pts<extra></extra>"
                ),
            )
        )

    sub = _window_subtitle(dossier)
    fig.update_layout(
        title=dict(
            text=f"Contributions marginales au couple Perf. / Risque{f' ({sub})' if sub else ''}",
            x=0.02,
            font=dict(size=16, color="#0f172a"),
        ),
        template="plotly_white",
        xaxis=dict(title="Δ Risque / Volatilité (pts)", range=[-x_pad, x_pad], zeroline=False),
        yaxis=dict(title="Δ Performance annualisée (pts)", range=[-y_pad, y_pad], zeroline=False),
        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5, font=dict(size=11)),
        margin=dict(l=65, r=30, t=58, b=95),
    )
    return fig


def build_fig_efficient_frontier(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None,
) -> go.Figure | None:
    """Frontière efficiente de Markowitz + supports individuels + portefeuilles remarquables."""
    fr = (raw_bundle or {}).get("frontier_raw")
    if not isinstance(fr, dict):
        return None
    points = list(fr.get("points") or [])
    if len(points) < 2:
        return None

    fig = go.Figure()
    fx = [float(p["volatility_pct"]) for p in points]
    fy = [float(p["expected_return_pct"]) for p in points]
    fig.add_trace(
        go.Scatter(
            x=fx,
            y=fy,
            mode="lines+markers",
            name="Frontière efficiente",
            line=dict(color="#1971c2", width=3.0),
            marker=dict(size=5, color="#1971c2"),
            hovertemplate="Vol. : %{x:.2f} %<br>Rend. : %{y:.2f} %<extra></extra>",
        )
    )

    funds_pts = list(fr.get("funds_points") or [])
    if funds_pts:
        df_fp = pd.DataFrame(funds_pts)
        for cls_name, grp in df_fp.groupby("Classe d'actif"):
            color = CLASS_COLORS.get(str(cls_name), "#64748b")
            fig.add_trace(
                go.Scatter(
                    x=grp["volatility_pct"],
                    y=grp["expected_return_pct"],
                    mode="markers+text",
                    name=str(cls_name),
                    text=[_short_label(s, 18) for s in grp["Support"]],
                    textposition="top center",
                    textfont=dict(size=9, color="#334155"),
                    marker=dict(size=10, color=color, opacity=0.85, line=dict(color="#ffffff", width=1.0)),
                    hovertemplate="<b>%{text}</b><br>Vol. : %{x:.2f} %<br>Rend. : %{y:.2f} %<extra></extra>",
                )
            )

    specials = [
        ("current", "Portefeuille actuel", "#f59f00", "diamond", 14, "bottom center"),
        ("min_vol", "Min Vol", "#2b8a3e", "circle", 13, "middle left"),
        ("max_sharpe", "Max Sharpe", "#c2185b", "star", 16, "top left"),
        ("same_vol", "Même Vol efficient", "#0c8599", "triangle-up", 13, "top right"),
    ]
    for key, label, color, symbol, size, tpos in specials:
        pt = fr.get(key)
        if not isinstance(pt, dict):
            continue
        sh_txt = f"{float(pt.get('sharpe') or 0.0):.2f}".replace(".", ",")
        fig.add_trace(
            go.Scatter(
                x=[float(pt["volatility_pct"])],
                y=[float(pt["expected_return_pct"])],
                mode="markers+text",
                name=f"{label} (Sharpe {sh_txt})",
                text=[label],
                textposition=tpos,
                textfont=dict(size=10, color=color),
                marker=dict(size=size, color=color, symbol=symbol, line=dict(color="#0f172a", width=1.2)),
                hovertemplate=f"<b>{label}</b><br>Vol. : %{{x:.2f}} %<br>Rend. : %{{y:.2f}} %<br>Sharpe : {sh_txt}<extra></extra>",
            )
        )

    sub = _window_subtitle(dossier)
    fig.update_layout(
        title=dict(
            text=f"Frontière efficiente de Markowitz{f' ({sub})' if sub else ''}",
            x=0.02,
            font=dict(size=16, color="#0f172a"),
        ),
        template="plotly_white",
        xaxis_title="Volatilité annualisée (%)",
        yaxis_title="Rendement annualisé (%)",
        legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5, font=dict(size=10.5)),
        margin=dict(l=62, r=30, t=58, b=115),
    )
    return fig


def build_fig_sri_optimiz(dossier: dict[str, Any]) -> go.Figure | None:
    """Jauge horizontale SRI 1–7 (méthode Optimiz-Portfolio : volatilité hebdo 5 ans)."""
    sri_info = dossier.get("optimiz_sri")
    if not isinstance(sri_info, dict) or sri_info.get("sri_optimiz") is None:
        return None
    sri_val = int(sri_info["sri_optimiz"])
    vol_pct = sri_info.get("vol_weekly_5y_pct")
    sri_avg = sri_info.get("sri_weighted_avg")
    years_used = sri_info.get("years_used") or 0.0
    is_full = bool(sri_info.get("is_full_5y"))

    colors = ["#1b7f4b", "#3aa856", "#8bc34a", "#facc15", "#f59e0b", "#ea580c", "#dc2626"]
    band_labels = ["< 0,5 %", "0,5–2 %", "2–5 %", "5–10 %", "10–15 %", "15–25 %", "≥ 25 %"]

    fig = go.Figure()
    for i in range(1, 8):
        is_sel = i == sri_val
        fig.add_shape(
            type="rect",
            x0=i - 0.48,
            x1=i + 0.48,
            y0=0.25,
            y1=0.78 if is_sel else 0.68,
            fillcolor=colors[i - 1],
            opacity=1.0 if is_sel else 0.30,
            line=dict(color="#0f172a" if is_sel else "#cbd5e1", width=2.8 if is_sel else 1.0),
        )
        fig.add_annotation(
            x=i,
            y=0.51 if is_sel else 0.46,
            text=f"<b>{i}</b>",
            showarrow=False,
            font=dict(size=22 if is_sel else 15, color="#0f172a" if i == 4 else ("#ffffff" if is_sel else "#334155")),
        )
        fig.add_annotation(
            x=i,
            y=0.14,
            text=band_labels[i - 1],
            showarrow=False,
            font=dict(size=10, color="#475569"),
        )

    if sri_avg is not None:
        fig.add_shape(
            type="line",
            x0=float(sri_avg),
            x1=float(sri_avg),
            y0=0.22,
            y1=0.88,
            line=dict(color="#1d4ed8", width=2.5, dash="dash"),
        )
        fig.add_annotation(
            x=float(sri_avg),
            y=0.95,
            text=f"Moy. pond. SRI fonds : {str(sri_avg).replace('.', ',')}",
            showarrow=False,
            font=dict(size=10.5, color="#1d4ed8"),
        )

    vol_txt = f"{str(vol_pct).replace('.', ',')} %" if vol_pct is not None else "—"
    dur_txt = "5 ans hebdo" if is_full else f"{str(years_used).replace('.', ',')} ans hebdo (historique max)"
    fig.update_layout(
        title=dict(
            text=f"SRI Optimiz : {sri_val} / 7 — Volatilité {dur_txt} : {vol_txt}",
            x=0.02,
            font=dict(size=16, color="#0f172a"),
        ),
        template="plotly_white",
        xaxis=dict(range=[0.4, 7.6], visible=False),
        yaxis=dict(range=[0.0, 1.06], visible=False),
        margin=dict(l=24, r=24, t=58, b=24),
        showlegend=False,
    )
    return fig


def build_fig_expositions_synthese(dossier: dict[str, Any]) -> go.Figure | None:
    """Barres horizontales des principales expositions Optimiz-Portfolio (Devises, Géo, Secteurs/Notations)."""
    from plotly.subplots import make_subplots

    exp = dossier.get("exposures")
    if not isinstance(exp, dict):
        return None
    dims = exp.get("dimensions") or {}
    if not isinstance(dims, dict) or not dims:
        return None

    preferred_order = [
        ("devises", "Devises", "#0c8599"),
        ("geographie_actions", "Géographie (Actions)", "#1971c2"),
        ("secteurs_actions", "Secteurs (Actions)", "#d9480f"),
        ("geographie_obligations", "Géographie (Oblig.)", "#364fc7"),
        ("notations_obligations", "Notations crédit", "#a61e4d"),
        ("duree_obligations", "Durées (Oblig.)", "#2b8a3e"),
        ("decompo_classes", "Classes (Flexibles)", "#7048e8"),
    ]
    chosen: list[tuple[str, str, str, dict[str, float], float | None]] = []
    for dk, short_title, color in preferred_order:
        d_info = dims.get(dk)
        if not isinstance(d_info, dict):
            continue
        w_map = d_info.get("weights_covered_pct") or {}
        if not w_map:
            continue
        cov = d_info.get("covered_weight_pct")
        chosen.append((dk, short_title, color, w_map, cov))
        if len(chosen) >= 3:
            break

    if not chosen:
        return None

    n_cols = len(chosen)
    titles = [
        f"{t} (couv. {str(cov).replace('.', ',')} %)" if cov is not None else t
        for _, t, _, _, cov in chosen
    ]
    fig = make_subplots(rows=1, cols=n_cols, subplot_titles=titles, horizontal_spacing=0.14)
    for col_i, (_, _, color, w_map, _) in enumerate(chosen, start=1):
        items = sorted(w_map.items(), key=lambda kv: -float(kv[1] or 0.0))[:8]
        items.reverse()
        labels = [_short_label(k, 20) for k, _ in items]
        vals = [float(v or 0.0) for _, v in items]
        fig.add_trace(
            go.Bar(
                x=vals,
                y=labels,
                orientation="h",
                marker_color=color,
                text=[f"{v:.1f} %".replace(".", ",") for v in vals],
                textposition="outside",
                textfont=dict(size=10),
                showlegend=False,
                hovertemplate="<b>%{y}</b> : %{x:.2f} %<extra></extra>",
            ),
            row=1,
            col=col_i,
        )
        max_x = max(vals) if vals else 100.0
        fig.update_xaxes(range=[0, max(max_x * 1.28, 10.0)], title_text="%", row=1, col=col_i)

    fig.update_layout(
        title=dict(text="Expositions pondérées du portefeuille (Optimiz-Portfolio)", x=0.02, font=dict(size=16, color="#0f172a")),
        template="plotly_white",
        margin=dict(l=145, r=36, t=78, b=45),
    )
    return fig


def build_analysis_figures(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Construit la liste ordonnée des figures Plotly disponibles pour cette analyse."""
    scenario_lbl = str(dossier.get("scenario_label") or "").strip()
    specs = [
        ("sri_optimiz", "SRI Optimiz (volatilité hebdo 5 ans)", build_fig_sri_optimiz(dossier), 1150, 320, False),
        ("expositions_synthese", "Expositions pondérées (Devises / Géo / Secteurs)", build_fig_expositions_synthese(dossier), 1300, 480, False),
        ("evolution_vl", "Évolution des VL (Base 100)", build_fig_evolution_vl(dossier, raw_bundle), 1200, 620, True),
        ("drawdown", "Drawdowns (pertes maximales)", build_fig_drawdown(dossier, raw_bundle), 1200, 560, True),
        ("performances_glissantes", "Performances glissantes comparées", build_fig_performances_glissantes(dossier), 1200, 580, True),
        ("correlations", "Matrice de corrélation", build_fig_correlation_heatmap(dossier, raw_bundle), 1150, 760, False),
        ("contributions_marginales", "Contributions marginales (Perf / Risque)", build_fig_marginal_contributions(dossier, raw_bundle), 1150, 640, True),
        ("frontiere_markowitz", "Frontière efficiente de Markowitz", build_fig_efficient_frontier(dossier, raw_bundle), 1200, 650, True),
    ]
    out: list[dict[str, Any]] = []
    for key, label, fig, width, height, legend_bottom in specs:
        if fig is not None:
            if scenario_lbl:
                cur_title = ""
                if fig.layout.title and fig.layout.title.text:
                    cur_title = str(fig.layout.title.text)
                if cur_title and not cur_title.startswith(f"[{scenario_lbl}]"):
                    fig.update_layout(title=dict(text=f"[{scenario_lbl}] {cur_title}"))
            out.append(
                {
                    "key": key,
                    "label": label,
                    "fig": fig,
                    "width": width,
                    "height": height,
                    "legend_bottom": legend_bottom,
                }
            )
    return out


def export_analysis_charts_png(
    dossier: dict[str, Any],
    raw_bundle: dict[str, Any] | None,
    charts_dir: Path,
    label_prefix: str = "",
) -> dict[str, str]:
    """Exporte toutes les figures disponibles en PNG haute résolution dans `charts_dir`."""
    import re as _re
    from pptx_report_generator import convert_figure_to_png_bytes

    figs = build_analysis_figures(dossier, raw_bundle)
    if not figs:
        return {}

    eff_prefix = str(label_prefix or dossier.get("scenario_label") or "").strip()
    slug = _re.sub(r"[^a-zA-Z0-9_-]+", "_", eff_prefix).strip("_").lower() if eff_prefix else ""

    out_dir = Path(charts_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    for item in figs:
        try:
            png_bytes = convert_figure_to_png_bytes(
                item["fig"],
                width_px=int(item["width"]),
                height_px=int(item["height"]),
                scale=2,
                legend_bottom=bool(item["legend_bottom"]),
            )
            if not png_bytes:
                continue
            fname = f"{slug}_{item['key']}.png" if slug else f"{item['key']}.png"
            target = (out_dir / fname).resolve()
            target.write_bytes(png_bytes)
            out_label = f"{eff_prefix} — {item['label']}" if eff_prefix else str(item["label"])
            exported[out_label] = str(target)
        except Exception:
            continue
    return exported
