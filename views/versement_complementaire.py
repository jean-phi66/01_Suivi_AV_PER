import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from streamlit import session_state as ss

from config import BASE_EXPORTS_PATH
from data_loader import to_numeric_amount
from proxeema_client import (
    fetch_suravenir_ve_context,
    import_quantalys_contract_allocation,
    load_proxeema_credentials,
    load_suravenir_credentials,
    prepare_and_save_suravenir_versement_draft,
    project_versement_complementaire_annexe,
    search_quantalys_funds,
)

BASE_DIR = Path(__file__).resolve().parents[1]
CATALOGUE_PATH = BASE_DIR / "defaults" / "fonds_catalogue.json"
ANNEXES_EXPORT_DIR = Path(BASE_EXPORTS_PATH) / "05_Annexes_Fiche_Conseil"

TABLE_COLUMNS = [
    "Support",
    "Code ISIN",
    "Type",
    "Encours actuel (€)",
    "Poids actuel (%)",
    "Versement (%)",
    "Statut",
]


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


def _format_eur(val: float) -> str:
    return f"{val:,.2f} €".replace(",", " ").replace(".", ",")


def _build_initial_contract_df(df_alloc_contract: pd.DataFrame) -> pd.DataFrame:
    """Construit le tableau initial des supports du contrat depuis les allocations Proxeema."""
    if df_alloc_contract.empty:
        return pd.DataFrame(columns=TABLE_COLUMNS)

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
                "Versement (%)": 0.0,
                "Statut": "Contrat",
            }
        )
    df_out = pd.DataFrame(rows, columns=TABLE_COLUMNS)
    return df_out.sort_values(by="Encours actuel (€)", ascending=False).reset_index(drop=True)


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


def _append_support_to_state(state_key: str, nom: str, isin: str, typ: str = "OPC") -> tuple[bool, str]:
    """Ajoute un nouveau support (ou signale s'il existe déjà) dans le tableau de session."""
    df_cur = ss["vc_tables"][state_key].copy()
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
                "Poids actuel (%)": 0.0,
                "Versement (%)": 0.0,
                "Statut": "Ajouté",
            }
        ]
    )
    ss["vc_tables"][state_key] = pd.concat([df_cur, new_row], ignore_index=True)
    return True, f"Support « {clean_nom or clean_isin} » ajouté à la liste."


def _get_effective_credentials(manual_user: str, manual_pass: str) -> tuple[str, str]:
    creds = load_proxeema_credentials()
    if creds and creds.get("username") and creds.get("password"):
        return creds["username"], creds["password"]
    return manual_user.strip(), manual_pass


def _get_effective_suravenir_credentials(manual_user: str, manual_pass: str) -> tuple[str, str]:
    creds = load_suravenir_credentials()
    if creds and creds.get("username") and creds.get("password"):
        return creds["username"], creds["password"]
    return manual_user.strip(), manual_pass


def _build_repartition_payload(df_table: pd.DataFrame) -> list[dict]:
    return [
        {
            "isin": str(r["Code ISIN"]).strip().upper(),
            "nom": str(r["Support"]).strip(),
            "type": str(r["Type"]).strip(),
            "pourcentage": float(r["Versement (%)"]),
        }
        for _, r in df_table.iterrows()
        if float(r["Versement (%)"]) > 0
    ]


DEFAULT_SURAVENIR_MOTIFS = [
    {"codeMotifVersement": "22", "libelleMotifVersement": "Epargne déjà constituée"},
    {"codeMotifVersement": "12", "libelleMotifVersement": "Héritage/Donation"},
    {"codeMotifVersement": "13", "libelleMotifVersement": "Vente d'actifs immobiliers"},
    {"codeMotifVersement": "19", "libelleMotifVersement": "Capitaux activité pro."},
    {"codeMotifVersement": "21", "libelleMotifVersement": "Cession de bien"},
    {"codeMotifVersement": "23", "libelleMotifVersement": "Gains aux jeux"},
    {"codeMotifVersement": "24", "libelleMotifVersement": "Indemnisation/Dommages intérêts"},
]

DEFAULT_SURAVENIR_PER_REGIMES = [
    {"codeRegimeFiscal": "1", "libelleRegimeFiscal": "Article 163 quatervicies du CGI"},
    {"codeRegimeFiscal": "2", "libelleRegimeFiscal": "Article 154 bis du CGI (TNS non Agricoles)"},
    {"codeRegimeFiscal": "3", "libelleRegimeFiscal": "Article 154 bis-O A du CGI (TNS Agricoles)"},
]


st.title("💶 Projection d'un versement complémentaire (Optimiz-Portfolio)")
st.caption(
    "Importe l'allocation du contrat sur Quantalys Optimiz-Portfolio, projette le versement "
    "complémentaire (montant brut, frais et répartition) et génère l'Annexe à la fiche conseil en PDF."
)

df_contrats = ss.get("df_contrats", pd.DataFrame())
df_allocations = ss.get("df_allocations", pd.DataFrame())

if df_contrats.empty or df_allocations.empty:
    st.warning("Aucune donnée contrats/allocations disponible.")
    st.info("Ouvrez l'onglet Données pour charger les derniers exports Proxeema.")
    if st.button("Ouvrir Données"):
        st.switch_page("views/data_ingestion.py")
    st.stop()

ss.setdefault("vc_tables", {})
ss.setdefault("vc_quantalys_sync", {})
ss.setdefault("vc_search_results", [])
ss.setdefault("vc_last_result", None)
ss.setdefault("vc_suravenir_ctx", {})
ss.setdefault("vc_suravenir_last_result", None)
ss.setdefault("vc_suravenir_last_error_debug", None)

# ---------------------------------------------------------------------------
# 1. Sélection du titulaire et du contrat
# ---------------------------------------------------------------------------
st.subheader("1. Sélection du client et du contrat")

clients_options = sorted(df_contrats["Titulaire(s)"].dropna().astype(str).unique().tolist())
default_client = ss.get("client") if ss.get("client") in clients_options else (clients_options[0] if clients_options else None)
col_cli, col_ctr = st.columns([1, 1.4])

with col_cli:
    selected_client = st.selectbox(
        "Titulaire",
        options=clients_options,
        index=clients_options.index(default_client) if default_client in clients_options else 0,
        key="vc_client_select",
    )

df_contrats_client = df_contrats[df_contrats["Titulaire(s)"].astype(str) == str(selected_client)].copy()
contrats_options = df_contrats_client["N° de contrat"].astype(str).tolist()
default_contrat = ss.get("contrat") if ss.get("contrat") in contrats_options else (contrats_options[0] if contrats_options else None)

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
        key="vc_contrat_select",
    )

df_contrat_row = df_contrats_client[df_contrats_client["N° de contrat"].astype(str) == str(selected_contrat_num)]
if df_contrat_row.empty:
    st.error("Contrat sélectionné introuvable.")
    st.stop()

contract_info = df_contrat_row.iloc[0]
# L'import Optimiz-Portfolio exige le numéro complet (ex: "9E 269197960" pour Suravenir)
numero_contrat_proxeema = str(
    contract_info.get("Identifiant du contrat") or contract_info.get("N° de contrat") or ""
).strip()
if not numero_contrat_proxeema or numero_contrat_proxeema.lower() == "nan":
    numero_contrat_proxeema = str(selected_contrat_num).strip()

contrat_nom = str(contract_info.get("Contrat") or "").strip()
partenaire_nom = str(contract_info.get("Partenaire") or "").strip()
enveloppe_nom = str(contract_info.get("Enveloppe") or "").strip()
valorisation_export = float(contract_info.get("Valorisation") or 0.0)

# Mettre à jour la sélection globale sans casser le reste de l'app
ss["client"] = selected_client
ss["contrat"] = selected_contrat_num
ss["df_contrat_selected"] = df_contrat_row
df_alloc_contract = df_allocations[
    df_allocations["Numéro contrat"].astype(str) == str(selected_contrat_num)
].copy()
ss["df_allocations_client"] = df_alloc_contract

contract_key = f"{selected_client}::{selected_contrat_num}"
if contract_key not in ss["vc_tables"]:
    ss["vc_tables"][contract_key] = _build_initial_contract_df(df_alloc_contract)

sync_info = ss["vc_quantalys_sync"].get(contract_key)

# Bandeau infos contrat + synchro Optimiz-Portfolio optionnelle
col_info, col_sync = st.columns([2.2, 1])
with col_info:
    st.info(
        f"**{contrat_nom or enveloppe_nom}** • Partenaire : **{partenaire_nom}** • "
        f"N° Proxeema : `{numero_contrat_proxeema}` • Valorisation export : **{_format_eur(valorisation_export)}**"
    )

creds_saved = load_proxeema_credentials()
manual_username = ""
manual_password = ""
if not creds_saved:
    with st.expander("🔐 Identifiants Proxeema / Quantalys (non enregistrés dans le coffre)", expanded=True):
        c_u, c_p = st.columns(2)
        manual_username = c_u.text_input("Identifiant Proxeema", key="vc_manual_user")
        manual_password = c_p.text_input("Mot de passe Proxeema", type="password", key="vc_manual_pass")

with col_sync:
    sync_clicked = st.button(
        "🔄 Lire l'allocation depuis Optimiz-Portfolio",
        use_container_width=True,
        help="Remonte le contrat sur Quantalys Optimiz-Portfolio pour récupérer ses supports exacts, leur statut (Ouvert/Fermé) et filtrer les recherches.",
    )

if sync_clicked:
    u_cred, p_cred = _get_effective_credentials(manual_username, manual_password)
    if not u_cred or not p_cred:
        st.error("Veuillez d'abord renseigner ou enregistrer vos identifiants Proxeema / Quantalys.")
    else:
        with st.spinner("Connexion à Quantalys Optimiz-Portfolio et remontée du contrat..."):
            try:
                sync_data = import_quantalys_contract_allocation(
                    u_cred,
                    p_cred,
                    numero_contrat_proxeema,
                )
                ss["vc_quantalys_sync"][contract_key] = sync_data
                sync_info = sync_data
                q_rows = sync_data.get("lignes") or []
                if q_rows:
                    new_df = pd.DataFrame(
                        [
                            {
                                "Support": r["nom"],
                                "Code ISIN": r["isin"],
                                "Type": r["categorie"] or ("Support en euro" if r["type_produit"] == "FONDS_EURO" else "OPC"),
                                "Encours actuel (€)": round(float(r["montant_actuel"]), 2),
                                "Poids actuel (%)": round(float(r["poids_actuel"]), 2),
                                "Versement (%)": 0.0,
                                "Statut": "Fermé" if r["fonds_ferme"] else "Contrat",
                            }
                            for r in q_rows
                        ],
                        columns=TABLE_COLUMNS,
                    ).sort_values(by="Encours actuel (€)", ascending=False).reset_index(drop=True)
                    ss["vc_tables"][contract_key] = new_df
                st.success(
                    f"Allocation synchronisée depuis Optimiz-Portfolio ({len(q_rows)} supports, "
                    f"valorisation {_format_eur(sync_data.get('contract_valuation', 0.0))})."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Erreur lors de la synchronisation Optimiz-Portfolio : {exc}")

if sync_info:
    st.caption(
        f"Bassin Quantalys identifié : ID `{sync_info.get('id_contrat')}` • "
        f"Portefeuille origine `{sync_info.get('id_port_origin')}`"
    )

# ---------------------------------------------------------------------------
# 2. Paramètres de l'opération de versement complémentaire
# ---------------------------------------------------------------------------
st.divider()
st.subheader("2. Paramètres du versement complémentaire")

c_montant, c_frais, c_tit, c_cotit = st.columns([1, 0.9, 1.2, 1.1])
with c_montant:
    montant_brut = st.number_input(
        "Versement brut (€)",
        min_value=0.0,
        value=10000.0,
        step=500.0,
        format="%.2f",
        key=f"vc_montant_{contract_key}",
    )
with c_frais:
    taux_frais = st.number_input(
        "Taux de frais d'entrée (%)",
        min_value=0.0,
        max_value=10.0,
        value=0.0,
        step=0.10,
        format="%.2f",
        key=f"vc_frais_{contract_key}",
    )
with c_tit:
    titulaire_annexe = st.text_input(
        "Titulaire (Annexe)",
        value=str(selected_client),
        key=f"vc_titulaire_{contract_key}",
    )
with c_cotit:
    cotitulaire_annexe = st.text_input(
        "Co-titulaire (optionnel)",
        value="",
        key=f"vc_cotitulaire_{contract_key}",
    )

df_current_alloc = ss["vc_tables"][contract_key].copy()
encours_actuel_total = float(df_current_alloc["Encours actuel (€)"].sum()) if not df_current_alloc.empty else valorisation_export
if encours_actuel_total <= 0:
    encours_actuel_total = valorisation_export

montant_net = round(float(montant_brut) * (1.0 - float(taux_frais) / 100.0), 2)
montant_frais = round(float(montant_brut) - montant_net, 2)
nouvel_encours_proj = round(encours_actuel_total + montant_net, 2)

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Encours actuel", _format_eur(encours_actuel_total))
m2.metric("Versement brut", _format_eur(montant_brut))
m3.metric(f"Droits d'entrée ({taux_frais:.2f} %)", _format_eur(montant_frais))
m4.metric("Versement net investi", _format_eur(montant_net))
m5.metric("Encours après opération", _format_eur(nouvel_encours_proj))

# ---------------------------------------------------------------------------
# 3. Choix et pondération des supports du versement
# ---------------------------------------------------------------------------
st.divider()
st.subheader("3. Répartition du versement sur les supports")

with st.expander("➕ Ajouter un nouveau support à l'allocation du versement", expanded=False):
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
                key=f"vc_cat_sel_{contract_key}",
            )
            if st.button("Ajouter depuis le catalogue", key=f"vc_add_cat_{contract_key}"):
                chosen = cat_items[sel_cat_idx]
                typ_cat = "Support en euro" if "suravenir" in chosen["Nom"].lower() and chosen["Code ISIN"].startswith("QUA") else "OPC"
                ok, msg = _append_support_to_state(contract_key, chosen["Nom"], chosen["Code ISIN"], typ=typ_cat)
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
                key=f"vc_glob_sel_{contract_key}",
            )
            if st.button("Ajouter ce support", key=f"vc_add_glob_{contract_key}"):
                chosen_r = df_global_funds.iloc[sel_glob_idx]
                ok, msg = _append_support_to_state(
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
        id_bassin = int(sync_info.get("id_contrat")) if sync_info and sync_info.get("id_contrat") else None
        if id_bassin:
            st.caption(f"Recherche filtrée sur le bassin du contrat Quantalys (ID `{id_bassin}`).")
        else:
            st.caption("Recherche globale Quantalys (cliquez d'abord sur « Lire l'allocation depuis Optimiz-Portfolio » pour filtrer sur le contrat).")
        c_q1, c_q2 = st.columns([3, 1])
        q_query = c_q1.text_input("Nom du fonds ou code ISIN", key=f"vc_qsearch_input_{contract_key}")
        if c_q2.button("Rechercher", key=f"vc_qsearch_btn_{contract_key}", use_container_width=True):
            u_cred, p_cred = _get_effective_credentials(manual_username, manual_password)
            if not u_cred or not p_cred:
                st.error("Identifiants Proxeema / Quantalys requis pour la recherche en direct.")
            elif not q_query.strip():
                st.warning("Saisissez un nom de fonds ou un code ISIN.")
            else:
                with st.spinner("Recherche sur Quantalys..."):
                    try:
                        ss["vc_search_results"] = search_quantalys_funds(
                            u_cred, p_cred, q_query.strip(), id_contrat=id_bassin, limit=30
                        )
                    except Exception as exc:
                        st.error(f"Erreur recherche Quantalys : {exc}")
                        ss["vc_search_results"] = []

        q_results = ss.get("vc_search_results") or []
        if q_results:
            q_labels = [
                f"{r['nom']} ({r['isin']}) — {r['categorie']} [SRI {r['sri']}]"
                for r in q_results
            ]
            sel_q_idx = st.selectbox(
                "Résultats Quantalys",
                options=list(range(len(q_results))),
                format_func=lambda i: q_labels[i],
                key=f"vc_qres_sel_{contract_key}",
            )
            if st.button("Ajouter le fonds Quantalys sélectionné", key=f"vc_add_qres_{contract_key}"):
                chosen_q = q_results[sel_q_idx]
                ok, msg = _append_support_to_state(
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
        m_nom = cm1.text_input("Nom du support", key=f"vc_man_nom_{contract_key}")
        m_isin = cm2.text_input("Code ISIN / Quantalys", key=f"vc_man_isin_{contract_key}")
        m_typ = cm3.text_input("Type", value="OPC", key=f"vc_man_typ_{contract_key}")
        if st.button("Ajouter manuellement", key=f"vc_add_man_{contract_key}"):
            ok, msg = _append_support_to_state(contract_key, m_nom, m_isin, typ=m_typ)
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.warning(msg)

# Boutons rapides d'aide à la ventilation
b1, b2, b3, b4 = st.columns([1.2, 1.2, 1, 1.4])
if b1.button("⚖️ Prorata du contrat", use_container_width=True, key=f"vc_btn_prorata_{contract_key}"):
    df_tmp = ss["vc_tables"][contract_key].copy()
    eligible_mask = (df_tmp["Statut"] != "Fermé") & (df_tmp["Encours actuel (€)"] > 0)
    if eligible_mask.any():
        weights = df_tmp.loc[eligible_mask, "Encours actuel (€)"].tolist()
        df_tmp["Versement (%)"] = 0.0
        df_tmp.loc[eligible_mask, "Versement (%)"] = _normalize_pct_series(weights)
        ss["vc_tables"][contract_key] = df_tmp
        st.rerun()
    else:
        st.warning("Aucun support ouvert avec un encours positif pour calculer le prorata.")

if b2.button("🟰 Équipondérer", use_container_width=True, key=f"vc_btn_eq_{contract_key}"):
    df_tmp = ss["vc_tables"][contract_key].copy()
    active_mask = (df_tmp["Statut"] != "Fermé") & (df_tmp["Versement (%)"] > 0)
    if not active_mask.any():
        active_mask = df_tmp["Statut"] != "Fermé"
    n_act = int(active_mask.sum())
    if n_act > 0:
        df_tmp["Versement (%)"] = 0.0
        df_tmp.loc[active_mask, "Versement (%)"] = _normalize_pct_series([1.0] * n_act)
        ss["vc_tables"][contract_key] = df_tmp
        st.rerun()

if b3.button("🔄 Tout à 0 %", use_container_width=True, key=f"vc_btn_zero_{contract_key}"):
    df_tmp = ss["vc_tables"][contract_key].copy()
    df_tmp["Versement (%)"] = 0.0
    ss["vc_tables"][contract_key] = df_tmp
    st.rerun()

if b4.button("↩️ Réinitialiser supports", use_container_width=True, key=f"vc_btn_reset_{contract_key}"):
    ss["vc_tables"][contract_key] = _build_initial_contract_df(df_alloc_contract)
    st.rerun()

# Tableau éditable des pourcentages
edited_df = st.data_editor(
    ss["vc_tables"][contract_key],
    hide_index=True,
    use_container_width=True,
    num_rows="fixed",
    disabled=[
        "Support",
        "Code ISIN",
        "Type",
        "Encours actuel (€)",
        "Poids actuel (%)",
        "Statut",
    ],
    column_config={
        "Support": st.column_config.TextColumn("Support", width="large"),
        "Code ISIN": st.column_config.TextColumn("Code ISIN", width="small"),
        "Type": st.column_config.TextColumn("Type / Catégorie", width="medium"),
        "Encours actuel (€)": st.column_config.NumberColumn("Encours actuel (€)", format="%.2f €"),
        "Poids actuel (%)": st.column_config.NumberColumn("Poids actuel (%)", format="%.2f %%"),
        "Versement (%)": st.column_config.NumberColumn(
            "Versement (%)",
            help="Pourcentage du versement net investi sur ce support (la somme doit valoir 100 %).",
            min_value=0.0,
            max_value=100.0,
            step=1.0,
            format="%.2f %%",
        ),
        "Statut": st.column_config.TextColumn("Statut", width="small"),
    },
    key=f"vc_editor_{contract_key}",
)
ss["vc_tables"][contract_key] = edited_df.copy()

# Possibilité de retirer des supports ajoutés manuellement (encours 0 €)
added_rows = edited_df[edited_df["Statut"] == "Ajouté"]
if not added_rows.empty:
    c_rem1, c_rem2 = st.columns([3, 1])
    rem_labels = [f"{r['Support']} ({r['Code ISIN']})" for _, r in added_rows.iterrows()]
    to_remove = c_rem1.multiselect(
        "Retirer un support ajouté",
        options=rem_labels,
        key=f"vc_rem_sel_{contract_key}",
    )
    if c_rem2.button("🗑️ Retirer", key=f"vc_rem_btn_{contract_key}", use_container_width=True) and to_remove:
        keep_mask = ~edited_df.apply(
            lambda r: (r["Statut"] == "Ajouté") and (f"{r['Support']} ({r['Code ISIN']})" in to_remove),
            axis=1,
        )
        ss["vc_tables"][contract_key] = edited_df[keep_mask].reset_index(drop=True)
        st.rerun()

# Validation temps réel de la somme des pourcentages
edited_df["Versement (%)"] = pd.to_numeric(edited_df["Versement (%)"], errors="coerce").fillna(0.0)
total_pct = float(edited_df["Versement (%)"].sum())
reste_pct = round(100.0 - total_pct, 2)
pct_valid = abs(total_pct - 100.0) <= 0.05

closed_selected = edited_df[(edited_df["Statut"] == "Fermé") & (edited_df["Versement (%)"] > 0)]
if not closed_selected.empty:
    closed_names = ", ".join(closed_selected["Support"].astype(str).tolist())
    st.error(f"Attention : support(s) fermé(s) sélectionné(s) pour le versement : {closed_names}")

if pct_valid:
    st.success(f"Répartition valide : total investi = **{total_pct:.2f} %** ({_format_eur(montant_net)})")
elif total_pct == 0:
    st.info("Renseignez les pourcentages de versement dans la colonne **Versement (%)** pour atteindre **100,00 %**.")
else:
    st.warning(
        f"Total actuel : **{total_pct:.2f} %** — reste à répartir : **{reste_pct:+.2f} %** "
        "(la somme doit être égale à 100 %)."
    )

# Aperçu local Avant / Après
preview_df = edited_df.copy()
preview_df["Versement net (€)"] = (preview_df["Versement (%)"] / 100.0 * montant_net).round(2)
preview_df["Encours après (€)"] = (preview_df["Encours actuel (€)"] + preview_df["Versement net (€)"]).round(2)
total_after = float(preview_df["Encours après (€)"].sum())
preview_df["Poids après (%)"] = (
    (preview_df["Encours après (€)"] / total_after * 100.0).round(2) if total_after > 0 else 0.0
)

with st.expander("👁️ Aperçu Avant / Après versement (simulation locale)", expanded=True):
    st.dataframe(
        preview_df[
            [
                "Support",
                "Code ISIN",
                "Encours actuel (€)",
                "Poids actuel (%)",
                "Versement (%)",
                "Versement net (€)",
                "Encours après (€)",
                "Poids après (%)",
            ]
        ],
        hide_index=True,
        use_container_width=True,
        column_config={
            "Encours actuel (€)": st.column_config.NumberColumn(format="%.2f €"),
            "Poids actuel (%)": st.column_config.NumberColumn(format="%.2f %%"),
            "Versement (%)": st.column_config.NumberColumn(format="%.2f %%"),
            "Versement net (€)": st.column_config.NumberColumn(format="%.2f €"),
            "Encours après (€)": st.column_config.NumberColumn(format="%.2f €"),
            "Poids après (%)": st.column_config.NumberColumn(format="%.2f %%"),
        },
    )
    chart_df = preview_df[(preview_df["Encours actuel (€)"] > 0) | (preview_df["Versement net (€)"] > 0)].copy()
    if not chart_df.empty:
        fig = go.Figure(
            data=[
                go.Bar(
                    name="Avant (%)",
                    x=chart_df["Support"],
                    y=chart_df["Poids actuel (%)"],
                    marker_color="#64748b",
                ),
                go.Bar(
                    name="Après versement (%)",
                    x=chart_df["Support"],
                    y=chart_df["Poids après (%)"],
                    marker_color="#1d4ed8",
                ),
            ]
        )
        fig.update_layout(
            barmode="group",
            title="Comparaison des poids Avant / Après versement (%)",
            yaxis_title="Poids (%)",
            xaxis_tickangle=-25,
            height=380,
            margin=dict(l=20, r=20, t=50, b=80),
        )
        st.plotly_chart(fig, use_container_width=True)

# ---------------------------------------------------------------------------
# 4. Génération sur Quantalys Optimiz-Portfolio & téléchargement PDF
# ---------------------------------------------------------------------------
st.divider()
st.subheader("4. Génération de l'Annexe à la fiche conseil (Optimiz-Portfolio)")

cleanup_projection = st.checkbox(
    "Supprimer automatiquement la projection temporaire d'Optimiz-Portfolio après téléchargement du PDF",
    value=True,
    key=f"vc_cleanup_{contract_key}",
)

can_launch = (
    float(montant_brut) > 0
    and pct_valid
    and bool(str(titulaire_annexe or "").strip())
    and closed_selected.empty
)

launch_clicked = st.button(
    "🚀 Projeter sur Optimiz-Portfolio et générer l'Annexe à la fiche conseil",
    type="primary",
    disabled=not can_launch,
    use_container_width=True,
    key=f"vc_launch_{contract_key}",
)

if launch_clicked:
    u_cred, p_cred = _get_effective_credentials(manual_username, manual_password)
    if not u_cred or not p_cred:
        st.error("Identifiants Proxeema / Quantalys manquants. Renseignez-les ci-dessus.")
    else:
        repartition_payload = _build_repartition_payload(edited_df)

        with st.status("Traitement sur Quantalys Optimiz-Portfolio...", expanded=True) as status_box:
            def _progress(step: int, total: int, message: str) -> None:
                status_box.write(f"Étape {step}/{total} — {message}")

            try:
                res = project_versement_complementaire_annexe(
                    username=u_cred,
                    password=p_cred,
                    numero_contrat=numero_contrat_proxeema,
                    titulaire=titulaire_annexe,
                    montant_brut=float(montant_brut),
                    taux_frais=float(taux_frais),
                    repartition_fonds=repartition_payload,
                    cotitulaire=cotitulaire_annexe,
                    cleanup_projection=cleanup_projection,
                    progress_callback=_progress,
                )
                res["contract_key"] = contract_key
                ss["vc_last_result"] = res
                status_box.update(
                    label="Annexe à la fiche conseil générée avec succès !",
                    state="complete",
                    expanded=False,
                )
            except Exception as exc:
                status_box.update(
                    label="Échec de la génération sur Optimiz-Portfolio",
                    state="error",
                    expanded=True,
                )
                st.error(f"Erreur : {exc}")

last_res = ss.get("vc_last_result")
if last_res and last_res.get("contract_key") == contract_key:
    st.success(
        f"PDF généré pour **{last_res['contrat_name']}** (`{last_res['contract_number']}`) — "
        f"Brut : **{_format_eur(last_res['montant_brut'])}** • "
        f"Frais : **{_format_eur(last_res['montant_frais'])}** ({last_res['taux_frais']:.2f} %) • "
        f"Net : **{_format_eur(last_res['montant_net'])}**."
    )

    c_dl1, c_dl2 = st.columns([1.4, 1])
    with c_dl1:
        st.download_button(
            "📄 Télécharger l'Annexe à la fiche conseil (PDF)",
            data=last_res["pdf_bytes"],
            file_name=last_res["filename"],
            mime="application/pdf",
            type="primary",
            use_container_width=True,
        )
    with c_dl2:
        if st.button("💾 Enregistrer une copie dans 00_Exports", use_container_width=True):
            ANNEXES_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            out_path = ANNEXES_EXPORT_DIR / last_res["filename"]
            out_path.write_bytes(last_res["pdf_bytes"])
            st.success(f"Copie enregistrée : `{out_path}`")

    if not last_res.get("cleaned_up") and last_res.get("comparaison_url"):
        st.info(f"Projection conservée sur Optimiz-Portfolio : {last_res['comparaison_url']}")

    comp_cible = last_res.get("composition_cible") or []
    if comp_cible:
        with st.expander("📋 Situation cible enregistrée sur Optimiz-Portfolio", expanded=False):
            st.dataframe(pd.DataFrame(comp_cible), hide_index=True, use_container_width=True)

# ---------------------------------------------------------------------------
# 5. Préparation et sauvegarde sur l'extranet Suravenir (Oriadys)
# ---------------------------------------------------------------------------
st.divider()
st.subheader("5. Préparation et sauvegarde pour plus tard sur l'extranet Suravenir (Oriadys)")

is_suravenir_contract = "SURAVENIR" in partenaire_nom.upper()
if not is_suravenir_contract:
    st.info(
        f"La préparation automatique sur extranet est actuellement disponible pour les contrats Suravenir uniquement "
        f"(partenaire actuel : {partenaire_nom or 'non renseigné'})."
    )
else:
    sura_creds_saved = load_suravenir_credentials()
    sura_manual_user = ""
    sura_manual_pass = ""
    if not sura_creds_saved:
        with st.expander("🔐 Identifiants Oriadys Suravenir (non enregistrés dans le coffre)", expanded=True):
            st.caption(
                "Vous pouvez aussi les enregistrer de façon chiffrée dans l'onglet « Extranet Proxeema »."
            )
            cs1, cs2 = st.columns(2)
            sura_manual_user = cs1.text_input("Identifiant Oriadys Suravenir", key="vc_sura_manual_user")
            sura_manual_pass = cs2.text_input("Mot de passe Oriadys Suravenir", type="password", key="vc_sura_manual_pass")

    sura_ctx = ss["vc_suravenir_ctx"].get(contract_key)
    c_load_sura, c_info_sura = st.columns([1.2, 2])
    with c_load_sura:
        load_sura_ctx_clicked = st.button(
            "🔄 Charger les paramètres Suravenir (IBAN, motifs, règles)",
            use_container_width=True,
            key=f"vc_load_sura_ctx_{contract_key}",
        )

    if load_sura_ctx_clicked:
        su_user, su_pass = _get_effective_suravenir_credentials(sura_manual_user, sura_manual_pass)
        if not su_user or not su_pass:
            st.error("Veuillez d'abord renseigner ou enregistrer vos identifiants Oriadys Suravenir.")
        else:
            with st.spinner("Lecture du paramétrage du contrat sur Oriadys Suravenir..."):
                try:
                    loaded_ctx = fetch_suravenir_ve_context(su_user, su_pass, numero_contrat_proxeema)
                    ss["vc_suravenir_ctx"][contract_key] = loaded_ctx
                    sura_ctx = loaded_ctx
                    st.rerun()
                except Exception as exc:
                    st.error(f"Impossible de lire les paramètres Suravenir : {exc}")

    if sura_ctx:
        with c_info_sura:
            eff_date_short = str(sura_ctx.get("date_effet") or "")[:10]
            st.info(
                f"Cadre : **{sura_ctx.get('cadre_fiscal')}** • Min brut : **{_format_eur(sura_ctx.get('montant_brut_minimum', 0.0))}** • "
                f"Frais autorisés : **{sura_ctx.get('taux_frais_min', 0.0):.2f} % – {sura_ctx.get('taux_frais_max', 5.0):.2f} %** • "
                f"Date d'effet : `{eff_date_short}`"
            )
    else:
        with c_info_sura:
            st.caption("Facultatif : chargez le contexte Oriadys pour afficher l'IBAN, les seuils exacts et les options PER.")

    # Paramètres de saisie Oriadys
    motifs_opts = (sura_ctx.get("liste_motifs") if sura_ctx else None) or DEFAULT_SURAVENIR_MOTIFS
    default_motif_idx = next(
        (i for i, m in enumerate(motifs_opts) if str(m.get("codeMotifVersement")) == "22"),
        0,
    )
    c_motif, c_iban = st.columns([1, 1])
    with c_motif:
        sel_motif_idx = st.selectbox(
            "Origine / motif du versement",
            options=list(range(len(motifs_opts))),
            index=default_motif_idx,
            format_func=lambda i: f"{motifs_opts[i]['libelleMotifVersement']} ({motifs_opts[i]['codeMotifVersement']})",
            key=f"vc_sura_motif_{contract_key}",
        )
        chosen_motif_code = str(motifs_opts[sel_motif_idx]["codeMotifVersement"])

    with c_iban:
        ibans_list = (sura_ctx.get("liste_iban") if sura_ctx else None) or []
        if ibans_list:
            sel_iban_idx = st.selectbox(
                "IBAN de prélèvement",
                options=list(range(len(ibans_list))),
                format_func=lambda i: (
                    f"{ibans_list[i].get('codePays', 'FR')}{ibans_list[i].get('codeControle', '')} "
                    f"{ibans_list[i].get('numeroBban', '')}"
                ),
                key=f"vc_sura_iban_{contract_key}",
            )
            chosen_iban_id = str(ibans_list[sel_iban_idx].get("idIban") or "")
        else:
            st.text_input(
                "IBAN de prélèvement",
                value="Premier IBAN enregistré sur le contrat (détection auto)",
                disabled=True,
                key=f"vc_sura_iban_auto_{contract_key}",
            )
            chosen_iban_id = None

    # Options PER si le contrat le supporte (PERIN)
    per_deductible_val: bool = False
    per_regime_code = None
    is_per_deductible = bool(
        (sura_ctx and sura_ctx.get("cadre_fiscal") == "PERIN" and sura_ctx.get("deductible_per"))
        or (not sura_ctx and "PER" in enveloppe_nom.upper())
    )
    if is_per_deductible:
        cp1, cp2 = st.columns([1, 1.5])
        per_deductible_val = cp1.checkbox(
            "Versement déductible fiscalement (PER)",
            value=True,
            key=f"vc_sura_per_ded_{contract_key}",
        )
        regimes = (sura_ctx.get("liste_regime_fiscal_per") if sura_ctx else None) or DEFAULT_SURAVENIR_PER_REGIMES
        if per_deductible_val and regimes:
            default_reg_idx = next(
                (i for i, r in enumerate(regimes) if str(r.get("codeRegimeFiscal")) == "1"),
                0,
            )
            sel_reg_idx = cp2.selectbox(
                "Régime fiscal PER",
                options=list(range(len(regimes))),
                index=default_reg_idx,
                format_func=lambda i: f"{regimes[i].get('libelleRegimeFiscal')} ({regimes[i].get('codeRegimeFiscal')})",
                key=f"vc_sura_per_reg_{contract_key}",
            )
            per_regime_code = str(regimes[sel_reg_idx].get("codeRegimeFiscal") or "")

    # Pièces jointes optionnelles SEAD
    attach_annexe = False
    uploaded_origine = None
    with st.expander("📎 Pièces jointes optionnelles à joindre sur Suravenir", expanded=False):
        if last_res and last_res.get("contract_key") == contract_key and last_res.get("pdf_bytes"):
            attach_annexe = st.checkbox(
                f"Joindre l'Annexe à la fiche conseil générée ({last_res['filename']}) en pièce diverse",
                value=False,
                key=f"vc_sura_attach_annexe_{contract_key}",
            )
        else:
            st.caption("Générez d'abord l'Annexe à la fiche conseil (étape 4) si vous souhaitez l'attacher automatiquement.")
        uploaded_origine = st.file_uploader(
            "Justificatif d'origine des fonds (PDF, optionnel)",
            type=["pdf"],
            key=f"vc_sura_attach_orig_{contract_key}",
        )

    st.info(
        "🔒 **Sécurité d'enregistrement** : l'opération est contrôlée puis sauvegardée en statut "
        "**Mise en attente (`MISE_EN_ATTENTE`)** sur Oriadys. **Aucun e-mail ni SMS n'est envoyé au client** ; "
        "vous pourrez la reprendre et l'envoyer plus tard depuis votre espace Suravenir."
    )

    can_sura = float(montant_brut) > 0 and pct_valid and closed_selected.empty
    b_ctrl, b_save = st.columns([1, 1.3])
    sura_ctrl_clicked = b_ctrl.button(
        "🔍 Contrôler sur Suravenir (sans enregistrer)",
        disabled=not can_sura,
        use_container_width=True,
        key=f"vc_sura_ctrl_{contract_key}",
    )
    sura_save_clicked = b_save.button(
        "💾 Préparer et sauvegarder pour plus tard sur Suravenir",
        type="primary",
        disabled=not can_sura,
        use_container_width=True,
        key=f"vc_sura_save_{contract_key}",
    )

    if sura_ctrl_clicked or sura_save_clicked:
        su_user, su_pass = _get_effective_suravenir_credentials(sura_manual_user, sura_manual_pass)
        if not su_user or not su_pass:
            st.error("Identifiants Oriadys Suravenir manquants. Renseignez-les ci-dessus.")
        else:
            is_dry = bool(sura_ctrl_clicked)
            repartition_payload = _build_repartition_payload(edited_df)
            att_list: list[dict] = []
            if not is_dry:
                if attach_annexe and last_res and last_res.get("pdf_bytes"):
                    att_list.append(
                        {
                            "filename": last_res["filename"],
                            "content": last_res["pdf_bytes"],
                            "piece_type": "DIVERS",
                        }
                    )
                if uploaded_origine is not None:
                    att_list.append(
                        {
                            "filename": uploaded_origine.name,
                            "content": uploaded_origine.getvalue(),
                            "piece_type": "ORIGINE_FONDS",
                        }
                    )

            status_title = (
                "Contrôle métier en cours sur Oriadys Suravenir..."
                if is_dry
                else "Préparation et mise en attente sur Oriadys Suravenir..."
            )
            with st.status(status_title, expanded=True) as sura_status:
                def _sura_progress(step: int, total: int, message: str) -> None:
                    sura_status.write(f"Étape {step}/{total} — {message}")

                try:
                    sura_res = prepare_and_save_suravenir_versement_draft(
                        username=su_user,
                        password=su_pass,
                        contract_reference=numero_contrat_proxeema,
                        montant_brut=float(montant_brut),
                        taux_frais=float(taux_frais),
                        repartition_fonds=repartition_payload,
                        code_motif_versement=chosen_motif_code,
                        iban_id=chosen_iban_id,
                        per_deductible=per_deductible_val,
                        per_code_regime_fiscal=per_regime_code,
                        attachments=att_list or None,
                        dry_run=is_dry,
                        progress_callback=_sura_progress,
                    )
                    sura_res["contract_key"] = contract_key
                    ss["vc_suravenir_last_result"] = sura_res
                    ss["vc_suravenir_last_error_debug"] = None
                    done_label = (
                        "Contrôle Suravenir validé sans erreur !"
                        if is_dry
                        else "Opération mise en attente sur Oriadys Suravenir (non envoyée) !"
                    )
                    sura_status.update(label=done_label, state="complete", expanded=False)
                except Exception as exc:
                    sura_status.update(
                        label="Échec du traitement sur Oriadys Suravenir",
                        state="error",
                        expanded=True,
                    )
                    st.error(f"Erreur Suravenir : {exc}")
                    dbg = getattr(exc, "debug_info", None)
                    if isinstance(dbg, dict) and dbg:
                        dbg_copy = dict(dbg)
                        dbg_copy["contract_key"] = contract_key
                        ss["vc_suravenir_last_error_debug"] = dbg_copy
                    else:
                        ss["vc_suravenir_last_error_debug"] = None

    err_dbg = ss.get("vc_suravenir_last_error_debug")
    if isinstance(err_dbg, dict) and err_dbg.get("contract_key") == contract_key:
        err_dbg_display = {k: v for k, v in err_dbg.items() if k != "contract_key"}
        with st.expander("🔎 Diagnostic technique Oriadys (payload masqué & réponse serveur)", expanded=True):
            st.code(json.dumps(err_dbg_display, indent=2, ensure_ascii=False), language="json")

    sura_last = ss.get("vc_suravenir_last_result")
    if sura_last and sura_last.get("contract_key") == contract_key:
        eff_dt = str(sura_last.get("date_effet") or "")[:10]
        if sura_last.get("saved"):
            refs_parts = []
            if sura_last.get("cle_cro_mouvement"):
                refs_parts.append(f"Réf. mouvement : `{sura_last['cle_cro_mouvement']}`")
            if sura_last.get("rum"):
                refs_parts.append(f"RUM : `{sura_last['rum']}`")
            refs_suffix = f" ({' • '.join(refs_parts)})" if refs_parts else ""
            st.success(
                f"✅ Versement de **{_format_eur(sura_last['montant_brut'])}** (frais **{sura_last['taux_frais']:.2f} %**, "
                f"net estimé **{_format_eur(sura_last['montant_net_estime'])}**) **sauvegardé en attente (`MISE_EN_ATTENTE`)** "
                f"sur le contrat `{sura_last['contract_reference']}` — IBAN `{sura_last['iban_masked']}` — "
                f"Motif : *{sura_last['motif_label']}* — Date d'effet : `{eff_dt}`{refs_suffix}."
            )
            c_recap1, c_recap2 = st.columns([1.4, 1.2])
            if sura_last.get("edition_pdf_bytes"):
                with c_recap1:
                    st.download_button(
                        "📄 Télécharger le récapitulatif PDF Suravenir (Avenant VE)",
                        data=sura_last["edition_pdf_bytes"],
                        file_name=sura_last.get("edition_pdf_filename") or "Recapitulatif_VE_Suravenir.pdf",
                        mime="application/pdf",
                        key=f"vc_sura_dl_pdf_{contract_key}",
                        use_container_width=True,
                    )
            with (c_recap2 if sura_last.get("edition_pdf_bytes") else st.container()):
                st.markdown(
                    f"👉 Retrouvez et finalisez l'opération plus tard sur "
                    f"[Oriadys Suravenir]({sura_last['oriadys_url']})."
                )
        else:
            st.info(
                f"🔍 Contrôle Suravenir OK (aucune opération enregistrée) pour `{sura_last['contract_reference']}` — "
                f"Brut : **{_format_eur(sura_last['montant_brut'])}** • Frais : **{sura_last['taux_frais']:.2f} %** • "
                f"IBAN : `{sura_last['iban_masked']}` • Date d'effet : `{eff_dt}`."
            )
        sura_sups = sura_last.get("supports") or []
        if sura_sups:
            with st.expander("📋 Supports vérifiés sur Oriadys Suravenir", expanded=False):
                st.dataframe(pd.DataFrame(sura_sups), hide_index=True, use_container_width=True)
