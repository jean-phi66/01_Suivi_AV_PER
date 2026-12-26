"""Composants UI partagés pour harmoniser les 4 pages Opérations :
Versement complémentaire, Versement programmé, Arbitrage et Arbitrage progressif.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st
from streamlit import session_state as ss


def format_eur(val: float) -> str:
    return f"{float(val or 0.0):,.2f} €".replace(",", " ").replace(".", ",")


def mask_iban_display(raw_iban: str) -> str:
    """Masque un IBAN pour l'affichage UI (`FR76 **** **** 1234`)."""
    txt = str(raw_iban or "").strip()
    if not txt:
        return ""
    if "*" in txt:
        return txt
    clean = txt.replace(" ", "").upper()
    if len(clean) >= 8:
        return f"{clean[:4]} **** **** {clean[-4:]}"
    return clean


def render_operation_header(title: str, subtitle: str) -> None:
    st.title(title)
    st.caption(subtitle)


def render_operation_contract_selector(key_prefix: str) -> dict:
    """Affiche la section unifiée « 1. Client & Contrat » avec sélecteurs et fiche compacte."""
    df_contrats = ss.get("df_contrats", pd.DataFrame())
    df_allocations = ss.get("df_allocations", pd.DataFrame())

    if df_contrats.empty or df_allocations.empty:
        st.warning("Aucune donnée contrats/allocations disponible.")
        st.info("Ouvrez l'onglet Données pour charger les derniers exports Proxeema.")
        if st.button("Ouvrir Données", key=f"{key_prefix}_open_data_btn"):
            st.switch_page("views/data_ingestion.py")
        st.stop()

    st.subheader("1. Client & Contrat")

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
            key=f"{key_prefix}_client_select",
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
        return f"{num_contrat} — {ctr or env} ({part}) • {format_eur(val)}"

    with col_ctr:
        selected_contrat_num = st.selectbox(
            "Contrat",
            options=contrats_options,
            index=contrats_options.index(default_contrat) if default_contrat in contrats_options else 0,
            format_func=_format_contract_option,
            key=f"{key_prefix}_contrat_select",
        )

    df_contrat_row = df_contrats_client[
        df_contrats_client["N° de contrat"].astype(str) == str(selected_contrat_num)
    ].copy()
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

    with st.container(border=True):
        c1, c2, c3, c4, c5 = st.columns([1.4, 0.9, 1.0, 1.0, 0.9])
        c1.caption("Contrat")
        c1.markdown(f"**{contrat_nom or '—'}**")
        c2.caption("Enveloppe")
        c2.markdown(f"**{enveloppe_nom or '—'}**")
        c3.caption("Partenaire")
        c3.markdown(f"**{partenaire_nom or '—'}**")
        c4.caption("N° contrat")
        c4.markdown(f"`{numero_contrat_proxeema or '—'}`")
        c5.caption("Valorisation")
        c5.markdown(f"**{format_eur(valorisation_export)}**")

    return {
        "selected_client": selected_client,
        "selected_contrat_num": selected_contrat_num,
        "contract_key": f"{selected_client}::{selected_contrat_num}",
        "contract_info": contract_info,
        "df_contrat_row": df_contrat_row,
        "df_alloc_contract": df_alloc_contract,
        "numero_contrat_proxeema": numero_contrat_proxeema,
        "contrat_nom": contrat_nom,
        "partenaire_nom": partenaire_nom,
        "enveloppe_nom": enveloppe_nom,
        "valorisation_export": valorisation_export,
        "is_suravenir": "SURAVENIR" in partenaire_nom.upper(),
        "is_apicil": "APICIL" in partenaire_nom.upper(),
        "is_per": "PER" in enveloppe_nom.upper() or "PER" in contrat_nom.upper(),
    }


def render_credentials_fallback(
    service_label: str,
    key_prefix: str,
    creds_saved: dict | None,
    expanded: bool = False,
) -> tuple[str, str]:
    """Affiche un formulaire minimaliste si les identifiants ne sont pas dans le coffre."""
    if isinstance(creds_saved, dict) and creds_saved.get("username") and creds_saved.get("password"):
        return "", ""
    with st.expander(f"🔐 Identifiants {service_label} (non enregistrés)", expanded=expanded):
        st.caption("Vous pouvez aussi les mémoriser de façon chiffrée dans « Import données ».")
        cu, cp = st.columns(2)
        u = cu.text_input(f"Identifiant {service_label}", key=f"{key_prefix}_manual_user")
        p = cp.text_input(f"Mot de passe {service_label}", type="password", key=f"{key_prefix}_manual_pass")
    return u, p


def render_rib_selector(
    partner: str,
    contract_key: str,
    key_prefix: str,
    sura_ctx: dict | None = None,
    apicil_ctx: dict | None = None,
) -> tuple[str | None, int]:
    """Sélecteur unifié « RIB / IBAN de prélèvement » (IBAN masqué pour Suravenir et APICIL)."""
    p_low = str(partner or "").strip().lower()
    if p_low == "suravenir":
        ibans_list = (sura_ctx.get("liste_iban") if sura_ctx else None) or []
        if ibans_list:
            def _fmt_sura(i: int) -> str:
                it = ibans_list[i]
                raw = f"{it.get('codePays', 'FR')}{it.get('codeControle', '')}{it.get('numeroBban', '')}"
                masked = mask_iban_display(raw)
                holder = str(it.get("titulaire") or it.get("nomTitulaire") or "").strip()
                return f"{masked} — {holder}" if holder else masked

            sel_idx = st.selectbox(
                "RIB / IBAN de prélèvement",
                options=list(range(len(ibans_list))),
                format_func=_fmt_sura,
                key=f"{key_prefix}_sura_iban_{contract_key}",
            )
            return str(ibans_list[sel_idx].get("idIban") or ""), 0
        st.text_input(
            "RIB / IBAN de prélèvement",
            value="Premier RIB enregistré sur le contrat (détection auto)",
            disabled=True,
            key=f"{key_prefix}_sura_iban_auto_{contract_key}",
        )
        return None, 0

    if p_low == "apicil":
        ap_ibans = (apicil_ctx.get("liste_iban") if apicil_ctx else None) or []
        if ap_ibans:
            def _fmt_ap(i: int) -> str:
                it = ap_ibans[i]
                masked = mask_iban_display(it.get("iban_masked") or it.get("iban") or "")
                holder = str(it.get("titulaire") or "").strip()
                return f"{masked} — {holder}" if holder else masked

            sel_idx = st.selectbox(
                "RIB / IBAN de prélèvement",
                options=list(range(len(ap_ibans))),
                format_func=_fmt_ap,
                key=f"{key_prefix}_apicil_iban_{contract_key}",
            )
            return None, int(sel_idx)
        st.text_input(
            "RIB / IBAN de prélèvement",
            value="Premier RIB enregistré sur le contrat (détection auto)",
            disabled=True,
            key=f"{key_prefix}_apicil_iban_auto_{contract_key}",
        )
        return None, 0

    return None, 0


def render_per_deductibility_controls(
    partner: str,
    contract_key: str,
    key_prefix: str,
    enveloppe_nom: str,
    sura_ctx: dict | None = None,
    apicil_ctx: dict | None = None,
    default_suravenir_regimes: list[dict] | None = None,
) -> tuple[bool | None, str | None]:
    """Contrôles unifiés de déductibilité fiscale PER / PERIN."""
    p_low = str(partner or "").strip().lower()
    if p_low == "suravenir":
        is_per_ded = bool(
            (sura_ctx and sura_ctx.get("cadre_fiscal") == "PERIN" and sura_ctx.get("deductible_per"))
            or (not sura_ctx and "PER" in str(enveloppe_nom or "").upper())
        )
        if not is_per_ded:
            return False, None
        cp1, cp2 = st.columns([1, 1.5])
        per_ded = cp1.checkbox(
            "Versement déductible fiscalement (PER)",
            value=True,
            key=f"{key_prefix}_sura_per_ded_{contract_key}",
        )
        regimes = (sura_ctx.get("liste_regime_fiscal_per") if sura_ctx else None) or (default_suravenir_regimes or [])
        per_reg: str | None = None
        if per_ded and regimes:
            default_reg_idx = next(
                (i for i, r in enumerate(regimes) if str(r.get("codeRegimeFiscal")) == "1"),
                0,
            )
            sel_reg_idx = cp2.selectbox(
                "Régime fiscal PER",
                options=list(range(len(regimes))),
                index=default_reg_idx,
                format_func=lambda i: f"{regimes[i].get('libelleRegimeFiscal')} ({regimes[i].get('codeRegimeFiscal')})",
                key=f"{key_prefix}_sura_per_reg_{contract_key}",
            )
            per_reg = str(regimes[sel_reg_idx].get("codeRegimeFiscal") or "")
        return bool(per_ded), per_reg

    if p_low == "apicil":
        is_ap_perin = (
            str((apicil_ctx or {}).get("type_produit") or "").upper() == "PERIN"
            or (not apicil_ctx and "PER" in str(enveloppe_nom or "").upper())
        )
        if not is_ap_perin:
            return None, "1"
        age_limit = bool((apicil_ctx or {}).get("depasse_limite_age_deductibilite"))
        cp1, cp2 = st.columns([1, 1.5])
        ap_ded = cp1.checkbox(
            "Versement déductible fiscalement (PER)",
            value=not age_limit,
            disabled=age_limit,
            key=f"{key_prefix}_apicil_per_ded_{contract_key}",
        )
        ap_type = "1"
        if ap_ded:
            ap_type = cp2.selectbox(
                "Régime fiscal PER",
                options=["1", "2"],
                format_func=lambda k: (
                    "1 — Article 163 quatervicies (Salarié / général)"
                    if k == "1"
                    else "2 — Article 154 bis (TNS / Madelin)"
                ),
                key=f"{key_prefix}_apicil_per_type_{contract_key}",
            )
        return bool(ap_ded), str(ap_type)

    return None, None


def render_extranet_security_caption(partner: str) -> None:
    st.caption(
        f"🔒 Mise en attente / brouillon uniquement sur {partner} — "
        "aucun e-mail ni SMS n'est envoyé au client."
    )
