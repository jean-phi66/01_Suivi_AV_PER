from datetime import datetime
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from config import (
    BASE_EXPORTS_PATH,
    REAL_DATA_ALLOCATIONS_PATH,
    REAL_DATA_CONTRATS_PATH,
    REAL_DATA_FONDS_PATH,
)
from pdf_tri_analysis import APICIL_OPERATIONS_FILENAME, DEFAULT_PDF_DIR
from proxeema_client import (
    ApicilOtpRequiredError,
    apicil_credentials_exist,
    apicil_device_cookies_exist,
    authenticate_proxeema,
    delete_apicil_credentials,
    delete_apicil_device_cookies,
    delete_proxeema_credentials,
    delete_suravenir_credentials,
    extract_portfolio_funds_from_exports,
    fetch_and_save_apicil_operations,
    fetch_and_save_proxeema_exports,
    fetch_and_save_quantalys_top10_csv,
    fetch_and_save_suravenir_details,
    fetch_and_save_suravenir_pdfs,
    load_apicil_credentials,
    load_apicil_device_cookies,
    load_proxeema_credentials,
    load_suravenir_credentials,
    proxeema_credentials_exist,
    resend_apicil_otp,
    save_apicil_credentials,
    save_proxeema_credentials,
    save_suravenir_credentials,
    suravenir_credentials_exist,
)

st.title("Import données")
st.caption(
    "Récupération automatique des derniers exports Contrats et Situations détaillées (Supports) "
    "depuis https://proxeema.finzzle-groupe.com/contrats-stellium"
)

saved_creds = load_proxeema_credentials()

with st.container(border=True):
    st.subheader("Identifiants Proxeema (Finzzle / Prodemial)")
    if proxeema_credentials_exist() and saved_creds["username"]:
        st.success(f"Identifiants mémorisés dans le coffre local chiffré ({saved_creds['username']}).")
    else:
        st.info("Saisissez vos identifiants Proxeema ci-dessous.")

    col_u, col_p = st.columns(2)
    with col_u:
        username = st.text_input(
            "Identifiant (adresse email)",
            value=saved_creds["username"],
            placeholder="prenom.nom@...",
        )
    with col_p:
        password = st.text_input(
            "Mot de passe",
            value=saved_creds["password"],
            type="password",
        )

    col_save, col_del, _ = st.columns([1, 1, 2])
    with col_save:
        if st.button("💾 Mémoriser les identifiants"):
            try:
                save_proxeema_credentials(username, password)
                st.success("Identifiants enregistrés dans le coffre local chiffré.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    with col_del:
        if st.button("🗑️ Supprimer du coffre", disabled=not proxeema_credentials_exist()):
            try:
                delete_proxeema_credentials()
                st.success("Identifiants supprimés du coffre local.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

archive_previous = st.checkbox(
    "Archiver automatiquement les précédents exports dans 00_Exports/old/",
    value=True,
    help="Déplace les fichiers CSV existants de 1_Selection_Actifs et 2_Situations_Detaillées vers old/ avant d'enregistrer les nouveaux.",
)

with st.expander("Option avancée : utiliser un jeton Bearer manuellement (si double facteur actif)"):
    manual_token = st.text_input(
        "Bearer Token OAuth2 (optionnel)",
        type="password",
        help="Si renseigné, ce jeton sera utilisé directement sans passer par le formulaire CAS.",
    )

fetch_clicked = st.button(
    "🚀 Récupérer les derniers exports (Contrats & Situations)",
    type="primary",
    use_container_width=True,
)

if fetch_clicked:
    try:
        with st.status("Connexion et génération des exports sur Proxeema...", expanded=True) as status:
            if manual_token and manual_token.strip():
                st.write("🔑 Utilisation du jeton Bearer fourni manuellement...")
                token = manual_token.strip()
            else:
                st.write("🔐 Authentification sur le serveur CAS Prodemial / Finzzle...")
                token = authenticate_proxeema(username, password)
                st.write("✅ Authentification réussie.")

            st.write("📥 Génération et téléchargement des fichiers Contrats et Supports via l'API Proxeema...")
            result = fetch_and_save_proxeema_exports(token, archive_previous=archive_previous)
            status.update(label="Exports récupérés et enregistrés avec succès !", state="complete")

        st.success(
            f"Fichiers enregistrés :\n"
            f"- **Contrats** : `{result['contrats_path'].name}` ({result['contrats_size'] / 1024:.1f} Ko)\n"
            f"- **Supports / Situations** : `{result['supports_path'].name}` ({result['supports_size'] / 1024:.1f} Ko)\n\n"
            "Rendez-vous sur la page **Données** pour recharger l'application avec ces nouveaux fichiers."
        )
    except Exception as exc:
        st.error(f"Échec de la récupération : {exc}")

st.divider()
st.subheader("Extranet Oriadys Suravenir (Éditions de situation des contrats)")

saved_surav = load_suravenir_credentials()
with st.container(border=True):
    st.markdown("**Identifiants Oriadys Suravenir (`oriadys.suravenir.fr`)**")
    if suravenir_credentials_exist() and saved_surav["username"]:
        st.success(f"Identifiants Suravenir mémorisés dans le coffre local chiffré ({saved_surav['username']}).")
    else:
        st.info("Saisissez vos identifiants Oriadys Suravenir ci-dessous puis cliquez sur Mémoriser.")

    col_su, col_sp = st.columns(2)
    with col_su:
        surav_username = st.text_input(
            "Identifiant Oriadys Suravenir",
            value=saved_surav["username"],
            key="surav_user_input",
        )
    with col_sp:
        surav_password = st.text_input(
            "Mot de passe Oriadys Suravenir",
            value=saved_surav["password"],
            type="password",
            key="surav_pass_input",
        )

    col_ssave, col_sdel, _ = st.columns([1, 1, 2])
    with col_ssave:
        if st.button("💾 Mémoriser les identifiants Suravenir"):
            try:
                save_suravenir_credentials(surav_username, surav_password)
                st.success("Identifiants Suravenir enregistrés dans le coffre local chiffré.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    with col_sdel:
        if st.button("🗑️ Supprimer Suravenir du coffre", disabled=not suravenir_credentials_exist()):
            try:
                delete_suravenir_credentials()
                st.success("Identifiants Suravenir supprimés du coffre local.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

col_opt1, col_opt2 = st.columns(2)
with col_opt1:
    complete_situation = st.checkbox(
        "Inclure la liste des mouvements dans le PDF (requis pour le calcul de TRI)",
        value=True,
        help="Équivalent à la case « Souhaitez-vous intégrer la liste des mouvements au document généré ? » sur Oriadys.",
    )
with col_opt2:
    archive_pdf_prev = st.checkbox(
        "Archiver les anciennes éditions PDF des contrats mis à jour dans 00_Exports/old/04_Opérations/",
        value=True,
        help="Déplace les anciens fichiers PDF du contrat (y compris les doublons (1), (2)...) vers old/04_Opérations/.",
    )

col_btn_s1, col_btn_s2 = st.columns(2)
with col_btn_s1:
    fetch_surav_clicked = st.button(
        "📄 Récupérer les éditions de situation de tous les contrats Suravenir (PDF + intérêts fonds €)",
        type="primary",
        use_container_width=True,
    )
with col_btn_s2:
    fetch_surav_details_clicked = st.button(
        "💰 Récupérer uniquement les intérêts fonds € & frais UC Suravenir (rapide)",
        use_container_width=True,
    )

if fetch_surav_clicked:
    try:
        with st.status("Récupération des éditions de situation Suravenir en cours...", expanded=True) as s_status:
            if manual_token and manual_token.strip():
                st.write("🔑 Utilisation du jeton Bearer Proxeema fourni manuellement...")
                prox_token = manual_token.strip()
            else:
                if not (username or "").strip() or not password:
                    raise ValueError(
                        "Identifiants Proxeema requis (en haut de la page) pour lister les contrats Suravenir avant la connexion à Oriadys."
                    )
                st.write("🔐 Authentification sur Proxeema pour lister les contrats Suravenir et leurs identifiants...")
                prox_token = authenticate_proxeema(username, password)
                st.write("✅ Liste des contrats récupérée depuis Proxeema.")

            st.write("🔐 Authentification sur Oriadys Suravenir (Liferay + OAuth2 PKCE) et téléchargement des PDF + caractéristiques...")
            progress_bar = st.progress(0.0, text="Initialisation du téléchargement des PDF Suravenir...")
            progress_label = st.empty()

            def _on_progress(idx: int, total: int, num_contrat: str, titulaire: str):
                frac = idx / max(total, 1)
                label_txt = f"[{idx}/{total}] Téléchargement du contrat **{num_contrat}** ({titulaire})..."
                progress_bar.progress(frac, text=f"{idx}/{total} — {num_contrat}")
                progress_label.markdown(label_txt)

            surav_result = fetch_and_save_suravenir_pdfs(
                proxeema_token=prox_token,
                suravenir_username=surav_username,
                suravenir_password=surav_password,
                complete_situation=complete_situation,
                archive_previous=archive_pdf_prev,
                progress_callback=_on_progress,
                fetch_details=True,
            )
            progress_bar.progress(1.0, text="Téléchargement terminé !")
            progress_label.empty()

            # Vider les caches d'analyse TRI PDF afin que les pages Performance et TRI PDF prennent en compte les nouveaux fichiers
            st.cache_resource.clear()
            st.cache_data.clear()

            nb_ok = len(surav_result["downloaded"])
            nb_err = len(surav_result["errors"])
            nb_tot = surav_result["total"]
            s_status.update(
                label=f"Éditions Suravenir terminées : {nb_ok}/{nb_tot} PDF enregistrés dans 04_Opérations !",
                state="complete" if nb_err == 0 else "error",
            )

        if surav_result["downloaded"]:
            total_kb = sum(d["size_bytes"] for d in surav_result["downloaded"]) / 1024
            details_cnt = surav_result.get("details_count", 0)
            details_name = surav_result["details_path"].name if surav_result.get("details_path") else "suravenir_contract_details.json"
            st.success(
                f"✅ **{len(surav_result['downloaded'])} / {surav_result['total']}** éditions de situation PDF "
                f"téléchargées dans `{surav_result['pdf_dir']}` ({total_kb:.1f} Ko au total).\n\n"
                f"💰 Caractéristiques financières (intérêts fonds € + frais UC) enregistrées pour **{details_cnt}** contrat(s) dans `{details_name}`."
            )
            with st.expander(f"Voir le détail des {len(surav_result['downloaded'])} contrats téléchargés"):
                df_dl = pd.DataFrame(
                    [
                        {
                            "N° de contrat": d["numero_contrat"],
                            "Titulaire": d["titulaire"],
                            "Produit": d["produit"],
                            "Fichier PDF": d["file_name"],
                            "Taille (Ko)": round(d["size_bytes"] / 1024, 1),
                            "Intérêts nets fonds €": d.get("net_interest_amount"),
                            "Frais UC courus": d.get("uc_management_fee"),
                        }
                        for d in surav_result["downloaded"]
                    ]
                )
                st.dataframe(df_dl, use_container_width=True, hide_index=True)

        if surav_result["errors"]:
            st.warning(f"⚠️ {len(surav_result['errors'])} contrat(s) n'ont pas pu être téléchargés :")
            st.dataframe(pd.DataFrame(surav_result["errors"]), use_container_width=True, hide_index=True)

        if surav_result.get("details_errors"):
            st.warning(f"⚠️ {len(surav_result['details_errors'])} contrat(s) ont eu une erreur sur les caractéristiques :")
            st.dataframe(pd.DataFrame(surav_result["details_errors"]), use_container_width=True, hide_index=True)

    except Exception as exc:
        st.error(f"Échec de la récupération des éditions Suravenir : {exc}")

if fetch_surav_details_clicked:
    try:
        with st.status("Synchronisation rapide des intérêts fonds € et frais UC Suravenir...", expanded=True) as sd_status:
            if manual_token and manual_token.strip():
                st.write("🔑 Utilisation du jeton Bearer Proxeema fourni manuellement...")
                prox_token = manual_token.strip()
            else:
                if not (username or "").strip() or not password:
                    raise ValueError(
                        "Identifiants Proxeema requis (en haut de la page) pour lister les contrats Suravenir avant la connexion à Oriadys."
                    )
                st.write("🔐 Authentification sur Proxeema pour lister les contrats Suravenir...")
                prox_token = authenticate_proxeema(username, password)
                st.write("✅ Liste des contrats récupérée.")

            st.write("🔐 Authentification sur Oriadys Suravenir et lecture de l'onglet Caractéristiques...")
            progress_bar_d = st.progress(0.0, text="Initialisation...")
            progress_label_d = st.empty()

            def _on_progress_d(idx: int, total: int, num_contrat: str, titulaire: str):
                frac = idx / max(total, 1)
                progress_bar_d.progress(frac, text=f"{idx}/{total} — {num_contrat}")
                progress_label_d.markdown(f"[{idx}/{total}] Lecture du contrat **{num_contrat}** ({titulaire})...")

            det_result = fetch_and_save_suravenir_details(
                proxeema_token=prox_token,
                suravenir_username=surav_username,
                suravenir_password=surav_password,
                progress_callback=_on_progress_d,
            )
            progress_bar_d.progress(1.0, text="Synchronisation terminée !")
            progress_label_d.empty()

            st.cache_resource.clear()
            st.cache_data.clear()

            nb_ok_d = len(det_result["details"])
            nb_err_d = len(det_result["errors"])
            nb_tot_d = det_result["total"]
            sd_status.update(
                label=f"Caractéristiques Suravenir synchronisées : {nb_ok_d}/{nb_tot_d} contrats",
                state="complete" if nb_err_d == 0 else "error",
            )

        if det_result["details"]:
            st.success(
                f"✅ **{len(det_result['details'])} / {det_result['total']}** contrats synchronisés dans `{det_result['details_path'].name}`."
            )
            with st.expander(f"Voir les intérêts fonds € et frais UC des {len(det_result['details'])} contrats"):
                df_det = pd.DataFrame(
                    [
                        {
                            "N° de contrat": d["numero_contrat"],
                            "Titulaire": d.get("titulaire", ""),
                            "Produit": d.get("produit", ""),
                            "Solde (€)": d.get("estimated_balance"),
                            "Intérêts nets fonds € (€)": d.get("net_interest_amount"),
                            "Frais UC courus (€)": d.get("uc_management_fee"),
                            "Ajustement net (€)": d.get("net_adjustment"),
                        }
                        for d in det_result["details"]
                    ]
                )
                st.dataframe(df_det, use_container_width=True, hide_index=True)

        if det_result["errors"]:
            st.warning(f"⚠️ {len(det_result['errors'])} contrat(s) en erreur :")
            st.dataframe(pd.DataFrame(det_result["errors"]), use_container_width=True, hide_index=True)
    except Exception as exc:
        st.error(f"Échec de la récupération des caractéristiques Suravenir : {exc}")

st.divider()
st.subheader("Extranet APICIL (Historique des versements et frais)")

saved_apicil = load_apicil_credentials()
with st.container(border=True):
    st.markdown("**Identifiants Extranet APICIL / Intencial**")
    if apicil_credentials_exist() and saved_apicil["username"]:
        st.success(f"Identifiants APICIL mémorisés dans le coffre local chiffré ({saved_apicil['username']}).")
    else:
        st.info("Saisissez vos identifiants APICIL ci-dessous puis cliquez sur Mémoriser.")

    col_au, col_ap = st.columns(2)
    with col_au:
        apicil_username = st.text_input(
            "Identifiant APICIL",
            value=saved_apicil["username"],
            key="apicil_user_input",
        )
    with col_ap:
        apicil_password = st.text_input(
            "Mot de passe APICIL",
            value=saved_apicil["password"],
            type="password",
            key="apicil_pass_input",
        )

    col_asave, col_adel, col_adev, _ = st.columns([1, 1, 1, 1])
    with col_asave:
        if st.button("💾 Mémoriser les identifiants APICIL"):
            try:
                save_apicil_credentials(apicil_username, apicil_password)
                st.success("Identifiants APICIL enregistrés dans le coffre local chiffré.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    with col_adel:
        if st.button("🗑️ Supprimer APICIL du coffre", disabled=not apicil_credentials_exist()):
            try:
                delete_apicil_credentials()
                st.success("Identifiants APICIL supprimés du coffre local.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    with col_adev:
        if st.button("🔓 Réinitialiser appareil de confiance", disabled=not apicil_device_cookies_exist()):
            try:
                delete_apicil_device_cookies()
                st.session_state.pop("apicil_otp_pending", None)
                st.success("Cookie d'appareil de confiance APICIL supprimé.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

apicil_ops_path = Path(DEFAULT_PDF_DIR) / APICIL_OPERATIONS_FILENAME
apicil_status_parts: list[str] = []
if apicil_ops_path.exists():
    try:
        ap_meta = json.loads(apicil_ops_path.read_text(encoding="utf-8"))
        fetched_str = str(ap_meta.get("fetched_at") or "")[:16].replace("T", " ")
        cnt_str = ap_meta.get("contracts_count", len(ap_meta.get("contracts") or []))
        apicil_status_parts.append(f"Dernière synchro APICIL : {cnt_str} contrat(s) ({fetched_str})")
    except Exception:
        apicil_status_parts.append(f"Fichier `{APICIL_OPERATIONS_FILENAME}` présent")
else:
    apicil_status_parts.append("Aucune synchronisation APICIL enregistrée pour le moment")

if apicil_device_cookies_exist():
    dev_meta = load_apicil_device_cookies()
    dev_saved = str(dev_meta.get("saved_at") or "")[:10]
    apicil_status_parts.append(
        f"Appareil de confiance APICIL mémorisé (90 j{f' depuis le {dev_saved}' if dev_saved else ''})"
    )
else:
    apicil_status_parts.append("Code 2FA email requis à la prochaine première connexion")
st.caption(" • ".join(apicil_status_parts))

fetch_apicil_clicked = st.button(
    "📄 Synchroniser l'historique des versements et frais APICIL (tous les contrats)",
    type="primary",
    use_container_width=True,
    key="btn_sync_apicil_ops",
)


def _run_apicil_sync(otp_code: str | None = None, remember_dev: bool = True):
    try:
        with st.status("Synchronisation APICIL Hub en cours...", expanded=True) as ap_status:
            st.write("🔐 Authentification sur `hub-stellium.avepargne.fr`...")
            progress_bar_ap = st.progress(0.0, text="Initialisation de la lecture APICIL...")
            progress_label_ap = st.empty()

            def _on_ap_progress(idx: int, total: int, cid: str, titulaire: str):
                frac = idx / max(total, 1)
                progress_bar_ap.progress(frac, text=f"{idx}/{total} — {cid}")
                progress_label_ap.markdown(f"[{idx}/{total}] Lecture du contrat **{cid}** ({titulaire})...")

            ap_res = fetch_and_save_apicil_operations(
                apicil_username=apicil_username,
                apicil_password=apicil_password,
                otp=otp_code,
                remember_device=remember_dev,
                progress_callback=_on_ap_progress,
            )
            progress_bar_ap.progress(1.0, text="Synchronisation APICIL terminée !")
            progress_label_ap.empty()

            st.session_state.pop("apicil_otp_pending", None)
            st.cache_resource.clear()
            st.cache_data.clear()

            nb_ok_ap = len(ap_res["synced"])
            nb_err_ap = len(ap_res["errors"])
            nb_tot_ap = ap_res["total"]
            ap_status.update(
                label=f"Historique APICIL synchronisé : {nb_ok_ap}/{nb_tot_ap} contrats",
                state="complete" if nb_err_ap == 0 else "error",
            )

        if ap_res["synced"]:
            trusted_msg = " (appareil mémorisé 90 jours)" if ap_res.get("trusted_device_saved") else ""
            st.success(
                f"✅ **{len(ap_res['synced'])} / {ap_res['total']}** contrats APICIL enregistrés "
                f"dans `{ap_res['operations_path'].name}`{trusted_msg}."
            )
            with st.expander(f"Voir le détail des {len(ap_res['synced'])} contrats APICIL synchronisés"):
                df_ap_sync = pd.DataFrame(
                    [
                        {
                            "N° de contrat": d["contrat_id"],
                            "Titulaire": d.get("titulaire", ""),
                            "Produit": d.get("produit", ""),
                            "Type": d.get("type_produit", ""),
                            "Mouvements": d.get("nb_mouvements", 0),
                            "Versements bruts (€)": d.get("versements_bruts", 0.0),
                            "Versements nets (€)": d.get("versements_nets", 0.0),
                            "Frais entrée (€)": d.get("frais_entree", 0.0),
                            "Frais gestion UC (€)": d.get("frais_gestion_uc", 0.0),
                            "Intérêts nets fonds € (€)": d.get("interets_fonds_euros_nets", 0.0),
                        }
                        for d in ap_res["synced"]
                    ]
                )
                st.dataframe(df_ap_sync, use_container_width=True, hide_index=True)

        if ap_res["errors"]:
            st.warning(f"⚠️ {len(ap_res['errors'])} contrat(s) APICIL en erreur :")
            st.dataframe(pd.DataFrame(ap_res["errors"]), use_container_width=True, hide_index=True)

    except ApicilOtpRequiredError as otp_exc:
        st.session_state["apicil_otp_pending"] = {
            "contact": otp_exc.contact,
            "type_contact": otp_exc.type_contact,
            "period_days": otp_exc.period_days,
            "message": otp_exc.message,
        }
        st.info(
            f"🔐 Authentification forte APICIL requise : {otp_exc.message}"
        )
    except Exception as exc:
        st.error(f"Échec de la synchronisation APICIL : {exc}")


if fetch_apicil_clicked:
    _run_apicil_sync(otp_code=None, remember_dev=True)

otp_pending = st.session_state.get("apicil_otp_pending")
if isinstance(otp_pending, dict):
    with st.container(border=True):
        st.markdown("**Validation 2FA APICIL requise**")
        st.caption(
            otp_pending.get("message")
            or f"Saisissez le code de sécurité envoyé à {otp_pending.get('contact') or 'votre email'}."
        )
        col_otp1, col_otp2 = st.columns([2, 2])
        with col_otp1:
            apicil_otp_input = st.text_input(
                "Code de sécurité APICIL",
                max_chars=8,
                key="apicil_otp_code_input",
                placeholder="Ex: 123456",
            )
        with col_otp2:
            period_d = otp_pending.get("period_days") or 90
            apicil_remember_dev = st.checkbox(
                f"Mémoriser cet appareil ({period_d} jours)",
                value=True,
                key="apicil_remember_device_cb",
            )
        col_ov1, col_ov2, _ = st.columns([1.4, 1.2, 1.4])
        with col_ov1:
            validate_otp_clicked = st.button(
                "✅ Valider le code et synchroniser",
                type="primary",
                use_container_width=True,
                key="btn_validate_apicil_otp",
            )
        with col_ov2:
            resend_otp_clicked = st.button(
                "📧 Renvoyer un code",
                use_container_width=True,
                key="btn_resend_apicil_otp",
            )

        if resend_otp_clicked:
            try:
                resend_apicil_otp(apicil_username, apicil_password)
                st.success(f"Nouveau code de sécurité renvoyé vers {otp_pending.get('contact') or 'votre contact'}.")
            except Exception as exc:
                st.error(f"Impossible de renvoyer le code : {exc}")

        if validate_otp_clicked:
            if not (apicil_otp_input or "").strip():
                st.warning("Veuillez saisir le code de sécurité reçu.")
            else:
                _run_apicil_sync(otp_code=apicil_otp_input.strip(), remember_dev=apicil_remember_dev)

st.divider()
st.subheader("Quantalys Optimiz-Portfolio (Historique de performance des fonds)")
st.caption(
    "Récupération automatique de tous les supports du portefeuille et des listes de fonds types, "
    "mise à jour différentielle d'une allocation iso-weight sur https://optimiz-portfolio.quantalys.com/Stellium "
    "(mêmes identifiants CAS Prodemial / Proxeema que ci-dessus) et téléchargement de l'historique quotidien en CSV (`Export_Top_10_test.csv`)."
)

col_q1, col_q2 = st.columns([1, 2])
with col_q1:
    quantalys_alloc_name = st.text_input(
        "Nom de l'allocation sur Optimiz-Portfolio",
        value="Top 10 test",
        help="Si une allocation personnelle portant ce nom existe déjà sur Optimiz-Portfolio, sa composition sera mise à jour ; sinon elle sera créée.",
    )
with col_q2:
    include_model_lists_q = st.checkbox(
        "Inclure les fonds des listes types",
        value=True,
        help="Ajoute automatiquement tous les supports uniques des listes de fonds types enregistrées (hors fonds euros et produits structurés sauf case cochée).",
    )
    include_structured_q = st.checkbox(
        "Inclure les produits structurés dans l'allocation Optimiz-Portfolio",
        value=False,
        help="Par défaut, les supports en euros et les produits structurés sont exclus afin qu'un produit structuré échu ne bloque pas la date de fin de la courbe agrégée du portefeuille.",
    )
    archive_fonds_prev = st.checkbox(
        "Archiver l'ancien fichier d'historique des fonds dans 00_Exports/old/3_Fonds/",
        value=True,
        help="Déplace les fichiers CSV existants de 3_Fonds vers old/3_Fonds/ avant d'enregistrer le nouveau fichier.",
    )

try:
    preview_funds_info = extract_portfolio_funds_from_exports(
        include_structured=include_structured_q,
        include_model_lists=include_model_lists_q,
    )
    ml_added_preview = int(preview_funds_info.get("model_lists_added_count") or 0)
    ml_suffix = f", dont {ml_added_preview} issus des listes types" if ml_added_preview > 0 else ""
    with st.expander(
        f"Aperçu des supports détectés dans `{preview_funds_info['source_file'].name}` "
        f"({len(preview_funds_info['target_funds'])} fonds retenus / {preview_funds_info['all_unique_count']} supports uniques{ml_suffix})"
    ):
        df_preview_target = pd.DataFrame(preview_funds_info["target_funds"]).rename(
            columns={"code_isin": "Code ISIN", "support": "Support", "type": "Type", "source": "Source"}
        )
        st.dataframe(df_preview_target, use_container_width=True, hide_index=True)
        if preview_funds_info["excluded_supports"]:
            st.caption(f"Supports exclus ({len(preview_funds_info['excluded_supports'])}) :")
            df_preview_excl = pd.DataFrame(preview_funds_info["excluded_supports"]).rename(
                columns={"code_isin": "Code ISIN", "support": "Support", "type": "Type", "source": "Source", "raison": "Raison"}
            )
            st.dataframe(df_preview_excl, use_container_width=True, hide_index=True)
except Exception as exc:
    st.warning(f"Impossible de prévisualiser les supports du portefeuille : {exc}")

fetch_quantalys_clicked = st.button(
    "📈 Mettre à jour l'allocation iso-weight et télécharger l'historique des fonds (CSV)",
    type="primary",
    use_container_width=True,
)

if fetch_quantalys_clicked:
    try:
        with st.status(
            "Mise à jour de l'allocation iso-weight et export CSV sur Quantalys Optimiz-Portfolio...",
            expanded=True,
        ) as q_status:
            q_progress_bar = st.progress(0.0, text="Initialisation...")

            def _on_q_progress(step: int, total_steps: int, msg: str):
                st.write(f"🔄 **Étape {step}/{total_steps}** — {msg}")
                q_progress_bar.progress(min(step / max(total_steps, 1), 1.0), text=msg)

            q_result = fetch_and_save_quantalys_top10_csv(
                username=username,
                password=password,
                allocation_name=quantalys_alloc_name,
                include_structured=include_structured_q,
                include_model_lists=include_model_lists_q,
                archive_previous=archive_fonds_prev,
                progress_callback=_on_q_progress,
            )
            q_progress_bar.progress(1.0, text="Historique des fonds mis à jour !")
            st.cache_data.clear()
            q_status.update(
                label=(
                    f"Historique des fonds mis à jour avec succès : {q_result['file_path'].name} "
                    f"({q_result['unique_products_count']} fonds dans l'allocation « {q_result['allocation_name']} ») !"
                ),
                state="complete",
            )

        plage_dates = (
            f"du **{q_result['min_portfolio_date']}** au **{q_result['max_portfolio_date']}**"
            if q_result["min_portfolio_date"] and q_result["max_portfolio_date"]
            else "disponible"
        )
        ml_added_res = int(q_result.get("model_lists_added_count") or 0)
        ml_detail = f", dont **{ml_added_res}** issus des listes types" if q_result.get("include_model_lists") and ml_added_res > 0 else ""
        st.success(
            f"✅ Fichier enregistré : **`{q_result['file_path'].name}`** "
            f"({q_result['size_bytes'] / (1024 * 1024):.2f} Mo, {q_result['line_count']:,} lignes, "
            f"historique {plage_dates}).\n\n"
            f"- **Allocation Optimiz-Portfolio** : `{q_result['allocation_name']}` (ID `{q_result['allocation_id']}`)\n"
            f"- **Fonds inclus (iso-weight)** : **{q_result['unique_products_count']}** fonds Quantalys "
            f"(couvrant **{len(q_result['resolved_funds'])}** codes ISIN{ml_detail})"
        )

        with st.expander(f"Voir les {len(q_result['resolved_funds'])} supports résolus et intégrés dans l'historique"):
            df_res = pd.DataFrame(q_result["resolved_funds"]).rename(
                columns={
                    "code_isin_portefeuille": "ISIN Portefeuille",
                    "support_portefeuille": "Support Portefeuille",
                    "type_portefeuille": "Type",
                    "code_isin_quantalys": "ISIN Quantalys",
                    "nom_quantalys": "Nom Quantalys",
                    "id_produit": "ID Quantalys",
                    "mode_resolution": "Résolution",
                }
            )
            st.dataframe(df_res, use_container_width=True, hide_index=True)

        if q_result["unresolved_funds"]:
            st.warning(
                f"⚠️ {len(q_result['unresolved_funds'])} support(s) n'ont pas été trouvés dans Quantalys Optimiz-Portfolio :"
            )
            st.dataframe(pd.DataFrame(q_result["unresolved_funds"]), use_container_width=True, hide_index=True)

    except Exception as exc:
        st.error(f"Échec de la mise à jour de l'historique des fonds sur Quantalys : {exc}")

st.divider()
st.subheader("Fichiers actuellement présents dans 00_Exports")

col_c, col_s, col_f, col_p = st.columns(4)

with col_c:
    st.markdown("**1_Selection_Actifs (Contrats)**")
    contrats_files = sorted(Path(REAL_DATA_CONTRATS_PATH).glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not contrats_files:
        st.warning("Aucun fichier CSV présent.")
    else:
        for f in contrats_files:
            mtime = datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
            st.caption(f"📄 `{f.name}` — modifié le {mtime} ({f.stat().st_size / 1024:.1f} Ko)")
        try:
            df_c_preview = pd.read_csv(contrats_files[0], sep=";", decimal=",", thousands=" ")
            st.metric("Nombre de contrats dans le dernier export", len(df_c_preview))
            if "Date de valorisation" in df_c_preview.columns:
                st.caption(f"Dates de valorisation : {', '.join(df_c_preview['Date de valorisation'].dropna().astype(str).unique()[:3])}")
        except Exception:
            pass

with col_s:
    st.markdown("**2_Situations_Detaillées (Supports)**")
    supports_files = sorted(Path(REAL_DATA_ALLOCATIONS_PATH).glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not supports_files:
        st.warning("Aucun fichier CSV présent.")
    else:
        for f in supports_files:
            mtime = datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
            st.caption(f"📄 `{f.name}` — modifié le {mtime} ({f.stat().st_size / 1024:.1f} Ko)")
        try:
            df_s_preview = pd.read_csv(supports_files[0], sep=";", decimal=",", thousands=" ")
            st.metric("Nombre de lignes de supports dans le dernier export", len(df_s_preview))
            if "Date d'import" in df_s_preview.columns:
                st.caption(f"Date d'import : {', '.join(df_s_preview['Date d\'import'].dropna().astype(str).unique()[:3])}")
        except Exception:
            pass

with col_f:
    st.markdown("**3_Fonds (Historique Quantalys)**")
    fonds_files = sorted(Path(REAL_DATA_FONDS_PATH).glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not fonds_files:
        st.warning("Aucun fichier CSV présent.")
    else:
        for f in fonds_files:
            mtime = datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
            st.caption(f"📈 `{f.name}` — modifié le {mtime} ({f.stat().st_size / (1024 * 1024):.2f} Mo)")
        try:
            df_f_preview = pd.read_csv(fonds_files[0], sep=";", decimal=",", encoding="latin-1")
            nb_fonds_hist = df_f_preview[df_f_preview["Code ISIN"] != "Portefeuille"]["Code ISIN"].nunique()
            st.metric("Fonds dans l'historique", nb_fonds_hist)
            df_port_rows = df_f_preview[df_f_preview["Code ISIN"] == "Portefeuille"]
            if not df_port_rows.empty:
                st.caption(f"Dernière date : {df_port_rows['Date'].iloc[-1]}")
        except Exception:
            pass

with col_p:
    st.markdown("**04_Opérations (Éditions PDF Suravenir)**")
    pdf_files = sorted(Path(DEFAULT_PDF_DIR).glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not pdf_files:
        st.warning("Aucun fichier PDF présent.")
    else:
        st.metric("Nombre de fichiers PDF dans 04_Opérations", len(pdf_files))
        latest_mtime = datetime.fromtimestamp(pdf_files[0].stat().st_mtime).strftime("%d/%m/%Y %H:%M")
        st.caption(f"Dernier PDF mis à jour : `{pdf_files[0].name}` ({latest_mtime})")
        with st.expander("Voir les derniers PDF modifiés"):
            for pf in pdf_files[:15]:
                pmtime = datetime.fromtimestamp(pf.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                st.caption(f"📑 `{pf.name}` — {pmtime} ({pf.stat().st_size / 1024:.1f} Ko)")

