from __future__ import annotations

import json
import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from operations_ui import render_extranet_security_caption
from proxeema_client import (
    ApicilOtpRequiredError,
    delete_apicil_arbitrage_draft,
    fetch_apicil_arbitrage_context,
    load_apicil_credentials,
    prepare_and_save_apicil_arbitrage_draft,
    resend_apicil_otp,
)


def _format_eur(val: float) -> str:
    return f"{float(val):,.2f} €".replace(",", " ").replace(".", ",")


def _get_effective_apicil_credentials(manual_user: str, manual_pass: str) -> tuple[str, str]:
    creds = load_apicil_credentials()
    if creds and creds.get("username") and creds.get("password"):
        return creds["username"], creds["password"]
    return manual_user.strip(), manual_pass


def _sanitize_ctx_for_state(ctx: dict) -> dict:
    """Retire la session HTTP non sérialisable avant stockage dans `session_state`."""
    return {k: v for k, v in ctx.items() if k != "_session"}


def render_apicil_arbitrage_section(
    contract_key: str,
    numero_contrat: str,
    partenaire_nom: str,
    desinvest_payload: list[dict],
    reinvest_payload: list[dict],
    can_submit: bool,
    key_prefix: str = "arb",
) -> None:
    """
    Affiche la section réutilisable de contrôle et d'enregistrement EN ATTENTE
    (`POST/PUT /arbitrage/asigner`, aucun appel `/transmettre`, aucun envoi client)
    d'un arbitrage sur l'extranet APICIL Hub.
    """
    render_extranet_security_caption("APICIL Hub")

    if "APICIL" not in str(partenaire_nom or "").upper():
        st.info(
            "La préparation automatique d'arbitrage sur extranet APICIL est disponible "
            f"pour les contrats APICIL uniquement (partenaire actuel : {partenaire_nom or 'non renseigné'})."
        )
        return

    ctx_store_key = f"{key_prefix}_apicil_ctx"
    res_store_key = f"{key_prefix}_apicil_last_result"
    err_store_key = f"{key_prefix}_apicil_last_error_debug"
    otp_store_key = f"{key_prefix}_apicil_otp_pending"
    ss.setdefault(ctx_store_key, {})
    ss.setdefault(res_store_key, None)
    ss.setdefault(err_store_key, None)
    ss.setdefault(otp_store_key, None)

    ap_creds_saved = load_apicil_credentials()
    ap_manual_user = ""
    ap_manual_pass = ""
    if not ap_creds_saved:
        with st.expander("🔐 Identifiants APICIL Hub (non enregistrés dans le coffre)", expanded=True):
            st.caption(
                "Vous pouvez aussi les enregistrer de façon chiffrée dans l'onglet « Import données »."
            )
            cs1, cs2 = st.columns(2)
            ap_manual_user = cs1.text_input(
                "Identifiant APICIL",
                key=f"{key_prefix}_apicil_manual_user_{contract_key}",
            )
            ap_manual_pass = cs2.text_input(
                "Mot de passe APICIL",
                type="password",
                key=f"{key_prefix}_apicil_manual_pass_{contract_key}",
            )

    apicil_ctx = ss[ctx_store_key].get(contract_key)
    selected_cf = ""
    type_sig = "ELECTRONIQUE"
    taux_arb = 0.0
    overwrite_existing = True

    def _execute_action(
        action: str,
        otp_code: str | None = None,
        remember_dev: bool = True,
        action_params: dict | None = None,
    ) -> None:
        ap_user, ap_pass = _get_effective_apicil_credentials(ap_manual_user, ap_manual_pass)
        if not ap_user or not ap_pass:
            st.error("Veuillez d'abord renseigner ou enregistrer vos identifiants APICIL Hub.")
            return

        params = dict(action_params or {})
        try:
            if action == "load_ctx":
                with st.spinner("Lecture du contrat, de l'éligibilité et des supports sur APICIL Hub..."):
                    loaded = fetch_apicil_arbitrage_context(
                        apicil_username=ap_user,
                        apicil_password=ap_pass,
                        contrat_id=numero_contrat,
                        otp=otp_code,
                        remember_device=remember_dev,
                    )
                    ss[ctx_store_key][contract_key] = _sanitize_ctx_for_state(loaded)
                    ss[err_store_key] = None
                    ss[otp_store_key] = None
                    st.rerun()

            elif action in ("dry_run", "save_draft"):
                is_dry = action == "dry_run"
                label = (
                    "Contrôle de l'arbitrage sur APICIL Hub (simulation sans enregistrement)..."
                    if is_dry
                    else "Enregistrement du brouillon d'arbitrage sur APICIL Hub (sans envoi client)..."
                )
                with st.status(label, expanded=True) as status_box:
                    def _on_prog(step: int, total: int, msg: str) -> None:
                        status_box.write(f"Étape {step}/{total} — {msg}")

                    res = prepare_and_save_apicil_arbitrage_draft(
                        apicil_username=ap_user,
                        apicil_password=ap_pass,
                        contrat_id=numero_contrat,
                        supports_desinvestissement=desinvest_payload,
                        supports_reinvestissement=reinvest_payload,
                        code_fiscal=params.get("code_fiscal") or None,
                        taux_arbitrage=params.get("taux_arbitrage"),
                        type_signature=params.get("type_signature") or "ELECTRONIQUE",
                        dry_run=is_dry,
                        overwrite_existing=bool(params.get("overwrite_existing", True)),
                        otp=otp_code,
                        remember_device=remember_dev,
                        progress_callback=_on_prog,
                    )
                    res["contract_key"] = contract_key
                    ss[res_store_key] = res
                    ss[err_store_key] = None
                    ss[otp_store_key] = None
                    if not is_dry:
                        # Rafraîchit le contexte local pour refléter le brouillon créé/mis à jour
                        try:
                            refreshed = fetch_apicil_arbitrage_context(
                                apicil_username=ap_user,
                                apicil_password=ap_pass,
                                contrat_id=numero_contrat,
                                remember_device=remember_dev,
                            )
                            ss[ctx_store_key][contract_key] = _sanitize_ctx_for_state(refreshed)
                        except Exception:
                            pass
                    status_box.update(
                        label="Contrôle APICIL validé !" if is_dry else "Brouillon enregistré sur APICIL Hub !",
                        state="complete",
                        expanded=False,
                    )

            elif action == "delete_draft":
                op_id = str(params.get("operation_id") or "").strip()
                with st.spinner(f"Suppression du brouillon APICIL #{op_id}..."):
                    delete_apicil_arbitrage_draft(
                        apicil_username=ap_user,
                        apicil_password=ap_pass,
                        operation_id=op_id,
                        supprimer_activite=True,
                        otp=otp_code,
                        remember_device=remember_dev,
                    )
                    refreshed = fetch_apicil_arbitrage_context(
                        apicil_username=ap_user,
                        apicil_password=ap_pass,
                        contrat_id=numero_contrat,
                        remember_device=remember_dev,
                    )
                    ss[ctx_store_key][contract_key] = _sanitize_ctx_for_state(refreshed)
                    ss[err_store_key] = None
                    ss[otp_store_key] = None
                    ss[res_store_key] = None
                    st.success(f"Brouillon APICIL #{op_id} supprimé.")
                    st.rerun()

        except ApicilOtpRequiredError as otp_exc:
            ss[otp_store_key] = {
                "contract_key": contract_key,
                "action": action,
                "action_params": params,
                "message": otp_exc.message,
            }
            st.warning(f"🔐 Authentification forte APICIL requise : {otp_exc.message}")
        except Exception as exc:
            ss[otp_store_key] = None
            st.error(f"Échec de l'opération APICIL : {exc}")
            dbg = getattr(exc, "debug_info", None)
            if isinstance(dbg, dict) and dbg:
                dbg_copy = dict(dbg)
                dbg_copy["contract_key"] = contract_key
                ss[err_store_key] = dbg_copy

    # ------------------------------------------------------------------
    # Chargement du contexte APICIL
    # ------------------------------------------------------------------
    c_load_ap, c_info_ap = st.columns([1.25, 2])
    with c_load_ap:
        load_ctx_clicked = st.button(
            "🔄 Charger les paramètres d'arbitrage APICIL",
            use_container_width=True,
            key=f"{key_prefix}_load_apicil_ctx_{contract_key}",
        )

    if apicil_ctx:
        elig_txt = "Éligible ✅" if apicil_ctx.get("eligible") else "Non éligible ❌"
        draft_cur = apicil_ctx.get("existing_draft")
        draft_txt = (
            f"Brouillon en cours : **#{draft_cur.get('id') or draft_cur.get('operationId')}**"
            if isinstance(draft_cur, dict) and (draft_cur.get("id") or draft_cur.get("operationId"))
            else "Aucun brouillon en cours"
        )
        with c_info_ap:
            st.info(
                f"Contrat `{apicil_ctx.get('contrat_id')}` ({apicil_ctx.get('type_produit') or '—'}) • "
                f"Encours : **{_format_eur(apicil_ctx.get('montant_encours', 0.0))}** • "
                f"Frais arb. : **{float(apicil_ctx.get('taux_frais_arbitrage') or 0.0):.2f} %** • "
                f"{elig_txt} • {draft_txt}"
            )

        # Sélection du compartiment fiscal (PERIN)
        compartiments = [c for c in (apicil_ctx.get("compartiments") or []) if isinstance(c, dict)]
        displayed_supports = apicil_ctx.get("output_supports") or []
        if compartiments:
            cf_labels = {}
            cf_codes = []
            default_idx = 0
            def_cf = str(apicil_ctx.get("default_code_fiscal") or "").strip().upper()
            for idx, comp in enumerate(compartiments):
                code = str(comp.get("code") or "").strip()
                if not code:
                    continue
                lib = str(comp.get("libelle") or code).strip()
                enc = float(comp.get("montantEncours") or 0.0)
                cf_codes.append(code)
                cf_labels[code] = f"{code} — {lib} ({_format_eur(enc)})"
                if code.upper() == def_cf:
                    default_idx = len(cf_codes) - 1
            if cf_codes:
                selected_cf = st.selectbox(
                    "Compartiment fiscal PERIN à arbitrer",
                    options=cf_codes,
                    index=default_idx,
                    format_func=lambda k: cf_labels.get(k, k),
                    key=f"{key_prefix}_apicil_cf_{contract_key}",
                )
                matched_comp = next((c for c in compartiments if str(c.get("code") or "") == selected_cf), None)
                if matched_comp:
                    displayed_supports = [s for s in (matched_comp.get("portefeuille") or []) if isinstance(s, dict)]

        # Avertissement si un brouillon existe déjà sur ce contrat / compartiment
        existing_drafts = [d for d in (apicil_ctx.get("existing_drafts") or []) if isinstance(d, dict)]
        matching_draft = None
        if selected_cf:
            matching_draft = next(
                (
                    d for d in existing_drafts
                    if str(d.get("codeFiscal") or d.get("compartiment") or "").strip().upper() == selected_cf.upper()
                ),
                None,
            )
        elif existing_drafts:
            matching_draft = existing_drafts[0]

        if matching_draft:
            d_id = str(matching_draft.get("id") or matching_draft.get("operationId") or "").strip()
            c_w1, c_w2 = st.columns([3, 1.2], vertical_alignment="center")
            c_w1.warning(
                f"Un brouillon d'arbitrage APICIL est déjà présent (ID `#{d_id}`, statut : "
                f"`{matching_draft.get('statutActuel') or 'en cours'}`). "
                "Vous pouvez le mettre à jour automatiquement ou le supprimer."
            )
            if d_id and c_w2.button(
                "🗑️ Supprimer ce brouillon",
                use_container_width=True,
                key=f"{key_prefix}_apicil_del_draft_{contract_key}",
            ):
                _execute_action("delete_draft", action_params={"operation_id": d_id})

        if displayed_supports:
            with st.expander(f"📋 Supports en direct sur APICIL Hub ({len(displayed_supports)} lignes)", expanded=False):
                df_live = pd.DataFrame(
                    [
                        {
                            "Support": str(s.get("libelle") or "").strip(),
                            "Code ISIN": str(s.get("code") or "").strip(),
                            "Valorisation (€)": round(float(s.get("valorisation") or 0.0), 2),
                            "Poids (%)": round(float(s.get("repartition") or 0.0), 2),
                            "Désinvest. autorisé": "Oui" if s.get("desinvestissement") is not False else "Non",
                        }
                        for s in displayed_supports
                    ]
                )
                st.dataframe(df_live, hide_index=True, use_container_width=True)

    if load_ctx_clicked:
        _execute_action("load_ctx")

    # ------------------------------------------------------------------
    # Paramètres d'enregistrement APICIL
    # ------------------------------------------------------------------
    default_taux = float((apicil_ctx or {}).get("taux_frais_arbitrage") or 0.0)
    cp1, cp2, cp3 = st.columns([1.2, 1, 1.6], vertical_alignment="bottom")
    with cp1:
        type_sig = st.selectbox(
            "Mode de signature prévu",
            options=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"],
            index=0,
            key=f"{key_prefix}_apicil_sig_{contract_key}",
        )
    with cp2:
        taux_arb = st.number_input(
            "Frais d'arbitrage (%)",
            min_value=0.0,
            max_value=5.0,
            value=default_taux,
            step=0.1,
            format="%.2f",
            key=f"{key_prefix}_apicil_taux_{contract_key}_{default_taux:.2f}",
        )
    with cp3:
        overwrite_existing = st.checkbox(
            "Mettre à jour le brouillon APICIL existant si présent",
            value=True,
            key=f"{key_prefix}_apicil_overwrite_{contract_key}",
        )

    action_params = {
        "code_fiscal": selected_cf,
        "taux_arbitrage": float(taux_arb),
        "type_signature": type_sig,
        "overwrite_existing": overwrite_existing,
    }

    # ------------------------------------------------------------------
    # Boutons de contrôle / enregistrement en attente
    # ------------------------------------------------------------------
    cb1, cb2 = st.columns(2)
    with cb1:
        btn_dry = st.button(
            "🧪 Contrôler sur APICIL (simulation sans enregistrement)",
            disabled=not can_submit,
            use_container_width=True,
            key=f"{key_prefix}_apicil_btn_dry_{contract_key}",
        )
    with cb2:
        btn_save = st.button(
            "💾 Enregistrer l'arbitrage en attente sur APICIL (sans envoi client)",
            type="primary",
            disabled=not can_submit,
            use_container_width=True,
            key=f"{key_prefix}_apicil_btn_save_{contract_key}",
        )

    if btn_dry:
        _execute_action("dry_run", action_params=action_params)
    if btn_save:
        _execute_action("save_draft", action_params=action_params)

    # ------------------------------------------------------------------
    # Bloc 2FA OTP inline si demandé par APICIL
    # ------------------------------------------------------------------
    otp_pending = ss.get(otp_store_key)
    if isinstance(otp_pending, dict) and otp_pending.get("contract_key") == contract_key:
        with st.container(border=True):
            st.markdown("**🔐 Validation 2FA APICIL requise**")
            st.caption(str(otp_pending.get("message") or "Saisissez le code de sécurité reçu par email/SMS."))
            co1, co2 = st.columns([2, 1.5], vertical_alignment="bottom")
            otp_input = co1.text_input(
                "Code de sécurité APICIL",
                key=f"{key_prefix}_apicil_otp_input_{contract_key}",
            )
            remember_dev = co2.checkbox(
                "Mémoriser cet appareil",
                value=True,
                key=f"{key_prefix}_apicil_otp_rem_{contract_key}",
            )
            cb_o1, cb_o2 = st.columns(2)
            if cb_o1.button(
                "✅ Valider le code et continuer",
                type="primary",
                use_container_width=True,
                key=f"{key_prefix}_apicil_otp_submit_{contract_key}",
            ):
                if not (otp_input or "").strip():
                    st.warning("Veuillez saisir le code de sécurité.")
                else:
                    _execute_action(
                        str(otp_pending.get("action") or "load_ctx"),
                        otp_code=otp_input.strip(),
                        remember_dev=remember_dev,
                        action_params=otp_pending.get("action_params"),
                    )
            if cb_o2.button(
                "📩 Renvoyer le code",
                use_container_width=True,
                key=f"{key_prefix}_apicil_otp_resend_{contract_key}",
            ):
                ap_user, ap_pass = _get_effective_apicil_credentials(ap_manual_user, ap_manual_pass)
                if ap_user and ap_pass:
                    try:
                        resend_apicil_otp(ap_user, ap_pass)
                        st.success("Nouveau code envoyé par APICIL.")
                    except Exception as exc:
                        st.error(f"Impossible de renvoyer le code : {exc}")

    # ------------------------------------------------------------------
    # Diagnostic d'erreur détaillé
    # ------------------------------------------------------------------
    last_err = ss.get(err_store_key)
    if isinstance(last_err, dict) and last_err.get("contract_key") == contract_key:
        with st.expander("🛠️ Diagnostic technique APICIL", expanded=False):
            st.json(last_err)

    # ------------------------------------------------------------------
    # Affichage du résultat (simulation ou enregistrement)
    # ------------------------------------------------------------------
    last_res = ss.get(res_store_key)
    if isinstance(last_res, dict) and last_res.get("contract_key") == contract_key:
        for warn in (last_res.get("warnings") or []):
            st.warning(f"⚠️ {warn}")

        if last_res.get("status") == "DRY_RUN_VALIDATED":
            st.success(
                f"Contrôle APICIL validé (aucune écriture effectuée) — "
                f"Montant arbitré : **{_format_eur(last_res.get('montant_arbitre', 0.0))}** • "
                f"Mode signature : **{last_res.get('type_signature')}**"
                + (f" • Compartiment : **`{last_res.get('code_fiscal')}`**" if last_res.get("code_fiscal") else "")
            )
            if last_res.get("existing_draft_id"):
                st.info(
                    f"Un brouillon existe déjà (`#{last_res['existing_draft_id']}`) : "
                    "l'enregistrement le mettra à jour."
                )
        elif last_res.get("status") == "SAVED_DRAFT":
            action_lbl = "mis à jour" if last_res.get("mode") == "updated" else "créé"
            op_id = last_res.get("operation_id") or "—"
            st.success(
                f"Brouillon d'arbitrage {action_lbl} sur APICIL Hub (ID **`#{op_id}`**) — "
                f"Montant arbitré : **{_format_eur(last_res.get('montant_arbitre', 0.0))}**. "
                "Aucun email ni SMS n'a été envoyé au client."
            )
            recap_url = str(last_res.get("recap_url") or "").strip()
            if recap_url:
                st.link_button("🔗 Ouvrir le récapitulatif sur APICIL Hub", recap_url, use_container_width=False)
            bul_bytes = last_res.get("bulletin_pdf_bytes")
            if bul_bytes:
                st.download_button(
                    "📄 Télécharger le bulletin PDF APICIL",
                    data=bul_bytes,
                    file_name=last_res.get("bulletin_pdf_filename") or f"Bulletin_Arbitrage_APICIL_{numero_contrat}.pdf",
                    mime="application/pdf",
                    key=f"{key_prefix}_apicil_dl_bul_{contract_key}",
                )

        c_r1, c_r2 = st.columns(2)
        with c_r1:
            des_rows = last_res.get("desinvestissements_resolus") or []
            if des_rows:
                st.caption("Désinvestissements résolus")
                st.dataframe(pd.DataFrame(des_rows), hide_index=True, use_container_width=True)
        with c_r2:
            rei_rows = last_res.get("reinvestissements_resolus") or []
            if rei_rows:
                st.caption("Réinvestissements résolus")
                st.dataframe(pd.DataFrame(rei_rows), hide_index=True, use_container_width=True)

        with st.expander("🔍 Payload JSON envoyé / prévu pour APICIL Hub", expanded=False):
            st.code(
                json.dumps(last_res.get("save_payload_preview") or {}, ensure_ascii=False, indent=2),
                language="json",
            )
