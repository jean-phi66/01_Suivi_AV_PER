import calendar
import datetime as dt
import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from streamlit import session_state as ss

from config import FONDS_CATALOGUE_FILE
from data_loader import to_numeric_amount
from docusign_autofill import launch_chrome_and_autofill_docusign_ipro1
from fonds_modeles_utils import (
    enforce_eligibility_on_allocation_df,
    is_blocked_status_label,
    render_model_list_picker,
)
from operations_ui import (
    render_operation_contract_selector,
    render_operation_header,
)
from proxeema_client import (
    create_suravenir_eform_envelope,
    fetch_suravenir_eform_context,
    fetch_suravenir_eform_followups,
    get_suravenir_eform_envelope_url,
    load_proxeema_credentials,
    load_suravenir_credentials,
    search_quantalys_funds,
)

BASE_DIR = Path(__file__).resolve().parents[1]
CATALOGUE_PATH = FONDS_CATALOGUE_FILE

REINVEST_COLUMNS = [
    "Support",
    "Code ISIN",
    "Type",
    "Encours actuel (€)",
    "Réinvest (%)",
    "Statut",
]

PERIOD_MONTHS = {
    "Mensuelle": 1,
    "Trimestrielle": 3,
    "Semestrielle": 6,
    "Annuelle": 12,
}


def _format_eur(val: float) -> str:
    return f"{float(val):,.2f} €".replace(",", " ").replace(".", ",")


def _add_months(base_date: dt.date, months: int) -> dt.date:
    y = base_date.year + (base_date.month - 1 + months) // 12
    m = (base_date.month - 1 + months) % 12 + 1
    d = min(base_date.day, calendar.monthrange(y, m)[1])
    return dt.date(y, m, d)


def _default_first_date() -> dt.date:
    nxt = _add_months(dt.date.today(), 1)
    return dt.date(nxt.year, nxt.month, 5)


def _load_catalogue_funds() -> list[dict]:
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
    total = sum(weights)
    if total <= 0:
        return [0.0] * len(weights)
    scaled = [round(w / total * 100.0, 2) for w in weights]
    diff = round(100.0 - sum(scaled), 2)
    if diff != 0.0 and scaled:
        idx_max = max(range(len(scaled)), key=lambda i: scaled[i])
        scaled[idx_max] = round(scaled[idx_max] + diff, 2)
    return scaled


def _build_contract_lines(df_alloc_contract: pd.DataFrame) -> list[dict]:
    if df_alloc_contract.empty:
        return []
    work = df_alloc_contract.copy()
    work["Encours_num"] = to_numeric_amount(work["Encours en €"]).fillna(0.0)
    rows = []
    for _, row in work.iterrows():
        enc = float(row.get("Encours_num", 0.0) or 0.0)
        if enc <= 0:
            continue
        rows.append(
            {
                "Support": str(row.get("Support", "")).strip(),
                "Code ISIN": str(row.get("Code ISIN", "")).strip().upper(),
                "Type": str(row.get("Type", "")).strip(),
                "Encours": round(enc, 2),
            }
        )
    rows.sort(key=lambda r: r["Encours"], reverse=True)
    return rows


def _pick_default_source_idx(lines: list[dict]) -> int:
    for idx, r in enumerate(lines):
        t = (r.get("Type") or "").lower()
        n = (r.get("Support") or "").lower()
        if "euro" in t or "monét" in t or "monet" in t or "trésor" in n or "tresor" in n:
            return idx
    return 0


def _build_initial_reinvest_df(lines: list[dict], source_isin: str, source_name: str) -> pd.DataFrame:
    rows = []
    for r in lines:
        if source_isin and r["Code ISIN"] == source_isin:
            continue
        if not source_isin and r["Support"] == source_name:
            continue
        rows.append(
            {
                "Support": r["Support"],
                "Code ISIN": r["Code ISIN"],
                "Type": r["Type"],
                "Encours actuel (€)": r["Encours"],
                "Réinvest (%)": 0.0,
                "Statut": "Contrat",
            }
        )
    return pd.DataFrame(rows, columns=REINVEST_COLUMNS)


def _append_reinvest_support(state_key: str, nom: str, isin: str, typ: str = "OPC") -> tuple[bool, str]:
    df_cur = ss["arbprog_reinvest_tables"][state_key].copy()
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
    ss["arbprog_reinvest_tables"][state_key] = pd.concat([df_cur, new_row], ignore_index=True)
    return True, f"Support « {clean_nom or clean_isin} » ajouté aux supports cibles."


render_operation_header(
    "⏳ Arbitrage progressif",
    "Programmez des arbitrages progressifs d'un support d'attente vers vos supports cibles et pré-remplissez le E-Formulaire Suravenir (IPRO1).",
)

# ---------------------------------------------------------------------------
# 1. Client & Contrat
# ---------------------------------------------------------------------------
op_ctx = render_operation_contract_selector("arbprog")
client_name = op_ctx["selected_client"]
contrat_num = op_ctx["selected_contrat_num"]
contrat_id_full = op_ctx["numero_contrat_proxeema"]
contrat_label = op_ctx["contrat_nom"]
enveloppe = op_ctx["enveloppe_nom"]
partenaire = op_ctx["partenaire_nom"]
valorisation_totale = op_ctx["valorisation_export"]
is_suravenir = op_ctx["is_suravenir"]
df_allocations = ss.get("df_allocations", pd.DataFrame())
df_alloc_client = op_ctx["df_alloc_contract"]

contract_lines = _build_contract_lines(df_alloc_client)
if not contract_lines:
    st.warning("Ce contrat ne comporte aucune ligne valorisée dans les exports Proxeema.")
    st.stop()

state_key = op_ctx["contract_key"]
ss.setdefault("arbprog_reinvest_tables", {})
ss.setdefault("arbprog_reinvest_ver", {})
ss.setdefault("arbprog_eform_ctx", {})
ss.setdefault("arbprog_eform_env", {})
ss.setdefault("arbprog_followups", {})
ss.setdefault("arbprog_followup_urls", {})

# ---------------------------------------------------------------------------
# 2. Paramètres du programme
# ---------------------------------------------------------------------------
st.divider()
st.subheader("2. Paramètres du programme")

operation_type = st.radio(
    "Type d'opération sur le contrat",
    options=["Mise en place", "Modification", "Suppression"],
    horizontal=True,
    key=f"arbprog_optype_{state_key}",
)

source_options = [
    f"{r['Support']} ({r['Code ISIN']}) — {_format_eur(r['Encours'])}"
    for r in contract_lines
]
default_src_idx = _pick_default_source_idx(contract_lines)

col_src, col_per, col_amt, col_nb, col_dt = st.columns([2.2, 1.0, 1.0, 0.9, 1.1])
with col_src:
    selected_src_label = st.selectbox(
        "Support source (désinvesti à chaque échéance)",
        options=source_options,
        index=default_src_idx,
        key=f"arbprog_src_{state_key}",
    )
src_idx = source_options.index(selected_src_label)
source_line = contract_lines[src_idx]
source_isin = source_line["Code ISIN"]
source_name = source_line["Support"]
source_encours = float(source_line["Encours"])

with col_per:
    periodicite = st.selectbox(
        "Périodicité",
        options=list(PERIOD_MONTHS.keys()),
        index=0,
        key=f"arbprog_per_{state_key}",
    )
with col_amt:
    montant_echeance = float(
        st.number_input(
            "Montant / échéance (€)",
            min_value=50.0,
            max_value=500000.0,
            value=min(500.0, round(source_encours, 2)) if source_encours >= 50.0 else 50.0,
            step=50.0,
            key=f"arbprog_amt_{state_key}",
        )
    )
with col_nb:
    nb_echeances = int(
        st.number_input(
            "Nb d'échéances",
            min_value=2,
            max_value=60,
            value=12,
            step=1,
            key=f"arbprog_nb_{state_key}",
        )
    )
with col_dt:
    date_debut = st.date_input(
        "1ère échéance",
        value=_default_first_date(),
        format="DD/MM/YYYY",
        key=f"arbprog_dt_{state_key}",
    )

total_programme = round(montant_echeance * nb_echeances, 2)
pct_source_conso = (total_programme / source_encours * 100.0) if source_encours > 0 else 0.0
step_months = PERIOD_MONTHS[periodicite]
date_fin = _add_months(date_debut, step_months * (nb_echeances - 1))

k1, k2, k3, k4 = st.columns(4)
k1.metric("Encours support source", _format_eur(source_encours))
k2.metric("Total programmé", _format_eur(total_programme))
k3.metric("Part de la ligne source arbitrée", f"{pct_source_conso:.1f} %")
k4.metric("Dernière échéance estimée", date_fin.strftime("%d/%m/%Y"))

if total_programme > source_encours + 0.01:
    st.warning(
        f"⚠️ Le montant total programmé ({_format_eur(total_programme)}) dépasse l'encours actuel du support "
        f"source ({_format_eur(source_encours)}). Les échéances dépassant le solde seront plafonnées dans la simulation."
    )

# ---------------------------------------------------------------------------
# 2. Supports cibles (Réinvestissement)
# ---------------------------------------------------------------------------
reinvest_init_key = f"{state_key}::{source_isin or source_name}"
if state_key not in ss["arbprog_reinvest_tables"] or ss.get("arbprog_src_init_key") != reinvest_init_key:
    ss["arbprog_reinvest_tables"][state_key] = _build_initial_reinvest_df(contract_lines, source_isin, source_name)
    ss["arbprog_src_init_key"] = reinvest_init_key
    ss["arbprog_reinvest_ver"].setdefault(state_key, 0)

st.divider()
st.subheader("3. Répartition cible")
st.caption("Indiquez la répartition en % sur les supports cibles (la somme doit valoir **100 %**).")

applied_arbprog_ml = render_model_list_picker(
    "dynamisation_progressive",
    f"arbprog_ml_{state_key}",
    ss["arbprog_reinvest_tables"][state_key],
    pct_col="Réinvest (%)",
    exclude_isins={source_isin} if source_isin else None,
    exclude_names={source_name} if source_name else None,
    contrat_label=contrat_label,
)
if applied_arbprog_ml is not None:
    ss["arbprog_reinvest_tables"][state_key] = applied_arbprog_ml[0]
    ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
    st.rerun()

col_r1, col_r2, col_r3 = st.columns([1.1, 1.0, 1.1])
with col_r1:
    if st.button("🟰 Équipondérer", use_container_width=True, key=f"arbprog_eq_{state_key}"):
        df_tmp = ss["arbprog_reinvest_tables"][state_key].copy()
        if not df_tmp.empty:
            open_mask = ~df_tmp["Statut"].map(is_blocked_status_label)
            pcts = pd.to_numeric(df_tmp["Réinvest (%)"], errors="coerce").fillna(0.0).clip(lower=0.0)
            active_mask = open_mask & (pcts > 0)
            if active_mask.any():
                df_tmp["Réinvest (%)"] = 0.0
                df_tmp.loc[active_mask, "Réinvest (%)"] = _normalize_pct_series(pcts[active_mask].tolist())
            elif open_mask.any():
                df_tmp["Réinvest (%)"] = 0.0
                df_tmp.loc[open_mask, "Réinvest (%)"] = _normalize_pct_series([1.0] * int(open_mask.sum()))
            ss["arbprog_reinvest_tables"][state_key] = df_tmp
            ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
            st.rerun()
with col_r2:
    if st.button("🔄 Tout à 0 %", use_container_width=True, key=f"arbprog_zero_{state_key}"):
        df_tmp = ss["arbprog_reinvest_tables"][state_key].copy()
        if not df_tmp.empty:
            df_tmp["Réinvest (%)"] = 0.0
            ss["arbprog_reinvest_tables"][state_key] = df_tmp
            ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
            st.rerun()
with col_r3:
    if st.button("↩️ Réinitialiser", use_container_width=True, key=f"arbprog_reset_{state_key}"):
        ss["arbprog_reinvest_tables"][state_key] = _build_initial_reinvest_df(contract_lines, source_isin, source_name)
        ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
        st.rerun()

blocked_flash_aprog = ss.pop(f"arbprog_blocked_flash_{state_key}", None)
if blocked_flash_aprog:
    st.warning(str(blocked_flash_aprog))

df_ap_enforced, ap_blocked_info, ap_pre_blocked = enforce_eligibility_on_allocation_df(
    ss["arbprog_reinvest_tables"][state_key],
    contrat_label=contrat_label,
    pct_col="Réinvest (%)",
)
if ap_pre_blocked:
    ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
ss["arbprog_reinvest_tables"][state_key] = df_ap_enforced

ed_ver = ss["arbprog_reinvest_ver"].get(state_key, 0)
df_reinvest_edited = st.data_editor(
    ss["arbprog_reinvest_tables"][state_key],
    use_container_width=True,
    hide_index=True,
    num_rows="fixed",
    key=f"arbprog_reinvest_editor_{state_key}_v{ed_ver}",
    column_config={
        "Support": st.column_config.TextColumn(disabled=True),
        "Code ISIN": st.column_config.TextColumn(disabled=True),
        "Type": st.column_config.TextColumn(disabled=True),
        "Encours actuel (€)": st.column_config.NumberColumn(format="%.2f €", disabled=True),
        "Réinvest (%)": st.column_config.NumberColumn(min_value=0.0, max_value=100.0, step=1.0, format="%.2f %%"),
        "Statut": st.column_config.TextColumn(disabled=True),
    },
)
df_reinvest_edited, ap_blocked_post, ap_blocked_edit = enforce_eligibility_on_allocation_df(
    df_reinvest_edited,
    contrat_label=contrat_label,
    pct_col="Réinvest (%)",
)
if ap_blocked_edit:
    blocked_names = ", ".join(f"{b['Support']} ({b['statut_label']})" for b in ap_blocked_post if b["had_positive_pct"])
    ss["arbprog_reinvest_tables"][state_key] = df_reinvest_edited.copy()
    ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
    ss[f"arbprog_blocked_flash_{state_key}"] = (
        f"🚫 Saisie bloquée et remise à 0 % sur support(s) fermé(s) ou indisponible(s) pour ce contrat : {blocked_names}."
    )
    st.rerun()
ss["arbprog_reinvest_tables"][state_key] = df_reinvest_edited.copy()

if ap_blocked_post:
    blocked_list_str = ", ".join(f"{b['Support']} ({b['statut_label']})" for b in ap_blocked_post)
    st.warning(
        f"⚠️ Support(s) bloqué(s) à 0 % car fermé(s) ou indisponible(s) sur **{contrat_label}** : {blocked_list_str}."
    )

reinvest_pcts = pd.to_numeric(df_reinvest_edited["Réinvest (%)"], errors="coerce").fillna(0.0).clip(lower=0.0)
total_reinvest_pct = round(float(reinvest_pcts.sum()), 2)
if abs(total_reinvest_pct - 100.0) <= 0.05:
    st.success(f"Somme réinvestissement : **{total_reinvest_pct:.2f} %**")
else:
    st.warning(f"Somme réinvestissement : **{total_reinvest_pct:.2f} %** (cible : **100,00 %**)")

with st.expander("➕ Ajouter un support cible (catalogue, portefeuille ou Quantalys)"):
    tab_cat, tab_ptf, tab_q = st.tabs(["Catalogue interne", "Portefeuille global", "Recherche Quantalys"])
    with tab_cat:
        cat_funds = _load_catalogue_funds()
        if cat_funds:
            cat_opts = [f"{f['Nom']} ({f['Code ISIN']})" for f in cat_funds]
            chosen_cat = st.selectbox("Support du catalogue", options=cat_opts, key=f"arbprog_cat_{state_key}")
            if st.button("Ajouter ce support (catalogue)", key=f"arbprog_add_cat_{state_key}"):
                f_sel = cat_funds[cat_opts.index(chosen_cat)]
                ok, msg = _append_reinvest_support(state_key, f_sel["Nom"], f_sel["Code ISIN"])
                if ok:
                    ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(msg)
        else:
            st.caption("Catalogue `defaults/fonds_catalogue.json` vide.")

    with tab_ptf:
        if not df_allocations.empty:
            ptf_unique = (
                df_allocations[["Support", "Code ISIN", "Type"]]
                .dropna(subset=["Support"])
                .drop_duplicates(subset=["Code ISIN", "Support"])
                .sort_values("Support")
            )
            ptf_opts = [f"{r['Support']} ({r['Code ISIN']})" for _, r in ptf_unique.iterrows()]
            chosen_ptf = st.selectbox("Support présent dans vos contrats", options=ptf_opts, key=f"arbprog_ptf_{state_key}")
            if st.button("Ajouter ce support (portefeuille)", key=f"arbprog_add_ptf_{state_key}"):
                r_sel = ptf_unique.iloc[ptf_opts.index(chosen_ptf)]
                ok, msg = _append_reinvest_support(
                    state_key,
                    str(r_sel["Support"]),
                    str(r_sel["Code ISIN"]),
                    str(r_sel.get("Type") or "OPC"),
                )
                if ok:
                    ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_q:
        q_query = st.text_input("Nom ou code ISIN", key=f"arbprog_q_inp_{state_key}", placeholder="Ex: FR001400KAV4 ou Carmignac")
        if st.button("🔍 Rechercher sur Quantalys", key=f"arbprog_q_btn_{state_key}"):
            creds_p = load_proxeema_credentials()
            if not creds_p["username"] or not creds_p["password"]:
                st.error("Identifiants Proxeema / Quantalys requis dans DONNEES → Import données.")
            else:
                try:
                    hits = search_quantalys_funds(creds_p["username"], creds_p["password"], q_query, max_results=20)
                    ss[f"arbprog_q_hits_{state_key}"] = hits
                except Exception as exc:
                    st.error(f"Erreur recherche Quantalys : {exc}")
        hits = ss.get(f"arbprog_q_hits_{state_key}") or []
        if hits:
            hit_opts = [f"{h.get('nom')} ({h.get('isin')}) — {h.get('categorie', '')}" for h in hits]
            chosen_hit = st.selectbox("Résultats Quantalys", options=hit_opts, key=f"arbprog_q_sel_{state_key}")
            if st.button("Ajouter le support Quantalys", key=f"arbprog_add_q_{state_key}"):
                h_sel = hits[hit_opts.index(chosen_hit)]
                ok, msg = _append_reinvest_support(state_key, str(h_sel.get("nom") or ""), str(h_sel.get("isin") or ""))
                if ok:
                    ss["arbprog_reinvest_ver"][state_key] = ss["arbprog_reinvest_ver"].get(state_key, 0) + 1
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(msg)

# ---------------------------------------------------------------------------
# 4. Simulation & Extranet
# ---------------------------------------------------------------------------
target_lines = []
for idx, row in df_reinvest_edited.iterrows():
    pct = float(pd.to_numeric(row.get("Réinvest (%)"), errors="coerce") or 0.0)
    if pct > 0:
        target_lines.append(
            {
                "Support": str(row.get("Support") or "").strip(),
                "Code ISIN": str(row.get("Code ISIN") or "").strip().upper(),
                "Type": str(row.get("Type") or "OPC").strip(),
                "Pourcentage": round(pct, 2),
            }
        )

st.divider()
st.subheader("4. Simulation & Extranet")

tab_sim, tab_eform, tab_suivi = st.tabs(
    [
        "📊 Simulation & Échéancier",
        "🏦 E-Formulaire Suravenir (DocuSign)",
        "📋 Suivi des demandes",
    ]
)

contract_ref_surav = contrat_id_full or contrat_num
docusign_ready = (operation_type == "Suppression") or (bool(target_lines) and abs(total_reinvest_pct - 100.0) <= 0.05)
effective_total_amt = round(min(total_programme, source_encours), 2)
docusign_params = {
    "operation_type": operation_type,
    "montant_global": effective_total_amt,
    "periodicite": periodicite,
    "nb_arbitrages": nb_echeances,
    "first_month": f"{date_debut.month:02d}",
    "first_year": f"{date_debut.year:04d}",
    "supports_depart": [
        {
            "nom": source_name,
            "isin": source_isin,
            "montant": effective_total_amt,
        }
    ],
    "supports_arrivee": [
        {
            "nom": t["Support"],
            "isin": t["Code ISIN"],
            "pourcentage": t["Pourcentage"],
        }
        for t in target_lines
    ],
}

with tab_sim:
    if not target_lines or abs(total_reinvest_pct - 100.0) > 0.05:
        st.info("Renseignez au moins un support cible dont la somme vaut 100 % pour afficher la simulation complète.")
    else:
        schedule_rows = []
        remaining_src = source_encours
        invested_by_target = {(t["Code ISIN"] or t["Support"]): 0.0 for t in target_lines}

        for n in range(1, nb_echeances + 1):
            d_ech = _add_months(date_debut, step_months * (n - 1))
            amt = round(min(montant_echeance, max(remaining_src, 0.0)), 2)
            remaining_src = round(remaining_src - amt, 2)
            row_s = {
                "Échéance": n,
                "Date": d_ech.strftime("%d/%m/%Y"),
                "Montant arbitré (€)": amt,
                "Solde source restant (€)": remaining_src,
            }
            for t in target_lines:
                key_t = t["Code ISIN"] or t["Support"]
                part_t = round(amt * t["Pourcentage"] / 100.0, 2)
                invested_by_target[key_t] = round(invested_by_target[key_t] + part_t, 2)
                row_s[f"→ {t['Support'][:26]} ({t['Pourcentage']:.0f}%)"] = part_t
            schedule_rows.append(row_s)

        total_real_arbitre = round(source_encours - remaining_src, 2)
        by_key: dict[str, dict] = {}
        for r in contract_lines:
            k = r["Code ISIN"] or r["Support"]
            by_key[k] = {
                "Support": r["Support"],
                "Code ISIN": r["Code ISIN"],
                "Encours avant (€)": r["Encours"],
                "Flux net (€)": 0.0,
            }
        src_k = source_isin or source_name
        by_key[src_k]["Flux net (€)"] = round(by_key[src_k]["Flux net (€)"] - total_real_arbitre, 2)
        for t in target_lines:
            tk = t["Code ISIN"] or t["Support"]
            add_val = invested_by_target.get(tk, 0.0)
            if tk in by_key:
                by_key[tk]["Flux net (€)"] = round(by_key[tk]["Flux net (€)"] + add_val, 2)
            else:
                by_key[tk] = {
                    "Support": t["Support"],
                    "Code ISIN": t["Code ISIN"],
                    "Encours avant (€)": 0.0,
                    "Flux net (€)": round(add_val, 2),
                }

        tot_avant = round(sum(v["Encours avant (€)"] for v in by_key.values()), 2)
        comp_rows = []
        for v in by_key.values():
            enc_ap = round(max(v["Encours avant (€)"] + v["Flux net (€)"], 0.0), 2)
            p_av = (v["Encours avant (€)"] / tot_avant * 100.0) if tot_avant > 0 else 0.0
            p_ap = (enc_ap / tot_avant * 100.0) if tot_avant > 0 else 0.0
            comp_rows.append(
                {
                    "Support": v["Support"],
                    "Code ISIN": v["Code ISIN"],
                    "Encours avant (€)": v["Encours avant (€)"],
                    "Poids avant (%)": round(p_av, 2),
                    "Flux total programmé (€)": v["Flux net (€)"],
                    "Encours après (€)": enc_ap,
                    "Poids après (%)": round(p_ap, 2),
                }
            )
        df_comp = pd.DataFrame(comp_rows).sort_values("Encours après (€)", ascending=False).reset_index(drop=True)

        t_sched, t_alloc, t_recap = st.tabs(
            ["📅 Échéancier prévisionnel", "📊 Allocation Avant / Après", "📋 Récapitulatif à reporter dans DocuSign"]
        )
        with t_sched:
            st.dataframe(pd.DataFrame(schedule_rows), use_container_width=True, hide_index=True)

        with t_alloc:
            st.dataframe(df_comp, use_container_width=True, hide_index=True)
            fig = go.Figure(
                data=[
                    go.Bar(name="Avant (%)", x=df_comp["Support"], y=df_comp["Poids avant (%)"]),
                    go.Bar(name="Après programme (%)", x=df_comp["Support"], y=df_comp["Poids après (%)"]),
                ]
            )
            fig.update_layout(
                barmode="group",
                title="Comparaison de la pondération Avant / Après achèvement du programme",
                yaxis_title="Poids (%)",
                height=400,
            )
            st.plotly_chart(fig, use_container_width=True)

        with t_recap:
            recap_lines = [
                f"Contrat : {contrat_label} ({enveloppe}) — N° {contrat_id_full or contrat_num}",
                f"Titulaire : {client_name}",
                "Option : Investissement progressif (Formulaire E-Signature Suravenir — IPRO1)",
                f"Support source : {source_name} ({source_isin}) — Encours actuel : {_format_eur(source_encours)}",
                f"Périodicité : {periodicite} | Montant par échéance : {_format_eur(montant_echeance)} | Durée : {nb_echeances} échéances",
                f"1ère échéance souhaitée : {date_debut.strftime('%d/%m/%Y')} (Fin estimée : {date_fin.strftime('%d/%m/%Y')})",
                f"Montant total programmé : {_format_eur(total_real_arbitre)}",
                "Supports cibles :",
                *[f"  - {t['Support']} ({t['Code ISIN']}) : {t['Pourcentage']:.2f} %" for t in target_lines],
            ]
            st.code("\n".join(recap_lines), language="text")

surav_creds = load_suravenir_credentials() if is_suravenir else {}
has_surav_creds = bool(surav_creds.get("username") and surav_creds.get("password"))

with tab_eform:
    if not is_suravenir:
        st.info(f"Contrat partenaire « {partenaire} » : l'envoi au Formulaire E-Signature Suravenir est disponible uniquement pour les contrats Suravenir.")
    elif not has_surav_creds:
        st.warning("Identifiants Oriadys Suravenir non configurés. Rendez-vous dans DONNEES → Import données pour les mémoriser.")
    else:
        st.caption(
            "Le formulaire est généré dans Oriadys (`motifDemande: IPRO1`) puis pré-rempli automatiquement dans Chrome "
            "(Page 3 : type d'opération, montant global, périodicité, nombre d'échéances, 05/MM/AAAA ; "
            "Page 4 : support(s) de départ + supports cibles). Rien n'est signé ni envoyé automatiquement."
        )

        col_b1, col_b2, col_b3 = st.columns([1.0, 1.35, 1.15])
        with col_b1:
            check_clicked = st.button(
                "🔍 Vérifier l'éligibilité E-Formulaire",
                use_container_width=True,
                key=f"arbprog_chk_{state_key}",
            )
        with col_b2:
            autofill_generate_clicked = st.button(
                "🤖 Générer & pré-remplir dans Chrome (sans signer)",
                type="primary",
                use_container_width=True,
                disabled=not docusign_ready,
                key=f"arbprog_gen_auto_{state_key}",
            )
        with col_b3:
            create_clicked = st.button(
                "📝 Générer lien DocuSign seul",
                use_container_width=True,
                key=f"arbprog_gen_{state_key}",
            )

        if not docusign_ready:
            st.caption("ℹ️ Complétez la répartition cible à 100 % ci-dessus pour activer le pré-remplissage automatique Chrome.")

        if check_clicked:
            with st.spinner("Vérification du dossier client & contrat sur Oriadys Formulaire E-Signature..."):
                try:
                    ef_ctx = fetch_suravenir_eform_context(
                        surav_creds["username"],
                        surav_creds["password"],
                        contract_ref_surav,
                    )
                    ef_clean = {k: v for k, v in ef_ctx.items() if k != "_internal"}
                    ss["arbprog_eform_ctx"][state_key] = ef_clean
                except Exception as exc:
                    st.error(f"Erreur lors de la vérification Oriadys : {exc}")

        if state_key in ss["arbprog_eform_ctx"]:
            ef_info = ss["arbprog_eform_ctx"][state_key]
            if ef_info.get("is_compliant"):
                st.success(
                    f"✅ Dossier éligible — Contrat `{ef_info.get('contract_reference')}` "
                    f"({ef_info.get('product_label')}, ouvert le {ef_info.get('souscription_date') or 'N/A'})."
                )
            else:
                st.error(
                    "❌ Client signalé non conforme dans Oriadys : "
                    + "; ".join(str(m) for m in (ef_info.get("compliance_messages") or []))
                )

        if autofill_generate_clicked or create_clicked:
            with st.status("Génération de l'enveloppe DocuSign Investissement progressif (`IPRO1`)...", expanded=True) as status_box:
                try:
                    def _on_prog(step: int, total: int, msg: str):
                        st.write(f"Étape {step}/{total} — {msg}")

                    res_env = create_suravenir_eform_envelope(
                        surav_creds["username"],
                        surav_creds["password"],
                        contract_ref_surav,
                        motif_code="IPRO1",
                        dry_run=False,
                        progress_callback=_on_prog,
                    )
                    ss["arbprog_eform_env"][state_key] = res_env
                    if autofill_generate_clicked:
                        env_uri_now = str(res_env.get("envelope_uri") or "").strip()
                        if not env_uri_now:
                            raise RuntimeError("URL DocuSign non renvoyée par Suravenir.")
                        st.write("🤖 Ouverture de Chrome et pré-remplissage automatique du formulaire DocuSign...")
                        af_res = launch_chrome_and_autofill_docusign_ipro1(env_uri_now, docusign_params)
                        res_env["autofill_result"] = af_res
                        if not af_res.get("ok"):
                            raise RuntimeError(str(af_res.get("error") or "Échec du pré-remplissage DocuSign"))
                        status_box.update(label="Formulaire DocuSign généré et pré-rempli dans Chrome !", state="complete")
                    else:
                        status_box.update(label="Formulaire E-Signature généré avec succès !", state="complete")
                except Exception as exc:
                    status_box.update(label="Échec lors de la génération / du pré-remplissage", state="error")
                    st.error(f"Erreur Oriadys / DocuSign : {exc}")

        if state_key in ss["arbprog_eform_env"]:
            env_res = ss["arbprog_eform_env"][state_key]
            env_uri = str(env_res.get("envelope_uri") or "").strip()
            env_id = str(env_res.get("envelope_id") or "").strip()
            st.success(
                f"✅ Enveloppe E-Signature prête pour `{env_res.get('contract_reference')}`"
                + (f" (ID : `{env_id}`)" if env_id else "")
                + "."
            )
            af_res = env_res.get("autofill_result")
            if isinstance(af_res, dict) and af_res.get("ok"):
                st.info(
                    f"✍️ **{af_res.get('filled_count', 0)} rubrique(s) pré-remplies automatiquement dans Chrome.** "
                    "Relisez le formulaire dans la fenêtre Chrome ouverte puis cliquez vous-même sur Signature / Terminer."
                )
                with st.expander("Voir les champs remplis automatiquement"):
                    for line in af_res.get("filled_summary") or []:
                        st.write(f"- {line}")
                    for warn in af_res.get("warnings") or []:
                        st.warning(warn)

            col_link1, col_link2 = st.columns(2)
            with col_link1:
                if env_uri:
                    st.link_button("✍️ Ouvrir le lien DocuSign dans votre navigateur", env_uri, use_container_width=True)
            with col_link2:
                if env_uri and st.button(
                    "🤖 Pré-remplir ce lien dans Chrome (sans signer)",
                    use_container_width=True,
                    disabled=not docusign_ready,
                    key=f"arbprog_re_af_{state_key}",
                ):
                    with st.spinner("Ouverture de Chrome et pré-remplissage DocuSign..."):
                        try:
                            af_again = launch_chrome_and_autofill_docusign_ipro1(env_uri, docusign_params)
                            env_res["autofill_result"] = af_again
                            if not af_again.get("ok"):
                                st.error(str(af_again.get("error") or "Échec du pré-remplissage"))
                            else:
                                st.rerun()
                        except Exception as exc:
                            st.error(f"Erreur pré-remplissage Chrome : {exc}")
            st.caption(
                "Tant que vous n'avez pas complété et signé le formulaire dans DocuSign, rien n'est transmis au client."
            )

with tab_suivi:
    if not is_suravenir:
        st.info("Le suivi des demandes E-Formulaire est disponible uniquement pour les contrats Suravenir.")
    elif not has_surav_creds:
        st.warning("Identifiants Oriadys Suravenir non configurés. Rendez-vous dans DONNEES → Import données pour les mémoriser.")
    else:
        col_f1, col_f2 = st.columns([1.4, 2.6])
        with col_f1:
            only_contract_fu = st.checkbox(
                "Filtrer sur ce contrat uniquement",
                value=True,
                key=f"arbprog_fu_only_{state_key}",
            )
        with col_f2:
            load_fu_clicked = st.button(
                "🔄 Charger le suivi des demandes E-Formulaire",
                key=f"arbprog_fu_btn_{state_key}",
            )

        if load_fu_clicked:
            with st.spinner("Chargement du suivi des demandes sur Oriadys..."):
                try:
                    fu_rows = fetch_suravenir_eform_followups(
                        surav_creds["username"],
                        surav_creds["password"],
                        form_type="SE",
                        contract_reference=contract_ref_surav if only_contract_fu else None,
                    )
                    ss["arbprog_followups"][state_key] = fu_rows
                except Exception as exc:
                    st.error(f"Erreur chargement suivi E-Formulaire : {exc}")

        if state_key in ss["arbprog_followups"]:
            fu_rows = ss["arbprog_followups"][state_key]
            if not fu_rows:
                st.info("Aucune demande E-Formulaire trouvée pour ce filtre.")
            else:
                df_fu = pd.DataFrame(
                    [
                        {
                            "Date": r.get("date_demande"),
                            "Motif": r.get("motif"),
                            "Contrat": r.get("contrat"),
                            "Client": r.get("client_nom"),
                            "Statut": r.get("statut"),
                            "Enveloppe ID": r.get("envelope_id"),
                        }
                        for r in fu_rows
                    ]
                )
                st.dataframe(df_fu, use_container_width=True, hide_index=True)

                in_progress = [r for r in fu_rows if r.get("envelope_id") and "COURS" in str(r.get("statut") or "").upper()]
                if in_progress:
                    opt_fu = [
                        f"{r.get('contrat')} — {r.get('motif')} ({r.get('date_demande')}) [{r.get('envelope_id')[:8]}…]"
                        for r in in_progress
                    ]
                    sel_fu = st.selectbox("Reprendre une demande en cours", options=opt_fu, key=f"arbprog_fu_sel_{state_key}")
                    chosen_fu = in_progress[opt_fu.index(sel_fu)]
                    if st.button("🔗 Obtenir le lien DocuSign de cette demande", key=f"arbprog_fu_link_{state_key}"):
                        try:
                            url_fu = get_suravenir_eform_envelope_url(
                                surav_creds["username"],
                                surav_creds["password"],
                                envelope_id=chosen_fu["envelope_id"],
                                external_person_id=chosen_fu["external_person_id"],
                                motif_code="IPRO1",
                                partner_code=chosen_fu.get("partner_code"),
                            )
                            ss["arbprog_followup_urls"][state_key] = url_fu
                        except Exception as exc:
                            st.error(f"Impossible de récupérer le lien DocuSign : {exc}")

                    if ss["arbprog_followup_urls"].get(state_key):
                        col_fu1, col_fu2 = st.columns(2)
                        with col_fu1:
                            st.link_button(
                                "✍️ Ouvrir la demande DocuSign",
                                ss["arbprog_followup_urls"][state_key],
                                use_container_width=True,
                            )
                        with col_fu2:
                            if st.button(
                                "🤖 Pré-remplir cette demande dans Chrome",
                                use_container_width=True,
                                disabled=not docusign_ready,
                                key=f"arbprog_fu_af_{state_key}",
                            ):
                                with st.spinner("Ouverture de Chrome et pré-remplissage DocuSign..."):
                                    try:
                                        af_fu = launch_chrome_and_autofill_docusign_ipro1(
                                            ss["arbprog_followup_urls"][state_key],
                                            docusign_params,
                                        )
                                        if af_fu.get("ok"):
                                            st.success(f"✅ {af_fu.get('filled_count', 0)} rubrique(s) pré-remplies dans Chrome.")
                                        else:
                                            st.error(str(af_fu.get("error") or "Échec du pré-remplissage"))
                                    except Exception as exc:
                                        st.error(f"Erreur pré-remplissage Chrome : {exc}")
