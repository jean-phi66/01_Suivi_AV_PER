"""Page Streamlit : Téléchargement et archivage historisé des documents fonds (Reporting / DIC / Prospectus)."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from config import FONDS_DOCUMENTS_INDEX_FILE, REAL_DATA_FONDS_DOCS_DIR
from fonds_documents_utils import (
    DEFAULT_SYNC_DOC_TYPES,
    DOC_TYPES,
    archive_fund_document_bytes,
    delete_archived_document,
    get_archived_document_abs_path,
    load_documents_index,
    query_archived_documents,
    read_archived_document_text,
)
from fonds_modeles_utils import load_model_lists
from proxeema_client import (
    load_proxeema_credentials,
    sync_fund_documents_from_quantalys,
)


def _consolidate_funds_from_lists(selected_lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dédoublonne par ISIN les supports issus d'une ou plusieurs listes de fonds types."""
    by_isin: dict[str, dict[str, Any]] = {}
    for ml in selected_lists:
        ml_name = str(ml.get("nom") or ml.get("id") or "").strip()
        for f in ml.get("fonds") or []:
            isin = str(f.get("Code ISIN") or f.get("isin") or "").strip().upper()
            nom = str(f.get("Nom") or f.get("Support") or isin).strip()
            typ = str(f.get("Type") or "OPC").strip()
            if not isin:
                continue
            entry = by_isin.get(isin)
            if entry is None:
                by_isin[isin] = {
                    "Code ISIN": isin,
                    "Nom": nom,
                    "Type": typ,
                    "listes": [ml_name] if ml_name else [],
                }
            elif ml_name and ml_name not in entry["listes"]:
                entry["listes"].append(ml_name)
    return sorted(by_isin.values(), key=lambda x: x["Nom"].casefold())


def _format_size(size_bytes: int | float | None) -> str:
    n = int(size_bytes or 0)
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} Mo"
    if n >= 1024:
        return f"{n / 1024:.0f} Ko"
    return f"{n} o"


def _format_ts(iso_ts: str | None) -> str:
    if not iso_ts:
        return "Jamais"
    return str(iso_ts).replace("T", " ")[:16]


def _render_tab_download(all_lists: list[dict[str, Any]]) -> None:
    st.markdown("#### Téléchargement & mise à jour depuis Optimiz-Portfolio")
    st.caption(
        "Télécharge automatiquement les derniers PDF disponibles (Reporting, DIC, Prospectus, TermSheet, SFDR) "
        "et les archive avec leur historique : un nouveau Reporting mensuel est ajouté sans écraser les précédents."
    )

    if not all_lists:
        st.info("Aucune liste de fonds type enregistrée. Créez-en dans **ALLOCATION & FONDS → Listes de fonds types**.")
        return

    list_by_id = {str(ml["id"]): ml for ml in all_lists}
    all_ids = list(list_by_id.keys())

    c_sel, c_all = st.columns([3.2, 1.0], vertical_alignment="bottom")
    with c_all:
        if st.button("Tout sélectionner", use_container_width=True, key="df_sel_all_lists"):
            ss["df_selected_lists"] = all_ids
            st.rerun()
    default_sel = [lid for lid in (ss.get("df_selected_lists") or [all_ids[0]]) if lid in list_by_id] or [all_ids[0]]
    with c_sel:
        selected_ids = st.multiselect(
            "Liste(s) de fonds type(s)",
            options=all_ids,
            default=default_sel,
            format_func=lambda lid: f"{list_by_id[lid]['nom']} ({len(list_by_id[lid].get('fonds') or [])} fonds)",
            key="df_selected_lists",
        )

    if not selected_ids:
        st.warning("Sélectionnez au moins une liste de fonds type.")
        return

    chosen_lists = [list_by_id[lid] for lid in selected_ids]
    funds = _consolidate_funds_from_lists(chosen_lists)

    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Support": f["Nom"],
                    "Code ISIN": f["Code ISIN"],
                    "Type": f["Type"],
                    "Listes": ", ".join(f["listes"]),
                }
                for f in funds
            ]
        ),
        hide_index=True,
        use_container_width=True,
    )

    with st.expander("Filtrer sur un sous-ensemble de fonds (optionnel)", expanded=False):
        isin_options = [f["Code ISIN"] for f in funds]
        isin_labels = {f["Code ISIN"]: f"{f['Nom']} ({f['Code ISIN']})" for f in funds}
        subset_isins = st.multiselect(
            "Limiter le téléchargement aux supports suivants (vide = tous)",
            options=isin_options,
            format_func=lambda c: isin_labels.get(c, c),
            key="df_subset_isins",
        )
    if subset_isins:
        subset_set = set(subset_isins)
        funds_to_sync = [f for f in funds if f["Code ISIN"] in subset_set]
    else:
        funds_to_sync = funds

    st.markdown("**Types de documents à synchroniser**")
    dt_cols = st.columns(len(DOC_TYPES))
    chosen_doc_types: list[str] = []
    for col, (dt_key, dt_label) in zip(dt_cols, DOC_TYPES.items()):
        with col:
            if st.checkbox(
                dt_label,
                value=(dt_key in DEFAULT_SYNC_DOC_TYPES),
                key=f"df_dt_{dt_key}",
            ):
                chosen_doc_types.append(dt_key)

    can_sync = bool(funds_to_sync and chosen_doc_types)
    if st.button(
        f"⬇️ Télécharger & archiver ({len(funds_to_sync)} fonds × {len(chosen_doc_types)} types)",
        type="primary",
        use_container_width=True,
        disabled=not can_sync,
        key="df_sync_btn",
    ):
        creds = load_proxeema_credentials()
        if not creds or not creds.get("username") or not creds.get("password"):
            st.error(
                "Identifiants Proxeema / Quantalys introuvables. "
                "Enregistrez-les d'abord dans **DONNEES → Import données**."
            )
            return

        prog_bar = st.progress(0.0, text="Initialisation…")
        status_box = st.empty()

        def _on_progress(step: int, total: int, message: str) -> None:
            ratio = min(max(step / max(total, 1), 0.0), 1.0)
            prog_bar.progress(ratio, text=message)
            status_box.caption(message)

        try:
            res = sync_fund_documents_from_quantalys(
                username=creds["username"],
                password=creds["password"],
                funds=funds_to_sync,
                doc_types=chosen_doc_types,
                progress_callback=_on_progress,
            )
            prog_bar.progress(1.0, text="Synchronisation terminée.")
            status_box.empty()
            ss["df_last_sync_result"] = res
        except Exception as exc:
            prog_bar.empty()
            status_box.empty()
            st.error(f"Erreur lors de la synchronisation Optimiz-Portfolio : {exc}")
            return

    last_res = ss.get("df_last_sync_result")
    if isinstance(last_res, dict):
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Fonds résolus", f"{last_res['funds_resolved']} / {last_res['funds_total']}")
        m2.metric("Nouveaux archivés", last_res["downloaded_new"])
        m3.metric("Déjà à jour", last_res["unchanged"])
        m4.metric("Indisponibles", last_res["unavailable"])
        m5.metric("Erreurs", last_res["errors_count"])

        if last_res.get("details"):
            st.dataframe(pd.DataFrame(last_res["details"]), hide_index=True, use_container_width=True)
        if last_res.get("errors_count", 0) > 0:
            st.warning("Certains téléchargements ont échoué (voir les lignes « Erreur » ci-dessus).")


def _render_tab_library(all_lists: list[dict[str, Any]]) -> None:
    st.markdown("#### Bibliothèque locale & historique des versions")
    idx_data = load_documents_index(FONDS_DOCUMENTS_INDEX_FILE)
    all_docs = query_archived_documents()

    unique_isins = sorted({str(d.get("isin") or "") for d in all_docs if d.get("isin")})
    nb_reportings = sum(1 for d in all_docs if d.get("doc_type") == "reporting")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Fonds archivés", len(unique_isins))
    k2.metric("Documents archivés", len(all_docs))
    k3.metric("Reportings (historique)", nb_reportings)
    k4.metric("Dernière synchro", _format_ts(idx_data.get("last_sync_at")))
    st.caption(f"Dossier d'archive local : `{REAL_DATA_FONDS_DOCS_DIR}`")

    with st.expander("📤 Importer manuellement un PDF (FCPR / SCPI / reporting externe)", expanded=False):
        cm1, cm2, cm3 = st.columns([1.2, 1.8, 1.0])
        imp_isin = cm1.text_input("Code ISIN", key="df_imp_isin", placeholder="Ex: FR001400K5J1")
        imp_name = cm2.text_input("Nom du support", key="df_imp_name", placeholder="Ex: FCPR Elevation Miriad Vie A")
        imp_type = cm3.selectbox(
            "Type de document",
            options=list(DOC_TYPES.keys()),
            format_func=lambda k: DOC_TYPES[k],
            key="df_imp_type",
        )
        cm4, cm5 = st.columns([1.0, 2.0])
        imp_date = cm4.date_input("Date du document", value=datetime.date.today(), key="df_imp_date")
        imp_list_names = [str(ml["nom"]) for ml in all_lists]
        imp_listes = cm5.multiselect("Associer aux listes types", options=imp_list_names, key="df_imp_listes")
        imp_file = st.file_uploader("Fichier PDF", type=["pdf"], key="df_imp_file")
        if st.button("💾 Archiver ce PDF", disabled=not (imp_file and imp_isin.strip()), key="df_imp_btn"):
            try:
                res_imp = archive_fund_document_bytes(
                    imp_file.getvalue(),
                    isin=imp_isin.strip().upper(),
                    fund_name=imp_name.strip() or imp_isin.strip().upper(),
                    doc_type=imp_type,
                    download_filename=imp_file.name,
                    source="manual_upload",
                    label_source=f"Import manuel ({imp_file.name})",
                    listes=imp_listes,
                    doc_date_override=imp_date.isoformat(),
                )
                if res_imp["status"] == "archived":
                    st.success(f"Document archivé : `{res_imp['entry']['doc_id']}`.")
                else:
                    st.info("Ce fichier exact est déjà archivé pour ce support.")
                st.rerun()
            except Exception as exc:
                st.error(f"Impossible d'archiver ce PDF : {exc}")

    if not all_docs:
        st.info("Aucun document archivé pour le moment. Utilisez l'onglet **Télécharger** ou importez un PDF ci-dessus.")
        return

    # Filtres
    f1, f2, f3 = st.columns([1.4, 1.1, 1.5])
    list_filter_opts = ["all"] + [str(ml["id"]) for ml in all_lists]
    list_label_map = {"all": "Toutes les listes", **{str(ml["id"]): str(ml["nom"]) for ml in all_lists}}
    sel_list_f = f1.selectbox(
        "Filtrer par liste",
        options=list_filter_opts,
        format_func=lambda k: list_label_map.get(k, k),
        key="df_lib_list_f",
    )
    dt_filter_opts = ["all"] + list(DOC_TYPES.keys())
    dt_label_map = {"all": "Tous types", **DOC_TYPES}
    sel_dt_f = f2.selectbox(
        "Filtrer par type",
        options=dt_filter_opts,
        format_func=lambda k: dt_label_map.get(k, k),
        key="df_lib_dt_f",
    )
    search_q = f3.text_input("Rechercher (ISIN ou nom)", key="df_lib_search")

    filtered_docs = query_archived_documents(
        liste_type=None if sel_list_f == "all" else sel_list_f,
        isin=search_q.strip() or None,
        doc_type=None if sel_dt_f == "all" else sel_dt_f,
    )
    if not filtered_docs:
        st.warning("Aucun document ne correspond à ces filtres.")
        return

    # Tableau synthétique par fonds
    by_fund: dict[str, list[dict[str, Any]]] = {}
    for d in filtered_docs:
        by_fund.setdefault(str(d["isin"]), []).append(d)

    summary_rows: list[dict[str, Any]] = []
    for isin_k, items in sorted(by_fund.items(), key=lambda kv: str(kv[1][0].get("fund_name") or "").casefold()):
        rep_items = [x for x in items if x.get("doc_type") == "reporting"]
        dic_items = [x for x in items if x.get("doc_type") == "dic"]
        pro_items = [x for x in items if x.get("doc_type") == "prospectus"]
        ts_items = [x for x in items if x.get("doc_type") == "termsheet"]
        listes_all = sorted({l for x in items for l in (x.get("listes") or [])})
        summary_rows.append(
            {
                "Support": items[0].get("fund_name"),
                "ISIN": isin_k,
                "Reportings": f"{len(rep_items)} (dernier : {rep_items[0]['doc_date']})" if rep_items else "0",
                "DIC": dic_items[0]["doc_date"] if dic_items else "—",
                "Prospectus": pro_items[0]["doc_date"] if pro_items else "—",
                "TermSheet": ts_items[0]["doc_date"] if ts_items else "—",
                "Listes": ", ".join(listes_all),
            }
        )
    st.dataframe(pd.DataFrame(summary_rows), hide_index=True, use_container_width=True)

    st.divider()
    st.markdown("##### Historique détaillé par fonds")
    fund_opts = sorted(by_fund.keys(), key=lambda k: str(by_fund[k][0].get("fund_name") or "").casefold())
    chosen_isin = st.selectbox(
        "Choisir un fonds pour consulter / télécharger ses versions archivées",
        options=fund_opts,
        format_func=lambda k: f"{by_fund[k][0].get('fund_name')} ({k}) — {len(by_fund[k])} doc(s)",
        key="df_lib_fund_sel",
    )

    fund_docs = by_fund[chosen_isin]
    for idx, doc in enumerate(fund_docs):
        dt_lbl = DOC_TYPES.get(str(doc.get("doc_type") or ""), str(doc.get("doc_type") or ""))
        with st.container(border=True):
            c_info, c_dl, c_del = st.columns([3.0, 1.0, 0.7], vertical_alignment="center")
            with c_info:
                badge = "📌 " if idx == 0 or doc.get("doc_type") == "reporting" else ""
                st.markdown(f"**{badge}{dt_lbl} — `{doc.get('doc_date')}`** · `{doc.get('doc_id')}`")
                st.caption(
                    f"Source : `{doc.get('source')}` · {doc.get('pages')} page(s) · "
                    f"{_format_size(doc.get('size_bytes'))} · archivé le {_format_ts(doc.get('downloaded_at'))}"
                )
            with c_dl:
                abs_path: Path = get_archived_document_abs_path(doc)
                if abs_path.is_file():
                    st.download_button(
                        "⬇️ PDF",
                        data=abs_path.read_bytes(),
                        file_name=abs_path.name,
                        mime="application/pdf",
                        key=f"df_dl_{doc['doc_id']}",
                        use_container_width=True,
                    )
                else:
                    st.caption("Fichier absent")
            with c_del:
                if st.button("🗑️", key=f"df_del_{doc['doc_id']}", help="Supprimer cette version archivée"):
                    delete_archived_document(str(doc["doc_id"]))
                    st.rerun()

            with st.expander("Aperçu du texte extrait (lu par agy)", expanded=False):
                try:
                    preview = read_archived_document_text(
                        doc_id=str(doc["doc_id"]),
                        page_start=1,
                        page_end=2,
                        max_chars=5000,
                    )
                    st.text(preview.get("text") or "(Aucun texte extractible — PDF scanné ?)")
                except Exception as exc:
                    st.caption(f"Erreur de lecture : {exc}")


c_head, c_cta = st.columns([3.2, 1.3], vertical_alignment="center")
with c_head:
    st.title("📥 Documents fonds (DIC / Reporting)")
    st.caption(
        "Téléchargez depuis Optimiz-Portfolio les documents réglementaires et commerciaux de vos listes de fonds types "
        "et conservez leur historique local (Reportings, DIC, Prospectus, TermSheets, SFDR)."
    )
with c_cta:
    if st.button("🧠 Analyse IA des fonds (agy) →", use_container_width=True, key="df_go_analyse_ia"):
        st.switch_page("views/analyse_ia_fonds.py")

all_lists = load_model_lists()
tab_dl, tab_lib = st.tabs(
    [
        "⬇️ Télécharger (Optimiz-Portfolio)",
        "📚 Bibliothèque & Historique",
    ]
)

with tab_dl:
    _render_tab_download(all_lists)

with tab_lib:
    _render_tab_library(all_lists)
