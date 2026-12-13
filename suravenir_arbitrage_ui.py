import json
import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from proxeema_client import (
    fetch_suravenir_arbitrage_context,
    load_suravenir_credentials,
    prepare_and_save_suravenir_arbitrage_draft,
)


def _format_eur(val: float) -> str:
    return f"{float(val):,.2f} €".replace(",", " ").replace(".", ",")


def _get_effective_suravenir_credentials(manual_user: str, manual_pass: str) -> tuple[str, str]:
    creds = load_suravenir_credentials()
    if creds and creds.get("username") and creds.get("password"):
        return creds["username"], creds["password"]
    return manual_user.strip(), manual_pass


def render_suravenir_arbitrage_section(
    contract_key: str,
    numero_contrat: str,
    partenaire_nom: str,
    desinvest_payload: list[dict],
    reinvest_payload: list[dict],
    can_submit: bool,
    key_prefix: str = "arb",
) -> None:
    """
    Affiche la section réutilisable de contrôle et de sauvegarde EN ATTENTE
    (`typeAction="MISE_EN_ATTENTE"`, `typeArbitrage="PROPOSITION"`, aucun envoi client)
    d'un arbitrage sur l'extranet Oriadys Suravenir.
    """
    st.divider()
    st.subheader("Préparation et sauvegarde pour plus tard sur l'extranet Suravenir (Oriadys)")

    if "SURAVENIR" not in str(partenaire_nom or "").upper():
        st.info(
            "La préparation automatique d'arbitrage sur extranet est actuellement disponible "
            f"pour les contrats Suravenir uniquement (partenaire actuel : {partenaire_nom or 'non renseigné'})."
        )
        return

    ctx_store_key = f"{key_prefix}_sura_ctx"
    res_store_key = f"{key_prefix}_sura_last_result"
    err_store_key = f"{key_prefix}_sura_last_error_debug"
    ss.setdefault(ctx_store_key, {})
    ss.setdefault(res_store_key, None)
    ss.setdefault(err_store_key, None)

    sura_creds_saved = load_suravenir_credentials()
    sura_manual_user = ""
    sura_manual_pass = ""
    if not sura_creds_saved:
        with st.expander("🔐 Identifiants Oriadys Suravenir (non enregistrés dans le coffre)", expanded=True):
            st.caption(
                "Vous pouvez aussi les enregistrer de façon chiffrée dans l'onglet « Import Proxeema »."
            )
            cs1, cs2 = st.columns(2)
            sura_manual_user = cs1.text_input(
                "Identifiant Oriadys Suravenir",
                key=f"{key_prefix}_sura_manual_user_{contract_key}",
            )
            sura_manual_pass = cs2.text_input(
                "Mot de passe Oriadys Suravenir",
                type="password",
                key=f"{key_prefix}_sura_manual_pass_{contract_key}",
            )

    sura_ctx = ss[ctx_store_key].get(contract_key)
    c_load_sura, c_info_sura = st.columns([1.25, 2])
    with c_load_sura:
        load_ctx_clicked = st.button(
            "🔄 Charger les paramètres d'arbitrage Suravenir (soldes arbitrables, seuils, gratuité)",
            use_container_width=True,
            key=f"{key_prefix}_load_sura_ctx_{contract_key}",
        )

    if load_ctx_clicked:
        su_user, su_pass = _get_effective_suravenir_credentials(sura_manual_user, sura_manual_pass)
        if not su_user or not su_pass:
            st.error("Veuillez d'abord renseigner ou enregistrer vos identifiants Oriadys Suravenir.")
        else:
            with st.spinner("Lecture des soldes arbitrables et seuils sur Oriadys Suravenir..."):
                try:
                    loaded_ctx = fetch_suravenir_arbitrage_context(su_user, su_pass, numero_contrat)
                    ss[ctx_store_key][contract_key] = loaded_ctx
                    ss[err_store_key] = None
                    sura_ctx = loaded_ctx
                    st.rerun()
                except Exception as exc:
                    st.error(f"Impossible de lire les paramètres d'arbitrage Suravenir : {exc}")
                    dbg = getattr(exc, "debug_info", None)
                    if isinstance(dbg, dict) and dbg:
                        dbg_copy = dict(dbg)
                        dbg_copy["contract_key"] = contract_key
                        ss[err_store_key] = dbg_copy

    if sura_ctx:
        with c_info_sura:
            st.info(
                f"Contrat `{sura_ctx.get('contract_reference')}` • Min arbitrage : "
                f"**{_format_eur(sura_ctx.get('montant_minimum_arbitrage', 0.0))}** • "
                f"Arbitrages gratuits disponibles : **{sura_ctx.get('nombre_arbitrage_gratuit', 0)}**"
            )
        out_sups = sura_ctx.get("output_supports") or []
        if out_sups:
            with st.expander(f"📋 Supports arbitrables en direct sur Oriadys ({len(out_sups)} lignes)", expanded=False):
                df_live = pd.DataFrame(
                    [
                        {
                            "Support": str(s.get("libelleSupport") or "").strip(),
                            "Code ISIN": str(s.get("codeISIN") or "").strip(),
                            "Solde arbitrable (€)": round(float(s.get("montantSoldeArbitrable") or 0.0), 2),
                            "Statut": str(s.get("codeStatutOuvertureSupport") or "").strip(),
                        }
                        for s in out_sups
                    ]
                )
                st.dataframe(df_live, hide_index=True, use_container_width=True)
    else:
        with c_info_sura:
            st.caption(
                "Facultatif : chargez le contexte Oriadys pour vérifier les soldes arbitrables "
                "et le seuil minimum avant soumission."
            )

    can_free = True if not sura_ctx else bool(sura_ctx.get("can_free_arbitration", True))
    arbitrage_gratuit = st.checkbox(
        "Arbitrage gratuit (dérogation frais à 0 €)",
        value=False,
        disabled=not can_free,
        key=f"{key_prefix}_sura_gratuit_{contract_key}",
    )

    st.info(
        "🔒 **Sécurité d'enregistrement** : la demande est contrôlée puis sauvegardée en statut "
        "**Mise en attente (`typeAction=\"MISE_EN_ATTENTE\"`, `typeArbitrage=\"PROPOSITION\"`)** sur Oriadys. "
        "**Aucun e-mail ni SMS n'est envoyé au client** ; vous pourrez la reprendre et l'envoyer plus tard depuis votre espace Suravenir."
    )

    if not can_submit:
        st.warning(
            "Renseignez au moins un support à désinvestir (> 0 %) et une répartition de réinvestissement "
            "valide égale à **100,00 %** pour activer la préparation sur Suravenir."
        )

    b_ctrl, b_save = st.columns([1, 1.35])
    ctrl_clicked = b_ctrl.button(
        "🔍 Contrôler l'arbitrage sur Suravenir (sans enregistrer)",
        disabled=not can_submit,
        use_container_width=True,
        key=f"{key_prefix}_sura_ctrl_{contract_key}",
    )
    save_clicked = b_save.button(
        "💾 Préparer et sauvegarder l'arbitrage pour plus tard sur Suravenir",
        type="primary",
        disabled=not can_submit,
        use_container_width=True,
        key=f"{key_prefix}_sura_save_{contract_key}",
    )

    if ctrl_clicked or save_clicked:
        su_user, su_pass = _get_effective_suravenir_credentials(sura_manual_user, sura_manual_pass)
        if not su_user or not su_pass:
            st.error("Identifiants Oriadys Suravenir manquants. Renseignez-les ci-dessus.")
        else:
            is_dry = bool(ctrl_clicked)
            status_title = (
                "Contrôle métier de l'arbitrage en cours sur Oriadys Suravenir..."
                if is_dry
                else "Préparation et mise en attente de l'arbitrage sur Oriadys Suravenir..."
            )
            with st.status(status_title, expanded=True) as sura_status:
                def _arb_progress(step: int, total: int, message: str) -> None:
                    sura_status.write(f"Étape {step}/{total} — {message}")

                try:
                    arb_res = prepare_and_save_suravenir_arbitrage_draft(
                        username=su_user,
                        password=su_pass,
                        contract_reference=numero_contrat,
                        supports_desinvestissement=desinvest_payload,
                        supports_reinvestissement=reinvest_payload,
                        arbitrage_gratuit=bool(arbitrage_gratuit),
                        dry_run=is_dry,
                        progress_callback=_arb_progress,
                    )
                    arb_res["contract_key"] = contract_key
                    ss[res_store_key] = arb_res
                    ss[err_store_key] = None
                    done_label = (
                        "Contrôle d'arbitrage Suravenir validé sans erreur !"
                        if is_dry
                        else "Arbitrage mis en attente sur Oriadys Suravenir (non envoyé) !"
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
                        ss[err_store_key] = dbg_copy
                    else:
                        ss[err_store_key] = None

    err_dbg = ss.get(err_store_key)
    if isinstance(err_dbg, dict) and err_dbg.get("contract_key") == contract_key:
        err_dbg_display = {k: v for k, v in err_dbg.items() if k != "contract_key"}
        with st.expander("🔎 Diagnostic technique Oriadys (payload masqué & réponse serveur)", expanded=True):
            st.code(json.dumps(err_dbg_display, indent=2, ensure_ascii=False), language="json")

    sura_last = ss.get(res_store_key)
    if isinstance(sura_last, dict) and sura_last.get("contract_key") == contract_key:
        if sura_last.get("saved"):
            num_op = sura_last.get("numero_operation")
            op_suffix = f" — N° opération : `{num_op}`" if num_op else ""
            st.success(
                f"✅ Arbitrage de **{_format_eur(sura_last.get('montant_brut_estime', 0.0))}** estimés "
                f"(frais estimés : **{_format_eur(sura_last.get('frais_estimes', 0.0))}**) "
                f"**sauvegardé en attente (`MISE_EN_ATTENTE`)** sur le contrat `{sura_last['contract_reference']}`"
                f"{op_suffix}."
            )
            c_recap1, c_recap2 = st.columns([1.4, 1.2])
            if sura_last.get("edition_pdf_bytes"):
                with c_recap1:
                    st.download_button(
                        "📄 Télécharger le récapitulatif PDF Suravenir (Arbitrage)",
                        data=sura_last["edition_pdf_bytes"],
                        file_name=sura_last.get("edition_pdf_filename") or "Recapitulatif_Arbitrage_Suravenir.pdf",
                        mime="application/pdf",
                        key=f"{key_prefix}_sura_dl_pdf_{contract_key}",
                        use_container_width=True,
                    )
            with (c_recap2 if sura_last.get("edition_pdf_bytes") else st.container()):
                st.markdown(
                    f"👉 Retrouvez et finalisez l'opération plus tard sur "
                    f"[Oriadys Suravenir]({sura_last['oriadys_url']})."
                )
        else:
            st.info(
                f"🔍 Contrôle d'arbitrage Suravenir OK (aucune opération enregistrée) pour `{sura_last['contract_reference']}` — "
                f"Montant estimé : **{_format_eur(sura_last.get('montant_brut_estime', 0.0))}** • "
                f"Frais estimés : **{_format_eur(sura_last.get('frais_estimes', 0.0))}**."
            )

        out_rows = sura_last.get("supports_sortie") or []
        in_rows = sura_last.get("supports_entree") or []
        if out_rows or in_rows:
            with st.expander("📋 Supports vérifiés sur Oriadys Suravenir (Sortie / Entrée)", expanded=False):
                c_out_t, c_in_t = st.columns(2)
                with c_out_t:
                    st.caption("Supports désinvestis")
                    if out_rows:
                        st.dataframe(pd.DataFrame(out_rows), hide_index=True, use_container_width=True)
                with c_in_t:
                    st.caption("Supports réinvestis")
                    if in_rows:
                        st.dataframe(pd.DataFrame(in_rows), hide_index=True, use_container_width=True)
