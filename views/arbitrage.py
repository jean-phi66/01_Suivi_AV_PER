import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from streamlit import session_state as ss

from config import FONDS_CATALOGUE_FILE
from data_loader import to_numeric_amount
from proxeema_client import (
    fetch_suravenir_arbitrage_context,
    load_proxeema_credentials,
    load_suravenir_credentials,
    search_quantalys_funds,
)
from suravenir_arbitrage_ui import render_suravenir_arbitrage_section

BASE_DIR = Path(__file__).resolve().parents[1]
CATALOGUE_PATH = FONDS_CATALOGUE_FILE

DIVEST_COLUMNS = [
    "Support",
    "Code ISIN",
    "Type",
    "Encours actuel (€)",
    "Poids actuel (%)",
    "Désinvest (%)",
    "Montant désinvesti (€)",
]

REINVEST_COLUMNS = [
    "Support",
    "Code ISIN",
    "Type",
    "Encours actuel (€)",
    "Réinvest (%)",
    "Statut",
]


def _format_eur(val: float) -> str:
    return f"{float(val):,.2f} €".replace(",", " ").replace(".", ",")


def _load_catalogue_funds() -> list[dict]:
    """Charge le catalogue des supports configuré dans `defaults/fonds_catalogue.json`."""
    if not CATALOGUE_PATH.exists():
        return []
    try:
        with CATALOGUE_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            return [
                {
                    "Nom": str(item.get("Nom", "")).strip(),
                    "Code ISIN": str(item.get("Code ISIN", "")).strip().upper(),
                }
                for item in data
                if item.get("Nom") or item.get("Code ISIN")
            ]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _normalize_pct_series(weights: list[float]) -> list[float]:
    """Normalise une liste de poids positifs pour que la somme vaille exactement 100.00."""
    total = sum(weights)
    if total <= 0:
        return [0.0] * len(weights)
    scaled = [round(w / total * 100.0, 2) for w in weights]
    diff = round(100.0 - sum(scaled), 2)
    if diff != 0.0 and scaled:
        idx_max = max(range(len(scaled)), key=lambda i: scaled[i])
        scaled[idx_max] = round(scaled[idx_max] + diff, 2)
    return scaled


def _build_initial_divest_df(df_alloc_contract: pd.DataFrame) -> pd.DataFrame:
    if df_alloc_contract.empty:
        return pd.DataFrame(columns=DIVEST_COLUMNS)

    work = df_alloc_contract.copy()
    work["Encours_num"] = to_numeric_amount(work["Encours en €"]).fillna(0.0)
    work = work[work["Encours_num"] > 0].copy()
    if work.empty:
        work = df_alloc_contract.copy()
        work["Encours_num"] = to_numeric_amount(work["Encours en €"]).fillna(0.0)

    total_enc = float(work["Encours_num"].sum())
    rows = []
    for _, row in work.iterrows():
        enc = float(row.get("Encours_num", 0.0) or 0.0)
        poids = (enc / total_enc * 100.0) if total_enc > 0 else 0.0
        rows.append(
            {
                "Support": str(row.get("Support", "")).strip(),
                "Code ISIN": str(row.get("Code ISIN", "")).strip().upper(),
                "Type": str(row.get("Type", "")).strip(),
                "Encours actuel (€)": round(enc, 2),
                "Poids actuel (%)": round(poids, 2),
                "Désinvest (%)": 0.0,
                "Montant désinvesti (€)": 0.0,
            }
        )
    return pd.DataFrame(rows, columns=DIVEST_COLUMNS).sort_values(
        by="Encours actuel (€)", ascending=False
    ).reset_index(drop=True)


def _build_initial_reinvest_df(df_alloc_contract: pd.DataFrame) -> pd.DataFrame:
    if df_alloc_contract.empty:
        return pd.DataFrame(columns=REINVEST_COLUMNS)

    work = df_alloc_contract.copy()
    work["Encours_num"] = to_numeric_amount(work["Encours en €"]).fillna(0.0)
    work = work[work["Encours_num"] > 0].copy()
    if work.empty:
        return pd.DataFrame(columns=REINVEST_COLUMNS)

    rows = []
    for _, row in work.iterrows():
        enc = float(row.get("Encours_num", 0.0) or 0.0)
        rows.append(
            {
                "Support": str(row.get("Support", "")).strip(),
                "Code ISIN": str(row.get("Code ISIN", "")).strip().upper(),
                "Type": str(row.get("Type", "")).strip(),
                "Encours actuel (€)": round(enc, 2),
                "Réinvest (%)": 0.0,
                "Statut": "Contrat",
            }
        )
    return pd.DataFrame(rows, columns=REINVEST_COLUMNS).sort_values(
        by="Encours actuel (€)", ascending=False
    ).reset_index(drop=True)


def _append_reinvest_support(state_key: str, nom: str, isin: str, typ: str = "OPC") -> tuple[bool, str]:
    df_cur = ss["arb_reinvest_tables"][state_key].copy()
    clean_isin = str(isin or "").strip().upper()
    clean_nom = str(nom or "").strip()
    if not clean_isin and not clean_nom:
        return False, "Veuillez indiquer un nom ou un code ISIN."

    existing_isins = set(df_cur["Code ISIN"].astype(str).str.strip().str.upper())
    existing_names = set(df_cur["Support"].astype(str).str.strip().str.lower())
    if (clean_isin and clean_isin in existing_isins) or (clean_nom and clean_nom.lower() in existing_names):
        return False, f"Le support « {clean_nom or clean_isin} » est déjà présent dans la liste."

    new_row = pd.DataFrame(
        [
            {
                "Support": clean_nom or clean_isin,
                "Code ISIN": clean_isin,
                "Type": str(typ or "OPC").strip(),
                "Encours actuel (€)": 0.0,
                "Réinvest (%)": 0.0,
                "Statut": "Ajouté",
            }
        ]
    )
    ss["arb_reinvest_tables"][state_key] = pd.concat([df_cur, new_row], ignore_index=True)
    return True, f"Support « {clean_nom or clean_isin} » ajouté à la liste de réinvestissement."


st.title("🔀 Arbitrage & préparation sur extranet Suravenir")
st.caption(
    "Sélectionnez les supports à désinvestir et à réinvestir, visualisez l'impact Avant / Après "
    "et préparez l'opération en attente (`MISE_EN_ATTENTE`, non envoyée) sur Oriadys Suravenir."
)

df_contrats = ss.get("df_contrats", pd.DataFrame())
df_allocations = ss.get("df_allocations", pd.DataFrame())

if df_contrats.empty or df_allocations.empty:
    st.warning("Aucune donnée contrats/allocations disponible.")
    st.info("Ouvrez l'onglet Données pour charger les derniers exports Proxeema.")
    if st.button("Ouvrir Données"):
        st.switch_page("views/data_ingestion.py")
    st.stop()

ss.setdefault("arb_divest_tables", {})
ss.setdefault("arb_reinvest_tables", {})
ss.setdefault("arb_search_results", [])

# ---------------------------------------------------------------------------
# 1. Sélection du client et du contrat
# ---------------------------------------------------------------------------
st.subheader("1. Sélection du client et du contrat")

clients_options = sorted(df_contrats["Titulaire(s)"].dropna().astype(str).unique().tolist())
default_client = (
    ss.get("client")
    if ss.get("client") in clients_options
    else (clients_options[0] if clients_options else None)
)
col_cli, col_ctr = st.columns([1, 1.4])

with col_cli:
    selected_client = st.selectbox(
        "Titulaire",
        options=clients_options,
        index=clients_options.index(default_client) if default_client in clients_options else 0,
        key="arb_client_select",
    )

df_contrats_client = df_contrats[df_contrats["Titulaire(s)"].astype(str) == str(selected_client)].copy()
contrats_options = df_contrats_client["N° de contrat"].astype(str).tolist()
default_contrat = (
    ss.get("contrat")
    if ss.get("contrat") in contrats_options
    else (contrats_options[0] if contrats_options else None)
)


def _format_contract_option(num_contrat: str) -> str:
    sub = df_contrats_client[df_contrats_client["N° de contrat"].astype(str) == str(num_contrat)]
    if sub.empty:
        return str(num_contrat)
    row = sub.iloc[0]
    env = str(row.get("Enveloppe", "")).strip()
    part = str(row.get("Partenaire", "")).strip()
    ctr = str(row.get("Contrat", "")).strip()
    val = float(row.get("Valorisation", 0.0) or 0.0)
    return f"{num_contrat} — {ctr or env} ({part}) • {_format_eur(val)}"


with col_ctr:
    selected_contrat_num = st.selectbox(
        "Contrat",
        options=contrats_options,
        index=contrats_options.index(default_contrat) if default_contrat in contrats_options else 0,
        format_func=_format_contract_option,
        key="arb_contrat_select",
    )

df_contrat_row = df_contrats_client[df_contrats_client["N° de contrat"].astype(str) == str(selected_contrat_num)]
if df_contrat_row.empty:
    st.error("Contrat sélectionné introuvable.")
    st.stop()

contract_info = df_contrat_row.iloc[0]
numero_contrat_proxeema = str(
    contract_info.get("Identifiant du contrat") or contract_info.get("N° de contrat") or ""
).strip()
if not numero_contrat_proxeema or numero_contrat_proxeema.lower() == "nan":
    numero_contrat_proxeema = str(selected_contrat_num).strip()

contrat_nom = str(contract_info.get("Contrat") or "").strip()
partenaire_nom = str(contract_info.get("Partenaire") or "").strip()
enveloppe_nom = str(contract_info.get("Enveloppe") or "").strip()
valorisation_export = float(contract_info.get("Valorisation") or 0.0)

ss["client"] = selected_client
ss["contrat"] = selected_contrat_num
ss["df_contrat_selected"] = df_contrat_row
df_alloc_contract = df_allocations[
    df_allocations["Numéro contrat"].astype(str) == str(selected_contrat_num)
].copy()
ss["df_allocations_client"] = df_alloc_contract

contract_key = f"{selected_client}::{selected_contrat_num}"
if contract_key not in ss["arb_divest_tables"]:
    ss["arb_divest_tables"][contract_key] = _build_initial_divest_df(df_alloc_contract)
if contract_key not in ss["arb_reinvest_tables"]:
    ss["arb_reinvest_tables"][contract_key] = _build_initial_reinvest_df(df_alloc_contract)

mc1, mc2, mc3, mc4, mc5 = st.columns(5)
mc1.metric("Enveloppe", enveloppe_nom or "-")
mc2.metric("Partenaire", partenaire_nom or "-")
mc3.metric("Contrat", contrat_nom or "-")
mc4.metric("N° de contrat", numero_contrat_proxeema or "-")
mc5.metric("Valorisation", _format_eur(valorisation_export))

# ---------------------------------------------------------------------------
# 2. Supports à désinvestir
# ---------------------------------------------------------------------------
st.divider()
st.subheader("2. Supports à désinvestir")

c_d1, c_d2, c_d3 = st.columns([1.2, 1.2, 1.6])
if c_d1.button("🔄 Tout à 0 %", use_container_width=True, key=f"arb_div_zero_{contract_key}"):
    df_tmp = ss["arb_divest_tables"][contract_key].copy()
    df_tmp["Désinvest (%)"] = 0.0
    df_tmp["Montant désinvesti (€)"] = 0.0
    ss["arb_divest_tables"][contract_key] = df_tmp
    st.rerun()

if c_d2.button("⚡ Tout désinvestir (100 %)", use_container_width=True, key=f"arb_div_all_{contract_key}"):
    df_tmp = ss["arb_divest_tables"][contract_key].copy()
    df_tmp["Désinvest (%)"] = 100.0
    df_tmp["Montant désinvesti (€)"] = df_tmp["Encours actuel (€)"].round(2)
    ss["arb_divest_tables"][contract_key] = df_tmp
    st.rerun()

if "SURAVENIR" in partenaire_nom.upper():
    if c_d3.button(
        "🔄 Synchroniser soldes arbitrables Suravenir",
        use_container_width=True,
        key=f"arb_div_sync_sura_{contract_key}",
    ):
        sura_creds = load_suravenir_credentials()
        if not sura_creds or not sura_creds.get("username") or not sura_creds.get("password"):
            st.warning("Enregistrez vos identifiants Suravenir dans l'onglet « Import Proxeema » (ou section 4).")
        else:
            with st.spinner("Lecture des soldes arbitrables sur Oriadys Suravenir..."):
                try:
                    ctx_data = fetch_suravenir_arbitrage_context(
                        sura_creds["username"],
                        sura_creds["password"],
                        numero_contrat_proxeema,
                    )
                    ss.setdefault("arb_sura_ctx", {})[contract_key] = ctx_data
                    out_sups = ctx_data.get("output_supports") or []
                    if out_sups:
                        total_arb = sum(float(s.get("montantSoldeArbitrable") or 0.0) for s in out_sups)
                        rows_sync = []
                        for s in out_sups:
                            solde = round(float(s.get("montantSoldeArbitrable") or 0.0), 2)
                            poids = round((solde / total_arb * 100.0), 2) if total_arb > 0 else 0.0
                            rows_sync.append(
                                {
                                    "Support": str(s.get("libelleSupport") or "").strip(),
                                    "Code ISIN": str(s.get("codeISIN") or "").strip().upper(),
                                    "Type": str((s.get("categorieSupport") or {}).get("libelleCategorie") or "").strip(),
                                    "Encours actuel (€)": solde,
                                    "Poids actuel (%)": poids,
                                    "Désinvest (%)": 0.0,
                                    "Montant désinvesti (€)": 0.0,
                                }
                            )
                        ss["arb_divest_tables"][contract_key] = pd.DataFrame(
                            rows_sync, columns=DIVEST_COLUMNS
                        ).sort_values(by="Encours actuel (€)", ascending=False).reset_index(drop=True)
                    st.rerun()
                except Exception as exc:
                    st.error(f"Erreur Suravenir : {exc}")

edited_divest = st.data_editor(
    ss["arb_divest_tables"][contract_key],
    hide_index=True,
    use_container_width=True,
    num_rows="fixed",
    disabled=["Support", "Code ISIN", "Type", "Encours actuel (€)", "Poids actuel (%)", "Montant désinvesti (€)"],
    column_config={
        "Support": st.column_config.TextColumn("Support", width="large"),
        "Code ISIN": st.column_config.TextColumn("Code ISIN", width="small"),
        "Type": st.column_config.TextColumn("Type / Catégorie", width="medium"),
        "Encours actuel (€)": st.column_config.NumberColumn("Encours actuel (€)", format="%.2f €"),
        "Poids actuel (%)": st.column_config.NumberColumn("Poids actuel (%)", format="%.2f %%"),
        "Désinvest (%)": st.column_config.NumberColumn(
            "Désinvest (%)",
            help="Pourcentage de la ligne à désinvestir (0 à 100 %).",
            min_value=0.0,
            max_value=100.0,
            step=5.0,
            format="%.2f %%",
        ),
        "Montant désinvesti (€)": st.column_config.NumberColumn("Montant désinvesti (€)", format="%.2f €"),
    },
    key=f"arb_div_editor_{contract_key}",
)
edited_divest["Désinvest (%)"] = pd.to_numeric(edited_divest["Désinvest (%)"], errors="coerce").fillna(0.0).clip(0.0, 100.0)
edited_divest["Encours actuel (€)"] = pd.to_numeric(edited_divest["Encours actuel (€)"], errors="coerce").fillna(0.0)
edited_divest["Montant désinvesti (€)"] = (
    edited_divest["Encours actuel (€)"] * edited_divest["Désinvest (%)"] / 100.0
).round(2)
ss["arb_divest_tables"][contract_key] = edited_divest.copy()

total_desinvest_eur = float(edited_divest["Montant désinvesti (€)"].sum())
desinvest_payload = [
    {
        "isin": str(r["Code ISIN"]).strip().upper(),
        "nom": str(r["Support"]).strip(),
        "type": str(r["Type"]).strip(),
        "pourcentage": float(r["Désinvest (%)"]),
    }
    for _, r in edited_divest.iterrows()
    if float(r["Désinvest (%)"]) > 0
]

if desinvest_payload:
    st.success(
        f"Montant total estimé à arbitrer : **{_format_eur(total_desinvest_eur)}** "
        f"({len(desinvest_payload)} support(s) désinvesti(s))."
    )
else:
    st.info("Indiquez un pourcentage dans la colonne **Désinvest (%)** pour au moins un support.")

# ---------------------------------------------------------------------------
# 3. Supports à réinvestir
# ---------------------------------------------------------------------------
st.divider()
st.subheader("3. Supports à réinvestir")

with st.expander("➕ Ajouter un nouveau support à la répartition cible", expanded=False):
    tab_cat, tab_port, tab_qsearch, tab_manual = st.tabs(
        ["Catalogue des fonds", "Supports du portefeuille global", "Recherche Quantalys en direct", "Saisie manuelle"]
    )

    with tab_cat:
        cat_items = _load_catalogue_funds()
        if not cat_items:
            st.info("Le catalogue des fonds est vide.")
        else:
            cat_labels = [f"{it['Nom']} ({it['Code ISIN']})" for it in cat_items]
            sel_cat_idx = st.selectbox(
                "Support du catalogue",
                options=list(range(len(cat_items))),
                format_func=lambda i: cat_labels[i],
                key=f"arb_cat_sel_{contract_key}",
            )
            if st.button("Ajouter depuis le catalogue", key=f"arb_add_cat_{contract_key}"):
                chosen = cat_items[sel_cat_idx]
                typ_cat = "Support en euro" if "suravenir" in chosen["Nom"].lower() and chosen["Code ISIN"].startswith("QUA") else "OPC"
                ok, msg = _append_reinvest_support(contract_key, chosen["Nom"], chosen["Code ISIN"], typ=typ_cat)
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_port:
        df_global_funds = (
            df_allocations[["Support", "Code ISIN", "Type"]]
            .dropna(subset=["Support"])
            .drop_duplicates(subset=["Code ISIN", "Support"])
            .sort_values(by="Support")
            .reset_index(drop=True)
        )
        if df_global_funds.empty:
            st.info("Aucun support disponible.")
        else:
            global_labels = [
                f"{r['Support']} ({r['Code ISIN']}) — {r['Type']}"
                for _, r in df_global_funds.iterrows()
            ]
            sel_glob_idx = st.selectbox(
                "Support existant dans vos contrats",
                options=list(range(len(df_global_funds))),
                format_func=lambda i: global_labels[i],
                key=f"arb_glob_sel_{contract_key}",
            )
            if st.button("Ajouter ce support", key=f"arb_add_glob_{contract_key}"):
                chosen_r = df_global_funds.iloc[sel_glob_idx]
                ok, msg = _append_reinvest_support(
                    contract_key,
                    str(chosen_r["Support"]),
                    str(chosen_r["Code ISIN"]),
                    typ=str(chosen_r["Type"]),
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_qsearch:
        c_q1, c_q2 = st.columns([3, 1])
        q_query = c_q1.text_input("Nom du fonds ou code ISIN", key=f"arb_qsearch_input_{contract_key}")
        if c_q2.button("Rechercher", key=f"arb_qsearch_btn_{contract_key}", use_container_width=True):
            creds_p = load_proxeema_credentials()
            if not creds_p or not creds_p.get("username") or not creds_p.get("password"):
                st.error("Identifiants Proxeema / Quantalys requis (enregistrez-les dans « Import Proxeema »).")
            elif not q_query.strip():
                st.warning("Saisissez un nom de fonds ou un code ISIN.")
            else:
                with st.spinner("Recherche sur Quantalys..."):
                    try:
                        ss["arb_search_results"] = search_quantalys_funds(
                            creds_p["username"], creds_p["password"], q_query.strip(), limit=30
                        )
                    except Exception as exc:
                        st.error(f"Erreur recherche Quantalys : {exc}")
                        ss["arb_search_results"] = []

        q_results = ss.get("arb_search_results") or []
        if q_results:
            q_labels = [
                f"{r['nom']} ({r['isin']}) — {r['categorie']} [SRI {r['sri']}]"
                for r in q_results
            ]
            sel_q_idx = st.selectbox(
                "Résultats Quantalys",
                options=list(range(len(q_results))),
                format_func=lambda i: q_labels[i],
                key=f"arb_qres_sel_{contract_key}",
            )
            if st.button("Ajouter le fonds Quantalys sélectionné", key=f"arb_add_qres_{contract_key}"):
                chosen_q = q_results[sel_q_idx]
                ok, msg = _append_reinvest_support(
                    contract_key,
                    chosen_q["nom"],
                    chosen_q["isin"],
                    typ=chosen_q.get("categorie") or "OPC",
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_manual:
        cm1, cm2, cm3 = st.columns([2, 1.2, 1])
        m_nom = cm1.text_input("Nom du support", key=f"arb_man_nom_{contract_key}")
        m_isin = cm2.text_input("Code ISIN", key=f"arb_man_isin_{contract_key}")
        m_typ = cm3.text_input("Type", value="OPC", key=f"arb_man_typ_{contract_key}")
        if st.button("Ajouter manuellement", key=f"arb_add_man_{contract_key}"):
            ok, msg = _append_reinvest_support(contract_key, m_nom, m_isin, typ=m_typ)
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.warning(msg)

br1, br2, br3, br4 = st.columns([1.2, 1.2, 1, 1.4])
if br1.button("⚖️ Prorata restant", use_container_width=True, key=f"arb_btn_prorata_{contract_key}"):
    df_tmp = ss["arb_reinvest_tables"][contract_key].copy()
    mask = df_tmp["Encours actuel (€)"] > 0
    if mask.any():
        df_tmp["Réinvest (%)"] = 0.0
        df_tmp.loc[mask, "Réinvest (%)"] = _normalize_pct_series(df_tmp.loc[mask, "Encours actuel (€)"].tolist())
        ss["arb_reinvest_tables"][contract_key] = df_tmp
        st.rerun()

if br2.button("🟰 Équipondérer", use_container_width=True, key=f"arb_btn_eq_{contract_key}"):
    df_tmp = ss["arb_reinvest_tables"][contract_key].copy()
    act = df_tmp["Réinvest (%)"] > 0
    if not act.any():
        act = pd.Series(True, index=df_tmp.index)
    n_act = int(act.sum())
    if n_act > 0:
        df_tmp["Réinvest (%)"] = 0.0
        df_tmp.loc[act, "Réinvest (%)"] = _normalize_pct_series([1.0] * n_act)
        ss["arb_reinvest_tables"][contract_key] = df_tmp
        st.rerun()

if br3.button("🔄 Tout à 0 %", use_container_width=True, key=f"arb_btn_reinv_zero_{contract_key}"):
    df_tmp = ss["arb_reinvest_tables"][contract_key].copy()
    df_tmp["Réinvest (%)"] = 0.0
    ss["arb_reinvest_tables"][contract_key] = df_tmp
    st.rerun()

if br4.button("↩️ Réinitialiser supports", use_container_width=True, key=f"arb_btn_reinv_reset_{contract_key}"):
    ss["arb_reinvest_tables"][contract_key] = _build_initial_reinvest_df(df_alloc_contract)
    st.rerun()

edited_reinvest = st.data_editor(
    ss["arb_reinvest_tables"][contract_key],
    hide_index=True,
    use_container_width=True,
    num_rows="fixed",
    disabled=["Support", "Code ISIN", "Type", "Encours actuel (€)", "Statut"],
    column_config={
        "Support": st.column_config.TextColumn("Support", width="large"),
        "Code ISIN": st.column_config.TextColumn("Code ISIN", width="small"),
        "Type": st.column_config.TextColumn("Type / Catégorie", width="medium"),
        "Encours actuel (€)": st.column_config.NumberColumn("Encours actuel (€)", format="%.2f €"),
        "Réinvest (%)": st.column_config.NumberColumn(
            "Réinvest (%)",
            help="Pourcentage du montant arbitré investi sur ce support (somme = 100 %).",
            min_value=0.0,
            max_value=100.0,
            step=5.0,
            format="%.2f %%",
        ),
        "Statut": st.column_config.TextColumn("Statut", width="small"),
    },
    key=f"arb_reinv_editor_{contract_key}",
)
edited_reinvest["Réinvest (%)"] = pd.to_numeric(edited_reinvest["Réinvest (%)"], errors="coerce").fillna(0.0).clip(0.0, 100.0)
ss["arb_reinvest_tables"][contract_key] = edited_reinvest.copy()

total_reinvest_pct = float(edited_reinvest["Réinvest (%)"].sum())
reinvest_valid = abs(total_reinvest_pct - 100.0) <= 0.05
reinvest_payload = [
    {
        "isin": str(r["Code ISIN"]).strip().upper(),
        "nom": str(r["Support"]).strip(),
        "type": str(r["Type"]).strip(),
        "pourcentage": float(r["Réinvest (%)"]),
    }
    for _, r in edited_reinvest.iterrows()
    if float(r["Réinvest (%)"]) > 0
]

if reinvest_valid:
    st.success(f"Répartition de réinvestissement valide : **{total_reinvest_pct:.2f} %** ({_format_eur(total_desinvest_eur)}).")
elif total_reinvest_pct == 0:
    st.info("Renseignez les pourcentages dans **Réinvest (%)** pour atteindre **100,00 %**.")
else:
    st.warning(
        f"Total réinvestissement actuel : **{total_reinvest_pct:.2f} %** — "
        f"reste à répartir : **{100.0 - total_reinvest_pct:+.2f} %**."
    )

# Aperçu Avant / Après arbitrage
divest_map = {
    (str(r["Code ISIN"]).strip().upper(), str(r["Support"]).strip()): float(r["Montant désinvesti (€)"])
    for _, r in edited_divest.iterrows()
}
preview_rows: list[dict] = []
seen_keys: set[tuple[str, str]] = set()

for _, r in edited_reinvest.iterrows():
    isin = str(r["Code ISIN"]).strip().upper()
    nom = str(r["Support"]).strip()
    enc_av = float(r["Encours actuel (€)"] or 0.0)
    des_eur = divest_map.get((isin, nom), 0.0)
    add_eur = round(float(r["Réinvest (%)"]) / 100.0 * total_desinvest_eur, 2)
    enc_ap = round(max(0.0, enc_av - des_eur) + add_eur, 2)
    seen_keys.add((isin, nom))
    if enc_av > 0 or add_eur > 0 or des_eur > 0:
        preview_rows.append(
            {
                "Support": nom,
                "Code ISIN": isin,
                "Encours avant (€)": round(enc_av, 2),
                "Désinvesti (€)": round(des_eur, 2),
                "Réinvesti (€)": round(add_eur, 2),
                "Encours après (€)": enc_ap,
            }
        )

for _, r in edited_divest.iterrows():
    isin = str(r["Code ISIN"]).strip().upper()
    nom = str(r["Support"]).strip()
    if (isin, nom) in seen_keys:
        continue
    enc_av = float(r["Encours actuel (€)"] or 0.0)
    des_eur = float(r["Montant désinvesti (€)"] or 0.0)
    if enc_av > 0 or des_eur > 0:
        preview_rows.append(
            {
                "Support": nom,
                "Code ISIN": isin,
                "Encours avant (€)": round(enc_av, 2),
                "Désinvesti (€)": round(des_eur, 2),
                "Réinvesti (€)": 0.0,
                "Encours après (€)": round(max(0.0, enc_av - des_eur), 2),
            }
        )

if preview_rows:
    df_prev = pd.DataFrame(preview_rows)
    tot_av = float(df_prev["Encours avant (€)"].sum())
    tot_ap = float(df_prev["Encours après (€)"].sum())
    df_prev["Poids avant (%)"] = (df_prev["Encours avant (€)"] / tot_av * 100.0).round(2) if tot_av > 0 else 0.0
    df_prev["Poids après (%)"] = (df_prev["Encours après (€)"] / tot_ap * 100.0).round(2) if tot_ap > 0 else 0.0

    with st.expander("👁️ Aperçu Avant / Après arbitrage (simulation locale)", expanded=True):
        st.dataframe(
            df_prev[
                [
                    "Support",
                    "Code ISIN",
                    "Encours avant (€)",
                    "Poids avant (%)",
                    "Désinvesti (€)",
                    "Réinvesti (€)",
                    "Encours après (€)",
                    "Poids après (%)",
                ]
            ],
            hide_index=True,
            use_container_width=True,
            column_config={
                "Encours avant (€)": st.column_config.NumberColumn(format="%.2f €"),
                "Poids avant (%)": st.column_config.NumberColumn(format="%.2f %%"),
                "Désinvesti (€)": st.column_config.NumberColumn(format="%.2f €"),
                "Réinvesti (€)": st.column_config.NumberColumn(format="%.2f €"),
                "Encours après (€)": st.column_config.NumberColumn(format="%.2f €"),
                "Poids après (%)": st.column_config.NumberColumn(format="%.2f %%"),
            },
        )
        fig = go.Figure(
            data=[
                go.Bar(name="Avant (%)", x=df_prev["Support"], y=df_prev["Poids avant (%)"], marker_color="#64748b"),
                go.Bar(name="Après arbitrage (%)", x=df_prev["Support"], y=df_prev["Poids après (%)"], marker_color="#1d4ed8"),
            ]
        )
        fig.update_layout(
            barmode="group",
            title="Comparaison des poids Avant / Après arbitrage (%)",
            yaxis_title="Poids (%)",
            xaxis_tickangle=-25,
            height=380,
            margin=dict(l=20, r=20, t=50, b=80),
        )
        st.plotly_chart(fig, use_container_width=True)

# ---------------------------------------------------------------------------
# 4. Préparation et sauvegarde pour plus tard sur l'extranet Suravenir
# ---------------------------------------------------------------------------
can_submit_sura = bool(desinvest_payload) and bool(reinvest_payload) and reinvest_valid
render_suravenir_arbitrage_section(
    contract_key=contract_key,
    numero_contrat=numero_contrat_proxeema,
    partenaire_nom=partenaire_nom,
    desinvest_payload=desinvest_payload,
    reinvest_payload=reinvest_payload,
    can_submit=can_submit_sura,
    key_prefix="arb",
)
