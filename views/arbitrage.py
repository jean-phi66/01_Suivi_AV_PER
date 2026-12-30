import json
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from streamlit import session_state as ss

from apicil_arbitrage_ui import render_apicil_arbitrage_section
from config import FONDS_CATALOGUE_FILE, REAL_DATA_ANNEXES_PATH, TYPAGE_FONDS_FILE
from data_loader import to_numeric_amount
from fiche_conseil_arbitrage_ui import render_fiche_conseil_arbitrage_section
from fonds_modeles_utils import (
    enforce_eligibility_on_allocation_df,
    is_blocked_status_label,
    render_model_list_picker,
)
from operations_ui import (
    render_credentials_fallback,
    render_operation_contract_selector,
    render_operation_header,
)
from proxeema_client import (
    ApicilOtpRequiredError,
    fetch_apicil_arbitrage_context,
    fetch_suravenir_arbitrage_context,
    import_quantalys_contract_allocation,
    load_apicil_credentials,
    load_proxeema_credentials,
    load_suravenir_credentials,
    project_arbitrage_annexe,
    search_quantalys_funds,
)
from suravenir_arbitrage_ui import render_suravenir_arbitrage_section
from typage_fonds_utils import load_typage_config, map_simplified_type

BASE_DIR = Path(__file__).resolve().parents[1]
CATALOGUE_PATH = FONDS_CATALOGUE_FILE
ANNEXES_EXPORT_DIR = Path(REAL_DATA_ANNEXES_PATH)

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


def _build_empty_reinvest_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Support": pd.Series(dtype="object"),
            "Code ISIN": pd.Series(dtype="object"),
            "Type": pd.Series(dtype="object"),
            "Encours actuel (€)": pd.Series(dtype="float64"),
            "Réinvest (%)": pd.Series(dtype="float64"),
            "Statut": pd.Series(dtype="object"),
        },
        columns=REINVEST_COLUMNS,
    )


def _build_initial_reinvest_df(df_alloc_contract: pd.DataFrame) -> pd.DataFrame:
    if df_alloc_contract.empty:
        return _build_empty_reinvest_df()

    work = df_alloc_contract.copy()
    work["Encours_num"] = to_numeric_amount(work["Encours en €"]).fillna(0.0)
    work = work[work["Encours_num"] > 0].copy()
    if work.empty:
        return _build_empty_reinvest_df()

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
    ss["arb_reinv_ver"][state_key] = ss["arb_reinv_ver"].get(state_key, 0) + 1
    return True, f"Support « {clean_nom or clean_isin} » ajouté à la liste de réinvestissement."


render_operation_header(
    "🔀 Arbitrage",
    "Définissez l'arbitrage, visualisez l'impact Avant / Après, générez vos documents PDF et préparez l'opération en attente.",
)

ss.setdefault("arb_divest_tables", {})
ss.setdefault("arb_div_ver", {})
ss.setdefault("arb_reinvest_tables", {})
ss.setdefault("arb_reinv_ver", {})
ss.setdefault("arb_reinv_include_contract_state", {})
ss.setdefault("arb_search_results", [])
ss.setdefault("arb_quantalys_sync", {})
ss.setdefault("arb_annexe_last_result", None)

# ---------------------------------------------------------------------------
# 1. Client & Contrat
# ---------------------------------------------------------------------------
op_ctx = render_operation_contract_selector("arb")
selected_client = op_ctx["selected_client"]
selected_contrat_num = op_ctx["selected_contrat_num"]
df_contrat_row = op_ctx["df_contrat_row"]
df_allocations = ss.get("df_allocations", pd.DataFrame())
df_alloc_contract = op_ctx["df_alloc_contract"]
contract_info = op_ctx["contract_info"]
numero_contrat_proxeema = op_ctx["numero_contrat_proxeema"]
contrat_nom = op_ctx["contrat_nom"]
partenaire_nom = op_ctx["partenaire_nom"]
enveloppe_nom = op_ctx["enveloppe_nom"]
valorisation_export = op_ctx["valorisation_export"]
contract_key = op_ctx["contract_key"]

if contract_key not in ss["arb_divest_tables"]:
    ss["arb_divest_tables"][contract_key] = _build_initial_divest_df(df_alloc_contract)
if contract_key not in ss["arb_reinvest_tables"]:
    ss["arb_reinvest_tables"][contract_key] = _build_empty_reinvest_df()

# Application automatique d'une proposition IA envoyée depuis CLIENT → Analyse IA & Arbitrage
from contract_ai_advisor import apply_proposal_to_arbitrage_state
from data_loader import normalize_contract_number as _norm_ctr_fn

_norm_ctr_arb = str(_norm_ctr_fn(pd.Series([selected_contrat_num])).iloc[0]).strip()
_pending_ai_map = ss.get("ai_pending_arbitrage_apply") or {}
if _norm_ctr_arb and _norm_ctr_arb in _pending_ai_map:
    _pending_entry = _pending_ai_map.pop(_norm_ctr_arb)
    _ok_ai, _msg_ai = apply_proposal_to_arbitrage_state(
        ss,
        contract_key,
        _pending_entry.get("proposal") or {},
        df_alloc_contract,
        contrat_nom=_pending_entry.get("contrat_nom") or contrat_nom,
    )
    if _ok_ai:
        st.success(f"✨ {_msg_ai}")
    else:
        st.warning(_msg_ai)

saved_creds = load_proxeema_credentials()
manual_username, manual_password = render_credentials_fallback(
    "Proxeema / Quantalys", "arb_prox", saved_creds, expanded=False
)


def _get_effective_proxeema_credentials() -> tuple[str, str]:
    if saved_creds.get("username") and saved_creds.get("password"):
        return saved_creds["username"], saved_creds["password"]
    return manual_username.strip(), manual_password


sync_info = ss["arb_quantalys_sync"].get(contract_key)
col_sync_btn, col_sync_info = st.columns([1.1, 2.0])
with col_sync_btn:
    if st.button(
        "🔄 Synchroniser Optimiz-Portfolio",
        use_container_width=True,
        key=f"arb_sync_q_{contract_key}",
    ):
        u_cred, p_cred = _get_effective_proxeema_credentials()
        if not u_cred or not p_cred:
            st.error("Veuillez renseigner ou enregistrer vos identifiants Proxeema / Quantalys.")
        else:
            with st.spinner("Connexion à Quantalys Optimiz-Portfolio..."):
                try:
                    q_sync = import_quantalys_contract_allocation(u_cred, p_cred, numero_contrat_proxeema)
                    ss["arb_quantalys_sync"][contract_key] = q_sync
                    sync_info = q_sync
                    st.rerun()
                except Exception as exc:
                    st.error(f"Impossible de lire le contrat depuis Optimiz-Portfolio : {exc}")

with col_sync_info:
    if sync_info:
        st.caption(
            f"Optimiz-Portfolio : **{sync_info.get('nom_contrat', '')}** • "
            f"bassin `{sync_info.get('id_contrat', '')}` • {len(sync_info.get('lignes', []))} ligne(s)"
        )
    else:
        st.caption("Facultatif : chargez le bassin Quantalys pour filtrer les supports éligibles.")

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
    ss["arb_div_ver"][contract_key] = ss["arb_div_ver"].get(contract_key, 0) + 1
    st.rerun()

if c_d2.button("⚡ Tout désinvestir (100 %)", use_container_width=True, key=f"arb_div_all_{contract_key}"):
    df_tmp = ss["arb_divest_tables"][contract_key].copy()
    df_tmp["Désinvest (%)"] = 100.0
    df_tmp["Montant désinvesti (€)"] = df_tmp["Encours actuel (€)"].round(2)
    ss["arb_divest_tables"][contract_key] = df_tmp
    ss["arb_div_ver"][contract_key] = ss["arb_div_ver"].get(contract_key, 0) + 1
    st.rerun()

if "SURAVENIR" in partenaire_nom.upper():
    if c_d3.button(
        "🔄 Synchroniser soldes arbitrables Suravenir",
        use_container_width=True,
        key=f"arb_div_sync_sura_{contract_key}",
    ):
        sura_creds = load_suravenir_credentials()
        if not sura_creds or not sura_creds.get("username") or not sura_creds.get("password"):
            st.warning("Enregistrez vos identifiants Suravenir dans l'onglet « Import données » (ou section 4).")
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
                        ss["arb_div_ver"][contract_key] = ss["arb_div_ver"].get(contract_key, 0) + 1
                    st.rerun()
                except Exception as exc:
                    st.error(f"Erreur Suravenir : {exc}")
elif "APICIL" in partenaire_nom.upper():
    if c_d3.button(
        "🔄 Synchroniser soldes en direct APICIL",
        use_container_width=True,
        key=f"arb_div_sync_apicil_{contract_key}",
    ):
        ap_creds = load_apicil_credentials()
        if not ap_creds or not ap_creds.get("username") or not ap_creds.get("password"):
            st.warning("Enregistrez vos identifiants APICIL dans l'onglet « Import données » (ou section 4).")
        else:
            with st.spinner("Lecture des soldes en direct sur APICIL Hub..."):
                try:
                    ctx_data = fetch_apicil_arbitrage_context(
                        ap_creds["username"],
                        ap_creds["password"],
                        numero_contrat_proxeema,
                    )
                    ctx_safe = {k: v for k, v in ctx_data.items() if k != "_session"}
                    ss.setdefault("arb_apicil_ctx", {})[contract_key] = ctx_safe
                    out_sups = ctx_data.get("output_supports") or []
                    if out_sups:
                        total_val = sum(float(s.get("valorisation") or 0.0) for s in out_sups)
                        rows_sync = []
                        for s in out_sups:
                            valo = round(float(s.get("valorisation") or 0.0), 2)
                            poids = round(float(s.get("repartition") or ((valo / total_val * 100.0) if total_val > 0 else 0.0)), 2)
                            cls_obj = s.get("classeActif") if isinstance(s.get("classeActif"), dict) else {}
                            rows_sync.append(
                                {
                                    "Support": str(s.get("libelle") or "").strip(),
                                    "Code ISIN": str(s.get("code") or "").strip().upper(),
                                    "Type": str(cls_obj.get("libelle") or s.get("typeSupport") or "").strip(),
                                    "Encours actuel (€)": valo,
                                    "Poids actuel (%)": poids,
                                    "Désinvest (%)": 0.0,
                                    "Montant désinvesti (€)": 0.0,
                                }
                            )
                        ss["arb_divest_tables"][contract_key] = pd.DataFrame(
                            rows_sync, columns=DIVEST_COLUMNS
                        ).sort_values(by="Encours actuel (€)", ascending=False).reset_index(drop=True)
                        ss["arb_div_ver"][contract_key] = ss["arb_div_ver"].get(contract_key, 0) + 1
                    st.rerun()
                except ApicilOtpRequiredError as otp_exc:
                    st.warning(
                        f"🔐 Code 2FA APICIL requis ({otp_exc.message}). "
                        "Ouvrez l'onglet « Extranet APICIL (Hub) » en section 4 pour valider votre code."
                    )
                except Exception as exc:
                    st.error(f"Erreur APICIL : {exc}")
else:
    c_d3.button(
        "🔄 Synchronisation en direct (Suravenir / APICIL)",
        disabled=True,
        use_container_width=True,
        key=f"arb_div_sync_none_{contract_key}",
    )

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
    key=f"arb_div_editor_{contract_key}_v{ss['arb_div_ver'].get(contract_key, 0)}",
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

prev_include_contract = bool(ss["arb_reinv_include_contract_state"].get(contract_key, False))
include_contract_funds = st.checkbox(
    "Inclure les supports déjà présents au contrat",
    value=prev_include_contract,
    key=f"arb_reinv_inc_ctr_{contract_key}",
)
ss["arb_reinv_include_contract_state"][contract_key] = include_contract_funds
df_cur_reinv = ss["arb_reinvest_tables"][contract_key].copy()
has_contract_rows = bool((df_cur_reinv["Statut"].astype(str) == "Contrat").any())

if not include_contract_funds and has_contract_rows:
    kept = df_cur_reinv[df_cur_reinv["Statut"].astype(str) != "Contrat"].reset_index(drop=True)
    ss["arb_reinvest_tables"][contract_key] = kept if not kept.empty else _build_empty_reinvest_df()
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
    st.rerun()
elif include_contract_funds and include_contract_funds != prev_include_contract:
    df_ctr_funds = _build_initial_reinvest_df(df_alloc_contract)
    if not df_ctr_funds.empty:
        existing_isins = set(df_cur_reinv["Code ISIN"].astype(str).str.strip().str.upper()) - {""}
        existing_names = set(df_cur_reinv["Support"].astype(str).str.strip().str.lower()) - {""}
        rows_to_add = [
            row
            for _, row in df_ctr_funds.iterrows()
            if not (
                (str(row["Code ISIN"]).strip().upper() in existing_isins)
                or (str(row["Support"]).strip().lower() in existing_names)
            )
        ]
        if rows_to_add:
            ss["arb_reinvest_tables"][contract_key] = pd.concat(
                [df_cur_reinv, pd.DataFrame(rows_to_add, columns=REINVEST_COLUMNS)],
                ignore_index=True,
            )
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
    st.rerun()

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
        id_bassin = int(sync_info.get("id_contrat")) if sync_info and sync_info.get("id_contrat") else None
        if id_bassin:
            st.caption(f"Recherche filtrée sur le bassin du contrat Quantalys (ID `{id_bassin}`).")
        else:
            st.caption("Recherche globale Quantalys (cliquez ci-dessus sur « Lire le bassin / l'allocation depuis Optimiz-Portfolio » pour filtrer sur le contrat).")
        c_q1, c_q2 = st.columns([3, 1])
        q_query = c_q1.text_input("Nom du fonds ou code ISIN", key=f"arb_qsearch_input_{contract_key}")
        if c_q2.button("Rechercher", key=f"arb_qsearch_btn_{contract_key}", use_container_width=True):
            u_cred, p_cred = _get_effective_proxeema_credentials()
            if not u_cred or not p_cred:
                st.error("Identifiants Proxeema / Quantalys requis (enregistrez-les dans « Import données » ou ci-dessus).")
            elif not q_query.strip():
                st.warning("Saisissez un nom de fonds ou un code ISIN.")
            else:
                with st.spinner("Recherche sur Quantalys..."):
                    try:
                        ss["arb_search_results"] = search_quantalys_funds(
                            u_cred, p_cred, q_query.strip(), id_contrat=id_bassin, limit=30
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

id_bassin_arb = int(sync_info.get("id_contrat")) if sync_info and sync_info.get("id_contrat") else None
applied_arb_ml = render_model_list_picker(
    "arbitrage",
    f"arb_ml_{contract_key}",
    ss["arb_reinvest_tables"][contract_key],
    pct_col="Réinvest (%)",
    contrat_label=contrat_nom,
    id_contrat=id_bassin_arb,
)
if applied_arb_ml is not None:
    ss["arb_reinvest_tables"][contract_key] = applied_arb_ml[0]
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
    st.rerun()

br1, br2, br3, br4 = st.columns([1.2, 1.2, 1, 1.4])
if br1.button("⚖️ Prorata restant", use_container_width=True, key=f"arb_btn_prorata_{contract_key}"):
    df_tmp = ss["arb_reinvest_tables"][contract_key].copy()
    mask = (~df_tmp["Statut"].map(is_blocked_status_label)) & (df_tmp["Encours actuel (€)"] > 0)
    if mask.any():
        df_tmp["Réinvest (%)"] = 0.0
        df_tmp.loc[mask, "Réinvest (%)"] = _normalize_pct_series(df_tmp.loc[mask, "Encours actuel (€)"].tolist())
        ss["arb_reinvest_tables"][contract_key] = df_tmp
        ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
        st.rerun()
    else:
        st.warning("Cochez « Inclure les supports déjà présents au contrat » pour ventiler au prorata des encours actuels (supports ouverts uniquement).")

if br2.button("🟰 Équipondérer", use_container_width=True, key=f"arb_btn_eq_{contract_key}"):
    df_tmp = ss["arb_reinvest_tables"][contract_key].copy()
    act = (~df_tmp["Statut"].map(is_blocked_status_label)) & (df_tmp["Réinvest (%)"] > 0)
    if not act.any():
        act = ~df_tmp["Statut"].map(is_blocked_status_label)
    n_act = int(act.sum())
    if n_act > 0:
        df_tmp["Réinvest (%)"] = 0.0
        df_tmp.loc[act, "Réinvest (%)"] = _normalize_pct_series([1.0] * n_act)
        ss["arb_reinvest_tables"][contract_key] = df_tmp
        ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
        st.rerun()

if br3.button("🔄 Tout à 0 %", use_container_width=True, key=f"arb_btn_reinv_zero_{contract_key}"):
    df_tmp = ss["arb_reinvest_tables"][contract_key].copy()
    df_tmp["Réinvest (%)"] = 0.0
    ss["arb_reinvest_tables"][contract_key] = df_tmp
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
    st.rerun()

if br4.button("↩️ Réinitialiser supports", use_container_width=True, key=f"arb_btn_reinv_reset_{contract_key}"):
    ss["arb_reinvest_tables"][contract_key] = (
        _build_initial_reinvest_df(df_alloc_contract) if include_contract_funds else _build_empty_reinvest_df()
    )
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
    st.rerun()

blocked_flash_arb = ss.pop(f"arb_blocked_flash_{contract_key}", None)
if blocked_flash_arb:
    st.warning(str(blocked_flash_arb))

df_arb_enforced, arb_blocked_info, arb_pre_blocked = enforce_eligibility_on_allocation_df(
    ss["arb_reinvest_tables"][contract_key],
    contrat_label=contrat_nom,
    pct_col="Réinvest (%)",
    id_contrat=id_bassin_arb,
)
if arb_pre_blocked:
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
ss["arb_reinvest_tables"][contract_key] = df_arb_enforced

if ss["arb_reinvest_tables"][contract_key].empty:
    st.info(
        "Aucun support de réinvestissement sélectionné par défaut : ajoutez des supports ci-dessus, "
        "appliquez une liste de fonds type ou cochez « Inclure les supports déjà présents au contrat »."
    )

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
    key=f"arb_reinv_editor_{contract_key}_v{ss['arb_reinv_ver'].get(contract_key, 0)}",
)
edited_reinvest["Réinvest (%)"] = pd.to_numeric(edited_reinvest["Réinvest (%)"], errors="coerce").fillna(0.0).clip(0.0, 100.0)
edited_reinvest, arb_blocked_post, arb_blocked_edit = enforce_eligibility_on_allocation_df(
    edited_reinvest,
    contrat_label=contrat_nom,
    pct_col="Réinvest (%)",
    id_contrat=id_bassin_arb,
)
if arb_blocked_edit:
    blocked_names = ", ".join(f"{b['Support']} ({b['statut_label']})" for b in arb_blocked_post if b["had_positive_pct"])
    ss["arb_reinvest_tables"][contract_key] = edited_reinvest.copy()
    ss["arb_reinv_ver"][contract_key] = ss["arb_reinv_ver"].get(contract_key, 0) + 1
    ss[f"arb_blocked_flash_{contract_key}"] = (
        f"🚫 Saisie bloquée et remise à 0 % sur support(s) fermé(s) ou indisponible(s) pour ce contrat : {blocked_names}."
    )
    st.rerun()
ss["arb_reinvest_tables"][contract_key] = edited_reinvest.copy()

if arb_blocked_post:
    blocked_list_str = ", ".join(f"{b['Support']} ({b['statut_label']})" for b in arb_blocked_post)
    st.warning(
        f"⚠️ Support(s) bloqué(s) à 0 % car fermé(s) ou indisponible(s) sur **{contrat_nom}** : {blocked_list_str}."
    )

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

div_isins = {r["isin"] for r in desinvest_payload if r.get("isin")}
reinv_isins = {r["isin"] for r in reinvest_payload if r.get("isin")}
overlap_isins = sorted(div_isins & reinv_isins)
has_overlap = bool(overlap_isins)
if has_overlap:
    st.warning(
        "Support(s) présent(s) simultanément en désinvestissement et en réinvestissement : "
        f"**{', '.join(overlap_isins)}**. Optimiz-Portfolio (`ArbitrageLibreIV`) et Suravenir demandent "
        "de ne pas désinvestir et réinvestir un même support."
    )

# Aperçu Avant / Après arbitrage en donut par typologie simplifiée
global_type_by_isin: dict[str, str] = {}
if isinstance(df_allocations, pd.DataFrame) and not df_allocations.empty and "Code ISIN" in df_allocations.columns:
    for _, r_g in df_allocations.iterrows():
        g_isin = str(r_g.get("Code ISIN") or "").strip().upper()
        g_typ = str(r_g.get("Type") or "").strip()
        if g_isin and g_typ and g_isin not in global_type_by_isin:
            global_type_by_isin[g_isin] = g_typ


def _resolve_precise_type(raw_type: str, isin: str, pair_map: dict[tuple[str, str], str], isin_map: dict[str, str], nom: str) -> str:
    cand = str(raw_type or "").strip()
    if cand and cand.upper() != "OPC":
        return cand
    pair_typ = pair_map.get((isin, nom), "").strip()
    if pair_typ and pair_typ.upper() != "OPC":
        return pair_typ
    isin_typ = isin_map.get(isin, "").strip()
    if isin_typ and isin_typ.upper() != "OPC":
        return isin_typ
    glob_typ = global_type_by_isin.get(isin, "").strip()
    if glob_typ:
        return glob_typ
    return cand or pair_typ or isin_typ or "OPC"


divest_map: dict[tuple[str, str], float] = {}
divest_by_isin: dict[str, float] = {}
encours_av_map: dict[tuple[str, str], float] = {}
encours_av_by_isin: dict[str, float] = {}
type_by_pair: dict[tuple[str, str], str] = {}
type_by_isin: dict[str, str] = {}

for _, r_div in edited_divest.iterrows():
    d_isin = str(r_div["Code ISIN"]).strip().upper()
    d_nom = str(r_div["Support"]).strip()
    d_des = float(r_div["Montant désinvesti (€)"] or 0.0)
    d_enc = float(r_div["Encours actuel (€)"] or 0.0)
    d_typ = str(r_div.get("Type") or "").strip()
    divest_map[(d_isin, d_nom)] = divest_map.get((d_isin, d_nom), 0.0) + d_des
    encours_av_map[(d_isin, d_nom)] = encours_av_map.get((d_isin, d_nom), 0.0) + d_enc
    if d_typ and (d_isin, d_nom) not in type_by_pair:
        type_by_pair[(d_isin, d_nom)] = d_typ
    if d_isin:
        divest_by_isin[d_isin] = divest_by_isin.get(d_isin, 0.0) + d_des
        encours_av_by_isin[d_isin] = encours_av_by_isin.get(d_isin, 0.0) + d_enc
        if d_typ and d_isin not in type_by_isin:
            type_by_isin[d_isin] = d_typ

preview_rows: list[dict] = []
seen_keys: set[tuple[str, str]] = set()
seen_isins: set[str] = set()

for _, r in edited_reinvest.iterrows():
    isin = str(r["Code ISIN"]).strip().upper()
    nom = str(r["Support"]).strip()
    if isin in encours_av_by_isin:
        enc_av = encours_av_by_isin[isin]
        des_eur = divest_by_isin.get(isin, 0.0)
    else:
        enc_av = encours_av_map.get((isin, nom), float(r["Encours actuel (€)"] or 0.0))
        des_eur = divest_map.get((isin, nom), 0.0)
    add_eur = round(float(r["Réinvest (%)"]) / 100.0 * total_desinvest_eur, 2)
    enc_ap = round(max(0.0, enc_av - des_eur) + add_eur, 2)
    resolved_typ = _resolve_precise_type(str(r.get("Type") or ""), isin, type_by_pair, type_by_isin, nom)
    seen_keys.add((isin, nom))
    if isin:
        seen_isins.add(isin)
    if enc_av > 0 or add_eur > 0 or des_eur > 0:
        preview_rows.append(
            {
                "Support": nom,
                "Code ISIN": isin,
                "Type": resolved_typ,
                "Encours avant (€)": round(enc_av, 2),
                "Désinvesti (€)": round(des_eur, 2),
                "Réinvesti (€)": round(add_eur, 2),
                "Encours après (€)": enc_ap,
            }
        )

for _, r in edited_divest.iterrows():
    isin = str(r["Code ISIN"]).strip().upper()
    nom = str(r["Support"]).strip()
    if (isin, nom) in seen_keys or (isin and isin in seen_isins):
        continue
    enc_av = float(r["Encours actuel (€)"] or 0.0)
    des_eur = float(r["Montant désinvesti (€)"] or 0.0)
    resolved_typ = _resolve_precise_type(str(r.get("Type") or ""), isin, type_by_pair, type_by_isin, nom)
    if enc_av > 0 or des_eur > 0:
        preview_rows.append(
            {
                "Support": nom,
                "Code ISIN": isin,
                "Type": resolved_typ,
                "Encours avant (€)": round(enc_av, 2),
                "Désinvesti (€)": round(des_eur, 2),
                "Réinvesti (€)": 0.0,
                "Encours après (€)": round(max(0.0, enc_av - des_eur), 2),
            }
        )

if preview_rows:
    df_prev = pd.DataFrame(preview_rows)
    category_mapping, support_rules = load_typage_config(TYPAGE_FONDS_FILE)
    df_prev["Type simplifié"] = df_prev.apply(
        lambda r: map_simplified_type(r.get("Type"), r.get("Support"), category_mapping, support_rules),
        axis=1,
    )

    df_avant_typo = (
        df_prev[df_prev["Encours avant (€)"] > 0]
        .groupby("Type simplifié", as_index=False)["Encours avant (€)"]
        .sum()
        .sort_values(by="Encours avant (€)", ascending=False)
        .reset_index(drop=True)
    )
    df_apres_typo = (
        df_prev[df_prev["Encours après (€)"] > 0]
        .groupby("Type simplifié", as_index=False)["Encours après (€)"]
        .sum()
        .sort_values(by="Encours après (€)", ascending=False)
        .reset_index(drop=True)
    )

    all_cats = list(dict.fromkeys(df_avant_typo["Type simplifié"].tolist() + df_apres_typo["Type simplifié"].tolist()))
    palette = px.colors.qualitative.D3
    color_map = {cat: palette[idx % len(palette)] for idx, cat in enumerate(all_cats)}

    with st.expander("🍩 Aperçu Avant / Après arbitrage — Typologie simplifiée", expanded=True):
        col_av, col_ap = st.columns(2)
        with col_av:
            if df_avant_typo.empty:
                st.info("Aucun encours avant arbitrage.")
            else:
                fig_av = px.pie(
                    df_avant_typo,
                    values="Encours avant (€)",
                    names="Type simplifié",
                    color="Type simplifié",
                    color_discrete_map=color_map,
                    hole=0.5,
                )
                fig_av.update_traces(
                    hovertemplate="%{label}<br>%{value:,.2f} € (%{percent})<extra></extra>"
                )
                fig_av.update_layout(title="Avant arbitrage — Typologie simplifiée")
                st.plotly_chart(fig_av, use_container_width=True)

        with col_ap:
            if df_apres_typo.empty:
                st.info("Aucun encours après arbitrage.")
            else:
                fig_ap = px.pie(
                    df_apres_typo,
                    values="Encours après (€)",
                    names="Type simplifié",
                    color="Type simplifié",
                    color_discrete_map=color_map,
                    hole=0.5,
                )
                fig_ap.update_traces(
                    hovertemplate="%{label}<br>%{value:,.2f} € (%{percent})<extra></extra>"
                )
                fig_ap.update_layout(title="Après arbitrage — Typologie simplifiée")
                st.plotly_chart(fig_ap, use_container_width=True)

# ---------------------------------------------------------------------------
# 4. Documents & Extranet (livrables unifiés)
# ---------------------------------------------------------------------------
st.divider()
st.subheader("4. Documents & Extranet")

can_submit_extranet = bool(desinvest_payload) and bool(reinvest_payload) and reinvest_valid and not has_overlap
is_apicil_partner = "APICIL" in partenaire_nom.upper()
is_suravenir_partner = "SURAVENIR" in partenaire_nom.upper()
extranet_tab_label = (
    "🏦 Extranet APICIL (Hub)"
    if is_apicil_partner
    else ("🏦 Extranet Suravenir (Oriadys)" if is_suravenir_partner else "🏦 Extranet assureur")
)

tab_annexe, tab_fiche, tab_extranet = st.tabs(
    [
        "📄 Annexe Fiche Conseil (Optimiz-Portfolio)",
        "📝 Fiche Conseil (PDF)",
        extranet_tab_label,
    ]
)

with tab_annexe:
    c_tit1, c_tit2 = st.columns(2)
    titulaire_annexe = c_tit1.text_input(
        "Titulaire (annexe PDF)",
        value=selected_client,
        key=f"arb_tit_{contract_key}",
    )
    cotitulaire_annexe = c_tit2.text_input(
        "Co-titulaire (facultatif)",
        value="",
        key=f"arb_cotit_{contract_key}",
    )
    cleanup_projection = st.checkbox(
        "Supprimer automatiquement la projection temporaire d'Optimiz-Portfolio après téléchargement du PDF",
        value=True,
        key=f"arb_cleanup_{contract_key}",
    )

    can_launch_annexe = (
        bool(desinvest_payload)
        and bool(reinvest_payload)
        and reinvest_valid
        and not has_overlap
        and bool(str(titulaire_annexe or "").strip())
    )
    if not can_launch_annexe:
        st.info(
            "Pour activer la génération Optimiz-Portfolio, sélectionnez au moins un support à désinvestir (> 0 %), "
            "atteignez **100,00 %** en réinvestissement (sans chevauchement) et renseignez le nom du titulaire."
        )

    if st.button(
        "🚀 Projeter sur Optimiz-Portfolio et générer l'Annexe à la fiche conseil",
        type="primary",
        disabled=not can_launch_annexe,
        use_container_width=True,
        key=f"arb_annexe_launch_{contract_key}",
    ):
        u_cred, p_cred = _get_effective_proxeema_credentials()
        if not u_cred or not p_cred:
            st.error("Identifiants Proxeema / Quantalys manquants (renseignez-les ci-dessus ou dans « Import données »).")
        else:
            with st.status("Projection d'arbitrage sur Quantalys Optimiz-Portfolio...", expanded=True) as status_box:
                def _progress(step: int, total: int, message: str) -> None:
                    status_box.write(f"Étape {step}/{total} — {message}")

                try:
                    res = project_arbitrage_annexe(
                        username=u_cred,
                        password=p_cred,
                        numero_contrat=numero_contrat_proxeema,
                        titulaire=titulaire_annexe,
                        desinvestissements=desinvest_payload,
                        reinvestissements=reinvest_payload,
                        cotitulaire=cotitulaire_annexe,
                        cleanup_projection=cleanup_projection,
                        progress_callback=_progress,
                    )
                    res["contract_key"] = contract_key
                    ss["arb_annexe_last_result"] = res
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

    last_annexe = ss.get("arb_annexe_last_result")
    if isinstance(last_annexe, dict) and last_annexe.get("contract_key") == contract_key:
        st.success(
            f"PDF généré pour **{last_annexe['contrat_name']}** (`{last_annexe['contract_number']}`) — "
            f"Montant arbitré : **{_format_eur(last_annexe['montant_arbitre'])}** • "
            f"Valorisation : **{_format_eur(last_annexe['projected_valuation'])}**."
        )
        c_dl1, c_dl2 = st.columns([1.4, 1])
        with c_dl1:
            st.download_button(
                "📄 Télécharger l'Annexe à la fiche conseil (PDF)",
                data=last_annexe["pdf_bytes"],
                file_name=last_annexe["filename"],
                mime="application/pdf",
                type="primary",
                use_container_width=True,
                key=f"arb_annexe_dl_{contract_key}",
            )
        with c_dl2:
            if st.button("💾 Enregistrer une copie dans 00_Exports", use_container_width=True, key=f"arb_annexe_save_{contract_key}"):
                ANNEXES_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
                out_path = ANNEXES_EXPORT_DIR / last_annexe["filename"]
                out_path.write_bytes(last_annexe["pdf_bytes"])
                st.success(f"Copie enregistrée : `{out_path}`")

        if not last_annexe.get("cleaned_up") and last_annexe.get("comparaison_url"):
            st.info(f"Projection conservée sur Optimiz-Portfolio : {last_annexe['comparaison_url']}")

        comp_cible = last_annexe.get("composition_cible") or []
        if comp_cible:
            with st.expander("📋 Situation cible enregistrée sur Optimiz-Portfolio", expanded=False):
                st.dataframe(pd.DataFrame(comp_cible), hide_index=True, use_container_width=True)

with tab_fiche:
    render_fiche_conseil_arbitrage_section(
        contract_key=contract_key,
        contract_info=contract_info,
        desinvest_payload=desinvest_payload,
        reinvest_payload=reinvest_payload,
    )

with tab_extranet:
    if is_apicil_partner:
        render_apicil_arbitrage_section(
            contract_key=contract_key,
            numero_contrat=numero_contrat_proxeema,
            partenaire_nom=partenaire_nom,
            desinvest_payload=desinvest_payload,
            reinvest_payload=reinvest_payload,
            can_submit=can_submit_extranet,
            key_prefix="arb",
        )
    elif is_suravenir_partner:
        render_suravenir_arbitrage_section(
            contract_key=contract_key,
            numero_contrat=numero_contrat_proxeema,
            partenaire_nom=partenaire_nom,
            desinvest_payload=desinvest_payload,
            reinvest_payload=reinvest_payload,
            can_submit=can_submit_extranet,
            key_prefix="arb",
        )
    else:
        st.info(
            "La préparation automatique d'arbitrage sur extranet est actuellement disponible "
            f"pour **Suravenir** et **APICIL** (partenaire actuel : {partenaire_nom or 'non renseigné'})."
        )
