from __future__ import annotations

import datetime as dt
import json

import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from config import FONDS_CATALOGUE_FILE
from data_loader import to_numeric_amount
from fiche_conseil_vp_ui import render_fiche_conseil_vp_section
from fonds_modeles_utils import (
    enforce_eligibility_on_allocation_df,
    is_blocked_status_label,
    render_model_list_picker,
)
from operations_ui import (
    render_credentials_fallback,
    render_extranet_security_caption,
    render_operation_contract_selector,
    render_operation_header,
    render_per_deductibility_controls,
    render_rib_selector,
)
from proxeema_client import (
    ApicilOtpRequiredError,
    delete_apicil_vp_draft,
    fetch_apicil_vp_context,
    fetch_suravenir_vp_context,
    load_apicil_credentials,
    load_proxeema_credentials,
    load_suravenir_credentials,
    prepare_and_save_apicil_vp_draft,
    prepare_and_save_suravenir_vp_draft,
    resend_apicil_otp,
    search_quantalys_funds,
    suspend_apicil_vp_draft,
    suspend_suravenir_vp_draft,
)

APICIL_ORIGINE_FONDS_OPTIONS: dict[str, str] = {
    "ofRevenusPro": "Revenus professionnels",
    "ofAutresPlacements": "Autres placements",
    "ofVenteImmobiliere": "Vente immobilière",
    "ofCessionActifs": "Cession d'actifs professionnels",
    "ofBiensMobiliers": "Cession de biens mobiliers",
    "ofSuccessionDonation": "Succession / Donation",
    "ofDonation": "Donation",
    "ofTresorerieEntreprise": "Trésorerie d'entreprise",
    "ofAutre": "Autre (à préciser)",
}

TABLE_COLUMNS = [
    "Support",
    "Code ISIN",
    "Type",
    "Encours actuel (€)",
    "Poids actuel (%)",
    "Versement (%)",
    "Statut",
]

PERIODICITY_LABELS = {
    "MENSUELLE": "Mensuelle (12 / an)",
    "TRIMESTRIELLE": "Trimestrielle (4 / an)",
    "SEMESTRIELLE": "Semestrielle (2 / an)",
    "ANNUELLE": "Annuelle (1 / an)",
}
PERIODICITY_FACTORS = {
    "MENSUELLE": 12,
    "TRIMESTRIELLE": 4,
    "SEMESTRIELLE": 2,
    "ANNUELLE": 1,
}

DEFAULT_SURAVENIR_PER_REGIMES = [
    {"codeRegimeFiscal": "1", "libelleRegimeFiscal": "Article 163 quatervicies du CGI"},
    {"codeRegimeFiscal": "2", "libelleRegimeFiscal": "Article 154 bis du CGI (TNS non Agricoles)"},
    {"codeRegimeFiscal": "3", "libelleRegimeFiscal": "Article 154 bis-O A du CGI (TNS Agricoles)"},
]


def _load_catalogue_funds() -> list[dict]:
    if not FONDS_CATALOGUE_FILE.exists():
        return []
    try:
        data = json.loads(FONDS_CATALOGUE_FILE.read_text(encoding="utf-8"))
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


def _default_next_vp_date() -> dt.date:
    today = dt.date.today()
    year = today.year + (1 if today.month == 12 else 0)
    month = 1 if today.month == 12 else today.month + 1
    return dt.date(year, month, 10)


def _parse_iso_date_or_default(raw_val: object, fallback: dt.date) -> dt.date:
    txt = str(raw_val or "").strip()[:10]
    if len(txt) == 10:
        try:
            parsed = dt.date.fromisoformat(txt)
            if parsed >= dt.date.today():
                return parsed
        except ValueError:
            pass
    return fallback


def _normalize_pct_series(weights: list[float]) -> list[float]:
    total = sum(max(w, 0.0) for w in weights)
    if total <= 0:
        return [0.0 for _ in weights]
    scaled = [round(max(w, 0.0) / total * 100.0, 2) for w in weights]
    diff = round(100.0 - sum(scaled), 2)
    for i in range(len(scaled) - 1, -1, -1):
        if scaled[i] > 0:
            scaled[i] = round(max(0.0, scaled[i] + diff), 2)
            break
    return scaled


def _build_empty_vp_df() -> pd.DataFrame:
    return pd.DataFrame(columns=TABLE_COLUMNS)


def _build_initial_contract_df(df_alloc_contract: pd.DataFrame) -> pd.DataFrame:
    if df_alloc_contract.empty:
        return pd.DataFrame(columns=TABLE_COLUMNS)

    df_tmp = df_alloc_contract.copy()
    df_tmp["_encours"] = to_numeric_amount(df_tmp["Encours en €"]).fillna(0.0)
    total_encours = float(df_tmp["_encours"].sum())

    rows = []
    for _, row in df_tmp.iterrows():
        enc = float(row["_encours"])
        poids = round((enc / total_encours * 100.0), 2) if total_encours > 0 else 0.0
        rows.append(
            {
                "Support": str(row.get("Support") or "").strip(),
                "Code ISIN": str(row.get("Code ISIN") or "").strip().upper(),
                "Type": str(row.get("Type") or "").strip(),
                "Encours actuel (€)": round(enc, 2),
                "Poids actuel (%)": poids,
                "Versement (%)": 0.0,
                "Statut": "Contrat",
            }
        )
    return pd.DataFrame(rows, columns=TABLE_COLUMNS).sort_values(
        by="Encours actuel (€)", ascending=False
    ).reset_index(drop=True)


def _append_support_to_contract(
    contract_key: str,
    nom: str,
    isin: str,
    typ: str = "OPC",
) -> tuple[bool, str]:
    clean_nom = str(nom or "").strip()
    clean_isin = str(isin or "").strip().upper()
    if not clean_nom and not clean_isin:
        return False, "Veuillez saisir au moins un nom ou un code ISIN."

    df_cur = ss["vp_tables"].get(contract_key, pd.DataFrame(columns=TABLE_COLUMNS)).copy()
    if clean_isin and (df_cur["Code ISIN"].astype(str).str.upper() == clean_isin).any():
        return False, f"Le support {clean_isin} est déjà présent dans le tableau."
    if clean_nom and (df_cur["Support"].astype(str).str.casefold() == clean_nom.casefold()).any():
        return False, f"Le support « {clean_nom} » est déjà présent dans le tableau."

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
    ss["vp_tables"][contract_key] = pd.concat([df_cur, new_row], ignore_index=True)
    return True, f"Support « {clean_nom or clean_isin} » ajouté à la répartition."


def _apply_active_vp_supports(contract_key: str, active_vp: dict) -> int:
    vp_supports = active_vp.get("listeSupport") or []
    if not vp_supports:
        return 0
    df_cur = ss["vp_tables"].get(contract_key, pd.DataFrame(columns=TABLE_COLUMNS)).copy()
    df_cur["Versement (%)"] = 0.0
    applied = 0
    for sup in vp_supports:
        isin = str(sup.get("codeISIN") or "").strip().upper()
        nom = str(sup.get("libelleSupport") or "").strip()
        pct = round(float(sup.get("pourcentageRepartition") or 0.0), 2)
        if pct <= 0:
            continue
        matched_idx = None
        if isin:
            hits = df_cur.index[df_cur["Code ISIN"].astype(str).str.upper() == isin].tolist()
            if hits:
                matched_idx = hits[0]
        if matched_idx is None and nom:
            hits = df_cur.index[df_cur["Support"].astype(str).str.casefold() == nom.casefold()].tolist()
            if hits:
                matched_idx = hits[0]
        if matched_idx is not None:
            df_cur.at[matched_idx, "Versement (%)"] = pct
        else:
            cat = str((sup.get("categorieSupport") or {}).get("libelleCategorie") or "OPC").strip()
            new_row = pd.DataFrame(
                [
                    {
                        "Support": nom or isin,
                        "Code ISIN": isin,
                        "Type": cat,
                        "Encours actuel (€)": 0.0,
                        "Poids actuel (%)": 0.0,
                        "Versement (%)": pct,
                        "Statut": "Ajouté",
                    }
                ]
            )
            df_cur = pd.concat([df_cur, new_row], ignore_index=True)
        applied += 1
    ss["vp_tables"][contract_key] = df_cur.reset_index(drop=True)
    return applied


def _get_effective_suravenir_credentials(manual_user: str, manual_pass: str) -> tuple[str, str]:
    creds = load_suravenir_credentials()
    if creds and creds.get("username") and creds.get("password"):
        return creds["username"], creds["password"]
    return manual_user.strip(), manual_pass


def _get_effective_apicil_credentials(manual_user: str, manual_pass: str) -> tuple[str, str]:
    creds = load_apicil_credentials()
    if creds and creds.get("username") and creds.get("password"):
        return creds["username"], creds["password"]
    return manual_user.strip(), manual_pass


def _sanitize_apicil_ctx_for_state(ctx: dict) -> dict:
    return {k: v for k, v in ctx.items() if k not in ("_session", "_raw_ibans")}


def _apply_active_apicil_vp_supports(contract_key: str, active_vp: dict) -> int:
    vp_supports = active_vp.get("supports") or []
    if not vp_supports:
        return 0
    df_cur = ss["vp_tables"].get(contract_key, pd.DataFrame(columns=TABLE_COLUMNS)).copy()
    df_cur["Versement (%)"] = 0.0
    applied = 0
    for sup in vp_supports:
        isin = str(sup.get("code") or sup.get("isinCode") or "").strip().upper()
        nom = str(sup.get("libelle") or "").strip()
        raw_pct = sup.get("repartition")
        if raw_pct is None:
            raw_pct = sup.get("pourcentage")
        pct = round(float(raw_pct or 0.0), 2)
        if pct <= 0:
            continue
        matched_idx = None
        if isin:
            hits = df_cur.index[df_cur["Code ISIN"].astype(str).str.upper() == isin].tolist()
            if hits:
                matched_idx = hits[0]
        if matched_idx is None and nom:
            hits = df_cur.index[df_cur["Support"].astype(str).str.casefold() == nom.casefold()].tolist()
            if hits:
                matched_idx = hits[0]
        if matched_idx is not None:
            df_cur.at[matched_idx, "Versement (%)"] = pct
        else:
            cls_obj = sup.get("classeActif") if isinstance(sup.get("classeActif"), dict) else {}
            cat = str(cls_obj.get("libelle") or sup.get("typeSupport") or "OPC").strip()
            new_row = pd.DataFrame(
                [
                    {
                        "Support": nom or isin,
                        "Code ISIN": isin,
                        "Type": cat,
                        "Encours actuel (€)": 0.0,
                        "Poids actuel (%)": 0.0,
                        "Versement (%)": pct,
                        "Statut": "Ajouté",
                    }
                ]
            )
            df_cur = pd.concat([df_cur, new_row], ignore_index=True)
        applied += 1
    ss["vp_tables"][contract_key] = df_cur.reset_index(drop=True)
    return applied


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


render_operation_header(
    "🔁 Versement programmé",
    "Mettez en place, modifiez ou suspendez un versement programmé, générez la Fiche Conseil PDF et préparez l'opération en attente.",
)

ss.setdefault("vp_tables", {})
ss.setdefault("vp_include_contract_state", {})
ss.setdefault("vp_editor_ver", {})
ss.setdefault("vp_search_results", [])
ss.setdefault("vp_suravenir_ctx", {})
ss.setdefault("vp_suravenir_last_result", None)
ss.setdefault("vp_suravenir_last_error_debug", None)
ss.setdefault("vp_apicil_ctx", {})
ss.setdefault("vp_apicil_last_result", None)
ss.setdefault("vp_apicil_last_error_debug", None)
ss.setdefault("vp_apicil_otp_pending", None)

# ---------------------------------------------------------------------------
# 1. Client & Contrat
# ---------------------------------------------------------------------------
op_ctx = render_operation_contract_selector("vp")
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
is_suravenir = op_ctx["is_suravenir"]
is_apicil = op_ctx["is_apicil"]

if contract_key not in ss["vp_tables"]:
    ss["vp_tables"][contract_key] = _build_empty_vp_df()

if not is_suravenir and not is_apicil:
    st.caption(
        f"Extranet automatisé disponible pour Suravenir et APICIL (partenaire actuel : {partenaire_nom or 'non renseigné'}). "
        "La Fiche Conseil PDF reste générable ci-dessous."
    )

sura_manual_user = ""
sura_manual_pass = ""
apicil_manual_user = ""
apicil_manual_pass = ""
sura_ctx = None
apicil_ctx = None
active_vp = None
active_apicil_vp = None


def _execute_apicil_vp_action(
    action: str,
    otp_code: str | None = None,
    remember_dev: bool = True,
    action_params: dict | None = None,
) -> None:
    ap_user, ap_pass = _get_effective_apicil_credentials(apicil_manual_user, apicil_manual_pass)
    if not ap_user or not ap_pass:
        st.error("Veuillez d'abord renseigner ou enregistrer vos identifiants APICIL Hub.")
        return

    params = dict(action_params or {})
    try:
        if action == "load_ctx":
            with st.spinner("Lecture du paramétrage VP sur APICIL Hub..."):
                loaded = fetch_apicil_vp_context(
                    ap_user,
                    ap_pass,
                    numero_contrat_proxeema,
                    otp=otp_code,
                    remember_device=remember_dev,
                )
                ss["vp_apicil_ctx"][contract_key] = _sanitize_apicil_ctx_for_state(loaded)
                ss["vp_apicil_last_error_debug"] = None
                ss["vp_apicil_otp_pending"] = None
                st.rerun()

        elif action in ("dry_run", "save_draft"):
            is_dry = action == "dry_run"
            status_lbl = (
                "Contrôle métier VP en cours sur APICIL Hub..."
                if is_dry
                else "Enregistrement du brouillon VP sur APICIL Hub (sans envoi client)..."
            )
            with st.status(status_lbl, expanded=True) as ap_status:
                def _ap_prog(step: int, total: int, msg: str) -> None:
                    ap_status.write(f"Étape {step}/{total} — {msg}")

                res = prepare_and_save_apicil_vp_draft(
                    apicil_username=ap_user,
                    apicil_password=ap_pass,
                    contrat_id=numero_contrat_proxeema,
                    periodicite_versement=params["periodicite"],
                    montant_brut=float(params["montant_brut"]),
                    repartition_fonds=params["repartition_fonds"],
                    quantieme=params.get("quantieme"),
                    taux_frais=float(params.get("taux_frais", 0.0)),
                    origine_fonds_key=params.get("origine_fonds_key", "ofRevenusPro"),
                    origine_fonds_commentaire=params.get("origine_fonds_commentaire"),
                    iban_index=int(params.get("iban_index", 0)),
                    per_deductible=params.get("per_deductible"),
                    per_type_deductibilite=params.get("per_type_deductibilite", "1"),
                    type_signature=params.get("type_signature", "ELECTRONIQUE"),
                    dry_run=is_dry,
                    overwrite_existing=bool(params.get("overwrite_existing", True)),
                    otp=otp_code,
                    remember_device=remember_dev,
                    progress_callback=_ap_prog,
                )
                res["contract_key"] = contract_key
                ss["vp_apicil_last_result"] = res
                ss["vp_apicil_last_error_debug"] = None
                ss["vp_apicil_otp_pending"] = None
                if not is_dry:
                    try:
                        refreshed = fetch_apicil_vp_context(
                            ap_user, ap_pass, numero_contrat_proxeema, remember_device=remember_dev
                        )
                        ss["vp_apicil_ctx"][contract_key] = _sanitize_apicil_ctx_for_state(refreshed)
                    except Exception:
                        pass
                ap_status.update(
                    label="Contrôle VP APICIL validé !" if is_dry else "Brouillon VP enregistré sur APICIL Hub !",
                    state="complete",
                    expanded=False,
                )

        elif action in ("suspend_dry", "suspend_save"):
            is_dry = action == "suspend_dry"
            with st.spinner(
                "Contrôle de la suppression VP sur APICIL..."
                if is_dry
                else "Mise en attente de la suppression VP sur APICIL (sans envoi client)..."
            ):
                res = suspend_apicil_vp_draft(
                    apicil_username=ap_user,
                    apicil_password=ap_pass,
                    contrat_id=numero_contrat_proxeema,
                    type_signature=params.get("type_signature", "ELECTRONIQUE"),
                    dry_run=is_dry,
                    otp=otp_code,
                    remember_device=remember_dev,
                )
                res["contract_key"] = contract_key
                ss["vp_apicil_last_result"] = res
                ss["vp_apicil_last_error_debug"] = None
                ss["vp_apicil_otp_pending"] = None

        elif action == "delete_draft":
            op_id = str(params.get("operation_id") or "").strip()
            with st.spinner(f"Suppression du brouillon VP APICIL #{op_id}..."):
                delete_apicil_vp_draft(
                    ap_user,
                    ap_pass,
                    op_id,
                    supprimer_activite=True,
                    otp=otp_code,
                    remember_device=remember_dev,
                )
                refreshed = fetch_apicil_vp_context(
                    ap_user, ap_pass, numero_contrat_proxeema, remember_device=remember_dev
                )
                ss["vp_apicil_ctx"][contract_key] = _sanitize_apicil_ctx_for_state(refreshed)
                ss["vp_apicil_last_error_debug"] = None
                ss["vp_apicil_otp_pending"] = None
                ss["vp_apicil_last_result"] = None
                st.success(f"Brouillon VP APICIL #{op_id} supprimé.")
                st.rerun()

    except ApicilOtpRequiredError as otp_exc:
        ss["vp_apicil_otp_pending"] = {
            "contract_key": contract_key,
            "action": action,
            "action_params": params,
            "message": otp_exc.message,
        }
        st.warning(f"🔐 Authentification forte APICIL requise : {otp_exc.message}")
    except Exception as exc:
        ss["vp_apicil_otp_pending"] = None
        st.error(f"Erreur APICIL : {exc}")
        dbg = getattr(exc, "debug_info", None)
        if isinstance(dbg, dict) and dbg:
            dbg_copy = dict(dbg)
            dbg_copy["contract_key"] = contract_key
            ss["vp_apicil_last_error_debug"] = dbg_copy
        else:
            ss["vp_apicil_last_error_debug"] = None


def _render_apicil_otp_block() -> None:
    otp_pending = ss.get("vp_apicil_otp_pending")
    if not (isinstance(otp_pending, dict) and otp_pending.get("contract_key") == contract_key):
        return
    with st.container(border=True):
        st.markdown("**🔐 Validation 2FA APICIL requise**")
        st.caption(str(otp_pending.get("message") or "Saisissez le code de sécurité reçu par email/SMS."))
        co1, co2 = st.columns([2, 1.5], vertical_alignment="bottom")
        otp_input = co1.text_input("Code de sécurité APICIL", key=f"vp_apicil_otp_in_{contract_key}")
        rem_dev = co2.checkbox("Mémoriser cet appareil", value=True, key=f"vp_apicil_otp_rem_{contract_key}")
        cb_o1, cb_o2 = st.columns(2)
        if cb_o1.button("✅ Valider le code et continuer", type="primary", use_container_width=True, key=f"vp_apicil_otp_ok_{contract_key}"):
            if not (otp_input or "").strip():
                st.warning("Veuillez saisir le code de sécurité.")
            else:
                _execute_apicil_vp_action(
                    str(otp_pending.get("action") or "load_ctx"),
                    otp_code=otp_input.strip(),
                    remember_dev=rem_dev,
                    action_params=otp_pending.get("action_params"),
                )
        if cb_o2.button("📩 Renvoyer le code", use_container_width=True, key=f"vp_apicil_otp_re_{contract_key}"):
            ap_u, ap_p = _get_effective_apicil_credentials(apicil_manual_user, apicil_manual_pass)
            if ap_u and ap_p:
                try:
                    resend_apicil_otp(ap_u, ap_p)
                    st.success("Nouveau code envoyé par APICIL.")
                except Exception as exc:
                    st.error(f"Impossible de renvoyer le code : {exc}")


if is_suravenir:
    sura_creds_saved = load_suravenir_credentials()
    sura_manual_user, sura_manual_pass = render_credentials_fallback(
        "Oriadys Suravenir", "vp_sura", sura_creds_saved, expanded=False
    )

    sura_ctx = ss["vp_suravenir_ctx"].get(contract_key)
    c_load_sura, c_info_sura = st.columns([1.2, 2.0])
    with c_load_sura:
        load_sura_ctx_clicked = st.button(
            "🔄 Synchroniser Suravenir (VP, RIB & règles)",
            use_container_width=True,
            key=f"vp_load_sura_ctx_{contract_key}",
        )

    if load_sura_ctx_clicked:
        su_user, su_pass = _get_effective_suravenir_credentials(sura_manual_user, sura_manual_pass)
        if not su_user or not su_pass:
            st.error("Veuillez d'abord renseigner ou enregistrer vos identifiants Oriadys Suravenir.")
        else:
            with st.spinner("Lecture du paramétrage VP du contrat sur Oriadys Suravenir..."):
                try:
                    loaded_ctx = fetch_suravenir_vp_context(su_user, su_pass, numero_contrat_proxeema)
                    ss["vp_suravenir_ctx"][contract_key] = loaded_ctx
                    sura_ctx = loaded_ctx
                    st.rerun()
                except Exception as exc:
                    st.error(f"Impossible de lire les paramètres VP Suravenir : {exc}")

    if sura_ctx:
        per_summary = ", ".join(
            f"{p.get('periodicite')} (min {_format_eur(float(p.get('montantMinimum') or 0.0))})"
            for p in (sura_ctx.get("liste_periodicites") or [])
            if p.get("periodicite")
        )
        with c_info_sura:
            st.info(
                f"Cadre : **{sura_ctx.get('cadre_fiscal')}** • "
                f"Frais : **{sura_ctx.get('taux_frais_min', 0.0):.2f} % – {sura_ctx.get('taux_frais_max', 5.0):.2f} %**"
                + (f" • Périodicités : {per_summary}" if per_summary else "")
            )
    else:
        with c_info_sura:
            st.caption(
                "Facultatif mais recommandé : chargez le contexte Oriadys pour voir le VP en cours, "
                "l'IBAN, les minimums par périodicité et les options PER."
            )

    active_vp = (sura_ctx or {}).get("versement_programme_en_cours") if (sura_ctx and sura_ctx.get("has_active_vp")) else None
    if active_vp:
        c_vp_cur1, c_vp_cur2 = st.columns([2.2, 1])
        with c_vp_cur1:
            next_dt_str = str(active_vp.get("dateEffetProchainVersement") or "")[:10]
            last_dt_str = str((sura_ctx or {}).get("date_effet_dernier_vp") or "")[:10]
            active_fee = ((active_vp.get("tauxFrais") or {}).get("tauxFrais"))
            st.success(
                f"VP actif détecté : **{active_vp.get('periodiciteVersement')}** de "
                f"**{_format_eur(float(active_vp.get('montantBrut') or 0.0))}** "
                f"(frais {float(active_fee or 0.0):.2f} %) • Prochain prélèvement : `{next_dt_str}`"
                + (f" • Dernier VP : `{last_dt_str}`" if last_dt_str else "")
            )
        with c_vp_cur2:
            if st.button("📥 Reprendre les supports du VP en cours", use_container_width=True, key=f"vp_copy_cur_{contract_key}"):
                n_applied = _apply_active_vp_supports(contract_key, active_vp)
                ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
                st.toast(f"{n_applied} support(s) repris depuis le VP en cours.")
                st.rerun()

elif is_apicil:
    ap_creds_saved = load_apicil_credentials()
    apicil_manual_user, apicil_manual_pass = render_credentials_fallback(
        "APICIL Hub", "vp_apicil", ap_creds_saved, expanded=False
    )

    apicil_ctx = ss["vp_apicil_ctx"].get(contract_key)
    c_load_ap, c_info_ap = st.columns([1.2, 2.0])
    with c_load_ap:
        if st.button(
            "🔄 Synchroniser APICIL (VP, RIB & règles)",
            use_container_width=True,
            key=f"vp_load_apicil_ctx_{contract_key}",
        ):
            _execute_apicil_vp_action("load_ctx")

    if apicil_ctx:
        mins_ap = apicil_ctx.get("min_by_periodicite") or {}
        mins_str = ", ".join(
            f"{k.title()} min {_format_eur(v)}" for k, v in mins_ap.items() if v > 0
        )
        elig_lbl = "Éligible ✅" if apicil_ctx.get("eligible") else "Non éligible ❌"
        with c_info_ap:
            st.info(
                f"Produit : **{apicil_ctx.get('type_produit') or '—'}** • {elig_lbl} • "
                f"Frais : **{apicil_ctx.get('taux_frais_min', 0.0):.2f} % – {apicil_ctx.get('taux_frais_max', 4.5):.2f} %**"
                + (f" • {mins_str}" if mins_str else "")
            )
    else:
        with c_info_ap:
            st.caption(
                "Facultatif mais recommandé : chargez le contexte APICIL Hub pour voir le VP actif, "
                "l'IBAN, les minimums par périodicité et les options PERIN."
            )

    _render_apicil_otp_block()

    ex_draft = (apicil_ctx or {}).get("existing_draft")
    if isinstance(ex_draft, dict) and (ex_draft.get("id") or ex_draft.get("operationId")):
        d_id = str(ex_draft.get("id") or ex_draft.get("operationId")).strip()
        cw1, cw2 = st.columns([3, 1.2], vertical_alignment="center")
        cw1.warning(
            f"Un brouillon VP APICIL est déjà présent (ID `#{d_id}`, statut : "
            f"`{ex_draft.get('statutActuel') or 'en cours'}`). "
            "Vous pouvez le mettre à jour automatiquement ou le supprimer."
        )
        if cw2.button("🗑️ Supprimer ce brouillon", use_container_width=True, key=f"vp_apicil_del_{contract_key}"):
            _execute_apicil_vp_action("delete_draft", action_params={"operation_id": d_id})

    active_apicil_vp = (apicil_ctx or {}).get("active_vp") if (apicil_ctx and apicil_ctx.get("has_active_vp")) else None
    if active_apicil_vp:
        c_ap1, c_ap2 = st.columns([2.2, 1])
        with c_ap1:
            st.success(
                f"VP actif détecté sur APICIL : **{active_apicil_vp.get('periodicite')}** de "
                f"**{_format_eur(float(active_apicil_vp.get('montant') or 0.0))}** "
                f"(prélèvement le **{active_apicil_vp.get('quantieme') or 10}** du mois, mis en place le `{active_apicil_vp.get('dateMiseEnPlace') or '—'}`)"
            )
        with c_ap2:
            if st.button("📥 Reprendre les supports du VP en cours", use_container_width=True, key=f"vp_ap_copy_cur_{contract_key}"):
                n_applied = _apply_active_apicil_vp_supports(contract_key, active_apicil_vp)
                ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
                st.toast(f"{n_applied} support(s) repris depuis le VP actif APICIL.")
                st.rerun()

# ---------------------------------------------------------------------------
# 2. Paramètres du versement
# ---------------------------------------------------------------------------
st.divider()
st.subheader("2. Paramètres du versement")

op_mode = st.radio(
    "Action sur les versements programmés",
    options=["Mise en place / Modification", "Suspension des versements programmés"],
    horizontal=True,
    key=f"vp_op_mode_{contract_key}",
)

if op_mode == "Suspension des versements programmés":
    if is_suravenir:
        render_extranet_security_caption("Suravenir (Oriadys)")
        if st.button(
            "💾 Mettre en attente la suspension des VP sur Suravenir",
            type="primary",
            use_container_width=True,
            key=f"vp_suspend_btn_{contract_key}",
        ):
            su_user, su_pass = _get_effective_suravenir_credentials(sura_manual_user, sura_manual_pass)
            if not su_user or not su_pass:
                st.error("Identifiants Oriadys Suravenir manquants. Renseignez-les ci-dessus.")
            else:
                with st.spinner("Préparation de la suspension en attente sur Oriadys Suravenir..."):
                    try:
                        susp_res = suspend_suravenir_vp_draft(su_user, su_pass, numero_contrat_proxeema)
                        susp_res["contract_key"] = contract_key
                        ss["vp_suravenir_last_result"] = susp_res
                        ss["vp_suravenir_last_error_debug"] = None
                    except Exception as exc:
                        st.error(f"Erreur Suravenir : {exc}")
                        dbg = getattr(exc, "debug_info", None)
                        if isinstance(dbg, dict) and dbg:
                            dbg_copy = dict(dbg)
                            dbg_copy["contract_key"] = contract_key
                            ss["vp_suravenir_last_error_debug"] = dbg_copy

        susp_last = ss.get("vp_suravenir_last_result")
        if susp_last and susp_last.get("contract_key") == contract_key and susp_last.get("saved"):
            ref_txt = f" (Réf. `{susp_last['cle_cro_mouvement']}`)" if susp_last.get("cle_cro_mouvement") else ""
            st.success(
                f"✅ Suspension des versements programmés **mise en attente (`MISE_EN_ATTENTE`)** "
                f"sur le contrat `{susp_last['contract_reference']}`{ref_txt}."
            )
            if susp_last.get("edition_pdf_bytes"):
                st.download_button(
                    "📄 Télécharger le récapitulatif PDF Suravenir (Suspension VP)",
                    data=susp_last["edition_pdf_bytes"],
                    file_name=susp_last.get("edition_pdf_filename") or "Recapitulatif_Suspension_VP_Suravenir.pdf",
                    mime="application/pdf",
                    key=f"vp_susp_dl_pdf_{contract_key}",
                )
            st.markdown(f"👉 Finalisez l'opération sur [Oriadys Suravenir]({susp_last['oriadys_url']}).")
    elif is_apicil:
        render_extranet_security_caption("APICIL Hub")
        ap_susp_sig = st.selectbox(
            "Mode de signature prévu",
            options=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"],
            index=0,
            key=f"vp_ap_susp_sig_{contract_key}",
        )
        cs_a1, cs_a2 = st.columns(2)
        if cs_a1.button("🔍 Contrôler la suppression sur APICIL", use_container_width=True, key=f"vp_ap_susp_dry_{contract_key}"):
            _execute_apicil_vp_action("suspend_dry", action_params={"type_signature": ap_susp_sig})
        if cs_a2.button("💾 Mettre en attente la suppression du VP sur APICIL", type="primary", use_container_width=True, key=f"vp_ap_susp_save_{contract_key}"):
            _execute_apicil_vp_action("suspend_save", action_params={"type_signature": ap_susp_sig})
        _render_apicil_otp_block()
        ap_susp_last = ss.get("vp_apicil_last_result")
        if isinstance(ap_susp_last, dict) and ap_susp_last.get("contract_key") == contract_key and ap_susp_last.get("action") == "suspend":
            if ap_susp_last.get("saved"):
                op_id = ap_susp_last.get("operation_id") or "—"
                st.success(f"✅ Suppression du VP mise en brouillon sur APICIL Hub (ID **`#{op_id}`**). Aucun envoi client.")
                if ap_susp_last.get("recap_url"):
                    st.link_button("🔗 Ouvrir le récapitulatif sur APICIL Hub", ap_susp_last["recap_url"])
                if ap_susp_last.get("bulletin_pdf_bytes"):
                    st.download_button(
                        "📄 Télécharger le bulletin PDF APICIL (Suspension VP)",
                        data=ap_susp_last["bulletin_pdf_bytes"],
                        file_name=ap_susp_last.get("bulletin_pdf_filename") or "Bulletin_Suspension_VP_APICIL.pdf",
                        mime="application/pdf",
                        key=f"vp_ap_susp_dl_{contract_key}",
                    )
            else:
                st.info("🔍 Contrôle de suppression VP APICIL OK (aucune écriture effectuée).")
    st.stop()

# --- Paramètres Mise en place / Modification ---
apicil_quantieme: int | None = None
apicil_iban_index = 0
apicil_origine_key = "ofRevenusPro"
apicil_origine_comm = ""
apicil_type_sig = "ELECTRONIQUE"
apicil_per_deductible: bool | None = None
apicil_per_type_ded = "1"
apicil_overwrite = True

if is_suravenir:
    available_per_codes = [
        str(p.get("periodicite") or "").strip().upper()
        for p in ((sura_ctx or {}).get("liste_periodicites") or [])
        if str(p.get("periodicite") or "").strip().upper() in PERIODICITY_LABELS
    ] or list(PERIODICITY_LABELS.keys())

    default_per_code = str((active_vp or {}).get("periodiciteVersement") or "MENSUELLE").strip().upper()
    if default_per_code not in available_per_codes:
        default_per_code = available_per_codes[0]

    min_by_per = {
        str(p.get("periodicite") or "").strip().upper(): float(p.get("montantMinimum") or 0.0)
        for p in ((sura_ctx or {}).get("liste_periodicites") or [])
    }

    default_gross = float((active_vp or {}).get("montantBrut") or 200.0)
    default_fee = float(((active_vp or {}).get("tauxFrais") or {}).get("tauxFrais") or 0.0)
    default_next_dt = _parse_iso_date_or_default(
        (active_vp or {}).get("dateEffetProchainVersement"),
        _default_next_vp_date(),
    )
else:
    available_per_codes = list(PERIODICITY_LABELS.keys())
    raw_ap_per = str((active_apicil_vp or {}).get("periodicite") or "Mensuelle").strip().upper()
    default_per_code = raw_ap_per if raw_ap_per in available_per_codes else "MENSUELLE"
    min_by_per = dict((apicil_ctx or {}).get("min_by_periodicite") or {})
    default_gross = float((active_apicil_vp or {}).get("montant") or max(min_by_per.get(default_per_code, 50.0), 50.0))
    default_fee = 0.0
    default_next_dt = _default_next_vp_date()
    apicil_quantieme = (
        int(active_apicil_vp["quantieme"])
        if (active_apicil_vp and active_apicil_vp.get("quantieme"))
        else None
    )

if is_suravenir:
    c_p1, c_p2, c_p3, c_p4 = st.columns([1.2, 1.0, 0.9, 1.1])
else:
    c_p1, c_p2, c_p3 = st.columns([1.4, 1.0, 1.0])
    c_p4 = None
with c_p1:
    periodicite_code = st.selectbox(
        "Périodicité",
        options=available_per_codes,
        index=available_per_codes.index(default_per_code),
        format_func=lambda code: (
            f"{PERIODICITY_LABELS.get(code, code)} — min {_format_eur(min_by_per[code])}"
            if min_by_per.get(code, 0.0) > 0
            else PERIODICITY_LABELS.get(code, code)
        ),
        key=f"vp_periodicity_{contract_key}",
    )
with c_p2:
    montant_brut = st.number_input(
        "Versement brut / échéance (€)",
        min_value=0.0,
        value=default_gross,
        step=50.0,
        format="%.2f",
        key=f"vp_montant_{contract_key}",
    )
with c_p3:
    taux_frais = st.number_input(
        "Taux de frais d'entrée (%)",
        min_value=0.0,
        max_value=10.0,
        value=default_fee,
        step=0.10,
        format="%.2f",
        key=f"vp_frais_{contract_key}",
    )
if is_suravenir and c_p4 is not None:
    with c_p4:
        date_effet_vp = st.date_input(
            "Date d'effet prochain prélèvement",
            value=default_next_dt,
            min_value=dt.date.today(),
            format="DD/MM/YYYY",
            key=f"vp_date_effet_{contract_key}",
        )

c_p5, c_p6 = st.columns([1.5, 1.5])
if is_suravenir:
    with c_p5:
        chosen_iban_id, _ = render_rib_selector(
            "suravenir", contract_key, "vp", sura_ctx=sura_ctx
        )

    with c_p6:
        st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
        ajustement_vp = st.checkbox(
            "Ajustement automatique des versements programmés",
            value=bool((active_vp or {}).get("ajustementVP", False)),
            key=f"vp_ajustement_{contract_key}",
        )

    per_ded_raw, per_regime_code = render_per_deductibility_controls(
        "suravenir",
        contract_key,
        "vp",
        enveloppe_nom,
        sura_ctx=sura_ctx,
        default_suravenir_regimes=DEFAULT_SURAVENIR_PER_REGIMES,
    )
    per_deductible_val: bool = bool(per_ded_raw)
else:
    chosen_iban_id = None
    ajustement_vp = False
    per_deductible_val = False
    per_regime_code = None
    with c_p5:
        _, apicil_iban_index = render_rib_selector(
            "apicil", contract_key, "vp", apicil_ctx=apicil_ctx
        )
    with c_p6:
        apicil_origine_key = st.selectbox(
            "Origine des fonds",
            options=list(APICIL_ORIGINE_FONDS_OPTIONS.keys()),
            index=0,
            format_func=lambda k: APICIL_ORIGINE_FONDS_OPTIONS[k],
            key=f"vp_apicil_of_{contract_key}",
        )
    if apicil_origine_key == "ofAutre":
        apicil_origine_comm = st.text_input(
            "Précisez l'origine des fonds",
            key=f"vp_apicil_of_comm_{contract_key}",
        )
    apicil_per_deductible, apicil_per_type_ded_raw = render_per_deductibility_controls(
        "apicil",
        contract_key,
        "vp",
        enveloppe_nom,
        apicil_ctx=apicil_ctx,
    )
    apicil_per_type_ded = str(apicil_per_type_ded_raw or "1")

montant_net = round(float(montant_brut) * (1.0 - float(taux_frais) / 100.0), 2)
montant_frais = round(float(montant_brut) - montant_net, 2)
ann_factor = PERIODICITY_FACTORS.get(periodicite_code, 12)
total_brut_annuel = round(float(montant_brut) * ann_factor, 2)

m1, m2, m3, m4 = st.columns(4)
m1.metric("Brut / échéance", _format_eur(montant_brut))
m2.metric(f"Droits d'entrée ({taux_frais:.2f} %)", _format_eur(montant_frais))
m3.metric("Net investi / échéance", _format_eur(montant_net))
m4.metric("Total brut annuel estimé", _format_eur(total_brut_annuel))

# ---------------------------------------------------------------------------
# 3. Répartition des supports
# ---------------------------------------------------------------------------
st.divider()
st.subheader("3. Répartition des supports")

prev_include_contract_vp = bool(ss["vp_include_contract_state"].get(contract_key, False))
include_contract_funds_vp = st.checkbox(
    "Inclure les supports déjà présents au contrat",
    value=prev_include_contract_vp,
    key=f"vp_inc_ctr_{contract_key}",
)
ss["vp_include_contract_state"][contract_key] = include_contract_funds_vp
df_cur_vp = ss["vp_tables"][contract_key].copy()
_enc_num_vp = pd.to_numeric(df_cur_vp["Encours actuel (€)"], errors="coerce").fillna(0.0)
_is_contract_row_vp = df_cur_vp["Statut"].astype(str).isin({"Contrat", "Fermé"}) | (_enc_num_vp > 0)

if not include_contract_funds_vp and bool(_is_contract_row_vp.any()):
    kept_vp = df_cur_vp[~_is_contract_row_vp].reset_index(drop=True)
    ss["vp_tables"][contract_key] = kept_vp if not kept_vp.empty else _build_empty_vp_df()
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
    st.rerun()
elif include_contract_funds_vp and include_contract_funds_vp != prev_include_contract_vp:
    df_ctr_funds_vp = _build_initial_contract_df(df_alloc_contract)
    if not df_ctr_funds_vp.empty:
        existing_isins_vp = set(df_cur_vp["Code ISIN"].astype(str).str.strip().str.upper()) - {""}
        existing_names_vp = set(df_cur_vp["Support"].astype(str).str.strip().str.lower()) - {""}
        rows_to_add_vp = [
            row
            for _, row in df_ctr_funds_vp.iterrows()
            if not (
                (str(row["Code ISIN"]).strip().upper() in existing_isins_vp)
                or (str(row["Support"]).strip().lower() in existing_names_vp)
            )
        ]
        if rows_to_add_vp:
            ss["vp_tables"][contract_key] = pd.concat(
                [df_cur_vp, pd.DataFrame(rows_to_add_vp, columns=TABLE_COLUMNS)],
                ignore_index=True,
            )
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
    st.rerun()

applied_vp_ml = render_model_list_picker(
    "versement_programme",
    f"vp_ml_{contract_key}",
    ss["vp_tables"][contract_key],
    pct_col="Versement (%)",
    contrat_label=contrat_nom,
)
if applied_vp_ml is not None:
    ss["vp_tables"][contract_key] = applied_vp_ml[0]
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
    st.rerun()

with st.expander("➕ Ajouter un nouveau support à la répartition", expanded=False):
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
                key=f"vp_cat_sel_{contract_key}",
            )
            if st.button("Ajouter depuis le catalogue", key=f"vp_add_cat_{contract_key}"):
                chosen = cat_items[sel_cat_idx]
                typ_cat = "Support en euro" if "suravenir" in chosen["Nom"].lower() and chosen["Code ISIN"].startswith("QUA") else "OPC"
                ok, msg = _append_support_to_contract(contract_key, chosen["Nom"], chosen["Code ISIN"], typ=typ_cat)
                if ok:
                    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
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
                key=f"vp_glob_sel_{contract_key}",
            )
            if st.button("Ajouter ce support", key=f"vp_add_glob_{contract_key}"):
                chosen_r = df_global_funds.iloc[sel_glob_idx]
                ok, msg = _append_support_to_contract(
                    contract_key,
                    str(chosen_r["Support"]),
                    str(chosen_r["Code ISIN"]),
                    typ=str(chosen_r["Type"]),
                )
                if ok:
                    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_qsearch:
        c_q1, c_q2 = st.columns([3, 1])
        q_query = c_q1.text_input("Nom du fonds ou code ISIN", key=f"vp_qsearch_input_{contract_key}")
        if c_q2.button("Rechercher", key=f"vp_qsearch_btn_{contract_key}", use_container_width=True):
            creds_p = load_proxeema_credentials()
            if not creds_p or not creds_p.get("username") or not creds_p.get("password"):
                st.error("Identifiants Proxeema / Quantalys requis (enregistrez-les dans « Import données »).")
            elif not q_query.strip():
                st.warning("Saisissez un nom de fonds ou un code ISIN.")
            else:
                with st.spinner("Recherche sur Quantalys..."):
                    try:
                        ss["vp_search_results"] = search_quantalys_funds(
                            creds_p["username"], creds_p["password"], q_query.strip(), limit=30
                        )
                    except Exception as exc:
                        st.error(f"Erreur recherche Quantalys : {exc}")
                        ss["vp_search_results"] = []

        q_results = ss.get("vp_search_results") or []
        if q_results:
            q_labels = [
                f"{r.get('nom')} ({r.get('isin')}) — {r.get('categorie', '')} [SRI {r.get('sri', '')}]"
                for r in q_results
            ]
            sel_q_idx = st.selectbox(
                "Résultats Quantalys",
                options=list(range(len(q_results))),
                format_func=lambda i: q_labels[i],
                key=f"vp_qres_sel_{contract_key}",
            )
            if st.button("Ajouter le fonds Quantalys sélectionné", key=f"vp_add_qres_{contract_key}"):
                chosen_q = q_results[sel_q_idx]
                ok, msg = _append_support_to_contract(
                    contract_key,
                    str(chosen_q.get("nom") or ""),
                    str(chosen_q.get("isin") or ""),
                    typ=str(chosen_q.get("categorie") or "OPC"),
                )
                if ok:
                    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_manual:
        cm1, cm2, cm3 = st.columns([2, 1.2, 1])
        m_nom = cm1.text_input("Nom du support", key=f"vp_man_nom_{contract_key}")
        m_isin = cm2.text_input("Code ISIN", key=f"vp_man_isin_{contract_key}")
        m_typ = cm3.text_input("Type", value="OPC", key=f"vp_man_typ_{contract_key}")
        if st.button("Ajouter manuellement", key=f"vp_add_man_{contract_key}"):
            ok, msg = _append_support_to_contract(contract_key, m_nom, m_isin, typ=m_typ)
            if ok:
                ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
                st.rerun()
            else:
                st.warning(msg)

b1, b2, b3, b4 = st.columns([1.1, 1.1, 1, 1.1])
if b1.button("⚖️ Prorata", use_container_width=True, key=f"vp_btn_prorata_{contract_key}"):
    df_tmp = ss["vp_tables"][contract_key].copy()
    eligible_mask = (~df_tmp["Statut"].map(is_blocked_status_label)) & (df_tmp["Encours actuel (€)"] > 0)
    if eligible_mask.any():
        weights = df_tmp.loc[eligible_mask, "Encours actuel (€)"].tolist()
        df_tmp["Versement (%)"] = 0.0
        df_tmp.loc[eligible_mask, "Versement (%)"] = _normalize_pct_series(weights)
        ss["vp_tables"][contract_key] = df_tmp
        ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
        st.rerun()
    else:
        st.warning("Cochez « Inclure les supports déjà présents au contrat » pour ventiler au prorata des encours actuels (supports ouverts uniquement).")

if b2.button("🟰 Équipondérer", use_container_width=True, key=f"vp_btn_eq_{contract_key}"):
    df_tmp = ss["vp_tables"][contract_key].copy()
    active_mask = (~df_tmp["Statut"].map(is_blocked_status_label)) & (df_tmp["Versement (%)"] > 0)
    if not active_mask.any():
        active_mask = ~df_tmp["Statut"].map(is_blocked_status_label)
    n_act = int(active_mask.sum())
    if n_act > 0:
        df_tmp["Versement (%)"] = 0.0
        df_tmp.loc[active_mask, "Versement (%)"] = _normalize_pct_series([1.0] * n_act)
        ss["vp_tables"][contract_key] = df_tmp
        ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
        st.rerun()

if b3.button("🔄 Tout à 0 %", use_container_width=True, key=f"vp_btn_zero_{contract_key}"):
    df_tmp = ss["vp_tables"][contract_key].copy()
    df_tmp["Versement (%)"] = 0.0
    ss["vp_tables"][contract_key] = df_tmp
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
    st.rerun()

if b4.button("↩️ Réinitialiser", use_container_width=True, key=f"vp_btn_reset_{contract_key}"):
    ss["vp_tables"][contract_key] = (
        _build_initial_contract_df(df_alloc_contract) if include_contract_funds_vp else _build_empty_vp_df()
    )
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
    st.rerun()

blocked_flash_vp = ss.pop(f"vp_blocked_flash_{contract_key}", None)
if blocked_flash_vp:
    st.warning(str(blocked_flash_vp))

df_vp_enforced, vp_blocked_info, vp_pre_blocked = enforce_eligibility_on_allocation_df(
    ss["vp_tables"][contract_key],
    contrat_label=contrat_nom,
    pct_col="Versement (%)",
)
if vp_pre_blocked:
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
ss["vp_tables"][contract_key] = df_vp_enforced

if ss["vp_tables"][contract_key].empty:
    st.info(
        "Aucun support sélectionné par défaut : appliquez une liste de fonds type, "
        "ajoutez des supports ci-dessus ou cochez « Inclure les supports déjà présents au contrat »."
    )

ed_ver = ss["vp_editor_ver"].get(contract_key, 0)
edited_df = st.data_editor(
    ss["vp_tables"][contract_key],
    hide_index=True,
    use_container_width=True,
    num_rows="fixed",
    disabled=["Support", "Code ISIN", "Type", "Encours actuel (€)", "Poids actuel (%)", "Statut"],
    column_config={
        "Support": st.column_config.TextColumn("Support", width="large"),
        "Code ISIN": st.column_config.TextColumn("Code ISIN", width="small"),
        "Type": st.column_config.TextColumn("Type / Catégorie", width="medium"),
        "Encours actuel (€)": st.column_config.NumberColumn("Encours actuel (€)", format="%.2f €"),
        "Poids actuel (%)": st.column_config.NumberColumn("Poids actuel (%)", format="%.2f %%"),
        "Versement (%)": st.column_config.NumberColumn(
            "Versement (%)",
            help="Pourcentage de chaque versement programmé investi sur ce support (somme = 100 %).",
            min_value=0.0,
            max_value=100.0,
            step=1.0,
            format="%.2f %%",
        ),
        "Statut": st.column_config.TextColumn("Statut", width="small"),
    },
    key=f"vp_editor_{contract_key}_v{ed_ver}",
)
edited_df, vp_blocked_post, vp_blocked_edit = enforce_eligibility_on_allocation_df(
    edited_df,
    contrat_label=contrat_nom,
    pct_col="Versement (%)",
)
if vp_blocked_edit:
    blocked_names = ", ".join(f"{b['Support']} ({b['statut_label']})" for b in vp_blocked_post if b["had_positive_pct"])
    ss["vp_tables"][contract_key] = edited_df.copy()
    ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
    ss[f"vp_blocked_flash_{contract_key}"] = (
        f"🚫 Saisie bloquée et remise à 0 % sur support(s) fermé(s) ou indisponible(s) pour ce contrat : {blocked_names}."
    )
    st.rerun()
ss["vp_tables"][contract_key] = edited_df.copy()

added_rows = edited_df[edited_df["Statut"] == "Ajouté"]
if not added_rows.empty:
    c_rem1, c_rem2 = st.columns([3, 1])
    rem_labels = [f"{r['Support']} ({r['Code ISIN']})" for _, r in added_rows.iterrows()]
    to_remove = c_rem1.multiselect("Retirer un support ajouté", options=rem_labels, key=f"vp_rem_sel_{contract_key}")
    if c_rem2.button("🗑️ Retirer", key=f"vp_rem_btn_{contract_key}", use_container_width=True) and to_remove:
        keep_mask = ~edited_df.apply(
            lambda r: (r["Statut"] == "Ajouté") and (f"{r['Support']} ({r['Code ISIN']})" in to_remove),
            axis=1,
        )
        ss["vp_tables"][contract_key] = edited_df[keep_mask].reset_index(drop=True)
        ss["vp_editor_ver"][contract_key] = ss["vp_editor_ver"].get(contract_key, 0) + 1
        st.rerun()

edited_df["Versement (%)"] = pd.to_numeric(edited_df["Versement (%)"], errors="coerce").fillna(0.0)
total_pct = float(edited_df["Versement (%)"].sum())
reste_pct = round(100.0 - total_pct, 2)
pct_valid = abs(total_pct - 100.0) <= 0.05

closed_selected = edited_df[edited_df["Statut"].map(is_blocked_status_label) & (edited_df["Versement (%)"] > 0)]
if not closed_selected.empty:
    closed_names = ", ".join(closed_selected["Support"].astype(str).tolist())
    st.error(f"Attention : support(s) fermé(s) ou indisponible(s) sélectionné(s) : {closed_names}")
elif vp_blocked_post:
    blocked_list_str = ", ".join(f"{b['Support']} ({b['statut_label']})" for b in vp_blocked_post)
    st.warning(
        f"⚠️ Support(s) bloqué(s) à 0 % car fermé(s) ou indisponible(s) sur **{contrat_nom}** : {blocked_list_str}."
    )

if pct_valid:
    st.success(f"Répartition valide : total investi = **{total_pct:.2f} %** ({_format_eur(montant_net)} / échéance)")
elif total_pct == 0:
    st.info("Renseignez les pourcentages dans **Versement (%)** ou appliquez une liste de fonds type pour atteindre **100,00 %**.")
else:
    st.warning(f"Total actuel : **{total_pct:.2f} %** — reste à répartir : **{reste_pct:+.2f} %** (cible : 100 %).")

active_preview = edited_df[edited_df["Versement (%)"] > 0].copy()
if not active_preview.empty and montant_net > 0:
    active_preview["Net / échéance (€)"] = (active_preview["Versement (%)"] / 100.0 * montant_net).round(2)
    active_preview["Net annuel estimé (€)"] = (active_preview["Net / échéance (€)"] * ann_factor).round(2)
    with st.expander("👁️ Récapitulatif chiffré par support", expanded=False):
        st.dataframe(
            active_preview[["Support", "Code ISIN", "Versement (%)", "Net / échéance (€)", "Net annuel estimé (€)"]],
            hide_index=True,
            use_container_width=True,
            column_config={
                "Versement (%)": st.column_config.NumberColumn(format="%.2f %%"),
                "Net / échéance (€)": st.column_config.NumberColumn(format="%.2f €"),
                "Net annuel estimé (€)": st.column_config.NumberColumn(format="%.2f €"),
            },
        )

# ---------------------------------------------------------------------------
# 4. Documents & Extranet
# ---------------------------------------------------------------------------
st.divider()
st.subheader("4. Documents & Extranet")

extranet_vp_tab_label = (
    "🏦 Extranet APICIL (Hub)"
    if is_apicil
    else ("🏦 Extranet Suravenir (Oriadys)" if is_suravenir else "🏦 Extranet assureur")
)
tab_fiche_vp, tab_extranet_vp = st.tabs(
    [
        "📝 Fiche Conseil (PDF)",
        extranet_vp_tab_label,
    ]
)

with tab_fiche_vp:
    eff_per_ded = bool(
        per_deductible_val
        if is_suravenir
        else (apicil_per_deductible if apicil_per_deductible is not None else True)
    )
    render_fiche_conseil_vp_section(
        contract_key=contract_key,
        contract_info=contract_info.to_dict(),
        repartition_payload=_build_repartition_payload(edited_df),
        periodicite_code=periodicite_code,
        montant_brut=float(montant_brut),
        has_active_vp=bool(active_vp or active_apicil_vp),
        per_deductible=eff_per_ded,
    )

with tab_extranet_vp:
    if is_apicil:
        st.subheader("Contrôle et mise en brouillon sur l'extranet APICIL (Hub)")
        cp_ap1, cp_ap2 = st.columns([1.2, 2], vertical_alignment="bottom")
        with cp_ap1:
            apicil_type_sig = st.selectbox(
                "Mode de signature prévu",
                options=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"],
                index=0,
                key=f"vp_apicil_sig_{contract_key}",
            )
        with cp_ap2:
            apicil_overwrite = st.checkbox(
                "Mettre à jour le brouillon VP APICIL existant si présent",
                value=True,
                key=f"vp_apicil_overwrite_{contract_key}",
            )

        render_extranet_security_caption("APICIL Hub")

        can_apicil = float(montant_brut) > 0 and pct_valid and closed_selected.empty
        b_ap_ctrl, b_ap_save = st.columns([1, 1.3])
        ap_ctrl_clicked = b_ap_ctrl.button(
            "🔍 Contrôler sur APICIL (sans enregistrer)",
            disabled=not can_apicil,
            use_container_width=True,
            key=f"vp_ap_ctrl_{contract_key}",
        )
        ap_save_clicked = b_ap_save.button(
            "💾 Préparer et sauvegarder en attente sur APICIL (sans envoi client)",
            type="primary",
            disabled=not can_apicil,
            use_container_width=True,
            key=f"vp_ap_save_{contract_key}",
        )
        if ap_ctrl_clicked or ap_save_clicked:
            ap_params = {
                "periodicite": periodicite_code,
                "montant_brut": float(montant_brut),
                "repartition_fonds": _build_repartition_payload(edited_df),
                "quantieme": apicil_quantieme,
                "taux_frais": float(taux_frais),
                "origine_fonds_key": apicil_origine_key,
                "origine_fonds_commentaire": apicil_origine_comm or None,
                "iban_index": int(apicil_iban_index),
                "per_deductible": apicil_per_deductible,
                "per_type_deductibilite": apicil_per_type_ded,
                "type_signature": apicil_type_sig,
                "overwrite_existing": apicil_overwrite,
            }
            _execute_apicil_vp_action("dry_run" if ap_ctrl_clicked else "save_draft", action_params=ap_params)

        _render_apicil_otp_block()

        ap_err_dbg = ss.get("vp_apicil_last_error_debug")
        if isinstance(ap_err_dbg, dict) and ap_err_dbg.get("contract_key") == contract_key:
            with st.expander("🛠️ Diagnostic technique APICIL", expanded=False):
                st.json({k: v for k, v in ap_err_dbg.items() if k != "contract_key"})

        ap_last = ss.get("vp_apicil_last_result")
        if isinstance(ap_last, dict) and ap_last.get("contract_key") == contract_key and "periodicite" in ap_last:
            for warn in (ap_last.get("warnings") or []):
                st.warning(f"⚠️ {warn}")
            if ap_last.get("saved"):
                op_id = ap_last.get("operation_id") or "—"
                mode_lbl = "mis à jour" if ap_last.get("mode") == "updated" else "créé"
                st.success(
                    f"✅ Versement programmé **{ap_last['periodicite']}** de **{_format_eur(ap_last['montant_brut'])}** "
                    f"(prélèvement le **{ap_last.get('quantieme')}** du mois, frais **{ap_last['taux_frais']:.2f} %**) "
                    f"{mode_lbl} en brouillon sur APICIL Hub (ID **`#{op_id}`**). Aucun envoi client."
                )
                if ap_last.get("recap_url"):
                    st.link_button("🔗 Ouvrir le récapitulatif sur APICIL Hub", ap_last["recap_url"])
                if ap_last.get("bulletin_pdf_bytes"):
                    st.download_button(
                        "📄 Télécharger le bulletin PDF APICIL",
                        data=ap_last["bulletin_pdf_bytes"],
                        file_name=ap_last.get("bulletin_pdf_filename") or f"Bulletin_VP_APICIL_{numero_contrat_proxeema}.pdf",
                        mime="application/pdf",
                        key=f"vp_ap_dl_bul_{contract_key}",
                    )
            else:
                st.info(
                    f"🔍 Contrôle VP APICIL validé (aucune écriture effectuée) — "
                    f"**{ap_last['periodicite']}** : **{_format_eur(ap_last['montant_brut'])}** • "
                    f"Prélèvement le **{ap_last.get('quantieme')}** du mois • IBAN : `{ap_last.get('iban_masked') or 'auto'}`."
                )
            ap_sups = ap_last.get("supports") or []
            if ap_sups:
                with st.expander("📋 Supports vérifiés sur APICIL Hub", expanded=False):
                    st.dataframe(pd.DataFrame(ap_sups), hide_index=True, use_container_width=True)
            with st.expander("🔍 Payload JSON envoyé / prévu (IBAN masqué)", expanded=False):
                st.code(
                    json.dumps(ap_last.get("save_payload_preview") or {}, indent=2, ensure_ascii=False),
                    language="json",
                )
    elif is_suravenir:
        st.subheader("Contrôle et mise en attente sur l'extranet Suravenir (Oriadys)")

        with st.expander("📎 Pièces jointes optionnelles à joindre sur Suravenir", expanded=False):
            uploaded_origine = st.file_uploader(
                "Justificatif d'origine des fonds (PDF, optionnel)",
                type=["pdf"],
                key=f"vp_sura_attach_orig_{contract_key}",
            )
            uploaded_divers = st.file_uploader(
                "Pièce diverse (PDF, optionnel)",
                type=["pdf"],
                key=f"vp_sura_attach_div_{contract_key}",
            )

        render_extranet_security_caption("Suravenir (Oriadys)")

        can_sura = float(montant_brut) > 0 and pct_valid and closed_selected.empty
        b_ctrl, b_save = st.columns([1, 1.3])
        sura_ctrl_clicked = b_ctrl.button(
            "🔍 Contrôler sur Suravenir (sans enregistrer)",
            disabled=not can_sura,
            use_container_width=True,
            key=f"vp_sura_ctrl_{contract_key}",
        )
        sura_save_clicked = b_save.button(
            "💾 Préparer et sauvegarder pour plus tard sur Suravenir",
            type="primary",
            disabled=not can_sura,
            use_container_width=True,
            key=f"vp_sura_save_{contract_key}",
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
                    if uploaded_origine is not None:
                        att_list.append(
                            {
                                "filename": uploaded_origine.name,
                                "content": uploaded_origine.getvalue(),
                                "piece_type": "ORIGINE_FONDS",
                            }
                        )
                    if uploaded_divers is not None:
                        att_list.append(
                            {
                                "filename": uploaded_divers.name,
                                "content": uploaded_divers.getvalue(),
                                "piece_type": "DIVERS",
                            }
                        )

                status_title = (
                    "Contrôle métier VP en cours sur Oriadys Suravenir..."
                    if is_dry
                    else "Préparation et mise en attente VP sur Oriadys Suravenir..."
                )
                with st.status(status_title, expanded=True) as sura_status:
                    def _sura_progress(step: int, total: int, message: str) -> None:
                        sura_status.write(f"Étape {step}/{total} — {message}")

                    try:
                        sura_res = prepare_and_save_suravenir_vp_draft(
                            username=su_user,
                            password=su_pass,
                            contract_reference=numero_contrat_proxeema,
                            periodicite_versement=periodicite_code,
                            date_effet_prochain_versement=date_effet_vp.isoformat(),
                            montant_brut=float(montant_brut),
                            taux_frais=float(taux_frais),
                            repartition_fonds=repartition_payload,
                            iban_id=chosen_iban_id,
                            ajustement_vp=ajustement_vp,
                            per_deductible=per_deductible_val,
                            per_code_regime_fiscal=per_regime_code,
                            attachments=att_list or None,
                            dry_run=is_dry,
                            progress_callback=_sura_progress,
                        )
                        sura_res["contract_key"] = contract_key
                        ss["vp_suravenir_last_result"] = sura_res
                        ss["vp_suravenir_last_error_debug"] = None
                        done_label = (
                            "Contrôle VP Suravenir validé sans erreur !"
                            if is_dry
                            else "Versement programmé mis en attente sur Oriadys Suravenir (non envoyé) !"
                        )
                        sura_status.update(label=done_label, state="complete", expanded=False)
                    except Exception as exc:
                        sura_status.update(label="Échec du traitement VP sur Oriadys Suravenir", state="error", expanded=True)
                        st.error(f"Erreur Suravenir : {exc}")
                        dbg = getattr(exc, "debug_info", None)
                        if isinstance(dbg, dict) and dbg:
                            dbg_copy = dict(dbg)
                            dbg_copy["contract_key"] = contract_key
                            ss["vp_suravenir_last_error_debug"] = dbg_copy
                        else:
                            ss["vp_suravenir_last_error_debug"] = None

        err_dbg = ss.get("vp_suravenir_last_error_debug")
        if isinstance(err_dbg, dict) and err_dbg.get("contract_key") == contract_key:
            err_dbg_display = {k: v for k, v in err_dbg.items() if k != "contract_key"}
            with st.expander("🔎 Diagnostic technique Oriadys (payload masqué & réponse serveur)", expanded=True):
                st.code(json.dumps(err_dbg_display, indent=2, ensure_ascii=False), language="json")

        sura_last = ss.get("vp_suravenir_last_result")
        if sura_last and sura_last.get("contract_key") == contract_key and "periodicite" in sura_last:
            eff_dt = str(sura_last.get("date_effet_prochain_versement") or "")[:10]
            if sura_last.get("saved"):
                refs_parts = []
                if sura_last.get("cle_cro_mouvement"):
                    refs_parts.append(f"Réf. mouvement : `{sura_last['cle_cro_mouvement']}`")
                if sura_last.get("rum"):
                    refs_parts.append(f"RUM : `{sura_last['rum']}`")
                refs_suffix = f" ({' • '.join(refs_parts)})" if refs_parts else ""
                st.success(
                    f"✅ Versement programmé **{sura_last['periodicite']}** de **{_format_eur(sura_last['montant_brut'])}** "
                    f"(frais **{sura_last['taux_frais']:.2f} %**, net estimé **{_format_eur(sura_last['montant_net_estime'])}**) "
                    f"**sauvegardé en attente (`MISE_EN_ATTENTE`)** ({sura_last.get('operation_mode')}) sur le contrat "
                    f"`{sura_last['contract_reference']}` — IBAN `{sura_last['iban_masked']}` — Prochain prélèvement : `{eff_dt}`{refs_suffix}."
                )
                c_recap1, c_recap2 = st.columns([1.4, 1.2])
                if sura_last.get("edition_pdf_bytes"):
                    with c_recap1:
                        st.download_button(
                            "📄 Télécharger le récapitulatif PDF Suravenir (Avenant VP)",
                            data=sura_last["edition_pdf_bytes"],
                            file_name=sura_last.get("edition_pdf_filename") or "Recapitulatif_VP_Suravenir.pdf",
                            mime="application/pdf",
                            key=f"vp_sura_dl_pdf_{contract_key}",
                            use_container_width=True,
                        )
                with (c_recap2 if sura_last.get("edition_pdf_bytes") else st.container()):
                    st.markdown(f"👉 Retrouvez et finalisez l'opération plus tard sur [Oriadys Suravenir]({sura_last['oriadys_url']}).")
            else:
                st.info(
                    f"🔍 Contrôle VP Suravenir OK (aucune opération enregistrée) pour `{sura_last['contract_reference']}` — "
                    f"**{sura_last['periodicite']}** : **{_format_eur(sura_last['montant_brut'])}** • "
                    f"Frais : **{sura_last['taux_frais']:.2f} %** • IBAN : `{sura_last['iban_masked']}` • Date : `{eff_dt}`."
                )
            sura_sups = sura_last.get("supports") or []
            if sura_sups:
                with st.expander("📋 Supports vérifiés sur Oriadys Suravenir", expanded=False):
                    st.dataframe(pd.DataFrame(sura_sups), hide_index=True, use_container_width=True)
    else:
        st.info(
            "La préparation automatique des versements programmés sur extranet est disponible "
            f"pour **Suravenir** et **APICIL** (partenaire actuel : {partenaire_nom or 'non renseigné'})."
        )
