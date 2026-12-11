import streamlit as st
from streamlit import session_state as ss

import pandas as pd

from config import DEMO_MODE
from data_loader import (
    build_contrats_upd,
    detect_export_outliers,
    filter_dataset_by_holders,
    load_allocations_df,
    load_contract_filter_presets,
    load_contrats_df,
    load_historical_contracts,
    load_suivi_dataset,
    normalize_contract_number,
    save_contract_filter_presets,
    to_numeric_amount,
)

# Afficher le statut du mode démo
if DEMO_MODE:
    st.info("📊 Utilisation des données de démonstration")

import_data_checkbox = st.checkbox("Importer données", value=False)

if import_data_checkbox:
    filename_contrats = st.file_uploader("Données des contrats", type={"csv"})
    filename_allocations = st.file_uploader("Données détaillées", type={"csv"})

    df_contrats, nb_imput_bruts_courant, details_courant = load_contrats_df(filename_contrats)
    df_allocations, df_summary_allocations = load_allocations_df(filename_allocations)
    df_contrats_upd = (
        build_contrats_upd(df_contrats, df_summary_allocations)
        if filename_contrats is not None and filename_allocations is not None
        else pd.DataFrame()
    )
    hist = load_historical_contracts()
    dataset = {
        "df_contrats_raw": df_contrats,
        "df_allocations_raw": df_allocations,
        "df_summary_allocations_raw": df_summary_allocations,
        "df_contrats_upd_raw": df_contrats_upd,
        "df_portfolio": pd.DataFrame(),
        "df_contrat_agg_raw_all": hist["df_contrat_agg"],
        "df_contrat_agg_filtered_all": hist["df_contrat_agg_filtered"],
        "export_exclusion_dates": hist["export_exclusion_dates"],
        "export_exclusion_details": hist["export_exclusion_details"],
        "nb_imput_bruts_courant": nb_imput_bruts_courant,
        "nb_imput_bruts_historique": hist["nb_imput_bruts_historique"],
        "imput_bruts_details": details_courant + hist["imput_bruts_details"],
    }
else:
    dataset = load_suivi_dataset(demo_mode=DEMO_MODE)

df_contrats = dataset["df_contrats_raw"]
df_allocations = dataset["df_allocations_raw"]
df_contrats_upd = dataset["df_contrats_upd_raw"]
df_summary_allocations = dataset["df_summary_allocations_raw"]
df_portfolio = dataset["df_portfolio"]
df_contrat_agg = dataset["df_contrat_agg_raw_all"]
df_contrat_agg_filtered = dataset["df_contrat_agg_filtered_all"]
exports_a_exclure_resume = dataset["export_exclusion_dates"]
exports_a_exclure_details = dataset["export_exclusion_details"]
nb_imput_bruts_courant = dataset["nb_imput_bruts_courant"]
nb_imput_bruts_historique = dataset["nb_imput_bruts_historique"]
imput_bruts_details = dataset["imput_bruts_details"]

if not df_contrats.empty:
    st.dataframe(df_contrats)

if exports_a_exclure_resume:
    st.warning(
        f"⚠️ {len(exports_a_exclure_resume)} export(s) avec données aberrantes exclu(s) dès l'ingestion"
    )
    with st.expander("Voir les exports exclus"):
        for d in exports_a_exclure_resume:
            st.write(f"- **{d['date'].strftime('%d/%m/%Y')}** : {d['raison']}")

nb_imput_total = int(nb_imput_bruts_courant + nb_imput_bruts_historique)
if nb_imput_total > 0:
    st.info(
        f"ℹ️ Versements bruts imputes depuis versements nets: {nb_imput_total} ligne(s) "
        f"(courant: {nb_imput_bruts_courant}, historique: {nb_imput_bruts_historique})."
    )
    if imput_bruts_details:
        df_imput_bruts = pd.concat(imput_bruts_details, ignore_index=True).drop_duplicates()
        with st.expander("Voir les contrats concernes par l'imputation des versements bruts"):
            st.dataframe(df_imput_bruts, hide_index=True)

# Filtre global des titulaires (persistant) pour le reste de l'application
st.subheader("Filtrage global des titulaires")

all_holders = (
    sorted(df_contrats["Titulaire(s)"].astype(str).unique().tolist())
    if not df_contrats.empty and "Titulaire(s)" in df_contrats.columns
    else []
)
if "global_holder_filter_selection" not in ss:
    ss["global_holder_filter_selection"] = all_holders

presets = load_contract_filter_presets()
preset_names = sorted(presets.keys())

col_preset, col_load, col_reset = st.columns([2, 1, 1])
with col_preset:
    selected_preset_name = st.selectbox(
        "Profil de filtre sauvegarde",
        options=["(Aucun)"] + preset_names,
        index=0,
        key="holder_filter_preset_selector",
    )
with col_load:
    load_preset_clicked = st.button("Charger")
with col_reset:
    reset_filter_clicked = st.button("Tout afficher")

if load_preset_clicked and selected_preset_name != "(Aucun)":
    loaded_holders = [h for h in presets.get(selected_preset_name, []) if h in all_holders]
    ss["global_holder_filter_selection"] = loaded_holders

if reset_filter_clicked:
    ss["global_holder_filter_selection"] = all_holders

selected_holders = st.multiselect(
    "Titulaires affiches dans le reste de l'application",
    options=all_holders,
    key="global_holder_filter_selection",
)

save_col, save_name_col, delete_col = st.columns([1, 2, 1])
with save_name_col:
    preset_name_to_save = st.text_input("Nom du profil", key="holder_filter_profile_name")
with save_col:
    save_profile_clicked = st.button("Sauvegarder profil")
with delete_col:
    delete_profile_clicked = st.button("Supprimer profil")

if save_profile_clicked:
    clean_name = preset_name_to_save.strip()
    if not clean_name:
        st.warning("Veuillez saisir un nom de profil.")
    else:
        presets[clean_name] = [str(h) for h in selected_holders]
        save_contract_filter_presets(presets)
        st.success(f"Profil '{clean_name}' sauvegarde.")

if delete_profile_clicked:
    clean_name = preset_name_to_save.strip()
    if not clean_name:
        st.warning("Indiquez le nom du profil a supprimer.")
    elif clean_name not in presets:
        st.warning("Profil introuvable.")
    else:
        presets.pop(clean_name, None)
        save_contract_filter_presets(presets)
        st.success(f"Profil '{clean_name}' supprime.")

effective_holders = [str(h) for h in selected_holders]
if len(effective_holders) == 0 and all_holders:
    st.warning("Aucun titulaire selectionne: le filtre est ignore et tous les titulaires sont affiches.")
    effective_holders = all_holders

filtered = filter_dataset_by_holders(dataset, selected_holders=effective_holders)
effective_contracts = filtered["effective_contracts"]

if "df_contrat_selected" in ss and not ss["df_contrat_selected"].empty:
    contrat_actif = (
        str(ss["df_contrat_selected"]["N° de contrat"].iloc[0])
        if "N° de contrat" in ss["df_contrat_selected"].columns
        else None
    )
    if contrat_actif and contrat_actif not in set(effective_contracts):
        ss["df_contrat_selected"] = pd.DataFrame()
        ss["df_allocations_client"] = pd.DataFrame()
        ss["contrat"] = None
        ss["client"] = None

for key in [
    "df_allocations",
    "df_contrats",
    "df_contrats_upd",
    "df_summary_allocations",
    "df_portfolio",
    "df_contrat_agg",
    "df_contrat_agg_filtered",
    "df_contrat_agg_raw",
    "df_contrats_raw",
    "df_contrats_upd_raw",
    "df_allocations_raw",
    "df_summary_allocations_raw",
]:
    if key not in ss:
        ss[key] = pd.DataFrame()

if "export_exclusion_dates" not in ss:
    ss["export_exclusion_dates"] = []
if "export_exclusion_details" not in ss:
    ss["export_exclusion_details"] = []

ss["df_allocations_raw"] = df_allocations
ss["df_contrats_raw"] = df_contrats
ss["df_contrats_upd_raw"] = df_contrats_upd
ss["df_summary_allocations_raw"] = df_summary_allocations

ss["df_allocations"] = filtered["df_allocations"]
ss["df_contrats"] = filtered["df_contrats"]
ss["df_contrats_upd"] = filtered["df_contrats_upd"]
ss["df_summary_allocations"] = filtered["df_summary_allocations"]
ss["df_portfolio"] = df_portfolio
ss["df_contrat_agg_raw"] = filtered["df_contrat_agg_raw"]
ss["df_contrat_agg"] = filtered["df_contrat_agg"]
ss["df_contrat_agg_filtered"] = filtered["df_contrat_agg_filtered"]
ss["export_exclusion_dates"] = exports_a_exclure_resume
ss["export_exclusion_details"] = exports_a_exclure_details
