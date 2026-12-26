from __future__ import annotations

from datetime import datetime
import io
import os
import sys
import zipfile

import pandas as pd
import streamlit as st
from streamlit import session_state as ss

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.append(ROOT_DIR)

from pptx_report_generator import (
    _deduplicate_archive_path,
    build_contract_pptx_context,
    sanitize_pptx_filename,
)
from report_generator import generate_contract_pdf_from_context
from reporting_helpers import SOURCE_RELEVES_LABEL, load_latest_fund_perf_file
from tri_integration import load_tri_analyses, match_tri_analyses_to_contracts, pdf_dir_signature


@st.cache_resource(show_spinner=False)
def _get_tri_analyses(pdf_signature: tuple = ()):
    return load_tri_analyses()


def _render_fund_dates_and_overlays(df_perfs: pd.DataFrame):
    """Affiche les sélecteurs communs alignés sur le bilan PowerPoint."""
    date_debut = None
    date_fin = None
    if not df_perfs.empty:
        min_date = df_perfs["Date"].min().date()
        max_date = df_perfs["Date"].max().date()
        default_start = (df_perfs["Date"].max() - pd.DateOffset(years=1)).date()
        if default_start < min_date:
            default_start = min_date
        d1, d2 = st.columns(2)
        with d1:
            date_debut = st.date_input(
                "Date de début (évolution des fonds base 100)",
                value=default_start,
                min_value=min_date,
                max_value=max_date,
                key="pdf_batch_funds_start",
            )
        with d2:
            date_fin = st.date_input(
                "Date de fin (évolution des fonds base 100)",
                value=max_date,
                min_value=min_date,
                max_value=max_date,
                key="pdf_batch_funds_end",
            )
        if date_debut >= date_fin:
            st.error("La date de début doit être antérieure à la date de fin.")
            st.stop()
    else:
        st.caption("Aucun fichier de performance quotidienne des fonds (*Top*.csv) trouvé dans 00_Exports/3_Fonds.")

    e1, e2 = st.columns(2)
    with e1:
        show_versements = st.checkbox(
            "Afficher les versements",
            value=True,
            key="pdf_batch_show_versements",
        )
    with e2:
        show_arbitrages = st.checkbox(
            "Afficher les arbitrages",
            value=True,
            key="pdf_batch_show_arbitrages",
        )
    return date_debut, date_fin, show_versements, show_arbitrages


def generate_batch_reports(
    contrats_selectionnes: pd.DataFrame,
    format_fichiers: str,
    inclure_timestamp: bool,
    group_by_client_folder: bool,
    preferred_source: str,
    date_debut,
    date_fin,
    show_versements: bool,
    show_arbitrages: bool,
    df_perfs: pd.DataFrame,
    latest_funds_file: str | None,
) -> None:
    """Génère les bilans PDF alignés sur le PowerPoint pour les contrats sélectionnés."""
    df_contrats = ss["df_contrats"]
    df_allocations = ss["df_allocations"]
    df_contrat_agg = ss.get("df_contrat_agg_filtered", ss.get("df_contrat_agg", pd.DataFrame()))

    _, tri_contracts_map = match_tri_analyses_to_contracts(
        _get_tri_analyses(pdf_dir_signature()),
        df_contrats[["N° de contrat", "Titulaire(s)", "Enveloppe", "Partenaire"]].drop_duplicates().copy(),
    )

    progress_bar = st.progress(0.0)
    status_text = st.empty()

    rapports_generes: list[dict] = []
    errors: list[str] = []
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S") if inclure_timestamp else ""
    total_contrats = len(contrats_selectionnes)
    used_zip_paths: set[str] = set()

    for idx_i, (_, contrat_row) in enumerate(contrats_selectionnes.iterrows(), start=1):
        contrat_num = str(contrat_row["N° de contrat"])
        client_name = str(contrat_row["Titulaire(s)"])
        status_text.text(f"Génération du bilan PDF ({idx_i}/{total_contrats}) : {client_name} — {contrat_num}...")
        try:
            df_contrat_selected = df_contrats[df_contrats["N° de contrat"].astype(str) == contrat_num].copy()
            if "Numéro contrat" in df_allocations.columns:
                df_allocations_client = df_allocations[
                    df_allocations["Numéro contrat"].astype(str) == contrat_num
                ].copy()
            elif "Contrat" in df_allocations.columns:
                df_allocations_client = df_allocations[
                    df_allocations["Contrat"].astype(str) == contrat_num
                ].copy()
            else:
                errors.append(f"{client_name} ({contrat_num}) : colonne de liaison contrat absente.")
                continue

            if df_contrat_selected.empty or df_allocations_client.empty:
                errors.append(f"{client_name} ({contrat_num}) : données manquantes.")
                continue

            ctx = build_contract_pptx_context(
                client_name=client_name,
                contrat_num=contrat_num,
                df_contrats_all=df_contrats,
                df_allocations_all=df_allocations,
                df_contrat_selected=df_contrat_selected,
                df_allocations_client=df_allocations_client,
                df_contrat_agg=df_contrat_agg,
                tri_analysis=tri_contracts_map.get(contrat_num),
                preferred_source=preferred_source,
                date_debut=date_debut,
                date_fin=date_fin,
                show_versements=show_versements,
                show_arbitrages=show_arbitrages,
                auto_extract_tri=False,
                df_perfs=df_perfs,
                latest_funds_file=latest_funds_file,
            )
            pdf_bytes = generate_contract_pdf_from_context(ctx=ctx, df_contrat_sel=df_contrat_selected)

            safe_client = sanitize_pptx_filename(client_name, "client")
            safe_ctr = sanitize_pptx_filename(contrat_num, "contrat")
            suffix = f"_{timestamp}" if timestamp else ""
            base_name = f"{safe_client} - {safe_ctr} - Bilan{suffix}.pdf"
            archive_path = f"{safe_client}/{base_name}" if group_by_client_folder else base_name
            archive_path = _deduplicate_archive_path(archive_path, used_zip_paths)

            rapports_generes.append(
                {
                    "nom_fichier": base_name,
                    "archive_path": archive_path,
                    "data": pdf_bytes,
                    "client": client_name,
                    "contrat": contrat_num,
                }
            )
        except Exception as exc:
            errors.append(f"{client_name} ({contrat_num}) : {exc}")
        finally:
            progress_bar.progress(idx_i / max(total_contrats, 1))

    status_text.text("Génération terminée.")

    zip_bytes = None
    zip_name = None
    if rapports_generes and format_fichiers == "Archive ZIP":
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for r in rapports_generes:
                zf.writestr(r["archive_path"], r["data"])
        zip_bytes = zip_buf.getvalue()
        zip_name = f"Bilans_PDF_{timestamp}.zip" if timestamp else "Bilans_PDF.zip"

    ss["pdf_batch_last_result"] = {
        "format": format_fichiers,
        "reports": rapports_generes,
        "errors": errors,
        "zip_bytes": zip_bytes,
        "zip_name": zip_name,
    }


def _render_last_result() -> None:
    last = ss.get("pdf_batch_last_result")
    if not isinstance(last, dict):
        return
    reports = last.get("reports") or []
    errors = last.get("errors") or []
    if errors:
        with st.expander(f"⚠️ {len(errors)} erreur(s) lors de la génération", expanded=True):
            for err in errors:
                st.error(err)
    if not reports:
        if not errors:
            st.info("Aucun bilan PDF généré.")
        return

    st.success(f"✅ {len(reports)} bilan(s) PDF généré(s) (alignés sur le contenu PowerPoint).")
    if last.get("format") == "Archive ZIP" and last.get("zip_bytes"):
        st.download_button(
            label="📦 Télécharger l'archive ZIP des bilans PDF",
            data=last["zip_bytes"],
            file_name=last.get("zip_name") or "Bilans_PDF.zip",
            mime="application/zip",
            type="primary",
            use_container_width=True,
            key="download_zip_reports",
        )
    else:
        for i, r in enumerate(reports):
            c1, c2 = st.columns([3, 1])
            c1.text(f"📄 {r['client']} — {r['contrat']} ({len(r['data']) / 1024:.0f} Ko)")
            c2.download_button(
                label="⬇️ Télécharger",
                data=r["data"],
                file_name=r["nom_fichier"],
                mime="application/pdf",
                use_container_width=True,
                key=f"download_individual_pdf_{i}",
            )


def main() -> None:
    st.title("🧾 Rapports PDF (Bilan complet)")
    st.caption(
        "Même structure, graphiques, projections, tableaux et indicateurs que le **Bilan PowerPoint** "
        "(page de garde, composition, détail des lignes, évolution VL, projection 2 ans, annexes fonds & flux, waterfalls et 4ème de couverture)."
    )

    if "df_contrats" not in ss or "df_allocations" not in ss:
        st.error("⚠️ Les données ne sont pas chargées. Rendez-vous d'abord sur la page Données.")
        st.stop()

    df_contrats = ss["df_contrats"]
    df_allocations = ss["df_allocations"]
    if df_contrats.empty or df_allocations.empty:
        st.warning("Aucune donnée contrats/allocations disponible.")
        st.stop()

    _, tri_contracts_map = match_tri_analyses_to_contracts(
        _get_tri_analyses(pdf_dir_signature()),
        df_contrats[["N° de contrat", "Titulaire(s)", "Enveloppe", "Partenaire"]].drop_duplicates().copy(),
    )
    df_perfs, latest_funds_file = load_latest_fund_perf_file()

    df_selection = df_contrats[["Titulaire(s)", "N° de contrat", "Enveloppe", "Partenaire", "Valorisation"]].copy()
    if "Enveloppe" in df_selection.columns:
        df_selection["Type"] = df_selection["Enveloppe"].apply(
            lambda x: "PER"
            if "PER" in str(x).upper()
            else ("AV" if any(k in str(x).upper() for k in ["AV", "ASSURANCE", "VIE"]) else "Autre")
        )
    else:
        df_selection["Type"] = "Autre"

    df_selection["Relevé d'opérations"] = df_selection["N° de contrat"].astype(str).apply(
        lambda num: "Oui" if num in tri_contracts_map else "Non"
    )
    df_selection["Valorisation_formatted"] = df_selection["Valorisation"].apply(
        lambda x: f"{float(x or 0.0):,.0f} €".replace(",", " ")
    )
    df_selection["Selection"] = False

    st.subheader("1. Sélection des contrats")
    col1, col2, col3 = st.columns(3)
    with col1:
        titulaires_sel = st.multiselect(
            "Filtrer par titulaire(s)",
            options=sorted(df_selection["Titulaire(s)"].dropna().astype(str).unique()),
            key="filtre_titulaires",
        )
    with col2:
        types_sel = st.multiselect(
            "Filtrer par type",
            options=sorted(df_selection["Type"].dropna().astype(str).unique()),
            key="filtre_types",
        )
    with col3:
        partenaires_sel = st.multiselect(
            "Filtrer par partenaire",
            options=sorted(df_selection["Partenaire"].dropna().astype(str).unique()),
            key="filtre_partenaires",
        )

    df_filtre = df_selection.copy()
    if titulaires_sel:
        df_filtre = df_filtre[df_filtre["Titulaire(s)"].astype(str).isin(titulaires_sel)]
    if types_sel:
        df_filtre = df_filtre[df_filtre["Type"].astype(str).isin(types_sel)]
    if partenaires_sel:
        df_filtre = df_filtre[df_filtre["Partenaire"].astype(str).isin(partenaires_sel)]

    if "selections_batch" not in ss:
        ss["selections_batch"] = {}

    b1, b2, b3, b4 = st.columns(4)
    if b1.button("Tout sélectionner", use_container_width=True, key="select_all"):
        for cid in df_filtre["N° de contrat"]:
            ss["selections_batch"][cid] = True
        st.rerun()
    if b2.button("Tout désélectionner", use_container_width=True, key="deselect_all"):
        for cid in df_filtre["N° de contrat"]:
            ss["selections_batch"][cid] = False
        st.rerun()
    if b3.button("Inverser la sélection", use_container_width=True, key="invert_selection"):
        for cid in df_filtre["N° de contrat"]:
            ss["selections_batch"][cid] = not bool(ss["selections_batch"].get(cid, False))
        st.rerun()
    if b4.button("Réinitialiser", use_container_width=True, key="reset_selections"):
        ss["selections_batch"] = {}
        st.rerun()

    df_filtre["Selection"] = df_filtre["N° de contrat"].apply(lambda cid: bool(ss["selections_batch"].get(cid, False)))

    edited_df = st.data_editor(
        df_filtre[["Selection", "Titulaire(s)", "N° de contrat", "Type", "Partenaire", "Relevé d'opérations", "Valorisation_formatted"]],
        column_config={
            "Selection": st.column_config.CheckboxColumn("Sélectionner", default=False),
            "Valorisation_formatted": st.column_config.TextColumn("Valorisation"),
        },
        disabled=["Titulaire(s)", "N° de contrat", "Type", "Partenaire", "Relevé d'opérations", "Valorisation_formatted"],
        hide_index=True,
        use_container_width=True,
        key="contrats_selector",
    )

    for _, r in edited_df.iterrows():
        ss["selections_batch"][r["N° de contrat"]] = bool(r["Selection"])

    contrats_selectionnes = edited_df[edited_df["Selection"]].copy()
    if not contrats_selectionnes.empty:
        n_sel = len(contrats_selectionnes)
        n_per = int((contrats_selectionnes["Type"] == "PER").sum())
        n_av = n_sel - n_per
        n_rel = int((contrats_selectionnes["Relevé d'opérations"] == "Oui").sum())
        with st.container(border=True):
            c1, c2, c3 = st.columns(3)
            c1.caption("Contrats sélectionnés")
            c1.markdown(f"**{n_sel}**")
            c2.caption("PER / Assurance-vie")
            c2.markdown(f"**{n_per} / {n_av}**")
            c3.caption("Relevés d'opérations appariés")
            c3.markdown(f"**{n_rel} / {n_sel}**")

        st.subheader("2. Options du bilan PDF")
        preferred_source = st.radio(
            "Source des versements",
            options=[SOURCE_RELEVES_LABEL, "CSV contrats"],
            index=0,
            horizontal=True,
            help="Si le relevé d'opérations n'est pas disponible pour un contrat, le rapport repasse automatiquement sur les valeurs CSV.",
        )
        date_debut, date_fin, show_versements, show_arbitrages = _render_fund_dates_and_overlays(df_perfs)

        co1, co2, co3 = st.columns([1.1, 1.0, 1.1])
        with co1:
            format_fichiers = st.radio(
                "Format de sortie",
                options=["Archive ZIP", "Fichiers séparés"],
                horizontal=True,
            )
        with co2:
            inclure_timestamp = st.checkbox("Ajouter un timestamp", value=True)
        with co3:
            group_by_client_folder = st.checkbox(
                "Dossier par client (ZIP)",
                value=False,
                disabled=(format_fichiers != "Archive ZIP"),
            )

        if st.button("🚀 Générer les bilans PDF", type="primary", use_container_width=True, key="generate_reports"):
            generate_batch_reports(
                contrats_selectionnes=contrats_selectionnes,
                format_fichiers=format_fichiers,
                inclure_timestamp=inclure_timestamp,
                group_by_client_folder=group_by_client_folder,
                preferred_source=preferred_source,
                date_debut=date_debut,
                date_fin=date_fin,
                show_versements=show_versements,
                show_arbitrages=show_arbitrages,
                df_perfs=df_perfs,
                latest_funds_file=latest_funds_file,
            )
    else:
        st.info("Sélectionnez au moins un contrat pour générer des bilans PDF.")

    _render_last_result()


if __name__ == "__main__":
    main()
elif hasattr(st, "runtime") and st.runtime.exists():
    main()
