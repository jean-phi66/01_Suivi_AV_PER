"""Page Streamlit dédiée : Analyse IA des fonds (agy) croisant documents archivés (Reporting/DIC/Prospectus) et métriques quantitatives VL."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from analyse_liste_fonds_charts import build_analysis_figures
from analyse_liste_fonds_utils import (
    build_quant_analysis_dossier_for_llm,
    enrich_funds_metadata,
    load_funds_exposures_cache,
)
from fonds_documents_utils import (
    AGY_ANALYSIS_MODES,
    DOC_TYPES,
    build_agy_analysis_prompt,
    query_archived_documents,
)
from fonds_modeles_utils import load_funds_eligibility, load_model_lists


def _fmt_pct(val: float | None, decimals: int = 2, signed: bool = False) -> str:
    if val is None:
        return "—"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return "—"
    fmt = f"{f:+.{decimals}f} %" if signed else f"{f:.{decimals}f} %"
    return fmt.replace(".", ",")


def _fmt_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    try:
        return f"{float(val):.{decimals}f}".replace(".", ",")
    except (TypeError, ValueError):
        return "—"


def _default_doc_ids_for_mode(mode_key: str, pool_docs: list[dict[str, Any]]) -> list[str]:
    doc_ids = [str(d["doc_id"]) for d in pool_docs]
    by_id = {str(d["doc_id"]): d for d in pool_docs}

    if mode_key in ("croisement_quant_qualitatif", "proposition_allocation", "synthese_fonds", "libre"):
        seen_pair: set[tuple[str, str]] = set()
        picked: list[str] = []
        for did in doc_ids:
            d = by_id[did]
            dt = str(d.get("doc_type") or "")
            if dt not in ("reporting", "dic"):
                continue
            key = (str(d.get("isin") or ""), dt)
            if key not in seen_pair:
                seen_pair.add(key)
                picked.append(did)
        return picked if picked else doc_ids[:8]

    if mode_key == "evolution_reportings":
        reps = [did for did in doc_ids if by_id[did].get("doc_type") == "reporting"]
        return reps if reps else doc_ids[:8]

    if mode_key == "audit_reglementaire":
        seen_pair = set()
        picked = []
        for did in doc_ids:
            d = by_id[did]
            dt = str(d.get("doc_type") or "")
            if dt not in ("dic", "prospectus"):
                continue
            key = (str(d.get("isin") or ""), dt)
            if key not in seen_pair:
                seen_pair.add(key)
                picked.append(did)
        return picked if picked else doc_ids[:8]

    if mode_key == "revue_liste":
        seen_rep: set[str] = set()
        picked = []
        for did in doc_ids:
            d = by_id[did]
            isin_u = str(d.get("isin") or "")
            if d.get("doc_type") == "reporting" and isin_u not in seen_rep:
                seen_rep.add(isin_u)
                picked.append(did)
        return picked if picked else doc_ids[:8]

    return doc_ids[:6]


def _build_asset_class_map(
    pool_docs: list[dict[str, Any]],
    all_lists: list[dict[str, Any]],
    dossier: dict[str, Any] | None,
) -> dict[str, str]:
    """Résout la classe d'actif simplifiée pour chaque ISIN des documents archivés."""
    class_map: dict[str, str] = {}
    if isinstance(dossier, dict):
        for f in dossier.get("per_fund_vl") or []:
            isin_u = str(f.get("isin") or "").strip().upper()
            cls_name = str(f.get("classe_actif") or "").strip()
            if isin_u and cls_name:
                class_map[isin_u] = cls_name

    # Récupérer Nom / Type connus depuis les listes types pour enrichir les supports hors dossier VL
    raw_meta_by_isin: dict[str, dict[str, str]] = {}
    for ml in all_lists:
        for f in ml.get("fonds") or []:
            isin_u = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
            if isin_u and isin_u not in raw_meta_by_isin:
                raw_meta_by_isin[isin_u] = {
                    "Code ISIN": isin_u,
                    "Nom": str(f.get("Nom") or f.get("Support") or isin_u).strip(),
                    "Type": str(f.get("Type") or "").strip(),
                }

    to_enrich: list[dict[str, str]] = []
    seen_missing: set[str] = set()
    for d in pool_docs:
        isin_u = str(d.get("isin") or "").strip().upper()
        if not isin_u or isin_u in class_map or isin_u in seen_missing:
            continue
        seen_missing.add(isin_u)
        known = raw_meta_by_isin.get(isin_u)
        if known:
            to_enrich.append(known)
        else:
            to_enrich.append(
                {
                    "Code ISIN": isin_u,
                    "Nom": str(d.get("fund_name") or isin_u).strip(),
                    "Type": "",
                }
            )

    if to_enrich:
        for entry in enrich_funds_metadata(to_enrich):
            isin_u = str(entry.get("Code ISIN") or "").strip().upper()
            cls_name = str(entry.get("Classe d'actif") or "Allocation flexible").strip()
            if isin_u:
                class_map[isin_u] = cls_name
    return class_map


def _filter_latest_docs_per_type(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Conserve uniquement la version la plus récente par couple (ISIN, doc_type)."""
    ordered = sorted(
        docs,
        key=lambda d: (str(d.get("doc_date") or ""), str(d.get("downloaded_at") or "")),
        reverse=True,
    )
    seen: set[tuple[str, str]] = set()
    kept: list[dict[str, Any]] = []
    for d in ordered:
        key = (str(d.get("isin") or "").strip().upper(), str(d.get("doc_type") or "").strip().lower())
        if key in seen:
            continue
        seen.add(key)
        kept.append(d)
    return kept


def _group_docs_by_class_and_fund(
    docs: list[dict[str, Any]],
    asset_class_by_isin: dict[str, str],
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Regroupe les documents en arbre ordonné : `{type_actif: {isin: [docs]}}`."""
    tree: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for d in docs:
        isin_u = str(d.get("isin") or "").strip().upper()
        cls_name = str(asset_class_by_isin.get(isin_u) or "Allocation flexible").strip()
        tree.setdefault(cls_name, {}).setdefault(isin_u, []).append(d)

    ordered_tree: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for cls_name in sorted(tree.keys(), key=lambda c: c.casefold()):
        funds_map = tree[cls_name]
        ordered_funds: dict[str, list[dict[str, Any]]] = {}
        for isin_u in sorted(
            funds_map.keys(),
            key=lambda i: str(funds_map[i][0].get("fund_name") or i).casefold(),
        ):
            items = sorted(
                funds_map[isin_u],
                key=lambda x: (
                    str(x.get("doc_type") or ""),
                    "" if not x.get("doc_date") else str(x.get("doc_date")),
                ),
            )
            # Tri lisible : type puis date décroissante
            items.sort(key=lambda x: str(x.get("doc_date") or ""), reverse=True)
            items.sort(key=lambda x: {"reporting": 0, "dic": 1, "prospectus": 2, "termsheet": 3, "sfdr": 4}.get(str(x.get("doc_type") or ""), 9))
            ordered_funds[isin_u] = items
        ordered_tree[cls_name] = ordered_funds
    return ordered_tree


def _render_nested_documents_selector(
    pool_docs: list[dict[str, Any]],
    mode_key: str,
    asset_class_by_isin: dict[str, str],
    scope_sig: str,
) -> list[dict[str, Any]]:
    """Affiche une sélection emboîtée à 3 niveaux : Type d'actif ▸ Fonds ▸ Documents."""
    st.markdown("**Documents archivés à faire lire par AGY**")

    latest_default = mode_key != "evolution_reportings"
    latest_only = st.checkbox(
        "Dernière version uniquement par type de document",
        value=latest_default,
        key=f"aiaf_latest_only_{mode_key}",
        help="Décochez pour afficher et comparer d'anciennes versions archivées (ex. historique des Reportings).",
    )

    working_docs = _filter_latest_docs_per_type(pool_docs) if latest_only else list(pool_docs)
    full_tree = _group_docs_by_class_and_fund(working_docs, asset_class_by_isin)
    all_classes = list(full_tree.keys())
    all_doc_types = sorted(
        {str(d.get("doc_type") or "") for d in working_docs if d.get("doc_type")},
        key=lambda t: {"reporting": 0, "dic": 1, "prospectus": 2, "termsheet": 3, "sfdr": 4}.get(t, 9),
    )

    # Filtres rapides haut niveau (Type d'actif + Type de document)
    cf1, cf2 = st.columns(2)
    class_filter_key = f"aiaf_filter_classes_{scope_sig}_{int(latest_only)}"
    sel_classes = cf1.multiselect(
        "Filtrer par type d'actif",
        options=all_classes,
        default=all_classes,
        format_func=lambda c: (
            f"{c} ({len(full_tree[c])} fonds · {sum(len(v) for v in full_tree[c].values())} docs)"
        ),
        key=class_filter_key,
    )
    dt_filter_key = f"aiaf_filter_doctypes_{scope_sig}_{int(latest_only)}"
    sel_doc_types = cf2.multiselect(
        "Filtrer par type de document",
        options=all_doc_types,
        default=all_doc_types,
        format_func=lambda t: DOC_TYPES.get(t, t.upper()),
        key=dt_filter_key,
    )

    visible_docs = [
        d
        for d in working_docs
        if str(asset_class_by_isin.get(str(d.get("isin") or "").strip().upper()) or "Allocation flexible") in set(sel_classes)
        and str(d.get("doc_type") or "") in set(sel_doc_types)
    ]
    visible_tree = _group_docs_by_class_and_fund(visible_docs, asset_class_by_isin)
    visible_by_id = {str(d["doc_id"]): d for d in visible_docs}
    visible_ids_set = set(visible_by_id.keys())

    # Initialisation de la source unique de vérité `aiaf_selected_doc_ids`
    init_sig = f"{scope_sig}|{mode_key}|{int(latest_only)}"
    if ss.get("aiaf_tree_init_sig") != init_sig or "aiaf_selected_doc_ids" not in ss:
        ss["aiaf_selected_doc_ids"] = set(_default_doc_ids_for_mode(mode_key, working_docs))
        ss["aiaf_tree_init_sig"] = init_sig

    selected_set: set[str] = set(ss.get("aiaf_selected_doc_ids") or set())

    # Barre de présélections rapides en 1 clic
    b1, b2, b3, b4, b5 = st.columns(5)
    if b1.button("✨ Recommandé", use_container_width=True, key=f"aiaf_pre_rec_{mode_key}"):
        ss["aiaf_selected_doc_ids"] = set(_default_doc_ids_for_mode(mode_key, visible_docs))
        st.rerun()
    if b2.button("📄 Reportings", use_container_width=True, key=f"aiaf_pre_rep_{mode_key}"):
        ss["aiaf_selected_doc_ids"] = {did for did, d in visible_by_id.items() if d.get("doc_type") == "reporting"}
        st.rerun()
    if b3.button("📑 Reportings + DIC", use_container_width=True, key=f"aiaf_pre_repdic_{mode_key}"):
        ss["aiaf_selected_doc_ids"] = {
            did for did, d in visible_by_id.items() if d.get("doc_type") in ("reporting", "dic")
        }
        st.rerun()
    if b4.button("✅ Tout", use_container_width=True, key=f"aiaf_pre_all_{mode_key}"):
        ss["aiaf_selected_doc_ids"] = set(visible_ids_set)
        st.rerun()
    if b5.button("🗑️ Aucun", use_container_width=True, key=f"aiaf_pre_none_{mode_key}"):
        ss["aiaf_selected_doc_ids"] = set()
        st.rerun()

    if not visible_tree:
        st.info("Aucun document ne correspond aux filtres « Type d'actif » / « Type de document ».")
        return []

    def _toggle_group(group_key: str, group_ids: list[str]) -> None:
        cur: set[str] = set(ss.get("aiaf_selected_doc_ids") or set())
        if bool(ss.get(group_key, False)):
            cur.update(group_ids)
        else:
            cur.difference_update(group_ids)
        ss["aiaf_selected_doc_ids"] = cur

    def _toggle_doc(doc_key: str, doc_id: str) -> None:
        cur: set[str] = set(ss.get("aiaf_selected_doc_ids") or set())
        if bool(ss.get(doc_key, False)):
            cur.add(doc_id)
        else:
            cur.discard(doc_id)
        ss["aiaf_selected_doc_ids"] = cur

    auto_expand = len(visible_tree) <= 3
    for cls_name, funds_map in visible_tree.items():
        cls_doc_ids = [str(d["doc_id"]) for items in funds_map.values() for d in items]
        cls_sel_docs = sum(1 for did in cls_doc_ids if did in selected_set)
        cls_sel_funds = sum(
            1 for items in funds_map.values() if any(str(d["doc_id"]) in selected_set for d in items)
        )
        cls_slug = str(abs(hash(cls_name)) % 1000000)

        with st.expander(
            f"🏷️ {cls_name} — {cls_sel_funds}/{len(funds_map)} fonds · {cls_sel_docs}/{len(cls_doc_ids)} doc(s)",
            expanded=auto_expand,
        ):
            cls_chk_key = f"aiaf_chk_cls_{cls_slug}_{init_sig}"
            ss[cls_chk_key] = bool(cls_doc_ids) and (cls_sel_docs == len(cls_doc_ids))
            st.checkbox(
                f"Tout sélectionner — {cls_name}",
                key=cls_chk_key,
                on_change=_toggle_group,
                args=(cls_chk_key, cls_doc_ids),
            )

            for isin_u, items in funds_map.items():
                fund_name = str(items[0].get("fund_name") or isin_u)
                f_doc_ids = [str(d["doc_id"]) for d in items]
                f_sel_cnt = sum(1 for did in f_doc_ids if did in selected_set)

                with st.container(border=True):
                    c_fund, c_docs = st.columns([1.45, 2.55], vertical_alignment="center")
                    with c_fund:
                        f_chk_key = f"aiaf_chk_fund_{isin_u}_{init_sig}"
                        ss[f_chk_key] = bool(f_doc_ids) and (f_sel_cnt == len(f_doc_ids))
                        st.checkbox(
                            f"**{fund_name}** (`{isin_u}`) — {f_sel_cnt}/{len(f_doc_ids)}",
                            key=f_chk_key,
                            on_change=_toggle_group,
                            args=(f_chk_key, f_doc_ids),
                        )
                    with c_docs:
                        n_cols = min(max(len(items), 1), 4)
                        doc_cols = st.columns(n_cols)
                        for idx, d in enumerate(items):
                            did = str(d["doc_id"])
                            dt_lbl = DOC_TYPES.get(str(d.get("doc_type") or ""), str(d.get("doc_type") or "").upper())
                            dt_date = str(d.get("doc_date") or "—")
                            d_chk_key = f"aiaf_chk_doc_{did}_{init_sig}"
                            ss[d_chk_key] = did in selected_set
                            with doc_cols[idx % n_cols]:
                                st.checkbox(
                                    f"{dt_lbl} `{dt_date}`",
                                    key=d_chk_key,
                                    help=f"{d.get('pages', '?')} p. · source: {d.get('source', '?')}",
                                    on_change=_toggle_doc,
                                    args=(d_chk_key, did),
                                )

    selected_docs = [visible_by_id[did] for did in visible_by_id if did in selected_set]
    if selected_docs:
        counts_by_cls: dict[str, int] = {}
        funds_sel_set: set[str] = set()
        for d in selected_docs:
            isin_u = str(d.get("isin") or "").strip().upper()
            funds_sel_set.add(isin_u)
            cls_name = str(asset_class_by_isin.get(isin_u) or "Allocation flexible")
            counts_by_cls[cls_name] = counts_by_cls.get(cls_name, 0) + 1
        breakdown = " · ".join(f"{k} : {v}" for k, v in sorted(counts_by_cls.items()))
        st.caption(
            f"✅ **{len(selected_docs)} document(s)** sélectionné(s) sur **{len(funds_sel_set)} fonds** ({breakdown})"
        )
    else:
        st.caption("ℹ️ Aucun document sélectionné (vous pouvez utiliser les boutons rapides ci-dessus).")
    return selected_docs


c_title, c_nav1, c_nav2 = st.columns([2.8, 1.1, 1.1], vertical_alignment="center")
with c_title:
    st.title("🧠 Analyse IA des fonds (agy)")
    st.caption(
        "Croisez les **documents archivés** (Reporting, DIC, Prospectus, TermSheet) avec les **évolutions de VL** "
        "et les outils quantitatifs de **Analyse listes types** (backtest, corrélations, contributions marginales, Markowitz)."
    )
with c_nav1:
    if st.button("📥 Documents fonds", use_container_width=True, key="aiaf_go_docs"):
        st.switch_page("views/documents_fonds.py")
with c_nav2:
    if st.button("🧪 Analyse listes types", use_container_width=True, key="aiaf_go_quant"):
        st.switch_page("views/analyse_liste_fonds.py")

all_lists = load_model_lists()
all_docs = query_archived_documents()
list_by_id = {str(ml["id"]): ml for ml in all_lists}
all_list_ids = list(list_by_id.keys())

# ── Étape 1 : Sélection du périmètre ──────────────────────────────────────────
st.markdown("### 1. Périmètre d'analyse")
if not all_lists and not all_docs:
    st.info(
        "Aucune liste type ni document archivé trouvé. Commencez par **ALLOCATION & FONDS → Listes de fonds types** "
        "puis **Documents fonds (DIC / Reporting)**."
    )
    st.stop()

c_ls, c_all = st.columns([3.4, 1.0], vertical_alignment="bottom")
with c_all:
    if st.button("Tout sélectionner", use_container_width=True, disabled=not all_list_ids, key="aiaf_sel_all_lists"):
        ss["aiaf_selected_lists"] = all_list_ids
        st.rerun()

default_lists = [
    lid for lid in (ss.get("aiaf_selected_lists") or ([all_list_ids[0]] if all_list_ids else [])) if lid in list_by_id
]
with c_ls:
    selected_list_ids = st.multiselect(
        "Liste(s) de fonds type(s)",
        options=all_list_ids,
        default=default_lists,
        format_func=lambda lid: f"{list_by_id[lid]['nom']} ({len(list_by_id[lid].get('fonds') or [])} fonds)",
        key="aiaf_selected_lists",
    )

selected_list_names = [str(list_by_id[lid]["nom"]) for lid in selected_list_ids if lid in list_by_id]

# Supports issus des listes sélectionnées
list_isins_map: dict[str, str] = {}
for lid in selected_list_ids:
    for f in list_by_id[lid].get("fonds") or []:
        isin_u = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
        if isin_u and isin_u not in list_isins_map:
            list_isins_map[isin_u] = str(f.get("Nom") or f.get("Support") or isin_u).strip()

# Supports archivés hors des listes sélectionnées
extra_archived_map: dict[str, str] = {}
for d in all_docs:
    isin_u = str(d.get("isin") or "").strip().upper()
    if isin_u and isin_u not in list_isins_map and isin_u not in extra_archived_map:
        extra_archived_map[isin_u] = str(d.get("fund_name") or isin_u).strip()

subset_isins: list[str] = []
extra_isins: list[str] = []
with st.expander("Affiner les supports (sous-ensemble ou fonds archivés hors listes)", expanded=False):
    if list_isins_map:
        subset_isins = st.multiselect(
            "Limiter aux supports suivants (vide = tous les fonds des listes sélectionnées)",
            options=sorted(list_isins_map.keys()),
            format_func=lambda c: f"{list_isins_map.get(c, c)} ({c})",
            key="aiaf_subset_isins",
        )
    if extra_archived_map:
        extra_isins = st.multiselect(
            "Ajouter des fonds archivés hors listes sélectionnées",
            options=sorted(extra_archived_map.keys()),
            format_func=lambda c: f"{extra_archived_map.get(c, c)} ({c})",
            key="aiaf_extra_isins",
        )

effective_isins_filter: list[str] = []
if subset_isins:
    effective_isins_filter.extend(subset_isins)
elif list_isins_map:
    effective_isins_filter.extend(list_isins_map.keys())
for ix in extra_isins:
    if ix not in effective_isins_filter:
        effective_isins_filter.append(ix)

# Pour l'outil quantitatif : passer `liste_ids` si on analyse toute(s) la/les liste(s) sans filtre ni ajout,
# sinon passer explicitement `isins` pour garantir la correspondance exacte.
use_explicit_isins_for_quant = bool(subset_isins or extra_isins or not selected_list_ids)

if not selected_list_ids and not effective_isins_filter:
    st.warning("Sélectionnez au moins une liste type ou un support archivé.")
    st.stop()

# ── Étape 2 : Paramètres quantitatifs (VL & moteur « Analyse listes types ») ─
st.divider()
st.markdown("### 2. Évolutions VL & paramètres quantitatifs")
quant_enabled = st.checkbox(
    "Activer le croisement quantitatif (évolutions VL, backtest, corrélations, contributions marginales, Markowitz & éligibilité)",
    value=True,
    key="aiaf_quant_enabled",
)

quant_config: dict[str, Any] = {"enabled": quant_enabled}
dossier: dict[str, Any] | None = None

if quant_enabled:
    p1, p2, p3, p4, p5 = st.columns([1.0, 1.15, 1.0, 0.9, 0.95])
    q_horizon = p1.selectbox("Horizon", options=["1 an", "3 ans", "5 ans", "Max"], index=1, key="aiaf_horizon")
    q_rebalance = p2.selectbox(
        "Rééquilibrage",
        options=["monthly", "annual", "buy_and_hold", "daily"],
        format_func=lambda k: {
            "monthly": "Mensuel",
            "annual": "Annuel",
            "buy_and_hold": "Buy & Hold",
            "daily": "Quotidien",
        }.get(k, k),
        key="aiaf_rebalance",
    )
    q_freq = p3.selectbox(
        "Fréquence",
        options=["daily_bdays", "weekly"],
        format_func=lambda k: "Quotidien (ouvrés)" if k == "daily_bdays" else "Hebdomadaire (ven.)",
        key="aiaf_freq",
    )
    q_rf_pct = p4.number_input("Taux sans risque (%)", min_value=0.0, max_value=10.0, value=0.0, step=0.25, key="aiaf_rf")
    q_max_w_pct = p5.number_input("Plafond Markowitz (%)", min_value=20, max_value=100, value=100, step=5, key="aiaf_max_w")

    m1, m2, m3, m4, m5 = st.columns(5)
    inc_vl = m1.checkbox("Évolutions VL & Base 100", value=True, key="aiaf_inc_vl")
    inc_corr = m2.checkbox("Corrélations", value=True, key="aiaf_inc_corr")
    inc_marg = m3.checkbox("Contributions marginales", value=True, key="aiaf_inc_marg")
    inc_front = m4.checkbox("Frontière Markowitz", value=True, key="aiaf_inc_front")
    inc_elig = m5.checkbox("Éligibilité contrats", value=True, key="aiaf_inc_elig")
    inc_charts = st.checkbox(
        "📈 Générer et afficher les graphiques visuels (VL Base 100, drawdown, perf. glissantes, corrélations, marginales, Markowitz)",
        value=True,
        key="aiaf_inc_charts",
    )

    quant_config.update(
        {
            "horizon": q_horizon,
            "frequency": q_freq,
            "rebalance": q_rebalance,
            "rf_annual_pct": float(q_rf_pct),
            "max_weight_pct": float(q_max_w_pct),
            "include_vl_series": inc_vl,
            "include_correlations": inc_corr,
            "include_marginal": inc_marg,
            "include_frontier": inc_front,
            "include_eligibility": inc_elig,
            "generate_charts": inc_charts,
        }
    )

    raw_bundle: dict[str, Any] | None = None
    try:
        dossier, raw_bundle = build_quant_analysis_dossier_for_llm(
            liste_types=selected_list_ids if selected_list_ids else None,
            isins=effective_isins_filter if use_explicit_isins_for_quant else None,
            horizon=q_horizon,
            frequency=q_freq,
            rebalance=q_rebalance,
            rf_annual=float(q_rf_pct) / 100.0,
            max_weight=float(q_max_w_pct) / 100.0,
            include_vl_series=inc_vl,
            include_correlations=inc_corr,
            include_marginal=inc_marg,
            include_frontier=inc_front,
            include_eligibility=inc_elig,
            include_docs_inventory=True,
            return_raw_objects=True,
        )
    except Exception as exc:
        st.warning(f"Aperçu quantitatif indisponible : {exc}")
        dossier = None
        raw_bundle = None

    if isinstance(dossier, dict):
        win = dossier.get("window") or {}
        bt = dossier.get("backtest") or {}
        pm = bt.get("portfolio_metrics") or {}
        docs_inv = dossier.get("docs_inventory") or {}
        total_docs_in_scope = sum(int(v.get("count") or 0) for v in docs_inv.values())

        k1, k2, k3, k4, k5, k6, k7 = st.columns(7)
        k1.metric("Couverture VL", f"{dossier.get('funds_with_vl', 0)} / {dossier.get('funds_total', 0)}")
        period_lbl = (
            f"{win.get('start_date')} → {win.get('end_date')}"
            if win.get("start_date") and win.get("end_date")
            else "—"
        )
        k2.metric("Fenêtre commune", f"{_fmt_num(win.get('actual_years'), 1)} ans", help=period_lbl)
        k3.metric("Perf. ann. (portef.)", _fmt_pct(pm.get("cagr_pct"), signed=True))
        k4.metric("Volatilité", _fmt_pct(pm.get("volatility_pct")))
        k5.metric("Sharpe / Max DD", f"{_fmt_num(pm.get('sharpe'))} / {_fmt_pct(pm.get('max_drawdown_pct'))}")
        sri_info = dossier.get("optimiz_sri") or {}
        sri_opt_v = sri_info.get("sri_optimiz")
        sri_vol_v = sri_info.get("vol_weekly_5y_pct")
        sri_help = (
            f"Volatilité hebdo ({_fmt_num(sri_info.get('years_used'), 1)} ans) : {_fmt_pct(sri_vol_v)} "
            f"| Moy. pond. SRI fonds : {_fmt_num(sri_info.get('sri_weighted_avg'))}"
        )
        k6.metric("SRI Optimiz", f"{sri_opt_v} / 7" if sri_opt_v is not None else "—", help=sri_help)
        k7.metric("Docs archivés", total_docs_in_scope)

        # Barre de synchronisation des expositions & SRI DIC depuis Optimiz-Portfolio
        exp_info = dossier.get("exposures") or {}
        ce1, ce2 = st.columns([2.8, 1.4], vertical_alignment="center")
        with ce1:
            exp_cov = exp_info.get("funds_with_exposures", 0)
            exp_tot = exp_info.get("funds_total", 0)
            frais_w = exp_info.get("frais_courants_priips_ponderes_pct")
            exp_upd = str(exp_info.get("updated_at") or "").replace("T", " ")[:16] or "jamais"
            frais_txt = f" · Frais courants PRIIPs pondérés : **{_fmt_pct(frais_w)}**" if frais_w is not None else ""
            st.caption(
                f"🌍 Expositions Optimiz-Portfolio : **{exp_cov} / {exp_tot} fonds** en cache (MAJ : `{exp_upd}`){frais_txt}"
            )
        with ce2:
            if st.button(
                "🔄 Sync expositions & SRI (Optimiz)",
                use_container_width=True,
                key="aiaf_sync_exposures_btn",
            ):
                from proxeema_client import load_proxeema_credentials, sync_fund_exposures_from_quantalys

                creds = load_proxeema_credentials()
                if not creds or not creds.get("username") or not creds.get("password"):
                    st.error("Identifiants Proxeema/Quantalys introuvables (page Import données).")
                else:
                    funds_sync = [
                        {"Code ISIN": f.get("isin"), "Nom": f.get("nom"), "Type": f.get("type")}
                        for f in (dossier.get("per_fund_vl") or [])
                    ]
                    with st.spinner("Synchronisation des expositions et SRI DIC depuis Optimiz-Portfolio…"):
                        try:
                            s_res = sync_fund_exposures_from_quantalys(
                                creds["username"], creds["password"], funds_sync
                            )
                            st.success(
                                f"Expositions synchronisées : {s_res['funds_synced']}/{s_res['funds_resolved']} fonds résolus."
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Erreur synchro expositions : {exc}")

        if period_lbl != "—":
            note = f"Période alignée : `{period_lbl}` ({win.get('n_obs_aligned', 0)} obs.) · Source(s) : `{', '.join(dossier.get('data_sources') or []) or 'aucune'}`"
            if win.get("shorter_than_requested") and win.get("limiting_funds"):
                lim_names = ", ".join(x.get("nom") or x.get("isin") for x in win["limiting_funds"][:3])
                note += f" · ⚠️ Fenêtre raccourcie par : {lim_names}"
            st.caption(note)

        # Tableau croisé synthétique VL + docs
        marg_zone_by_isin = {
            str(r.get("Code ISIN") or "").upper(): str(r.get("Zone") or "—")
            for r in (dossier.get("marginal_contributions") or [])
        }
        cross_rows: list[dict[str, Any]] = []
        for f in dossier.get("per_fund_vl") or []:
            isin_u = str(f.get("isin") or "").upper()
            inv = docs_inv.get(isin_u) or {}
            lbt = inv.get("latest_by_type") or {}
            rep_info = lbt.get("reporting")
            dic_info = lbt.get("dic")
            pro_info = lbt.get("prospectus")
            cross_rows.append(
                {
                    "Support": f.get("nom"),
                    "ISIN": isin_u,
                    "Classe": f.get("classe_actif"),
                    "Poids (%)": _fmt_num(f.get("poids_pct")),
                    "Dernière VL": f.get("last_date") or "—",
                    "1M": _fmt_pct(f.get("perf_1m_pct"), signed=True),
                    "3M": _fmt_pct(f.get("perf_3m_pct"), signed=True),
                    "YTD": _fmt_pct(f.get("perf_ytd_pct"), signed=True),
                    "1A": _fmt_pct(f.get("perf_1y_pct"), signed=True),
                    "3A": _fmt_pct(f.get("perf_3y_pct"), signed=True),
                    "Vol.": _fmt_pct(f.get("volatility_pct")),
                    "Max DD": _fmt_pct(f.get("max_drawdown_pct")),
                    "Zone marg.": marg_zone_by_isin.get(isin_u, "—"),
                    "Reporting": f"{rep_info['versions']} ({rep_info['doc_date']})" if rep_info else "—",
                    "DIC": dic_info["doc_date"] if dic_info else "—",
                    "Prospectus": pro_info["doc_date"] if pro_info else "—",
                }
            )
        st.dataframe(pd.DataFrame(cross_rows), hide_index=True, use_container_width=True)

        # Graphiques interactifs live (même moteur que l'export PNG AGY / CLI)
        if inc_charts:
            figs_list = build_analysis_figures(dossier, raw_bundle)
            figs_by_key = {item["key"]: item for item in figs_list}
            tab_specs: list[tuple[str, list[str]]] = []
            es_keys = [k for k in ("sri_optimiz", "expositions_synthese") if k in figs_by_key]
            if es_keys:
                tab_specs.append(("🌍 Expositions & SRI", es_keys))
            vl_keys = [k for k in ("evolution_vl", "drawdown") if k in figs_by_key]
            if vl_keys:
                tab_specs.append(("📈 VL & Drawdown", vl_keys))
            if "performances_glissantes" in figs_by_key:
                tab_specs.append(("📊 Perf. glissantes", ["performances_glissantes"]))
            if "correlations" in figs_by_key:
                tab_specs.append(("🔥 Corrélations", ["correlations"]))
            opt_keys = [k for k in ("contributions_marginales", "frontiere_markowitz") if k in figs_by_key]
            if opt_keys:
                tab_specs.append(("🧭 Marginales & Markowitz", opt_keys))
            if tab_specs:
                st.markdown("##### Visualisations graphiques (exportées en PNG dans l'analyse AGY)")
                tabs = st.tabs([t_lbl for t_lbl, _ in tab_specs])
                for tab_obj, (t_lbl, keys_in_tab) in zip(tabs, tab_specs):
                    with tab_obj:
                        if t_lbl == "🌍 Expositions & SRI":
                            for fk in keys_in_tab:
                                st.plotly_chart(figs_by_key[fk]["fig"], use_container_width=True)
                            dims_all = (dossier.get("exposures") or {}).get("dimensions") or {}
                            if dims_all:
                                with st.expander("Détail de toutes les dimensions extraites (géo, secteurs, devises, capi, style, notations, durées)", expanded=False):
                                    for dk, dv in dims_all.items():
                                        st.markdown(f"**{dv.get('label', dk)}** *(couverture : {_fmt_num(dv.get('covered_weight_pct'), 1)} %)*")
                                        wc = dv.get("weights_covered_pct") or {}
                                        st.dataframe(
                                            pd.DataFrame([{"Catégorie": k, "Poids couvert (%)": v} for k, v in wc.items()]),
                                            hide_index=True,
                                            use_container_width=True,
                                        )
                            top_h = (dossier.get("exposures") or {}).get("top_holdings") or []
                            if top_h:
                                with st.expander("Top 10 lignes sous-jacentes agrégées", expanded=False):
                                    st.dataframe(pd.DataFrame(top_h), hide_index=True, use_container_width=True)
                        elif len(keys_in_tab) == 2:
                            cg1, cg2 = st.columns(2)
                            with cg1:
                                st.plotly_chart(figs_by_key[keys_in_tab[0]]["fig"], use_container_width=True)
                            with cg2:
                                st.plotly_chart(figs_by_key[keys_in_tab[1]]["fig"], use_container_width=True)
                        else:
                            for fk in keys_in_tab:
                                st.plotly_chart(figs_by_key[fk]["fig"], use_container_width=True)

        if dossier.get("funds_with_vl", 0) < dossier.get("funds_total", 0):
            st.caption(
                "ℹ️ Certains supports n'ont pas encore d'historique VL en cache. "
                "Rafraîchissez les séries dans **ALLOCATION & FONDS → Analyse listes types** pour compléter."
            )

        with st.expander("Aperçu des signaux quantitatifs (corrélations & Markowitz)", expanded=False):
            corr = dossier.get("correlations") or {}
            fr = dossier.get("efficient_frontier") or {}
            c_left, c_right = st.columns(2)
            with c_left:
                st.markdown("**Top paires les plus corrélées**")
                top_p = corr.get("top_correlated_pairs") or []
                if top_p:
                    st.dataframe(pd.DataFrame(top_p)[["Fonds 1", "Fonds 2", "Même classe", "Corrélation", "Niveau"]], hide_index=True, use_container_width=True)
                else:
                    st.caption("Corrélations non disponibles sur cette sélection.")
                low_p = corr.get("lowest_correlated_pairs") or []
                if low_p:
                    st.markdown("**Meilleures diversifications (corrélation la plus faible)**")
                    st.dataframe(pd.DataFrame(low_p)[["Fonds 1", "Fonds 2", "Corrélation", "Niveau"]], hide_index=True, use_container_width=True)
            with c_right:
                st.markdown("**Frontière efficiente de Markowitz (portefeuilles clés)**")
                fr_rows = []
                for key_pt, lbl in [
                    ("current_portfolio", "Actuel"),
                    ("min_vol_portfolio", "Min Vol"),
                    ("max_sharpe_portfolio", "Max Sharpe"),
                    ("same_vol_efficient_portfolio", "Même Vol efficient"),
                    ("max_return_portfolio", "Max Rend."),
                ]:
                    pt = fr.get(key_pt)
                    if isinstance(pt, dict):
                        fr_rows.append(
                            {
                                "Portefeuille": lbl,
                                "Rend. att. (%)": _fmt_num(pt.get("expected_return_pct")),
                                "Vol. att. (%)": _fmt_num(pt.get("volatility_pct")),
                                "Sharpe": _fmt_num(pt.get("sharpe"), 3),
                            }
                        )
                if fr_rows:
                    st.dataframe(pd.DataFrame(fr_rows), hide_index=True, use_container_width=True)
                else:
                    st.caption(dossier.get("frontier_warning") or "Frontière efficiente non calculable sur cette sélection.")

        for w in dossier.get("warnings") or []:
            st.caption(f"⚠️ {w}")

# ── Étape 3 : Scénario, proposition d'allocation & lancement dans AGY ─────────
st.divider()
st.markdown("### 3. Documents PDF, proposition d'allocation & lancement dans AGY")

mode_key = st.selectbox(
    "Scénario d'analyse",
    options=list(AGY_ANALYSIS_MODES.keys()),
    format_func=lambda k: AGY_ANALYSIS_MODES[k],
    key="aiaf_mode",
)

default_propose = mode_key in ("croisement_quant_qualitatif", "proposition_allocation", "revue_liste")
propose_alloc = st.checkbox(
    "🎯 Proposer une allocation cible optimisée (avec simulation / backtest CLI Avant vs Après)",
    value=True if mode_key == "proposition_allocation" else default_propose,
    disabled=(mode_key == "proposition_allocation"),
    key=f"aiaf_propose_alloc_{mode_key}",
)

target_profile = ""
target_contract = ""
if propose_alloc or mode_key == "proposition_allocation":
    pa1, pa2 = st.columns(2)
    prof_choice = pa1.selectbox(
        "Profil cible (optionnel)",
        options=["Libre (selon les supports)", "Sécurisé", "Prudent", "Équilibré", "Dynamique", "Offensif"],
        key="aiaf_target_profile",
    )
    target_profile = "" if prof_choice.startswith("Libre") else prof_choice

    known_contracts = sorted((load_funds_eligibility().get("contrats") or {}).keys())
    ctr_choice = pa2.selectbox(
        "Contrat cible — filtre d'éligibilité (optionnel)",
        options=["Tous / non spécifié"] + known_contracts,
        key="aiaf_target_contract",
    )
    target_contract = "" if ctr_choice.startswith("Tous") else ctr_choice

scope_isin_set = set(effective_isins_filter)
pool_docs = [
    d
    for d in all_docs
    if not scope_isin_set or str(d.get("isin") or "").strip().upper() in scope_isin_set
]
pool_docs.sort(
    key=lambda d: (str(d.get("doc_date") or ""), str(d.get("downloaded_at") or "")),
    reverse=True,
)
pool_docs.sort(key=lambda d: (str(d.get("isin") or ""), str(d.get("doc_type") or "")))

doc_by_id = {str(d["doc_id"]): d for d in pool_docs}
doc_ids = list(doc_by_id.keys())

if pool_docs:
    asset_class_by_isin = _build_asset_class_map(pool_docs, all_lists, dossier)
    scope_sig = str(abs(hash(tuple(sorted(scope_isin_set)))) % 1000000)
    selected_docs = _render_nested_documents_selector(
        pool_docs=pool_docs,
        mode_key=mode_key,
        asset_class_by_isin=asset_class_by_isin,
        scope_sig=scope_sig,
    )
    chosen_doc_ids = [str(d["doc_id"]) for d in selected_docs]
else:
    chosen_doc_ids = []
    selected_docs = []
    st.info(
        "Aucun PDF archivé pour ce périmètre. AGY pourra néanmoins exécuter l'analyse quantitative VL complète, "
        "ou vous pouvez d'abord télécharger les Reportings/DIC dans **Documents fonds (DIC / Reporting)**."
    )

custom_instruction = st.text_area(
    "Consigne complémentaire / angle d'analyse",
    placeholder="Ex : Mets l'accent sur le drawdown récent, la cohérence avec un profil Équilibré (SRI 3-4) et les redondances US.",
    height=85,
    key="aiaf_custom",
)

auto_title, auto_prompt = build_agy_analysis_prompt(
    mode=mode_key,
    selected_docs=selected_docs,
    liste_names=selected_list_names,
    custom_instruction=custom_instruction,
    liste_ids=selected_list_ids if selected_list_ids else None,
    isins=effective_isins_filter if use_explicit_isins_for_quant else None,
    quant_config=quant_config,
    propose_allocation=bool(propose_alloc or mode_key == "proposition_allocation"),
    target_profile=target_profile,
    target_contract=target_contract,
)

final_prompt = st.text_area(
    "Prompt envoyé à Assistant IA (éditable)",
    value=auto_prompt,
    height=260,
    key=f"aiaf_prompt_{mode_key}_{len(chosen_doc_ids)}_{hash(auto_prompt) % 100000}",
)

backend_choice = st.radio(
    "Moteur cible",
    options=["antigravity_cli", "current"],
    format_func=lambda k: (
        "🚀 Antigravity CLI (agy) — recommandé"
        if k == "antigravity_cli"
        else "Conserver le moteur actuel de l'Assistant IA"
    ),
    horizontal=True,
    key="aiaf_backend",
)

can_launch = bool(final_prompt.strip()) and (bool(selected_docs) or quant_enabled or mode_key == "libre")
if st.button(
    "🚀 Lancer l'analyse dans Assistant IA (agy)",
    type="primary",
    use_container_width=True,
    disabled=not can_launch,
    key="aiaf_launch_btn",
):
    req: dict[str, Any] = {
        "title": auto_title,
        "prompt": final_prompt.strip(),
        "new_conversation": True,
    }
    if backend_choice == "antigravity_cli":
        req["backend"] = "antigravity_cli"
    ss["_assistant_queued_request"] = req
    st.switch_page("views/assistant_local.py")
