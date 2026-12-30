import base64
import csv
import hashlib
import hmac
import html as html_lib
import json
import re
import secrets
import shutil
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from cryptography.fernet import InvalidToken

from config import (
    BASE_EXPORTS_PATH,
    REAL_DATA_ALLOCATIONS_PATH,
    REAL_DATA_CONTRATS_PATH,
    REAL_DATA_FONDS_MODELES_DIR,
    REAL_DATA_FONDS_PATH,
)
from gemini_secret import GEMINI_SECRET_DIR, ensure_secret_dir, get_fernet
from pdf_tri_analysis import DEFAULT_PDF_DIR

PROXEEMA_VAULT_PATH = GEMINI_SECRET_DIR / "proxeema_credentials.enc"
SURAVENIR_VAULT_PATH = GEMINI_SECRET_DIR / "suravenir_credentials.enc"
APICIL_VAULT_PATH = GEMINI_SECRET_DIR / "apicil_credentials.enc"
APICIL_DEVICE_VAULT_PATH = GEMINI_SECRET_DIR / "apicil_device.enc"
SURAVENIR_DETAILS_FILENAME = "suravenir_contract_details.json"
SURAVENIR_DETAILS_PATH = Path(DEFAULT_PDF_DIR) / SURAVENIR_DETAILS_FILENAME
APICIL_HUB_BASE = "https://hub-stellium.avepargne.fr"
APICIL_FRONT_ORIGIN = "https://front-stellium.avepargne.fr"
APICIL_CSRF_KEY = b"02a91d3c81"
APICIL_OPERATIONS_FILENAME = "apicil_operations.json"

CAS_AUTHORIZE_URL = "https://reseau.prodemial.fr/cas/oauth2.0/authorize"
CAS_CLIENT_ID = "AVHk0axUd7.prod.box"
PROXEEMA_REDIRECT_URI = "https://proxeema.finzzle-groupe.com/contrats-stellium"
GRAPHQL_URL = "https://business-gateway-api.finzzle-groupe.com/graphql"

ORIADYS_BASE_URL = "https://oriadys.suravenir.fr"
ORIADYS_CLIENTS_CONTRATS_URL = f"{ORIADYS_BASE_URL}/clients-contrats"
ORIADYS_GROUP_CONTRATS_URL = f"{ORIADYS_BASE_URL}/group/partenaire/clients-contrats"
ORIADYS_EFORM_URL = f"{ORIADYS_BASE_URL}/formulaire-e-signature"
ORIADYS_EFORM_PORTLET_ID = "com_arkea_suravenir_portal_common_e_form_EFormPortlet"

QUANTALYS_BASE_URL = "https://optimiz-portfolio.quantalys.com"
QUANTALYS_STELLIUM_URL = f"{QUANTALYS_BASE_URL}/Stellium"
DEFAULT_TOP10_CSV_FILENAME = "Export_Top_10_test.csv"

MUTATION_EXPORT_CONTRATS = """
mutation GenerateContratsAgregationExport($filter: ContratConsultantFilterInput!) {
  generateContratsAgregationExport(filter: $filter) {
    fileName
    sasUrl
  }
}
"""

MUTATION_EXPORT_SUPPORTS = """
mutation GenerateSupportsAgregationExport($filter: SupportConsultantFilterInput!) {
  generateSupportsAgregationExport(filter: $filter) {
    fileName
    sasUrl
  }
}
"""

QUERY_CONTRATS_CONSULTANT_SURAVENIR = """
query contratsConsultantListe($filter: ContratConsultantFilterInput!, $take: Int, $skip: Int) {
  contratsConsultant(filter: $filter, take: $take, skip: $skip) {
    totalCount
    items {
      idContrat
      numeroContrat
      valorisation
      dateValorisation
      produit {
        designation
        enveloppe {
          libelle
        }
        partenaire {
          libelleLong
        }
      }
      contratsInvestisseurs {
        codeInvestisseur
        idPersonnePartenaire
        investisseur {
          nom
          prenom
        }
      }
    }
  }
}
"""

QUERY_CONTRATS_INVESTISSEUR = """
query contratsInvestisseurs($codeInvestisseur: String!) {
  contratsInvestisseur(codeInvestisseur: $codeInvestisseur) {
    idContrat
    idPersonnePartenaire
  }
}
"""


def load_proxeema_credentials() -> dict:
    if not PROXEEMA_VAULT_PATH.exists():
        return {"username": "", "password": ""}
    try:
        token = PROXEEMA_VAULT_PATH.read_bytes()
        data = json.loads(get_fernet().decrypt(token).decode("utf-8"))
        return {
            "username": str(data.get("username", "")).strip(),
            "password": str(data.get("password", "")),
        }
    except (OSError, InvalidToken, ValueError, json.JSONDecodeError):
        return {"username": "", "password": ""}


def save_proxeema_credentials(username: str, password: str):
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        raise ValueError("Veuillez renseigner l'identifiant et le mot de passe.")
    ensure_secret_dir()
    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    token = get_fernet().encrypt(payload)
    PROXEEMA_VAULT_PATH.write_bytes(token)
    try:
        PROXEEMA_VAULT_PATH.chmod(0o600)
    except OSError:
        pass


def delete_proxeema_credentials():
    if PROXEEMA_VAULT_PATH.exists():
        PROXEEMA_VAULT_PATH.unlink()


def proxeema_credentials_exist() -> bool:
    return PROXEEMA_VAULT_PATH.exists()


def load_suravenir_credentials() -> dict:
    if not SURAVENIR_VAULT_PATH.exists():
        return {"username": "", "password": ""}
    try:
        token = SURAVENIR_VAULT_PATH.read_bytes()
        data = json.loads(get_fernet().decrypt(token).decode("utf-8"))
        return {
            "username": str(data.get("username", "")).strip(),
            "password": str(data.get("password", "")),
        }
    except (OSError, InvalidToken, ValueError, json.JSONDecodeError):
        return {"username": "", "password": ""}


def save_suravenir_credentials(username: str, password: str):
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        raise ValueError("Veuillez renseigner l'identifiant et le mot de passe Suravenir.")
    ensure_secret_dir()
    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    token = get_fernet().encrypt(payload)
    SURAVENIR_VAULT_PATH.write_bytes(token)
    try:
        SURAVENIR_VAULT_PATH.chmod(0o600)
    except OSError:
        pass


def delete_suravenir_credentials():
    if SURAVENIR_VAULT_PATH.exists():
        SURAVENIR_VAULT_PATH.unlink()


def suravenir_credentials_exist() -> bool:
    return SURAVENIR_VAULT_PATH.exists()


def _load_vault_credentials(vault_path: Path) -> dict:
    """Déchiffre un couple identifiant/mot de passe depuis le coffre Fernet."""
    if not vault_path.exists():
        return {"username": "", "password": ""}
    try:
        token = vault_path.read_bytes()
        data = json.loads(get_fernet().decrypt(token).decode("utf-8"))
        return {
            "username": str(data.get("username", "")).strip(),
            "password": str(data.get("password", "")),
        }
    except (OSError, InvalidToken, ValueError, json.JSONDecodeError):
        return {"username": "", "password": ""}


def _save_vault_credentials(vault_path: Path, username: str, password: str, error_msg: str) -> None:
    """Chiffre et enregistre un couple identifiant/mot de passe dans le coffre Fernet (chmod 0600)."""
    clean_user = (username or "").strip()
    raw_password = password or ""
    if not clean_user or not raw_password:
        raise ValueError(error_msg)
    ensure_secret_dir()
    payload = json.dumps({"username": clean_user, "password": raw_password}).encode("utf-8")
    token = get_fernet().encrypt(payload)
    vault_path.write_bytes(token)
    try:
        vault_path.chmod(0o600)
    except OSError:
        pass


def load_apicil_credentials() -> dict:
    """Charge les identifiants APICIL depuis `~/.01_suivi_av_per/apicil_credentials.enc`."""
    return _load_vault_credentials(APICIL_VAULT_PATH)


def save_apicil_credentials(username: str, password: str) -> None:
    """Enregistre les identifiants APICIL dans le coffre local chiffré."""
    _save_vault_credentials(
        APICIL_VAULT_PATH,
        username,
        password,
        "Veuillez renseigner l'identifiant et le mot de passe APICIL.",
    )


def delete_apicil_credentials() -> None:
    """Supprime le coffre chiffré des identifiants APICIL."""
    if APICIL_VAULT_PATH.exists():
        APICIL_VAULT_PATH.unlink()


def apicil_credentials_exist() -> bool:
    """Indique si des identifiants APICIL sont mémorisés dans le coffre local."""
    return APICIL_VAULT_PATH.exists()


def _extract_access_token_from_url(url: str) -> str | None:
    if not url:
        return None
    match = re.search(r"[#?&]access_token=([^&#\s]+)", url)
    if match:
        return match.group(1)
    parsed = urlparse(url)
    for part in (parsed.fragment, parsed.query):
        qs = parse_qs(part)
        if "access_token" in qs and qs["access_token"]:
            return qs["access_token"][0]
    return None


def authenticate_proxeema(username: str, password: str, timeout: int = 25) -> str:
    """
    Authentifie l'utilisateur sur le serveur CAS Prodemial / Finzzle et retourne le Bearer access_token OAuth2.
    """
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        raise ValueError(
            "Identifiant et mot de passe Proxeema requis "
            "(section « Identifiants Proxeema » en haut de la page Import données)."
        )

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
        }
    )

    auth_params = {
        "response_type": "token",
        "client_id": CAS_CLIENT_ID,
        "redirect_uri": PROXEEMA_REDIRECT_URI,
    }
    resp = session.get(CAS_AUTHORIZE_URL, params=auth_params, allow_redirects=True, timeout=timeout)
    resp.raise_for_status()

    # Si déjà authentifié et redirigé avec un token
    token = _extract_access_token_from_url(resp.url)
    if token:
        return token

    html = resp.text
    exec_match = re.search(r'<input[^>]*name=["\']execution["\'][^>]*value=["\']([^"\']+)["\']', html)
    if not exec_match:
        exec_match = re.search(r'value=["\']([^"\']+)["\'][^>]*name=["\']execution["\']', html)
    if not exec_match:
        raise RuntimeError("Impossible de récupérer le jeton d'exécution sur la page de connexion CAS.")

    execution_token = exec_match.group(1)

    action_match = re.search(r'<form[^>]*id=["\']fm1["\'][^>]*action=["\']([^"\']+)["\']', html)
    post_url = urljoin(resp.url, action_match.group(1)) if action_match else resp.url

    form_data = {
        "username": username,
        "password": password,
        "execution": execution_token,
        "_eventId": "submit",
        "geolocation": "",
    }

    current_resp = session.post(post_url, data=form_data, allow_redirects=False, timeout=timeout)

    # Suivre manuellement la chaîne de redirections CAS -> OAuth2 -> Proxeema#access_token=...
    for _ in range(12):
        location = current_resp.headers.get("Location")
        if not location:
            break
        token = _extract_access_token_from_url(location)
        if token:
            return token
        next_url = urljoin(current_resp.url, location)
        token = _extract_access_token_from_url(next_url)
        if token:
            return token
        current_resp = session.get(next_url, allow_redirects=False, timeout=timeout)

    token = _extract_access_token_from_url(current_resp.url)
    if token:
        return token

    # Vérifier si la page contient un message d'erreur CAS
    body = current_resp.text or ""
    if "Invalid credentials" in body or "identifiants" in body.lower() or 'id="fm1"' in body:
        raise ValueError("Identifiant ou mot de passe incorrect (ou validation supplémentaire requise sur le portail).")

    raise RuntimeError(
        f"Authentification incomplète (statut HTTP {current_resp.status_code}). "
        "Aucun access_token n'a été retourné par le serveur CAS."
    )


def _call_export_mutation(access_token: str, query: str, variables: dict, timeout: int = 60) -> tuple[str, str]:
    headers = {
        "Authorization": f"Bearer {access_token.strip()}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Origin": "https://proxeema.finzzle-groupe.com",
        "Referer": "https://proxeema.finzzle-groupe.com/contrats-stellium",
    }
    resp = requests.post(
        GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers=headers,
        timeout=timeout,
    )
    if resp.status_code == 401:
        raise PermissionError("Jeton d'accès expiré ou non autorisé (HTTP 401).")
    resp.raise_for_status()
    payload = resp.json()

    if payload.get("errors"):
        err_msg = "; ".join(str(e.get("message", e)) for e in payload["errors"])
        raise RuntimeError(f"Erreur GraphQL Proxeema : {err_msg}")

    data = payload.get("data") or {}
    export_obj = (
        data.get("generateContratsAgregationExport")
        or data.get("generateSupportsAgregationExport")
        or {}
    )
    sas_url = export_obj.get("sasUrl")
    file_name = export_obj.get("fileName")
    if not sas_url:
        raise RuntimeError("L'API Proxeema n'a pas retourné d'URL de téléchargement (sasUrl vide).")
    return sas_url, file_name or ""


def _archive_existing_csvs(target_dir: Path, old_dir: Path, keep_filename: str):
    old_dir.mkdir(parents=True, exist_ok=True)
    for csv_path in target_dir.glob("*.csv"):
        if csv_path.name == keep_filename:
            continue
        dest = old_dir / csv_path.name
        shutil.move(str(csv_path), str(dest))


def fetch_and_save_proxeema_exports(access_token: str, archive_previous: bool = True) -> dict:
    """
    Génère et télécharge les 2 exports CSV Proxeema :
    1) Contrats -> 00_Exports/1_Selection_Actifs/Export_Contrats_YYYY_MM_DD.csv
    2) Supports (Situations détaillées) -> 00_Exports/2_Situations_Detaillées/Export_Supports_YYYY_MM_DD.csv
    """
    date_suffix = datetime.now().strftime("%Y_%m_%d")
    contrats_dir = Path(REAL_DATA_CONTRATS_PATH)
    supports_dir = Path(REAL_DATA_ALLOCATIONS_PATH)
    old_dir = Path(BASE_EXPORTS_PATH) / "old"

    contrats_dir.mkdir(parents=True, exist_ok=True)
    supports_dir.mkdir(parents=True, exist_ok=True)

    # 1. Export Contrats
    contrats_vars = {
        "filter": {
            "filter": "",
            "enveloppes": [],
            "partenaires": [],
            "vp": [],
            "supports": [],
        }
    }
    contrats_sas_url, contrats_remote_name = _call_export_mutation(
        access_token, MUTATION_EXPORT_CONTRATS, contrats_vars
    )
    contrats_resp = requests.get(contrats_sas_url, timeout=60)
    contrats_resp.raise_for_status()

    contrats_filename = f"Export_Contrats_{date_suffix}.csv"
    contrats_path = contrats_dir / contrats_filename
    if archive_previous:
        _archive_existing_csvs(contrats_dir, old_dir, keep_filename=contrats_filename)
    contrats_path.write_bytes(contrats_resp.content)

    # 2. Export Supports (Situations détaillées)
    supports_vars = {
        "filter": {
            "filter": "",
            "societesGestion": [],
            "classesActif": [],
        }
    }
    supports_sas_url, supports_remote_name = _call_export_mutation(
        access_token, MUTATION_EXPORT_SUPPORTS, supports_vars
    )
    supports_resp = requests.get(supports_sas_url, timeout=60)
    supports_resp.raise_for_status()

    supports_filename = f"Export_Supports_{date_suffix}.csv"
    supports_path = supports_dir / supports_filename
    if archive_previous:
        _archive_existing_csvs(supports_dir, old_dir, keep_filename=supports_filename)
    supports_path.write_bytes(supports_resp.content)

    return {
        "contrats_path": contrats_path,
        "contrats_remote_name": contrats_remote_name,
        "contrats_size": len(contrats_resp.content),
        "supports_path": supports_path,
        "supports_remote_name": supports_remote_name,
        "supports_size": len(supports_resp.content),
    }


def fetch_suravenir_contracts_from_proxeema(access_token: str, timeout: int = 30) -> list[dict]:
    """
    Récupère la liste de tous les contrats Suravenir depuis l'API GraphQL Proxeema,
    avec leur numéro de contrat (`numeroContrat`) et l'identifiant personne partenaire
    Suravenir (`idPersonnePartenaire` / `externalPersonId`).
    """
    headers = {
        "Authorization": f"Bearer {access_token.strip()}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Origin": "https://proxeema.finzzle-groupe.com",
        "Referer": "https://proxeema.finzzle-groupe.com/contrats-stellium",
    }

    all_items: list[dict] = []
    skip = 0
    page_size = 100

    while True:
        variables = {
            "filter": {
                "filter": "",
                "enveloppes": [],
                "partenaires": [],
                "vp": [],
                "supports": [],
            },
            "take": page_size,
            "skip": skip,
        }
        resp = requests.post(
            GRAPHQL_URL,
            json={"query": QUERY_CONTRATS_CONSULTANT_SURAVENIR, "variables": variables},
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code == 401:
            raise PermissionError("Jeton d'accès Proxeema expiré ou non autorisé (HTTP 401).")
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errors"):
            err_msg = "; ".join(str(e.get("message", e)) for e in payload["errors"])
            raise RuntimeError(f"Erreur GraphQL Proxeema (liste contrats) : {err_msg}")

        container = (payload.get("data") or {}).get("contratsConsultant") or {}
        items = container.get("items") or []
        total_count = int(container.get("totalCount") or 0)
        all_items.extend(items)
        skip += len(items)
        if not items or skip >= total_count:
            break

    suravenir_items = [
        it
        for it in all_items
        if "SURAVENIR"
        in str(((it.get("produit") or {}).get("partenaire") or {}).get("libelleLong", "")).upper()
    ]

    # Si certains contrats n'ont pas idPersonnePartenaire directement renseigné, le récupérer via contratsInvestisseur
    missing_investor_codes = sorted(
        {
            inv.get("codeInvestisseur")
            for it in suravenir_items
            for inv in (it.get("contratsInvestisseurs") or [])
            if inv.get("codeInvestisseur") and not inv.get("idPersonnePartenaire")
        }
    )

    fallback_person_map: dict[tuple[str, str], str] = {}
    if missing_investor_codes:
        def _fetch_inv(code_inv: str):
            r_inv = requests.post(
                GRAPHQL_URL,
                json={"query": QUERY_CONTRATS_INVESTISSEUR, "variables": {"codeInvestisseur": code_inv}},
                headers=headers,
                timeout=timeout,
            )
            r_inv.raise_for_status()
            rows = ((r_inv.json().get("data") or {}).get("contratsInvestisseur")) or []
            return code_inv, rows

        with ThreadPoolExecutor(max_workers=6) as executor:
            for code_inv, rows in executor.map(_fetch_inv, missing_investor_codes):
                for row in rows:
                    if row.get("idContrat") and row.get("idPersonnePartenaire"):
                        fallback_person_map[(row["idContrat"], code_inv)] = str(row["idPersonnePartenaire"])

    contracts: list[dict] = []
    for it in suravenir_items:
        id_contrat = str(it.get("idContrat") or "").strip()
        numero_contrat = str(it.get("numeroContrat") or "").strip()
        if not numero_contrat:
            continue

        invs = it.get("contratsInvestisseurs") or []
        external_person_id = ""
        titulaire_parts: list[str] = []
        for inv in invs:
            code_inv = str(inv.get("codeInvestisseur") or "").strip()
            pers_id = str(inv.get("idPersonnePartenaire") or "").strip()
            if not pers_id and id_contrat and code_inv:
                pers_id = fallback_person_map.get((id_contrat, code_inv), "")
            if pers_id and not external_person_id:
                external_person_id = pers_id

            inv_info = inv.get("investisseur") or {}
            prenom = str(inv_info.get("prenom") or "").strip()
            nom = str(inv_info.get("nom") or "").strip()
            full_name = f"{prenom} {nom}".strip()
            if full_name:
                titulaire_parts.append(full_name)

        produit_obj = it.get("produit") or {}
        enveloppe_obj = produit_obj.get("enveloppe") or {}
        contracts.append(
            {
                "id_contrat": id_contrat,
                "numero_contrat": numero_contrat,
                "external_person_id": external_person_id,
                "titulaire": ", ".join(titulaire_parts),
                "produit": str(produit_obj.get("designation") or "").strip(),
                "enveloppe": str(enveloppe_obj.get("libelle") or "").strip(),
                "valorisation": it.get("valorisation"),
                "date_valorisation": it.get("dateValorisation"),
            }
        )

    return contracts


def _extract_xml_or_input_value(tag_name: str, text: str) -> str:
    m = re.search(rf"<{tag_name}>(.*?)</{tag_name}>", text, re.S)
    if m:
        return html_lib.unescape(m.group(1).strip())
    m2 = re.search(rf'name=["\']{tag_name}["\'][^>]*value=["\']([^"\']*)["\']', text)
    return html_lib.unescape(m2.group(1)) if m2 else ""


def _oriadys_liferay_login(username: str, password: str, timeout: int = 30) -> tuple[requests.Session, str, str, str]:
    """
    Authentifie l'utilisateur sur le portail Liferay Oriadys Suravenir et retourne
    `(sess, cc_html, plid, group_id)`.
    """
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        raise ValueError("Identifiant et mot de passe Oriadys Suravenir requis.")

    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
        }
    )

    r_get = sess.get(ORIADYS_CLIENTS_CONTRATS_URL, allow_redirects=True, timeout=timeout)
    r_get.raise_for_status()
    page_html = r_get.text

    form_match = re.search(
        r'<form[^>]*id=["\']_com_liferay_login_web_portlet_LoginPortlet_loginForm["\'][^>]*>(.*?)</form>',
        page_html,
        re.S,
    )
    if form_match:
        action_match = re.search(
            r'<form[^>]*action=["\']([^"\']+)["\'][^>]*id=["\']_com_liferay_login_web_portlet_LoginPortlet_loginForm["\']',
            page_html,
        ) or re.search(
            r'<form[^>]*id=["\']_com_liferay_login_web_portlet_LoginPortlet_loginForm["\'][^>]*action=["\']([^"\']+)["\']',
            page_html,
        )
        if not action_match:
            raise RuntimeError("Impossible de trouver l'URL d'action du formulaire de connexion Oriadys.")
        action_url = html_lib.unescape(action_match.group(1))

        form_data: dict[str, str] = {}
        for inp in re.findall(r'<input[^>]*type=["\']hidden["\'][^>]*>', form_match.group(1)):
            nm = re.search(r'name=["\']([^"\']+)["\']', inp)
            vl = re.search(r'value=["\']([^"\']*)["\']', inp)
            if nm:
                form_data[nm.group(1)] = html_lib.unescape(vl.group(1)) if vl else ""

        ns = "_com_liferay_login_web_portlet_LoginPortlet_"
        form_data[f"{ns}login"] = username
        form_data[f"{ns}password"] = password

        r_login = sess.post(action_url, data=form_data, allow_redirects=True, timeout=timeout)
        r_login.raise_for_status()

    r_cc = sess.get(ORIADYS_GROUP_CONTRATS_URL, allow_redirects=True, timeout=timeout)
    r_cc.raise_for_status()
    cc_html = r_cc.text

    if "_com_liferay_login_web_portlet_LoginPortlet_loginForm" in cc_html:
        raise ValueError("Identifiant ou mot de passe Oriadys Suravenir incorrect.")

    plid_m = (
        re.search(r'getPlid:\s*function\(\)\s*\{\s*return\s*["\'](\d+)["\']\s*\}', cc_html)
        or re.search(r'getPlid:\s*\(\)\s*=>\s*["\'](\d+)["\']', cc_html)
    )
    group_m = (
        re.search(r'getScopeGroupId:\s*function\(\)\s*\{\s*return\s*["\'](\d+)["\']\s*\}', cc_html)
        or re.search(r'getScopeGroupId:\s*\(\)\s*=>\s*["\'](\d+)["\']', cc_html)
    )
    plid = plid_m.group(1) if plid_m else "457"
    group_id = group_m.group(1) if group_m else "64198"
    return sess, cc_html, plid, group_id


def _oriadys_extract_portlet_params(cc_html: str, portlet_prefix: str) -> dict:
    """Extrait le JSON `data-liferay-params` d'un portlet Oriadys."""
    m_params = re.search(
        rf'id=["\']{re.escape(portlet_prefix)}[^"\']*["\']\s+data-liferay-params=([\'"])([^\'"]+)\1',
        cc_html,
    )
    if m_params:
        return json.loads(urllib.parse.unquote(m_params.group(2)))
    return {}


def _oriadys_oauth2_pkce_token(
    sess: requests.Session,
    portal_url: str,
    client_id: str,
    timeout: int = 30,
) -> str:
    """Effectue l'échange OAuth2 PKCE sur Oriadys pour un `client_id` donné et retourne l'`access_token`."""
    redirect_uri = portal_url
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
    code_verifier = "".join(secrets.choice(alphabet) for _ in range(43))
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

    auth_url = (
        f"{portal_url}/o/oauth2/authorize/?client_id={client_id}"
        f"&response_type=code&code_challenge={code_challenge}"
        f"&code_challenge_method=S256&redirect_uri={redirect_uri}"
    )
    r_auth = sess.get(auth_url, headers={"Accept": "*/*"}, allow_redirects=True, timeout=timeout)
    r_auth.raise_for_status()

    code = None
    if "?code=" in r_auth.url or "&code=" in r_auth.url:
        code = parse_qs(urlparse(r_auth.url).query).get("code", [None])[0]
    else:
        decision_data = {
            "scope": _extract_xml_or_input_value("proposedScope", r_auth.text),
            "response_type": _extract_xml_or_input_value("responseType", r_auth.text) or "code",
            "session_authenticity_token": _extract_xml_or_input_value("authenticityToken", r_auth.text),
            "redirect_uri": _extract_xml_or_input_value("redirectUri", r_auth.text) or redirect_uri,
            "code_challenge": _extract_xml_or_input_value("clientCodeChallenge", r_auth.text) or code_challenge,
            "client_id": _extract_xml_or_input_value("clientId", r_auth.text) or client_id,
            "oauthDecision": "allow",
        }
        r_dec = sess.post(
            f"{portal_url}/o/oauth2/authorize/decision",
            data=decision_data,
            headers={"Accept": "*/*", "Content-Type": "application/x-www-form-urlencoded"},
            allow_redirects=False,
            timeout=timeout,
        )
        loc = r_dec.headers.get("Location", "")
        if "code=" in loc:
            code = parse_qs(urlparse(loc).query).get("code", [None])[0]

    if not code:
        raise RuntimeError("Impossible d'obtenir le code d'autorisation OAuth2 sur Oriadys Suravenir.")

    r_tok = sess.post(
        f"{portal_url}/o/oauth2/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=timeout,
    )
    r_tok.raise_for_status()
    tok_json = r_tok.json()
    access_token = tok_json.get("access_token")
    if not access_token:
        raise RuntimeError("Le serveur OAuth2 Oriadys n'a pas retourné d'access_token.")
    return access_token


def authenticate_oriadys_suravenir(username: str, password: str, timeout: int = 30) -> dict:
    """
    Authentifie l'utilisateur sur le portail Oriadys Suravenir (Liferay + OAuth2 PKCE)
    et retourne le contexte contenant la session et le Bearer access_token pour l'API Arkea/Suravenir.
    """
    sess, cc_html, plid, group_id = _oriadys_liferay_login(username, password, timeout=timeout)
    liferay_params = _oriadys_extract_portlet_params(
        cc_html,
        "com_arkea_suravenir_portal_common_life_consultation_LifeConsultationPortlet",
    )
    client_id = liferay_params.get("clientId", "id-d0911cf6-926a-b386-9e52-995c71d5aa61")
    portal_url = liferay_params.get("portalUrl", ORIADYS_BASE_URL).rstrip("/")
    partner_code = liferay_params.get("partnerCode", "00344")
    access_token = _oriadys_oauth2_pkce_token(sess, portal_url, client_id, timeout=timeout)

    return {
        "session": sess,
        "access_token": access_token,
        "portal_url": portal_url,
        "partner_code": partner_code,
        "group_id": group_id,
        "plid": plid,
        "username": (username or "").strip(),
        "password": password,
    }


_ORIADYS_PAYMENT_CTX_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_ORIADYS_PAYMENT_CACHE_TTL_SECONDS = 420.0


def authenticate_oriadys_payment(
    username: str,
    password: str,
    timeout: int = 30,
    force_refresh: bool = False,
) -> dict:
    """
    Authentifie l'utilisateur sur Oriadys Suravenir avec le client OAuth2 du portlet
    de versement (`PaymentPortlet`) pour préparer/contrôler/sauvegarder un versement exceptionnel.
    Réutilise la session en cache pendant 420 secondes afin d'éviter les connexions Liferay répétées.
    """
    clean_user = (username or "").strip()
    pw_hash = hashlib.sha256((password or "").encode("utf-8")).hexdigest()
    cache_key = (clean_user, pw_hash)
    now_ts = time.monotonic()

    if not force_refresh and cache_key in _ORIADYS_PAYMENT_CTX_CACHE:
        cached_at, cached_ctx = _ORIADYS_PAYMENT_CTX_CACHE[cache_key]
        if (now_ts - cached_at) < _ORIADYS_PAYMENT_CACHE_TTL_SECONDS:
            return cached_ctx
    elif force_refresh:
        _ORIADYS_PAYMENT_CTX_CACHE.pop(cache_key, None)

    sess, cc_html, plid, group_id = _oriadys_liferay_login(clean_user, password, timeout=timeout)
    liferay_params = _oriadys_extract_portlet_params(
        cc_html,
        "com_arkea_suravenir_portal_common_payment_PaymentPortlet",
    )
    client_id = liferay_params.get("clientId", "id-aa2c80fd-f7cc-938d-ce69-fb91a13cdc41")
    portal_url = liferay_params.get("portalUrl", ORIADYS_BASE_URL).rstrip("/")
    partner_code = liferay_params.get("partnerCode", "00344")
    application_id = liferay_params.get("applicationId", "PV")
    callback_url = liferay_params.get("callbackURL", f"{portal_url}/web/partenaire/callback")
    access_token = _oriadys_oauth2_pkce_token(sess, portal_url, client_id, timeout=timeout)

    ctx = {
        "session": sess,
        "access_token": access_token,
        "portal_url": portal_url,
        "partner_code": partner_code,
        "application_id": application_id,
        "callback_url": callback_url,
        "group_id": group_id,
        "plid": plid,
        "username": clean_user,
        "password": password,
        "_cache_key": cache_key,
    }
    _ORIADYS_PAYMENT_CTX_CACHE[cache_key] = (time.monotonic(), ctx)
    return ctx


def download_suravenir_contract_pdf(
    oriadys_ctx: dict,
    contract_reference: str,
    external_person_id: str,
    complete_situation: bool = True,
    timeout: int = 60,
) -> bytes:
    """
    Télécharge l'édition de situation PDF d'un contrat Suravenir depuis l'API REST Oriadys.
    """
    portal_url = oriadys_ctx["portal_url"]
    pdf_url = f"{portal_url}/o/arkea-rest-endpoint-contract-life/v1.0/contract-situation"
    headers = {
        "Authorization": f"Bearer {oriadys_ctx['access_token']}",
        "Accept": "application/octet-stream",
        "Content-Type": "application/json",
        "GROUP_ID": str(oriadys_ctx["group_id"]),
        "PAGE_LAYOUT_ID": str(oriadys_ctx["plid"]),
    }
    params = {
        "contractReference": contract_reference.strip(),
        "externalPersonId": external_person_id.strip(),
        "completeSituation": "true" if complete_situation else "false",
        "partnerCode": str(oriadys_ctx["partner_code"]),
    }
    sess: requests.Session = oriadys_ctx["session"]
    resp = sess.get(pdf_url, headers=headers, params=params, timeout=timeout)

    # Si le token OAuth2 (durée 600s) a expiré en cours de lot, on se ré-authentifie une fois
    if resp.status_code == 401 and oriadys_ctx.get("username") and oriadys_ctx.get("password"):
        refreshed = authenticate_oriadys_suravenir(
            oriadys_ctx["username"], oriadys_ctx["password"], timeout=timeout
        )
        oriadys_ctx.update(refreshed)
        headers["Authorization"] = f"Bearer {oriadys_ctx['access_token']}"
        resp = oriadys_ctx["session"].get(pdf_url, headers=headers, params=params, timeout=timeout)

    resp.raise_for_status()
    content = resp.content
    if not content.startswith(b"%PDF"):
        raise RuntimeError(
            f"La réponse pour le contrat {contract_reference} n'est pas un fichier PDF valide "
            f"({len(content)} octets reçus)."
        )
    return content


def _normalize_suravenir_contract_key(contract_reference: str) -> str:
    """Normalise un numéro de contrat Suravenir en retirant son préfixe produit éventuel (ex: '9E 270766652' -> '270766652')."""
    s = str(contract_reference or "").strip()
    return re.sub(r"^[A-Z0-9]{1,4}\s+(?=\d{6,}$)", "", s)


def fetch_suravenir_contract_details(
    oriadys_ctx: dict,
    contract_reference: str,
    timeout: int = 30,
) -> dict:
    """
    Récupère les caractéristiques financières d'un contrat Suravenir depuis l'API REST Oriadys
    (`/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{contractReference}`),
    notamment les intérêts nets des fonds euros (`netInterestAmount`) et les frais de gestion UC (`ucManagementFee`).
    """
    portal_url = oriadys_ctx["portal_url"]
    ref_clean = contract_reference.strip()
    ref_encoded = urllib.parse.quote(ref_clean, safe="")
    details_url = f"{portal_url}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_encoded}"
    headers = {
        "Authorization": f"Bearer {oriadys_ctx['access_token']}",
        "Accept": "application/json",
        "GROUP_ID": str(oriadys_ctx["group_id"]),
        "PAGE_LAYOUT_ID": str(oriadys_ctx["plid"]),
    }
    params = {"partnerCode": str(oriadys_ctx["partner_code"])}
    sess: requests.Session = oriadys_ctx["session"]
    resp = sess.get(details_url, headers=headers, params=params, timeout=timeout)

    if resp.status_code == 401 and oriadys_ctx.get("username") and oriadys_ctx.get("password"):
        refreshed = authenticate_oriadys_suravenir(
            oriadys_ctx["username"], oriadys_ctx["password"], timeout=timeout
        )
        oriadys_ctx.update(refreshed)
        headers["Authorization"] = f"Bearer {oriadys_ctx['access_token']}"
        resp = oriadys_ctx["session"].get(details_url, headers=headers, params=params, timeout=timeout)

    resp.raise_for_status()
    data = resp.json()

    net_interest = float(data.get("netInterestAmount") or 0.0)
    uc_fee = float(data.get("ucManagementFee") or 0.0)
    euro_supports = []
    for sup in data.get("contractSupports") or []:
        if str(sup.get("supportTypeCode") or "").strip().upper() == "F":
            pend = float(sup.get("pendingInterests") or 0.0)
            mgmt = float(sup.get("managementFee") or 0.0)
            euro_supports.append(
                {
                    "isin_code": str(sup.get("isinCode") or "").strip(),
                    "support_label": str(sup.get("supportLabel") or "").strip(),
                    "estimate_balance": round(float(sup.get("estimateBalance") or 0.0), 2),
                    "pending_interests": round(pend, 2),
                    "management_fee": round(mgmt, 2),
                    "net_interests": round(pend - mgmt, 2),
                }
            )

    return {
        "numero_contrat": ref_clean,
        "numero_contrat_norm": _normalize_suravenir_contract_key(ref_clean),
        "net_interest_amount": round(net_interest, 2),
        "uc_management_fee": round(uc_fee, 2),
        "net_adjustment": round(net_interest - uc_fee, 2),
        "estimated_balance": round(float(data.get("estimatedBalance") or 0.0), 2),
        "contract_performance_pct": data.get("contractPerformance"),
        "contract_performance_amount": data.get("contractPerformanceAmount"),
        "euro_supports": euro_supports,
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }


def _save_suravenir_details_store(
    details_by_key: dict[str, dict],
    details_path: Path = SURAVENIR_DETAILS_PATH,
) -> Path:
    """Enregistre ou fusionne les caractéristiques Suravenir dans un fichier JSON local."""
    details_path.parent.mkdir(parents=True, exist_ok=True)
    existing_contracts: dict[str, dict] = {}
    if details_path.exists():
        try:
            payload = json.loads(details_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("contracts"), dict):
                existing_contracts = payload["contracts"]
        except (OSError, ValueError, json.JSONDecodeError):
            existing_contracts = {}

    existing_contracts.update(details_by_key)
    out_payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "contracts": existing_contracts,
    }
    details_path.write_text(
        json.dumps(out_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return details_path


def _archive_contract_existing_pdfs(pdf_dir: Path, old_pdf_dir: Path, file_stem: str):
    """
    Déplace vers 00_Exports/old/04_Opérations/ tout ancien PDF correspondant au même contrat
    (ex: `9E_269197960.pdf`, `9E_269197960 (1).pdf`, `9E_269197960 (2).pdf`).
    """
    old_pdf_dir.mkdir(parents=True, exist_ok=True)
    pattern = re.compile(rf"^{re.escape(file_stem)}(\s+\(\d+\))?\.pdf$", re.IGNORECASE)
    for existing in pdf_dir.glob("*.pdf"):
        if pattern.match(existing.name):
            dest = old_pdf_dir / existing.name
            shutil.move(str(existing), str(dest))


def fetch_and_save_suravenir_pdfs(
    proxeema_token: str,
    suravenir_username: str,
    suravenir_password: str,
    complete_situation: bool = True,
    archive_previous: bool = True,
    selected_contract_numbers: list[str] | None = None,
    progress_callback=None,
    fetch_details: bool = True,
) -> dict:
    """
    Récupère la liste des contrats Suravenir via Proxeema, s'authentifie sur Oriadys Suravenir,
    et télécharge l'édition de situation PDF de chaque contrat dans `00_Exports/04_Opérations/`,
    ainsi que les caractéristiques financières (`netInterestAmount`, `ucManagementFee`) dans `suravenir_contract_details.json`.
    """
    contracts = fetch_suravenir_contracts_from_proxeema(proxeema_token)
    if selected_contract_numbers is not None:
        selected_set = {c.strip() for c in selected_contract_numbers}
        contracts = [c for c in contracts if c["numero_contrat"] in selected_set]

    if not contracts:
        return {
            "total": 0,
            "downloaded": [],
            "errors": [],
            "pdf_dir": Path(DEFAULT_PDF_DIR),
            "details_count": 0,
            "details_path": SURAVENIR_DETAILS_PATH,
            "details_errors": [],
        }

    oriadys_ctx = authenticate_oriadys_suravenir(suravenir_username, suravenir_password)

    pdf_dir = Path(DEFAULT_PDF_DIR)
    old_pdf_dir = Path(BASE_EXPORTS_PATH) / "old" / "04_Opérations"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    downloaded: list[dict] = []
    errors: list[dict] = []
    details_by_key: dict[str, dict] = {}
    details_errors: list[dict] = []
    total = len(contracts)

    for idx, contract in enumerate(contracts, start=1):
        num = contract["numero_contrat"]
        ext_id = contract["external_person_id"]
        titulaire = contract.get("titulaire") or ""
        if progress_callback:
            progress_callback(idx, total, num, titulaire)

        detail_data: dict | None = None
        if fetch_details:
            try:
                detail_data = fetch_suravenir_contract_details(oriadys_ctx, contract_reference=num)
                detail_data["titulaire"] = titulaire
                detail_data["produit"] = contract.get("produit", "")
                norm_key = detail_data["numero_contrat_norm"] or num.strip()
                details_by_key[norm_key] = detail_data
            except Exception as exc:
                details_errors.append(
                    {
                        "numero_contrat": num,
                        "titulaire": titulaire,
                        "error": str(exc),
                    }
                )

        if not ext_id:
            errors.append(
                {
                    "numero_contrat": num,
                    "titulaire": titulaire,
                    "error": "Identifiant personne partenaire (idPersonnePartenaire) introuvable sur Proxeema.",
                }
            )
            continue

        try:
            pdf_bytes = download_suravenir_contract_pdf(
                oriadys_ctx,
                contract_reference=num,
                external_person_id=ext_id,
                complete_situation=complete_situation,
            )
            file_stem = re.sub(r"\s+", "_", num.strip())
            file_name = f"{file_stem}.pdf"
            file_path = pdf_dir / file_name

            if archive_previous:
                _archive_contract_existing_pdfs(pdf_dir, old_pdf_dir, file_stem)

            file_path.write_bytes(pdf_bytes)
            downloaded.append(
                {
                    "numero_contrat": num,
                    "titulaire": titulaire,
                    "produit": contract.get("produit", ""),
                    "file_name": file_name,
                    "file_path": file_path,
                    "size_bytes": len(pdf_bytes),
                    "net_interest_amount": detail_data.get("net_interest_amount") if detail_data else None,
                    "uc_management_fee": detail_data.get("uc_management_fee") if detail_data else None,
                }
            )
        except Exception as exc:
            errors.append(
                {
                    "numero_contrat": num,
                    "titulaire": titulaire,
                    "error": str(exc),
                }
            )

    details_path = SURAVENIR_DETAILS_PATH
    if details_by_key:
        details_path = _save_suravenir_details_store(details_by_key, details_path=SURAVENIR_DETAILS_PATH)

    return {
        "total": total,
        "downloaded": downloaded,
        "errors": errors,
        "pdf_dir": pdf_dir,
        "details_count": len(details_by_key),
        "details_path": details_path,
        "details_errors": details_errors,
    }


def fetch_and_save_suravenir_details(
    proxeema_token: str,
    suravenir_username: str,
    suravenir_password: str,
    selected_contract_numbers: list[str] | None = None,
    progress_callback=None,
) -> dict:
    """
    Récupère rapidement les caractéristiques financières (intérêts nets fonds euros et frais UC courus)
    de tous les contrats Suravenir via Oriadys et les enregistre dans `suravenir_contract_details.json`.
    """
    contracts = fetch_suravenir_contracts_from_proxeema(proxeema_token)
    if selected_contract_numbers is not None:
        selected_set = {c.strip() for c in selected_contract_numbers}
        contracts = [c for c in contracts if c["numero_contrat"] in selected_set]

    if not contracts:
        return {
            "total": 0,
            "details": [],
            "errors": [],
            "details_path": SURAVENIR_DETAILS_PATH,
        }

    oriadys_ctx = authenticate_oriadys_suravenir(suravenir_username, suravenir_password)

    details_by_key: dict[str, dict] = {}
    details_list: list[dict] = []
    errors: list[dict] = []
    total = len(contracts)

    for idx, contract in enumerate(contracts, start=1):
        num = contract["numero_contrat"]
        titulaire = contract.get("titulaire") or ""
        if progress_callback:
            progress_callback(idx, total, num, titulaire)

        try:
            detail_data = fetch_suravenir_contract_details(oriadys_ctx, contract_reference=num)
            detail_data["titulaire"] = titulaire
            detail_data["produit"] = contract.get("produit", "")
            norm_key = detail_data["numero_contrat_norm"] or num.strip()
            details_by_key[norm_key] = detail_data
            details_list.append(detail_data)
        except Exception as exc:
            errors.append(
                {
                    "numero_contrat": num,
                    "titulaire": titulaire,
                    "error": str(exc),
                }
            )

    details_path = SURAVENIR_DETAILS_PATH
    if details_by_key:
        details_path = _save_suravenir_details_store(details_by_key, details_path=SURAVENIR_DETAILS_PATH)

    return {
        "total": total,
        "details": details_list,
        "errors": errors,
        "details_path": details_path,
    }


def authenticate_quantalys(username: str, password: str, timeout: int = 30) -> requests.Session:
    """
    Authentifie l'utilisateur sur Quantalys Optimiz-Portfolio (https://optimiz-portfolio.quantalys.com/Stellium)
    via le portail CAS Prodemial / Finzzle Groupe (mêmes identifiants que Proxeema)
    et retourne une session `requests.Session` authentifiée.
    """
    username = (username or "").strip()
    password = password or ""
    if not username or not password:
        raise ValueError("Identifiant et mot de passe Proxeema / Quantalys requis.")

    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
        }
    )

    resp = sess.get(QUANTALYS_STELLIUM_URL, allow_redirects=True, timeout=timeout)
    resp.raise_for_status()

    # Suivre les éventuelles redirections JavaScript anti-bot (window.location.href)
    for _ in range(5):
        m_js = re.search(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]", resp.text)
        if not m_js:
            break
        next_url = urljoin(resp.url, html_lib.unescape(m_js.group(1)))
        resp = sess.get(next_url, allow_redirects=True, timeout=timeout)
        resp.raise_for_status()

    if "reseau.prodemial.fr/cas/login" in resp.url or 'name="execution"' in resp.text:
        exec_match = re.search(r'name="execution"\s+value="([^"]+)"', resp.text)
        if not exec_match:
            raise RuntimeError("Impossible d'extraire le jeton d'exécution CAS pour Quantalys Optimiz-Portfolio.")
        execution_token = exec_match.group(1)

        action_match = re.search(r'<form[^>]*id="fm1"[^>]*action="([^"]+)"', resp.text) or re.search(
            r'<form[^>]*action="([^"]+)"[^>]*id="fm1"', resp.text
        )
        post_url = urljoin(resp.url, html_lib.unescape(action_match.group(1))) if action_match else resp.url

        resp = sess.post(
            post_url,
            data={
                "username": username,
                "password": password,
                "execution": execution_token,
                "_eventId": "submit",
                "geolocation": "",
            },
            allow_redirects=True,
            timeout=timeout,
        )
        resp.raise_for_status()

        for _ in range(5):
            m_js = re.search(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]", resp.text)
            if not m_js:
                break
            next_url = urljoin(resp.url, html_lib.unescape(m_js.group(1)))
            resp = sess.get(next_url, allow_redirects=True, timeout=timeout)
            resp.raise_for_status()

    if "reseau.prodemial.fr/cas/login" in resp.url or 'id="fm1"' in resp.text:
        raise ValueError("Identifiant ou mot de passe Proxeema / Quantalys incorrect.")

    return sess


def extract_portfolio_funds_from_exports(
    include_structured: bool = False,
    include_model_lists: bool = True,
) -> dict:
    """
    Extrait la liste unique des supports (Code ISIN, Support, Type, Source) présents dans le dernier
    export `00_Exports/2_Situations_Detaillées/*.csv`, et optionnellement dans toutes les listes de
    fonds types enregistrées (`load_model_lists()`).
    Par défaut, exclut les supports en euros ainsi que les produits structurés
    (sauf si `include_structured=True`).
    """
    alloc_dir = Path(REAL_DATA_ALLOCATIONS_PATH)
    csv_files = sorted(alloc_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not csv_files:
        raise FileNotFoundError(
            f"Aucun fichier CSV de situations détaillées trouvé dans {alloc_dir}. "
            "Veuillez d'abord importer les supports depuis Proxeema."
        )

    latest_csv = csv_files[0]
    raw_bytes = latest_csv.read_bytes()
    text_content = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text_content = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text_content is None:
        text_content = raw_bytes.decode("latin-1", errors="replace")

    reader = csv.DictReader(text_content.splitlines(), delimiter=";")
    unique_by_isin: dict[str, dict] = {}
    for row in reader:
        isin = (row.get("Code ISIN") or "").strip().upper()
        support = (row.get("Support") or "").strip()
        support_type = (row.get("Type") or "").strip()
        if not isin:
            continue
        if isin not in unique_by_isin:
            unique_by_isin[isin] = {
                "code_isin": isin,
                "support": support,
                "type": support_type,
                "source": "Portefeuille",
            }
    portfolio_unique_count = len(unique_by_isin)

    model_lists_count = 0
    if include_model_lists:
        # Import paresseux pour éviter tout import circulaire
        from fonds_modeles_utils import load_model_lists

        model_lists = load_model_lists()
        model_lists_count = len(model_lists)
        for ml in model_lists:
            ml_name = str(ml.get("nom") or ml.get("id") or "Liste type").strip()
            for f_item in (ml.get("fonds") or []):
                if not isinstance(f_item, dict):
                    continue
                isin = str(
                    f_item.get("Code ISIN") or f_item.get("code_isin") or f_item.get("isin") or ""
                ).strip().upper()
                if not isin:
                    continue
                nom = str(f_item.get("Nom") or f_item.get("support") or f_item.get("nom") or isin).strip()
                stype = str(f_item.get("Type") or f_item.get("type") or "OPC").strip() or "OPC"
                if isin in unique_by_isin:
                    if unique_by_isin[isin]["source"] == "Portefeuille":
                        unique_by_isin[isin]["source"] = "Portefeuille + Liste type"
                else:
                    unique_by_isin[isin] = {
                        "code_isin": isin,
                        "support": nom,
                        "type": stype,
                        "source": f"Liste type ({ml_name})",
                    }

    target_funds: list[dict] = []
    excluded_supports: list[dict] = []

    for isin, info in unique_by_isin.items():
        stype = str(info.get("type") or "")
        stype_low = stype.lower()
        if stype_low == "support en euro" or "fonds euro" in stype_low or isin.startswith("EURO"):
            excluded_supports.append({**info, "raison": "Fonds en euros (non coté dans Quantalys)"})
        elif not include_structured and "structur" in stype_low:
            excluded_supports.append({**info, "raison": "Produit structuré exclu par défaut"})
        else:
            target_funds.append(info)

    model_lists_added_count = sum(
        1 for f_info in target_funds if str(f_info.get("source") or "").startswith("Liste type")
    )

    return {
        "source_file": latest_csv,
        "all_unique_count": len(unique_by_isin),
        "portfolio_unique_count": portfolio_unique_count,
        "model_lists_count": model_lists_count,
        "model_lists_added_count": model_lists_added_count,
        "target_funds": target_funds,
        "excluded_supports": excluded_supports,
    }


def _query_quantalys_recherche_data(
    sess: requests.Session,
    search_text: str,
    timeout: int = 45,
    id_contrat: int | None = None,
    length: int = 500,
    open_to_buy_only: bool = True,
) -> list[dict]:
    """
    Interroge l'endpoint DataTables `POST /Recherche/Data` de Quantalys Optimiz-Portfolio
    pour résoudre un lot de codes ISIN (séparés par retour à la ligne) ou un nom de support.
    """
    cols = [
        "ID_Produit",
        "cTypeFinancialItem",
        "cClasseFinancialItem",
        "sTypeFinancialObject",
        "checkbox",
        "sNom",
        "sCodeISIN",
        "sNomCategorie",
        "nSRRI",
    ]
    payload: dict[str, str] = {
        "draw": "1",
        "start": "0",
        "length": str(int(length)),
        "order[0][column]": "5",
        "order[0][dir]": "asc",
        "Values.isTypeProduitV2": "true",
        "Values.sNomOrISIN": search_text,
        "sNomOrISIN": search_text,
        "Values.isForProposition": "false",
    }
    if open_to_buy_only:
        payload["Values.bOuvertAchat"] = "true"
    if id_contrat is not None and int(id_contrat) > 0:
        payload["Values.lstContrats[0]"] = str(int(id_contrat))
    for idx, col in enumerate(cols):
        payload[f"columns[{idx}][name]"] = col

    resp = sess.post(
        f"{QUANTALYS_BASE_URL}/Recherche/Data",
        data=payload,
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Referer": QUANTALYS_STELLIUM_URL,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return (resp.json() or {}).get("data") or []


def _resolve_quantalys_products(
    sess: requests.Session,
    target_funds: list[dict],
    timeout: int = 60,
) -> dict:
    """
    Résout chaque support en produit Quantalys (`ID_Produit`, `cTypeFinancialItem`,
    `cClasseFinancialItem`, `sCodeISIN`, `sNom`).
    Interroge `/Recherche/Data` par lots de 40 ISIN (ouverts d'abord, puis tous statuts),
    et tente une résolution par nom exact si un code assureur spécifique n'est pas reconnu.
    """
    if not target_funds:
        return {
            "unique_products": [],
            "resolved_funds": [],
            "alias_mappings": [],
            "unresolved_funds": [],
        }

    isin_list = list(dict.fromkeys(f["code_isin"].strip().upper() for f in target_funds if f.get("code_isin")))
    by_isin: dict[str, dict] = {}
    batch_size = 40
    for i in range(0, len(isin_list), batch_size):
        chunk = isin_list[i : i + batch_size]
        batch_rows = _query_quantalys_recherche_data(
            sess,
            "\n".join(chunk),
            timeout=timeout,
            length=500,
            open_to_buy_only=True,
        )
        for row in batch_rows:
            code = str(row.get("sCodeISIN") or "").strip().upper()
            if code and code not in by_isin:
                by_isin[code] = row

    missing_isins = [code for code in isin_list if code not in by_isin]
    for i in range(0, len(missing_isins), batch_size):
        chunk = missing_isins[i : i + batch_size]
        batch_rows = _query_quantalys_recherche_data(
            sess,
            "\n".join(chunk),
            timeout=timeout,
            length=500,
            open_to_buy_only=False,
        )
        for row in batch_rows:
            code = str(row.get("sCodeISIN") or "").strip().upper()
            if code and code not in by_isin:
                by_isin[code] = row

    unique_products_by_id: dict[int, dict] = {}
    resolved_funds: list[dict] = []
    alias_mappings: list[dict] = []
    unresolved_funds: list[dict] = []

    for fund in target_funds:
        code_upper = fund["code_isin"].strip().upper()
        q_row = by_isin.get(code_upper)
        matched_by = "ISIN"

        if not q_row and fund.get("support"):
            support_name = fund["support"].strip()
            name_rows = _query_quantalys_recherche_data(sess, support_name, timeout=timeout)
            norm_target = re.sub(r"\s+", " ", support_name).lower()
            for cand in name_rows:
                cand_name = re.sub(r"\s+", " ", str(cand.get("sNom") or "").strip()).lower()
                if cand_name == norm_target or cand_name.startswith(norm_target):
                    q_row = cand
                    matched_by = f"Nom ({cand.get('sCodeISIN')})"
                    break

        if not q_row:
            unresolved_funds.append(
                {
                    **fund,
                    "raison": "Introuvable dans la base Quantalys Optimiz-Portfolio",
                }
            )
            continue

        id_produit = int(q_row["ID_Produit"])
        c_type = int(q_row.get("cTypeFinancialItem") or 1)
        c_classe = int(q_row.get("cClasseFinancialItem") or 0)
        q_isin = str(q_row.get("sCodeISIN") or "").strip()
        q_nom = str(q_row.get("sNom") or "").strip()

        if id_produit not in unique_products_by_id:
            unique_products_by_id[id_produit] = {
                "ID_Produit": id_produit,
                "cTypeFinancialItem": c_type,
                "cClasseFinancialItem": c_classe,
                "sCodeISIN": q_isin,
                "sNom": q_nom,
            }

        resolved_funds.append(
            {
                "code_isin_portefeuille": fund["code_isin"],
                "support_portefeuille": fund["support"],
                "type_portefeuille": fund["type"],
                "code_isin_quantalys": q_isin,
                "nom_quantalys": q_nom,
                "id_produit": id_produit,
                "mode_resolution": matched_by,
            }
        )

        if q_isin.upper() != code_upper:
            alias_mappings.append(
                {
                    "portfolio_isin": fund["code_isin"],
                    "portfolio_support": fund["support"],
                    "quantalys_isin": q_isin,
                    "quantalys_nom": q_nom,
                }
            )

    return {
        "unique_products": list(unique_products_by_id.values()),
        "resolved_funds": resolved_funds,
        "alias_mappings": alias_mappings,
        "unresolved_funds": unresolved_funds,
    }


def _classify_quantalys_doc_type(label: str, filename: str = "") -> str:
    """Classe un lien documentaire Quantalys en `reporting|dic|prospectus|termsheet|sfdr|autre`."""
    blob = f"{label or ''} {filename or ''}".lower()
    if "sfdr" in blob:
        return "sfdr"
    if "reporting" in blob or "factsheet" in blob or "mensuel" in blob:
        return "reporting"
    if re.search(r"\b(dic|kid|dici|kiid)\b", blob) or blob.startswith("kid_") or "_kid_" in blob:
        return "dic"
    if "prospectus" in blob:
        return "prospectus"
    if "termsheet" in blob or "term sheet" in blob or "brochure" in blob:
        return "termsheet"
    return "autre"


def fetch_quantalys_product_documents_links(
    sess: requests.Session,
    id_produit: int,
    timeout: int = 30,
) -> list[dict]:
    """Récupère les liens PDF (`/Produit/Post/DownloadDocument?...`) sur la fiche produit Optimiz-Portfolio."""
    import html as html_lib
    from urllib.parse import parse_qs, urlparse

    resp = None
    for attempt in range(2):
        try:
            resp = sess.get(
                f"{QUANTALYS_BASE_URL}/Produit/{int(id_produit)}",
                headers={"Referer": QUANTALYS_STELLIUM_URL},
                timeout=timeout,
            )
            resp.raise_for_status()
            break
        except requests.RequestException:
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise
    assert resp is not None

    links: list[dict] = []
    seen_keys: set[str] = set()
    pattern = re.compile(
        r'<a[^>]+href=["\']([^"\']*/Produit/Post/DownloadDocument[^"\']*)["\'][^>]*>(.*?)</a>',
        re.S | re.I,
    )
    for raw_href, raw_label in pattern.findall(resp.text):
        href = html_lib.unescape(raw_href).strip()
        full_url = href if href.startswith("http") else f"{QUANTALYS_BASE_URL}{href}"
        label = " ".join(re.sub(r"<[^>]+>", " ", html_lib.unescape(raw_label)).split()).strip()
        qs = parse_qs(urlparse(full_url).query)
        doc_uuid = str((qs.get("documentName") or [""])[0]).strip().upper()
        subfolder = str((qs.get("subFolder") or [""])[0]).strip()
        dl_filename = str((qs.get("downloadFileName") or [""])[0]).strip()
        dedup_key = doc_uuid or full_url
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        links.append(
            {
                "label": label,
                "doc_type": _classify_quantalys_doc_type(label, dl_filename),
                "document_uuid": doc_uuid,
                "subfolder": subfolder,
                "download_filename": dl_filename or f"{label or 'document'}.pdf",
                "url": full_url,
            }
        )
    return links


def download_quantalys_document_pdf(
    sess: requests.Session,
    url: str,
    timeout: int = 45,
) -> bytes:
    """Télécharge un PDF depuis Quantalys Optimiz-Portfolio et vérifie sa signature `%PDF`."""
    resp = None
    for attempt in range(2):
        try:
            resp = sess.get(
                url,
                headers={
                    "Referer": QUANTALYS_STELLIUM_URL,
                    "Accept": "application/pdf,*/*;q=0.8",
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            break
        except requests.RequestException:
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise
    assert resp is not None
    content = resp.content or b""
    if not content.startswith(b"%PDF"):
        ct = resp.headers.get("Content-Type", "")
        raise ValueError(f"Réponse non PDF reçue depuis Quantalys (Content-Type={ct}, {len(content)} octets).")
    return content


def sync_fund_documents_from_quantalys(
    username: str,
    password: str,
    funds: list[dict],
    doc_types: tuple[str, ...] | list[str] = ("reporting", "dic", "prospectus", "termsheet"),
    progress_callback: Callable[[int, int, str], None] | None = None,
    timeout: int = 45,
) -> dict:
    """Télécharge et archive avec historique les Reportings / DIC / Prospectus / TermSheets depuis Optimiz-Portfolio."""
    from datetime import datetime
    from fonds_documents_utils import (
        DEFAULT_SYNC_DOC_TYPES,
        archive_fund_document_bytes,
        has_quantalys_uuid,
        load_documents_index,
        save_documents_index,
        touch_existing_document,
    )

    wanted_types = [str(t).strip().lower() for t in (doc_types or DEFAULT_SYNC_DOC_TYPES) if str(t).strip()]
    wanted_set = set(wanted_types)

    target_funds: list[dict] = []
    listes_by_isin: dict[str, list[str]] = {}
    for item in funds or []:
        if not isinstance(item, dict):
            continue
        isin = str(item.get("Code ISIN") or item.get("code_isin") or item.get("isin") or "").strip().upper()
        if not isin:
            continue
        nom = str(item.get("Nom") or item.get("support") or item.get("nom") or isin).strip()
        typ = str(item.get("Type") or item.get("type") or "OPC").strip()
        listes_val = item.get("listes") or []
        if isinstance(listes_val, str):
            listes_val = [listes_val]
        existing_ls = listes_by_isin.setdefault(isin, [])
        for l_name in listes_val:
            lc = str(l_name or "").strip()
            if lc and lc not in existing_ls:
                existing_ls.append(lc)
        if not any(f["code_isin"] == isin for f in target_funds):
            target_funds.append({"code_isin": isin, "support": nom, "type": typ})

    if not target_funds:
        return {
            "funds_total": 0,
            "funds_resolved": 0,
            "funds_unresolved": 0,
            "unresolved_funds": [],
            "downloaded_new": 0,
            "unchanged": 0,
            "unavailable": 0,
            "errors_count": 0,
            "errors": [],
            "details": [],
        }

    total_steps = len(target_funds) + 2
    if progress_callback:
        progress_callback(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio…")
    sess = authenticate_quantalys(username, password, timeout=min(timeout, 35))

    if progress_callback:
        progress_callback(2, total_steps, f"Résolution de {len(target_funds)} support(s) dans Quantalys…")
    resolved = _resolve_quantalys_products(sess, target_funds, timeout=timeout)
    resolved_funds = resolved.get("resolved_funds") or []
    unresolved_funds = resolved.get("unresolved_funds") or []

    index_data = load_documents_index()
    downloaded_new = 0
    unchanged = 0
    unavailable = 0
    errors: list[dict] = []
    details: list[dict] = []

    for idx_f, rf in enumerate(resolved_funds, start=1):
        isin_p = str(rf.get("code_isin_portefeuille") or "").strip().upper()
        fund_name = str(rf.get("support_portefeuille") or rf.get("nom_quantalys") or isin_p).strip()
        pid = int(rf["id_produit"])
        fund_listes = listes_by_isin.get(isin_p, [])
        if progress_callback:
            progress_callback(idx_f + 2, total_steps, f"{idx_f}/{len(resolved_funds)} — {fund_name} ({isin_p})")

        try:
            doc_links = fetch_quantalys_product_documents_links(sess, pid, timeout=timeout)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            errors.append({"isin": isin_p, "fund_name": fund_name, "doc_type": "*", "error": err_msg})
            details.append(
                {
                    "ISIN": isin_p,
                    "Fonds": fund_name,
                    "Type doc": "—",
                    "Statut": "Erreur",
                    "Détail": err_msg,
                }
            )
            continue

        found_by_type: dict[str, list[dict]] = {}
        for lnk in doc_links:
            dt = str(lnk.get("doc_type") or "")
            if dt in wanted_set:
                found_by_type.setdefault(dt, []).append(lnk)

        for dt in wanted_types:
            candidates = found_by_type.get(dt) or []
            if not candidates:
                unavailable += 1
                details.append(
                    {
                        "ISIN": isin_p,
                        "Fonds": fund_name,
                        "Type doc": dt.upper(),
                        "Statut": "Indisponible",
                        "Détail": "Non fourni sur Optimiz-Portfolio",
                    }
                )
                continue

            for lnk in candidates:
                doc_uuid = str(lnk.get("document_uuid") or "").strip().upper()
                existing = has_quantalys_uuid(index_data, isin_p, dt, doc_uuid)
                if existing is not None:
                    touch_existing_document(
                        index_data,
                        existing,
                        listes=fund_listes,
                        quantalys_uuid=doc_uuid,
                        save=False,
                    )
                    unchanged += 1
                    details.append(
                        {
                            "ISIN": isin_p,
                            "Fonds": fund_name,
                            "Type doc": dt.upper(),
                            "Statut": "Déjà archivé",
                            "Détail": f"{existing.get('doc_date')} ({existing.get('pages')} p.)",
                        }
                    )
                    continue

                try:
                    pdf_bytes = download_quantalys_document_pdf(sess, lnk["url"], timeout=timeout)
                    arch_res = archive_fund_document_bytes(
                        pdf_bytes,
                        isin=isin_p,
                        fund_name=fund_name,
                        doc_type=dt,
                        download_filename=lnk.get("download_filename") or f"{dt}_{isin_p}.pdf",
                        source="quantalys",
                        quantalys_id=pid,
                        quantalys_uuid=doc_uuid,
                        quantalys_subfolder=lnk.get("subfolder") or "",
                        label_source=lnk.get("label") or "",
                        listes=fund_listes,
                        index_data=index_data,
                        save_index=False,
                    )
                    entry = arch_res["entry"]
                    if arch_res["status"] == "archived":
                        downloaded_new += 1
                        details.append(
                            {
                                "ISIN": isin_p,
                                "Fonds": fund_name,
                                "Type doc": dt.upper(),
                                "Statut": "Nouveau archivé",
                                "Détail": f"{entry.get('doc_date')} — {entry.get('pages')} p. ({entry.get('size_bytes', 0) // 1024} Ko)",
                            }
                        )
                    else:
                        unchanged += 1
                        details.append(
                            {
                                "ISIN": isin_p,
                                "Fonds": fund_name,
                                "Type doc": dt.upper(),
                                "Statut": "Déjà archivé (contenu identique)",
                                "Détail": f"{entry.get('doc_date')} ({entry.get('pages')} p.)",
                            }
                        )
                except Exception as exc:
                    err_msg = f"{type(exc).__name__}: {exc}"
                    errors.append({"isin": isin_p, "fund_name": fund_name, "doc_type": dt, "error": err_msg})
                    details.append(
                        {
                            "ISIN": isin_p,
                            "Fonds": fund_name,
                            "Type doc": dt.upper(),
                            "Statut": "Erreur",
                            "Détail": err_msg,
                        }
                    )

    for uf in unresolved_funds:
        details.append(
            {
                "ISIN": str(uf.get("code_isin") or "").upper(),
                "Fonds": str(uf.get("support") or ""),
                "Type doc": "—",
                "Statut": "Non résolu",
                "Détail": str(uf.get("raison") or "Introuvable sur Quantalys"),
            }
        )

    index_data["last_sync_at"] = datetime.now().replace(microsecond=0).isoformat()
    save_documents_index(index_data)

    return {
        "funds_total": len(target_funds),
        "funds_resolved": len(resolved_funds),
        "funds_unresolved": len(unresolved_funds),
        "unresolved_funds": unresolved_funds,
        "downloaded_new": downloaded_new,
        "unchanged": unchanged,
        "unavailable": unavailable,
        "errors_count": len(errors),
        "errors": errors,
        "details": details,
        "last_sync_at": index_data["last_sync_at"],
    }


_COMPO_TYPE_MAP: dict[int, str] = {
    1: "geographie_actions",
    2: "secteurs_actions",
    3: "capitalisations_actions",
    6: "styles_actions",
    10: "geographie_obligations",
    4: "duree_obligations",
    5: "notations_obligations",
    8: "emetteurs_obligations",
    7: "decompo_classes",
}

_PORTFOLIO_COLLAPSE_MAP: dict[str, str] = {
    "collapse_action_DecompoDetail_geo": "geographie_actions",
    "collapse_action_DecompoDetail_secteur": "secteurs_actions",
    "collapse_action_DecompoDetail_capi": "capitalisations_actions",
    "collapse_action_DecompoDetail_style": "styles_actions",
    "collapse_obligation_DecompoDetail_geo": "geographie_obligations",
    "collapse_obligation_DecompoDetail_devises": "devises",
    "collapse_obligation_DecompoDetail_duree": "duree_obligations",
    "collapse_obligation_DecompoDetail_emetteur": "emetteurs_obligations",
    "collapse_obligation_DecompoDetail_notes": "notations_obligations",
}


def _http_with_retry(fn: Callable[[], requests.Response]) -> requests.Response:
    """Exécute un appel HTTP avec 1 nouvelle tentative sur erreur réseau transitoire."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = fn()
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _parse_pct_value(raw: Any) -> float | None:
    if raw is None:
        return None
    s = str(raw).replace("\xa0", " ").replace("\u202f", " ").replace("%", "").strip()
    s = s.replace(",", ".")
    if not s or s in ("-", "—", "N/A", "NaN"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if v != v:  # NaN
        return None
    return round(v, 2)


def _extract_currency_code(raw_devise_text: str) -> str:
    txt = str(raw_devise_text or "").upper()
    m = re.search(r"\b(EUR|USD|GBP|CHF|JPY|CAD|AUD|SEK|NOK|DKK|HKD|SGD|CNY|BRL|MXN|PLN|CZK|ZAR)\b", txt)
    return m.group(1) if m else ""


def _norm_fund_name_key(name: str) -> str:
    t = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def fetch_quantalys_fund_profile_and_exposures(
    sess: requests.Session,
    id_produit: int,
    timeout: int = 30,
) -> dict:
    """Récupère SRI DIC, devise de cotation, frais courants PRIIPs, expositions détaillées et Top 10 d'un fonds."""
    pid = int(id_produit)
    base_headers = {"Referer": f"{QUANTALYS_BASE_URL}/Produit/{pid}"}
    ajax_headers = {"X-Requested-With": "XMLHttpRequest", "Referer": f"{QUANTALYS_BASE_URL}/Fonds/Composition/{pid}"}

    out: dict = {
        "id_produit": pid,
        "type_fonds": "",
        "sri_dic": None,
        "devise_cotation": "",
        "frais_courants_priips_pct": None,
        "exposures": {},
        "exposures_dates": {},
        "top_holdings": [],
        "holdings_date": "",
        "source_url": f"{QUANTALYS_BASE_URL}/Produit/{pid}",
    }

    # 1. Fiche produit principale (/Produit/{pid} -> /Fonds/{pid} ou autre)
    r_prod = _http_with_retry(
        lambda: sess.get(f"{QUANTALYS_BASE_URL}/Produit/{pid}", headers={"Referer": QUANTALYS_STELLIUM_URL}, timeout=timeout)
    )
    out["source_url"] = r_prod.url
    m_sri = re.search(r"indic-srri-selected[^>]*>\s*(\d)\s*<", r_prod.text, re.I)
    if m_sri:
        val = int(m_sri.group(1))
        if 1 <= val <= 7:
            out["sri_dic"] = val

    m_dev = re.search(r"devise-value[^>]*>([^<]+)<", r_prod.text, re.I)
    if m_dev:
        out["devise_cotation"] = _extract_currency_code(html_lib.unescape(m_dev.group(1)))

    m_fc = re.search(r"Frais courants PRIIPS.{0,400}?(\d+[,.]\d+)\s*%", r_prod.text, re.S | re.I)
    if m_fc:
        out["frais_courants_priips_pct"] = _parse_pct_value(m_fc.group(1))

    # Seuls les OPCVM (/Fonds/) exposent l'onglet Composition AJAX
    if "/Fonds/" not in r_prod.url:
        return out

    # 2. Onglet Composition pour lire sTypeFonds
    try:
        r_comp = _http_with_retry(
            lambda: sess.get(f"{QUANTALYS_BASE_URL}/Fonds/Composition/{pid}", headers=base_headers, timeout=timeout)
        )
        m_tf = re.search(r'id=["\']sTypeFonds["\'][^>]*value=["\']([^"\']*)["\']', r_comp.text, re.I)
        if m_tf:
            out["type_fonds"] = m_tf.group(1).strip().upper()
    except Exception:
        return out

    tf = out["type_fonds"]
    if tf == "ACTION":
        type_codes = (1, 2, 3, 6)
    elif tf == "OBLIG":
        type_codes = (10, 4, 5, 8)
    else:
        type_codes = (7,)

    for tc in type_codes:
        dim_key = _COMPO_TYPE_MAP.get(tc)
        if not dim_key:
            continue
        try:
            r_tc = _http_with_retry(
                lambda _tc=tc: sess.post(
                    f"{QUANTALYS_BASE_URL}/Fonds/GetCompoTableAndGraph",
                    data={"ID_Produit": pid, "typeCompo": _tc},
                    headers=ajax_headers,
                    timeout=min(timeout, 25),
                )
            )
            js = r_tc.json() or {}
            dp = ((js.get("graph") or {}).get("dataProvider") or [])
            if not dp:
                continue
            last_pt = dp[-1]
            if not isinstance(last_pt, dict):
                continue
            dt_str = str(last_pt.get("x") or "").strip()
            vals: dict[str, float] = {}
            for k, v in last_pt.items():
                if k == "x":
                    continue
                fv = _parse_pct_value(v)
                if fv is not None and fv > 0.0:
                    vals[str(k).strip()] = fv
            if vals:
                out["exposures"][dim_key] = dict(sorted(vals.items(), key=lambda kv: -kv[1]))
                if dt_str:
                    out["exposures_dates"][dim_key] = dt_str
        except Exception:
            continue

    # 3. Top 10 lignes en portefeuille
    try:
        r_lg = _http_with_retry(
            lambda: sess.post(
                f"{QUANTALYS_BASE_URL}/Fonds/GetCompoLignePortefeuille",
                data={"ID_Produit": pid, "nbMax": 10},
                headers=ajax_headers,
                timeout=min(timeout, 25),
            )
        )
        raw_lg = r_lg.json()
        parsed_lg = json.loads(raw_lg) if isinstance(raw_lg, str) else (raw_lg or {})
        items_lg = parsed_lg.get("data") or []
        if isinstance(items_lg, list) and items_lg:
            out["holdings_date"] = str(parsed_lg.get("date") or "").strip()
            holdings = []
            for row in items_lg:
                if not isinstance(row, dict):
                    continue
                nom = str(row.get("sNom") or "").strip()
                poids = _parse_pct_value(row.get("sPoids"))
                if not nom or poids is None or poids <= 0.0:
                    continue
                holdings.append(
                    {
                        "nom": nom,
                        "poids_pct": poids,
                        "secteur": str(row.get("sNomSecteur") or "").strip(),
                        "pays": str(row.get("sPays") or "").strip(),
                    }
                )
            out["top_holdings"] = holdings[:10]
    except Exception:
        pass

    return out


def parse_quantalys_portfolio_compositions_html(html_text: str) -> dict:
    """Parse `/Portefeuille/Compositions/{id}` (ou `/Synthese/{id}`) : devises globales, SRI et tableaux par fonds."""
    res: dict = {
        "sri_portfolio": None,
        "devises_global": {},
        "dimensions_global": {},
        "per_fund_dimensions": {},
    }
    if not html_text:
        return res

    # SRI global du portefeuille si présent
    m_sri = re.search(r"indic-srri-selected[^>]*>\s*(\d)\s*<", html_text, re.I)
    if m_sri:
        val = int(m_sri.group(1))
        if 1 <= val <= 7:
            res["sri_portfolio"] = val

    # JSON direct devises globales (chart-pie-expo-devise)
    m_dev = re.search(
        r'chart-pie-expo-devise.{0,600}?chart-pie-json-data[^>]*value=["\']([^"\']+)["\']',
        html_text,
        re.S | re.I,
    )
    if m_dev:
        try:
            raw_json = html_lib.unescape(m_dev.group(1))
            arr = json.loads(raw_json)
            if isinstance(arr, list):
                dev_map: dict[str, float] = {}
                for item in arr:
                    if not isinstance(item, dict):
                        continue
                    nom = str(item.get("sNom") or "").strip()
                    p = item.get("nPoids")
                    try:
                        pf = round(float(p) * 100.0, 2)
                    except (TypeError, ValueError):
                        continue
                    if nom and pf > 0:
                        dev_map[nom] = pf
                if dev_map:
                    res["devises_global"] = dict(sorted(dev_map.items(), key=lambda kv: -kv[1]))
        except Exception:
            pass

    # Blocs collapse_* : synthèse globale + tableau détaillé fonds par fonds
    for cid, dim_key in _PORTFOLIO_COLLAPSE_MAP.items():
        pos = html_text.find(f'id="{cid}"')
        if pos == -1:
            pos = html_text.find(f"id='{cid}'")
        if pos == -1:
            continue

        # 1. Synthèse agrégée juste avant le div collapse
        pre = html_text[max(0, pos - 3500):pos]
        g_map: dict[str, float] = {}
        for title_raw in re.findall(r'class=["\']legendeItemCircle["\'][^>]*title=["\']([^"\']+)["\']', pre, re.I):
            t_clean = html_lib.unescape(title_raw).strip()
            m_kv = re.match(r"^(.+?)\s*[-–]\s*([0-9]+(?:[.,][0-9]+)?)\s*%$", t_clean)
            if not m_kv:
                continue
            lbl = m_kv.group(1).strip()
            pv = _parse_pct_value(m_kv.group(2))
            if lbl and pv is not None and pv > 0:
                g_map[lbl] = pv
        if g_map:
            res["dimensions_global"][dim_key] = dict(sorted(g_map.items(), key=lambda kv: -kv[1]))

        # 2. Tableau détaillé fonds par fonds (s'arrête au prochain collapse ou fin de table)
        end_tbl = html_text.find("</table>", pos)
        if end_tbl == -1:
            continue
        tbl_chunk = html_text[pos:end_tbl + 8]
        m_tbl = re.search(r"<table[^>]*decompo-detail-item[^>]*>(.*?)</table>", tbl_chunk, re.S | re.I)
        if not m_tbl:
            continue
        tbl_html = m_tbl.group(1)
        m_thead = re.search(r"<thead[^>]*>(.*?)</thead>", tbl_html, re.S | re.I)
        m_tbody = re.search(r"<tbody[^>]*>(.*?)</tbody>", tbl_html, re.S | re.I)
        if not m_thead or not m_tbody:
            continue
        hdr_cells = [
            re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", m_thead.group(1), re.S | re.I)
        ]
        # Les 2 premières colonnes sont généralement poids / nom du fonds
        label_cols_idx = [i for i, h in enumerate(hdr_cells) if h and i >= 2]
        if not label_cols_idx:
            label_cols_idx = [i for i, h in enumerate(hdr_cells) if h and h.lower() not in ("fonds", "support", "%", "poids")]
        if not label_cols_idx:
            continue

        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m_tbody.group(1), re.S | re.I):
            tds = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S | re.I)
            if len(tds) < 3:
                continue
            cell_texts = [
                re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", td))).strip()
                for td in tds
            ]
            # Repérer le nom du fonds (colonne 1 en général, parfois 0 ou 2 si vide)
            fund_name_cell = cell_texts[1] if len(cell_texts) > 1 and cell_texts[1] else cell_texts[0]
            # Si le lien vers /Produit/{id} existe, extraire l'id_produit pour un appariement exact !
            m_pid = re.search(r"/Produit/(\d+)|/Fonds/(\d+)", tr, re.I)
            pid_key = (m_pid.group(1) or m_pid.group(2)) if m_pid else ""
            f_key = f"pid:{pid_key}" if pid_key else f"name:{_norm_fund_name_key(fund_name_cell)}"
            if not f_key or f_key == "name:":
                continue

            row_map: dict[str, float] = {}
            for ci in label_cols_idx:
                if ci >= len(cell_texts) or ci >= len(hdr_cells):
                    continue
                lbl = hdr_cells[ci].strip()
                pv = _parse_pct_value(cell_texts[ci])
                if lbl and pv is not None and pv > 0:
                    row_map[lbl] = pv
            if row_map:
                target_f = res["per_fund_dimensions"].setdefault(f_key, {"_raw_name": fund_name_cell})
                target_f[dim_key] = dict(sorted(row_map.items(), key=lambda kv: -kv[1]))

    return res


def sync_fund_exposures_from_quantalys(
    username: str,
    password: str,
    funds: list[dict],
    *,
    progress_callback: Callable[[int, int, str], None] | None = None,
    timeout: int = 45,
) -> dict:
    """Synchronise les expositions (géo, devises, secteurs, notations, durées, Top 10, SRI DIC, frais PRIIPs) depuis Optimiz-Portfolio."""
    from analyse_liste_fonds_utils import load_funds_exposures_cache, save_funds_exposures_cache

    def _notify(step: int, total: int, msg: str) -> None:
        if progress_callback:
            progress_callback(step, total, msg)

    target_funds: list[dict] = []
    seen_isins: set[str] = set()
    for item in funds or []:
        if not isinstance(item, dict):
            continue
        isin = str(item.get("Code ISIN") or item.get("code_isin") or item.get("isin") or "").strip().upper()
        if not isin or isin in seen_isins:
            continue
        seen_isins.add(isin)
        target_funds.append(
            {
                "code_isin": isin,
                "support": str(item.get("Nom") or item.get("support") or item.get("nom") or isin).strip(),
                "type": str(item.get("Type") or item.get("type") or "OPC").strip(),
            }
        )

    if not target_funds:
        return {
            "funds_total": 0,
            "funds_resolved": 0,
            "funds_synced": 0,
            "errors_count": 0,
            "errors": [],
            "details": [],
        }

    total_steps = len(target_funds) + 4
    _notify(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio…")
    sess = authenticate_quantalys(username, password, timeout=min(timeout, 35))

    _notify(2, total_steps, f"Résolution de {len(target_funds)} support(s) dans Quantalys…")
    resolved = _resolve_quantalys_products(sess, target_funds, timeout=timeout)
    resolved_funds = resolved.get("resolved_funds") or []
    unresolved_funds = resolved.get("unresolved_funds") or []

    cache_data = load_funds_exposures_cache()
    fonds_cache: dict[str, dict] = dict(cache_data.get("fonds") or {})
    now_iso = datetime.now().replace(microsecond=0).isoformat()
    errors: list[dict] = []
    details: list[dict] = []
    synced_count = 0

    for idx_f, rf in enumerate(resolved_funds, start=1):
        isin_p = str(rf.get("code_isin_portefeuille") or "").strip().upper()
        fund_name = str(rf.get("support_portefeuille") or rf.get("nom_quantalys") or isin_p).strip()
        pid = int(rf["id_produit"])
        _notify(idx_f + 2, total_steps, f"Fiche & composition {idx_f}/{len(resolved_funds)} — {fund_name}")
        try:
            prof = fetch_quantalys_fund_profile_and_exposures(sess, pid, timeout=timeout)
            existing = dict(fonds_cache.get(isin_p) or {})
            fonds_cache[isin_p] = {
                "isin": isin_p,
                "nom": fund_name,
                "nom_quantalys": str(rf.get("nom_quantalys") or fund_name).strip(),
                "id_produit": pid,
                "type_fonds": prof.get("type_fonds") or existing.get("type_fonds", ""),
                "sri_dic": prof.get("sri_dic") if prof.get("sri_dic") is not None else existing.get("sri_dic"),
                "devise_cotation": prof.get("devise_cotation") or existing.get("devise_cotation", ""),
                "frais_courants_priips_pct": (
                    prof.get("frais_courants_priips_pct")
                    if prof.get("frais_courants_priips_pct") is not None
                    else existing.get("frais_courants_priips_pct")
                ),
                "exposures": {**(existing.get("exposures") or {}), **(prof.get("exposures") or {})},
                "exposures_dates": {**(existing.get("exposures_dates") or {}), **(prof.get("exposures_dates") or {})},
                "top_holdings": prof.get("top_holdings") or existing.get("top_holdings") or [],
                "holdings_date": prof.get("holdings_date") or existing.get("holdings_date", ""),
                "updated_at": now_iso,
            }
            synced_count += 1
        except Exception as exc:
            errors.append({"isin": isin_p, "fund_name": fund_name, "error": f"{type(exc).__name__}: {exc}"})

    # Passe transparence portefeuille (récupère `devises` et géo/secteurs des fonds flexibles/diversifiés)
    unique_products = resolved.get("unique_products") or []
    if unique_products:
        _notify(len(resolved_funds) + 3, total_steps, "Extraction transparence devises/géo/secteurs (portefeuille Quantalys)…")
        try:
            ajax_headers = {"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL}
            json_ajax_headers = {**ajax_headers, "Content-Type": "application/json; charset=UTF-8"}
            alloc_name = "Expositions Fonds (Auto)"
            r_list = sess.post(
                f"{QUANTALYS_BASE_URL}/Stellium/Allocation/List",
                data={"draw": 1, "start": 0, "length": 100, "Nom": ""},
                headers=ajax_headers,
                timeout=30,
            )
            r_list.raise_for_status()
            alloc_items = (r_list.json() or {}).get("data") or []
            existing_alloc = next(
                (a for a in alloc_items if a.get("isMine") and str(a.get("sNom") or "").strip().lower() == alloc_name.lower()),
                None,
            )
            desired_ids = {int(p["ID_Produit"]) for p in unique_products}
            if existing_alloc:
                id_port = int(existing_alloc["ID_Port"])
                sess.post(
                    f"{QUANTALYS_BASE_URL}/Stellium/Allocation/UpdateAllocationNameAndContrat",
                    json={"ID_Port": id_port, "sNom": alloc_name, "ID_Bassin": "-1"},
                    headers=json_ajax_headers,
                    timeout=60,
                )
                r_compo = sess.get(
                    f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
                    params={"id": id_port},
                    headers=ajax_headers,
                    timeout=60,
                )
                r_compo.raise_for_status()
                old_rows = re.findall(
                    r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
                    r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"[^>]*?'
                    r'data-produit-poche="(\d+)"',
                    r_compo.text,
                    re.S,
                )
                existing_ids = {int(pid) for pid, _, _, _ in old_rows}
                rows_to_delete = [r for r in old_rows if int(r[0]) not in desired_ids]
                for i in range(0, len(rows_to_delete), 25):
                    batch_del = rows_to_delete[i : i + 25]
                    r_del = sess.post(
                        f"{QUANTALYS_BASE_URL}/Portefeuille/DeleteProduits",
                        json={
                            "id": id_port,
                            "lstProduitsToDelete": [
                                {"ID_Produit": int(pid), "cTypeFinancialItem": ptype, "cClasseFinancialItem": pcls}
                                for pid, ptype, pcls, _ in batch_del
                            ],
                            "lstIdsPoche": [int(poche) for _, _, _, poche in batch_del],
                        },
                        headers=json_ajax_headers,
                        timeout=120,
                    )
                    r_del.raise_for_status()
                products_to_add = [p for p in unique_products if int(p["ID_Produit"]) not in existing_ids]
            else:
                create_payload = {
                    "sNom": alloc_name,
                    "sTypePtf": "model",
                    "sIdEnveloppe": "-1",
                    "sCurrency": "EUR",
                    "sTypeCreation": "poids",
                    "sEnveloppe": "",
                    "bFraisRecurrent": "",
                    "sFreqPrelevement": "",
                    "dtOuverture": None,
                    "sNumero": "",
                    "nFrais": None,
                    "sCptCible": [],
                    "SRRI": "",
                    "sNomCptTitre": "",
                    "nFraisEntree": None,
                    "nFraisArbitrage": None,
                }
                r_cr = sess.post(
                    f"{QUANTALYS_BASE_URL}/Portefeuille/CreationManuelle",
                    json=create_payload,
                    headers=json_ajax_headers,
                    timeout=60,
                )
                r_cr.raise_for_status()
                id_port = int((r_cr.json() or {})["ID_Port"])
                products_to_add = list(unique_products)

            for i in range(0, len(products_to_add), 25):
                batch_add = products_to_add[i : i + 25]
                r_add = sess.post(
                    f"{QUANTALYS_BASE_URL}/Portefeuille/AddProduits",
                    json={
                        "id": id_port,
                        "lstProduits": [
                            {
                                "ID_Produit": p["ID_Produit"],
                                "cTypeFinancialItem": p["cTypeFinancialItem"],
                                "cClasseFinancialItem": p["cClasseFinancialItem"],
                                "nModeCalcul": 0,
                            }
                            for p in batch_add
                        ],
                    },
                    headers=json_ajax_headers,
                    timeout=120,
                )
                r_add.raise_for_status()

            r_comp2 = sess.get(
                f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
                params={"id": id_port},
                headers=ajax_headers,
                timeout=60,
            )
            r_comp2.raise_for_status()
            added_rows = re.findall(
                r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
                r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"',
                r_comp2.text,
                re.S,
            )
            if added_rows:
                n_added = len(added_rows)
                base_bp = 10000 // n_added
                rem_bp = 10000 - (base_bp * n_added)
                list_produits_weights = []
                for idx_r, (pid_s, ptype, pcls) in enumerate(added_rows):
                    bp = base_bp + (1 if idx_r < rem_bp else 0)
                    list_produits_weights.append(
                        {
                            "cProduit": {
                                "cProduitIdentifier": {
                                    "ID_Produit": int(pid_s),
                                    "cTypeFinancialItem": ptype,
                                    "cClasseFinancialItem": pcls,
                                },
                                "sNom": "",
                                "sCodeISIN": "",
                                "sCurrency": "",
                                "nNbEtoile": 0,
                                "nSRRI": 0,
                                "cGroupeCat": 0,
                            },
                            "nPoids": round(bp / 10000.0, 6),
                            "nMontant": 0,
                        }
                    )
                r_upd = sess.post(
                    f"{QUANTALYS_BASE_URL}/Portefeuille/UpdateProduitMontantAndPoids",
                    json={"idPort": id_port, "listProduits": list_produits_weights},
                    headers=json_ajax_headers,
                    timeout=120,
                )
                r_upd.raise_for_status()

            sess.get(
                f"{QUANTALYS_BASE_URL}/Stellium/Allocation/RemoveFromCache",
                params={"portfolioId": id_port},
                headers=ajax_headers,
                timeout=60,
            )
            r_pc = _http_with_retry(
                lambda: sess.get(
                    f"{QUANTALYS_BASE_URL}/Portefeuille/Compositions/{id_port}?currency=EUR",
                    headers={"Referer": QUANTALYS_STELLIUM_URL},
                    timeout=90,
                )
            )
            parsed_pc = parse_quantalys_portfolio_compositions_html(r_pc.text)
            per_fund_dims = parsed_pc.get("per_fund_dimensions") or {}
            # Index par nom normalisé et par pid
            by_pid = {str(rf["id_produit"]): str(rf.get("code_isin_portefeuille") or "").upper() for rf in resolved_funds}
            by_norm_name: dict[str, str] = {}
            for rf in resolved_funds:
                iu = str(rf.get("code_isin_portefeuille") or "").upper()
                for cand in (rf.get("nom_quantalys"), rf.get("support_portefeuille")):
                    nk = _norm_fund_name_key(str(cand or ""))
                    if nk:
                        by_norm_name[nk] = iu

            for fk, dim_dict in per_fund_dims.items():
                matched_isin = ""
                if fk.startswith("pid:"):
                    matched_isin = by_pid.get(fk[4:], "")
                elif fk.startswith("name:"):
                    nk = fk[5:]
                    matched_isin = by_norm_name.get(nk, "")
                    if not matched_isin:
                        for known_nk, iu in by_norm_name.items():
                            if nk and (nk in known_nk or known_nk in nk):
                                matched_isin = iu
                                break
                if not matched_isin or matched_isin not in fonds_cache:
                    continue
                target_exp = fonds_cache[matched_isin].setdefault("exposures", {})
                for dk, dv in dim_dict.items():
                    if dk.startswith("_") or not isinstance(dv, dict) or not dv:
                        continue
                    # Ne pas écraser une dimension plus précise déjà extraite, sauf pour `devises`
                    if dk == "devises" or dk not in target_exp or not target_exp.get(dk):
                        target_exp[dk] = dv
        except Exception as exc:
            errors.append({"isin": "*", "fund_name": "Transparence portefeuille", "error": f"{type(exc).__name__}: {exc}"})

    cache_data["updated_at"] = now_iso
    cache_data["source"] = "Quantalys Optimiz-Portfolio"
    cache_data["fonds"] = fonds_cache
    save_funds_exposures_cache(cache_data)

    for rf in resolved_funds:
        isin_p = str(rf.get("code_isin_portefeuille") or "").upper()
        fc_entry = fonds_cache.get(isin_p) or {}
        dims_ok = sorted((fc_entry.get("exposures") or {}).keys())
        details.append(
            {
                "ISIN": isin_p,
                "Fonds": fc_entry.get("nom") or isin_p,
                "SRI DIC": fc_entry.get("sri_dic") if fc_entry.get("sri_dic") is not None else "—",
                "Devise": fc_entry.get("devise_cotation") or "—",
                "Frais PRIIPs (%)": fc_entry.get("frais_courants_priips_pct") if fc_entry.get("frais_courants_priips_pct") is not None else "—",
                "Dimensions": ", ".join(dims_ok) if dims_ok else "—",
                "Top lignes": len(fc_entry.get("top_holdings") or []),
            }
        )
    for uf in unresolved_funds:
        details.append(
            {
                "ISIN": str(uf.get("code_isin") or "").upper(),
                "Fonds": str(uf.get("support") or ""),
                "SRI DIC": "—",
                "Devise": "—",
                "Frais PRIIPs (%)": "—",
                "Dimensions": f"Non résolu ({uf.get('raison') or 'introuvable'})",
                "Top lignes": 0,
            }
        )

    _notify(total_steps, total_steps, "Synchronisation des expositions terminée.")
    return {
        "funds_total": len(target_funds),
        "funds_resolved": len(resolved_funds),
        "funds_synced": synced_count,
        "errors_count": len(errors),
        "errors": errors,
        "details": details,
        "updated_at": now_iso,
    }


def _append_alias_isin_rows_to_csv(csv_text: str, alias_mappings: list[dict]) -> tuple[str, int]:
    """
    Duplique les lignes d'historique des fonds résolus par nom sous leur code ISIN assureur
    (ex: `IGP11000043C` et `QS0002005277` à partir de `FR0014004GX5` pour `SCI Capimmo`),
    afin que les vues qui joignent par `Code ISIN` trouvent directement l'historique.
    """
    if not alias_mappings:
        return csv_text, 0

    lines = csv_text.splitlines()
    if not lines:
        return csv_text, 0

    by_quantalys_isin: dict[str, list[dict]] = {}
    for mapping in alias_mappings:
        q_isin = mapping["quantalys_isin"].strip().upper()
        by_quantalys_isin.setdefault(q_isin, []).append(mapping)

    extra_lines: list[str] = []
    for line in lines[1:]:
        parts = line.split(";")
        if len(parts) < 5:
            continue
        row_isin = parts[0].strip().upper()
        if row_isin in by_quantalys_isin:
            for mapping in by_quantalys_isin[row_isin]:
                alias_isin = mapping["portfolio_isin"]
                base_nom = parts[2].strip()
                alias_nom = f"{base_nom} ({alias_isin})"
                new_parts = [alias_isin, parts[1], alias_nom, parts[3], parts[4]]
                extra_lines.append(";".join(new_parts))

    if not extra_lines:
        return csv_text, 0

    sep = "\r\n" if "\r\n" in csv_text else "\n"
    base_clean = csv_text.rstrip("\r\n")
    return base_clean + sep + sep.join(extra_lines) + sep, len(extra_lines)


def fetch_and_save_quantalys_top10_csv(
    username: str,
    password: str,
    allocation_name: str = "Top 10 test",
    include_structured: bool = False,
    include_model_lists: bool = True,
    archive_previous: bool = True,
    output_filename: str = DEFAULT_TOP10_CSV_FILENAME,
    progress_callback=None,
) -> dict:
    """
    Automatise la mise à jour complète du fichier d'historique des fonds (`Export_Top_10_test.csv`) :
    1. Récupère les fonds du dernier export des supports du portefeuille et (par défaut) des listes types.
    2. S'authentifie sur Quantalys Optimiz-Portfolio (`https://optimiz-portfolio.quantalys.com/Stellium`).
    3. Résout les supports dans le référentiel Quantalys (par lots de 40).
    4. Crée ou met à jour en différentiel (lots de 25) l'allocation iso-weight (`allocation_name`).
    5. Télécharge l'historique quotidien des performances en CSV et l'enregistre dans `00_Exports/3_Fonds/`.
    """
    def _notify(step: int, total_steps: int, message: str):
        if progress_callback:
            progress_callback(step, total_steps, message)

    total_steps = 6
    _notify(
        1,
        total_steps,
        "Extraction des supports du portefeuille"
        + (" et des listes de fonds types..." if include_model_lists else "..."),
    )
    extracted = extract_portfolio_funds_from_exports(
        include_structured=include_structured,
        include_model_lists=include_model_lists,
    )
    target_funds = extracted["target_funds"]
    if not target_funds:
        raise RuntimeError("Aucun fonds éligible n'a été trouvé dans l'export des situations détaillées.")

    _notify(2, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio...")
    sess = authenticate_quantalys(username, password)

    _notify(
        3,
        total_steps,
        f"Résolution de {len(target_funds)} supports dans le référentiel Quantalys...",
    )
    resolution = _resolve_quantalys_products(sess, target_funds)
    unique_products = resolution["unique_products"]
    if not unique_products:
        raise RuntimeError("Aucun des supports du portefeuille n'a pu être résolu dans Quantalys.")

    _notify(
        4,
        total_steps,
        f"Mise à jour différentielle de l'allocation iso-weight « {allocation_name} » ({len(unique_products)} fonds)...",
    )
    ajax_headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": QUANTALYS_STELLIUM_URL,
    }
    json_ajax_headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/json; charset=UTF-8",
        "Referer": QUANTALYS_STELLIUM_URL,
    }
    chunk_size = 25

    # Rechercher si l'allocation existe déjà parmi les allocations personnelles de l'utilisateur
    r_list = sess.post(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/List",
        data={"draw": 1, "start": 0, "length": 100, "Nom": ""},
        headers=ajax_headers,
        timeout=30,
    )
    r_list.raise_for_status()
    alloc_items = (r_list.json() or {}).get("data") or []
    target_name_norm = allocation_name.strip().lower()
    existing_alloc = next(
        (
            a
            for a in alloc_items
            if a.get("isMine") and str(a.get("sNom") or "").strip().lower() == target_name_norm
        ),
        None,
    )

    desired_ids = {int(p["ID_Produit"]) for p in unique_products}
    if existing_alloc:
        id_port = int(existing_alloc["ID_Port"])
        # S'assurer que le contrat est positionné sur -1 ("Aucun contrat spécifié") pour accepter tous les fonds
        sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Allocation/UpdateAllocationNameAndContrat",
            json={"ID_Port": id_port, "sNom": allocation_name.strip(), "ID_Bassin": "-1"},
            headers={**ajax_headers, "Content-Type": "application/json; charset=UTF-8"},
            timeout=60,
        )
        # Récupérer les lignes actuelles pour n'appliquer que le différentiel (ajout / suppression)
        r_compo = sess.get(
            f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
            params={"id": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
            timeout=60,
        )
        r_compo.raise_for_status()
        old_rows = re.findall(
            r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
            r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"[^>]*?'
            r'data-produit-poche="(\d+)"',
            r_compo.text,
            re.S,
        )
        existing_ids = {int(pid) for pid, _, _, _ in old_rows}
        rows_to_delete = [r for r in old_rows if int(r[0]) not in desired_ids]
        for i in range(0, len(rows_to_delete), chunk_size):
            batch_del = rows_to_delete[i : i + chunk_size]
            lst_to_delete = [
                {
                    "ID_Produit": int(pid),
                    "cTypeFinancialItem": ptype,
                    "cClasseFinancialItem": pcls,
                }
                for pid, ptype, pcls, _ in batch_del
            ]
            lst_poches = [int(poche) for _, _, _, poche in batch_del]
            r_del = sess.post(
                f"{QUANTALYS_BASE_URL}/Portefeuille/DeleteProduits",
                json={
                    "id": id_port,
                    "lstProduitsToDelete": lst_to_delete,
                    "lstIdsPoche": lst_poches,
                },
                headers=json_ajax_headers,
                timeout=180,
            )
            r_del.raise_for_status()
        products_to_add = [p for p in unique_products if int(p["ID_Produit"]) not in existing_ids]
    else:
        create_payload = {
            "sNom": allocation_name.strip(),
            "sTypePtf": "model",
            "sIdEnveloppe": "-1",
            "sCurrency": "EUR",
            "sTypeCreation": "poids",
            "sEnveloppe": "",
            "bFraisRecurrent": "",
            "sFreqPrelevement": "",
            "dtOuverture": None,
            "sNumero": "",
            "nFrais": None,
            "sCptCible": [],
            "SRRI": "",
            "sNomCptTitre": "",
            "nFraisEntree": None,
            "nFraisArbitrage": None,
        }
        r_create = sess.post(
            f"{QUANTALYS_BASE_URL}/Portefeuille/CreationManuelle",
            json=create_payload,
            headers={**ajax_headers, "Content-Type": "application/json; charset=UTF-8"},
            timeout=60,
        )
        r_create.raise_for_status()
        create_data = r_create.json() or {}
        if not create_data.get("ID_Port"):
            raise RuntimeError(f"Échec de la création de l'allocation Quantalys : {r_create.text[:300]}")
        id_port = int(create_data["ID_Port"])
        products_to_add = list(unique_products)

    # Ajouter uniquement les fonds manquants par lots de 25 pour éviter les timeouts serveur
    for i in range(0, len(products_to_add), chunk_size):
        batch_add = products_to_add[i : i + chunk_size]
        lst_produits_add = [
            {
                "ID_Produit": p["ID_Produit"],
                "cTypeFinancialItem": p["cTypeFinancialItem"],
                "cClasseFinancialItem": p["cClasseFinancialItem"],
                "nModeCalcul": 0,
            }
            for p in batch_add
        ]
        r_add = sess.post(
            f"{QUANTALYS_BASE_URL}/Portefeuille/AddProduits",
            json={"id": id_port, "lstProduits": lst_produits_add},
            headers=json_ajax_headers,
            timeout=180,
        )
        r_add.raise_for_status()

    r_compo2 = sess.get(
        f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
        params={"id": id_port},
        headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
        timeout=60,
    )
    r_compo2.raise_for_status()
    added_rows = re.findall(
        r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
        r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"',
        r_compo2.text,
        re.S,
    )

    if not added_rows:
        raise RuntimeError("Aucun produit n'a pu être ajouté dans l'allocation Quantalys Optimiz-Portfolio.")

    _notify(
        5,
        total_steps,
        f"Application de la pondération iso-weight ({100.0 / len(added_rows):.2f} % par fonds)...",
    )
    n_added = len(added_rows)
    base_bp = 10000 // n_added
    rem_bp = 10000 - (base_bp * n_added)
    list_produits_weights = []
    for idx, (pid, ptype, pcls) in enumerate(added_rows):
        bp = base_bp + (1 if idx < rem_bp else 0)
        list_produits_weights.append(
            {
                "cProduit": {
                    "cProduitIdentifier": {
                        "ID_Produit": int(pid),
                        "cTypeFinancialItem": ptype,
                        "cClasseFinancialItem": pcls,
                    },
                    "sNom": "",
                    "sCodeISIN": "",
                    "sCurrency": "",
                    "nNbEtoile": 0,
                    "nSRRI": 0,
                    "cGroupeCat": 0,
                },
                "nPoids": round(bp / 10000.0, 6),
                "nMontant": 0,
            }
        )

    r_upd = sess.post(
        f"{QUANTALYS_BASE_URL}/Portefeuille/UpdateProduitMontantAndPoids",
        json={"idPort": id_port, "listProduits": list_produits_weights},
        headers=json_ajax_headers,
        timeout=180,
    )
    r_upd.raise_for_status()

    sess.get(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/RemoveFromCache",
        params={"portfolioId": id_port},
        headers=ajax_headers,
        timeout=60,
    )

    _notify(6, total_steps, "Téléchargement de l'historique des performances (CSV)...")
    # Charger la synthèse pour initialiser le calcul du portefeuille côté serveur
    sess.get(
        f"{QUANTALYS_BASE_URL}/Portefeuille/Synthese/{id_port}",
        headers={"Referer": QUANTALYS_STELLIUM_URL},
        timeout=180,
    )
    dt_visu = datetime.now().strftime("%m/%d/%Y 00:00:00")
    r_exp = sess.get(
        f"{QUANTALYS_BASE_URL}/Portefeuille/ExportPerfs",
        params={
            "Areas": "Portefeuille",
            "ID_Port": id_port,
            "cTypeFinancialItem": "PORTEFEUILLE",
            "dtVisualisation": dt_visu,
            "currency": "EUR",
        },
        headers={"Referer": f"{QUANTALYS_BASE_URL}/Portefeuille/Synthese/{id_port}"},
        timeout=180,
    )
    r_exp.raise_for_status()

    raw_csv_bytes = r_exp.content
    csv_text = raw_csv_bytes.decode("utf-8-sig", errors="replace")
    if not csv_text.startswith("Code ISIN;"):
        raise RuntimeError(
            f"Le contenu téléchargé depuis Quantalys n'est pas un export CSV valide : {csv_text[:200]}"
        )

    csv_text, alias_rows_added = _append_alias_isin_rows_to_csv(csv_text, resolution["alias_mappings"])

    fonds_dir = Path(REAL_DATA_FONDS_PATH)
    old_fonds_dir = Path(BASE_EXPORTS_PATH) / "old" / "3_Fonds"
    fonds_dir.mkdir(parents=True, exist_ok=True)
    target_path = fonds_dir / output_filename

    if archive_previous:
        old_fonds_dir.mkdir(parents=True, exist_ok=True)
        for existing_csv in fonds_dir.glob("*.csv"):
            timestamp_suffix = datetime.fromtimestamp(existing_csv.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
            archived_name = f"{existing_csv.stem}_{timestamp_suffix}{existing_csv.suffix}"
            shutil.move(str(existing_csv), str(old_fonds_dir / archived_name))

    # Encoder en latin-1 (sans BOM) pour compatibilité directe avec pd.read_csv(..., encoding='latin-1')
    encoded_bytes = csv_text.encode("latin-1", errors="replace")
    target_path.write_bytes(encoded_bytes)

    lines = csv_text.splitlines()
    portfolio_dates: list[datetime] = []
    for line in lines[1:]:
        if line.startswith("Portefeuille;"):
            parts = line.split(";")
            if len(parts) >= 4:
                try:
                    portfolio_dates.append(datetime.strptime(parts[3].strip(), "%d/%m/%Y"))
                except ValueError:
                    pass

    min_date_str = min(portfolio_dates).strftime("%d/%m/%Y") if portfolio_dates else None
    max_date_str = max(portfolio_dates).strftime("%d/%m/%Y") if portfolio_dates else None

    return {
        "file_path": target_path,
        "size_bytes": len(encoded_bytes),
        "line_count": len(lines),
        "allocation_id": id_port,
        "allocation_name": allocation_name.strip(),
        "source_supports_file": extracted["source_file"],
        "portfolio_unique_count": extracted.get("portfolio_unique_count", 0),
        "include_model_lists": include_model_lists,
        "model_lists_added_count": extracted.get("model_lists_added_count", 0),
        "unique_products_count": len(added_rows),
        "resolved_funds": resolution["resolved_funds"],
        "alias_mappings": resolution["alias_mappings"],
        "alias_rows_added": alias_rows_added,
        "excluded_supports": extracted["excluded_supports"],
        "unresolved_funds": resolution["unresolved_funds"],
        "min_portfolio_date": min_date_str,
        "max_portfolio_date": max_date_str,
    }


def push_quantalys_model_allocation(
    username: str,
    password: str,
    allocation_name: str,
    funds: list[dict],
    equal_weight: bool = False,
    id_contrat: int | None = None,
    contrat_name: str = "",
    progress_callback=None,
    timeout: int = 60,
) -> dict:
    """
    Crée ou met à jour une allocation modèle personnalisée sur Quantalys Optimiz-Portfolio
    à partir d'une liste de supports (`Code ISIN`, `Nom`, `Type`, `Poids (%)`).
    """
    def _notify(step: int, total_steps: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total_steps, message)

    clean_name = str(allocation_name or "").strip()
    if not clean_name:
        raise ValueError("Le nom de l'allocation modèle (--allocation-name / --nom) est requis.")

    dedup_by_isin: dict[str, dict] = {}
    for entry in (funds or []):
        if not isinstance(entry, dict):
            continue
        isin_u = str(
            entry.get("Code ISIN") or entry.get("isin") or entry.get("code_isin") or ""
        ).strip().upper()
        if not isin_u:
            continue
        nom = str(entry.get("Nom") or entry.get("nom") or entry.get("support") or isin_u).strip()
        typ = str(entry.get("Type") or entry.get("type") or "OPC").strip() or "OPC"
        raw_w = entry.get("Poids (%)")
        if raw_w is None:
            raw_w = entry.get("poids_pct", entry.get("pourcentage", entry.get("pct", entry.get("poids", 0.0))))
        try:
            w_val = max(0.0, float(str(raw_w).replace(",", "."))) if raw_w is not None else 0.0
        except (TypeError, ValueError):
            w_val = 0.0

        if isin_u in dedup_by_isin:
            dedup_by_isin[isin_u]["poids_pct"] += w_val
        else:
            dedup_by_isin[isin_u] = {
                "code_isin": isin_u,
                "support": nom,
                "type": typ,
                "poids_pct": w_val,
            }

    target_funds = list(dedup_by_isin.values())
    if not target_funds:
        raise ValueError("Aucun support avec code ISIN valide fourni pour l'allocation Quantalys.")

    total_steps = 5
    _notify(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio...")
    sess = authenticate_quantalys(username, password, timeout=timeout)

    _notify(2, total_steps, f"Résolution de {len(target_funds)} support(s) dans Quantalys...")
    resolution = _resolve_quantalys_products(sess, target_funds, timeout=timeout)
    unique_products = resolution["unique_products"]
    if not unique_products:
        raise RuntimeError("Aucun support n'a pu être résolu dans le référentiel Quantalys Optimiz-Portfolio.")

    weight_by_pid: dict[int, float] = {}
    meta_by_pid: dict[int, dict[str, str]] = {}
    for rf in resolution["resolved_funds"]:
        pid = int(rf["id_produit"])
        orig_isin = str(rf.get("code_isin_portefeuille") or "").strip().upper()
        w_orig = float((dedup_by_isin.get(orig_isin) or {}).get("poids_pct") or 0.0)
        weight_by_pid[pid] = weight_by_pid.get(pid, 0.0) + w_orig
        if pid not in meta_by_pid:
            meta_by_pid[pid] = {
                "isin": str(rf.get("code_isin_quantalys") or orig_isin).strip().upper(),
                "nom": str(rf.get("nom_quantalys") or rf.get("support_portefeuille") or orig_isin).strip(),
            }

    bassin_int = int(id_contrat) if (id_contrat is not None and int(id_contrat) > 0) else -1
    bassin_str = str(bassin_int)

    ajax_headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": QUANTALYS_STELLIUM_URL,
    }

    _notify(3, total_steps, f"Création / mise à jour de l'allocation « {clean_name} »...")
    r_list = sess.post(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/List",
        data={"draw": 1, "start": 0, "length": 200, "Nom": ""},
        headers=ajax_headers,
        timeout=30,
    )
    r_list.raise_for_status()
    alloc_items = (r_list.json() or {}).get("data") or []
    target_name_norm = clean_name.lower()
    existing_alloc = next(
        (
            a
            for a in alloc_items
            if a.get("isMine") and str(a.get("sNom") or "").strip().lower() == target_name_norm
        ),
        None,
    )

    if existing_alloc:
        mode = "updated"
        id_port = int(existing_alloc["ID_Port"])
        r_meta = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Allocation/UpdateAllocationNameAndContrat",
            json={"ID_Port": id_port, "sNom": clean_name, "ID_Bassin": bassin_str},
            headers={**ajax_headers, "Content-Type": "application/json; charset=UTF-8"},
            timeout=30,
        )
        r_meta.raise_for_status()

        r_compo = sess.get(
            f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
            params={"id": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
            timeout=30,
        )
        r_compo.raise_for_status()
        old_rows = re.findall(
            r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
            r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"[^>]*?'
            r'data-produit-poche="(\d+)"',
            r_compo.text,
            re.S,
        )
        if old_rows:
            lst_to_delete = [
                {
                    "ID_Produit": int(pid),
                    "cTypeFinancialItem": ptype,
                    "cClasseFinancialItem": pcls,
                }
                for pid, ptype, pcls, _ in old_rows
            ]
            lst_poches = [int(poche) for _, _, _, poche in old_rows]
            r_del = sess.post(
                f"{QUANTALYS_BASE_URL}/Portefeuille/DeleteProduits",
                json={
                    "id": id_port,
                    "lstProduitsToDelete": lst_to_delete,
                    "lstIdsPoche": lst_poches,
                },
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/json; charset=UTF-8",
                    "Referer": QUANTALYS_STELLIUM_URL,
                },
                timeout=timeout,
            )
            r_del.raise_for_status()
    else:
        mode = "created"
        create_payload = {
            "sNom": clean_name,
            "sTypePtf": "model",
            "sIdEnveloppe": "-1",
            "sCurrency": "EUR",
            "sTypeCreation": "poids",
            "sEnveloppe": "",
            "bFraisRecurrent": "",
            "sFreqPrelevement": "",
            "dtOuverture": None,
            "sNumero": "",
            "nFrais": None,
            "sCptCible": [],
            "SRRI": "",
            "sNomCptTitre": "",
            "nFraisEntree": None,
            "nFraisArbitrage": None,
        }
        r_create = sess.post(
            f"{QUANTALYS_BASE_URL}/Portefeuille/CreationManuelle",
            json=create_payload,
            headers={**ajax_headers, "Content-Type": "application/json; charset=UTF-8"},
            timeout=30,
        )
        r_create.raise_for_status()
        create_data = r_create.json() or {}
        if not create_data.get("ID_Port"):
            raise RuntimeError(f"Échec de la création de l'allocation Quantalys : {r_create.text[:300]}")
        id_port = int(create_data["ID_Port"])
        if bassin_int > 0:
            r_meta = sess.post(
                f"{QUANTALYS_BASE_URL}/Stellium/Allocation/UpdateAllocationNameAndContrat",
                json={"ID_Port": id_port, "sNom": clean_name, "ID_Bassin": bassin_str},
                headers={**ajax_headers, "Content-Type": "application/json; charset=UTF-8"},
                timeout=30,
            )
            r_meta.raise_for_status()

    _notify(4, total_steps, f"Ajout de {len(unique_products)} support(s) dans l'allocation #{id_port}...")
    lst_produits_add = [
        {
            "ID_Produit": p["ID_Produit"],
            "cTypeFinancialItem": p["cTypeFinancialItem"],
            "cClasseFinancialItem": p["cClasseFinancialItem"],
            "nModeCalcul": 0,
        }
        for p in unique_products
    ]
    r_add = sess.post(
        f"{QUANTALYS_BASE_URL}/Portefeuille/AddProduits",
        json={"id": id_port, "lstProduits": lst_produits_add},
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": QUANTALYS_STELLIUM_URL,
        },
        timeout=max(timeout, 90),
    )
    r_add.raise_for_status()

    row_pattern = (
        r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
        r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"'
    )
    added_rows = re.findall(row_pattern, r_add.text, re.S)
    if not added_rows:
        r_compo2 = sess.get(
            f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
            params={"id": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
            timeout=30,
        )
        r_compo2.raise_for_status()
        added_rows = re.findall(row_pattern, r_compo2.text, re.S)

    if not added_rows:
        raise RuntimeError("Aucun produit n'a pu être ajouté dans l'allocation Quantalys Optimiz-Portfolio.")

    # Déduplication défensive des lignes ajoutées par ID_Produit
    dedup_added: list[tuple[str, str, str]] = []
    added_pids: set[int] = set()
    for pid_s, ptype, pcls in added_rows:
        pid_i = int(pid_s)
        if pid_i not in added_pids:
            added_pids.add(pid_i)
            dedup_added.append((pid_s, ptype, pcls))

    not_added_funds = [
        {
            "id_produit": int(p["ID_Produit"]),
            "isin": str(p.get("sCodeISIN") or "").strip().upper(),
            "nom": str(p.get("sNom") or "").strip(),
        }
        for p in unique_products
        if int(p["ID_Produit"]) not in added_pids
    ]

    n_added = len(dedup_added)
    raw_weights = [float(weight_by_pid.get(int(pid_s), 0.0)) for pid_s, _, _ in dedup_added]
    use_equal = bool(equal_weight) or sum(raw_weights) <= 0.0
    if use_equal:
        base_bp = 10000 // n_added
        rem_bp = 10000 - (base_bp * n_added)
        bps = [base_bp + (1 if idx < rem_bp else 0) for idx in range(n_added)]
    else:
        total_raw = sum(raw_weights)
        bps = [int(round(w / total_raw * 10000.0)) for w in raw_weights]
        diff_bp = 10000 - sum(bps)
        if diff_bp != 0:
            idx_max = max(range(n_added), key=lambda i: raw_weights[i])
            bps[idx_max] += diff_bp

    _notify(
        5,
        total_steps,
        f"Application des pondérations ({'équipondéré' if use_equal else 'pondérations fournies'}) sur {n_added} support(s)...",
    )
    list_produits_weights = []
    produits_out = []
    for (pid_s, ptype, pcls), bp in zip(dedup_added, bps):
        pid_i = int(pid_s)
        meta = meta_by_pid.get(pid_i, {})
        list_produits_weights.append(
            {
                "cProduit": {
                    "cProduitIdentifier": {
                        "ID_Produit": pid_i,
                        "cTypeFinancialItem": ptype,
                        "cClasseFinancialItem": pcls,
                    },
                    "sNom": "",
                    "sCodeISIN": "",
                    "sCurrency": "",
                    "nNbEtoile": 0,
                    "nSRRI": 0,
                    "cGroupeCat": 0,
                },
                "nPoids": round(bp / 10000.0, 6),
                "nMontant": 0,
            }
        )
        produits_out.append(
            {
                "id_produit": pid_i,
                "isin": meta.get("isin", ""),
                "nom": meta.get("nom", ""),
                "poids_pct": round(bp / 100.0, 2),
            }
        )

    r_upd = sess.post(
        f"{QUANTALYS_BASE_URL}/Portefeuille/UpdateProduitMontantAndPoids",
        json={"idPort": id_port, "listProduits": list_produits_weights},
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": QUANTALYS_STELLIUM_URL,
        },
        timeout=timeout,
    )
    r_upd.raise_for_status()

    sess.get(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/RemoveFromCache",
        params={"portfolioId": id_port},
        headers=ajax_headers,
        timeout=30,
    )
    synth_url = f"{QUANTALYS_BASE_URL}/Portefeuille/Synthese/{id_port}"
    sess.get(synth_url, headers={"Referer": QUANTALYS_STELLIUM_URL}, timeout=timeout)

    return {
        "mode": mode,
        "allocation_id": id_port,
        "allocation_name": clean_name,
        "url": synth_url,
        "id_contrat": bassin_int,
        "equipondere": use_equal,
        "requested_count": len(target_funds),
        "resolved_count": len(unique_products),
        "added_count": n_added,
        "unresolved_count": len(resolution["unresolved_funds"]),
        "unresolved_funds": resolution["unresolved_funds"],
        "not_added_count": len(not_added_funds),
        "not_added_funds": not_added_funds,
        "poids_total_pct": round(sum(bps) / 100.0, 2),
        "produits": produits_out,
    }


def fetch_quantalys_model_list_history(
    username: str,
    password: str,
    funds: list[dict],
    list_id: str,
    list_name: str = "",
    allocation_name: str = "Analyse Liste Type (Auto)",
    save_dir: Path | None = None,
    progress_callback=None,
    timeout: int = 60,
) -> dict:
    """Récupère l'historique des performances journalières d'une liste de fonds type via Optimiz-Portfolio.

    Crée ou réutilise une allocation modèle dédiée (`allocation_name`), y place les supports résolus
    en iso-weight, télécharge `ExportPerfs` en CSV et sauvegarde `<slug>.csv` + `<slug>.meta.json`
    dans `save_dir` (par défaut `REAL_DATA_FONDS_MODELES_DIR`), sans modifier `Export_Top_10_test.csv`.
    """
    def _notify(step: int, total_steps: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total_steps, message)

    clean_alloc_name = str(allocation_name or "").strip() or "Analyse Liste Type (Auto)"
    dedup_by_isin: dict[str, dict] = {}
    for entry in (funds or []):
        if not isinstance(entry, dict):
            continue
        isin_u = str(
            entry.get("Code ISIN") or entry.get("isin") or entry.get("code_isin") or ""
        ).strip().upper()
        if not isin_u:
            continue
        nom = str(entry.get("Nom") or entry.get("nom") or entry.get("support") or isin_u).strip()
        typ = str(entry.get("Type") or entry.get("type") or "OPC").strip() or "OPC"
        if isin_u not in dedup_by_isin:
            dedup_by_isin[isin_u] = {
                "code_isin": isin_u,
                "support": nom,
                "type": typ,
            }

    target_funds = list(dedup_by_isin.values())
    if not target_funds:
        raise ValueError("Aucun support avec code ISIN valide fourni pour la récupération historique Quantalys.")

    total_steps = 6
    _notify(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio...")
    sess = authenticate_quantalys(username, password, timeout=timeout)

    _notify(2, total_steps, f"Résolution de {len(target_funds)} support(s) dans Quantalys...")
    resolution = _resolve_quantalys_products(sess, target_funds, timeout=timeout)
    unique_products = resolution["unique_products"]
    if not unique_products:
        raise RuntimeError("Aucun support n'a pu être résolu dans le référentiel Quantalys Optimiz-Portfolio.")

    ajax_headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": QUANTALYS_STELLIUM_URL,
    }

    _notify(3, total_steps, f"Préparation de l'allocation modèle « {clean_alloc_name} »...")
    r_list = sess.post(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/List",
        data={"draw": 1, "start": 0, "length": 200, "Nom": ""},
        headers=ajax_headers,
        timeout=30,
    )
    r_list.raise_for_status()
    alloc_items = (r_list.json() or {}).get("data") or []
    target_name_norm = clean_alloc_name.lower()
    existing_alloc = next(
        (
            a
            for a in alloc_items
            if a.get("isMine") and str(a.get("sNom") or "").strip().lower() == target_name_norm
        ),
        None,
    )

    if existing_alloc:
        id_port = int(existing_alloc["ID_Port"])
        r_compo = sess.get(
            f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
            params={"id": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
            timeout=30,
        )
        r_compo.raise_for_status()
        old_rows = re.findall(
            r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
            r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"[^>]*?'
            r'data-produit-poche="(\d+)"',
            r_compo.text,
            re.S,
        )
        if old_rows:
            lst_to_delete = [
                {
                    "ID_Produit": int(pid),
                    "cTypeFinancialItem": ptype,
                    "cClasseFinancialItem": pcls,
                }
                for pid, ptype, pcls, _ in old_rows
            ]
            lst_poches = [int(poche) for _, _, _, poche in old_rows]
            r_del = sess.post(
                f"{QUANTALYS_BASE_URL}/Portefeuille/DeleteProduits",
                json={
                    "id": id_port,
                    "lstProduitsToDelete": lst_to_delete,
                    "lstIdsPoche": lst_poches,
                },
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/json; charset=UTF-8",
                    "Referer": QUANTALYS_STELLIUM_URL,
                },
                timeout=timeout,
            )
            r_del.raise_for_status()
    else:
        create_payload = {
            "sNom": clean_alloc_name,
            "sTypePtf": "model",
            "sIdEnveloppe": "-1",
            "sCurrency": "EUR",
            "sTypeCreation": "poids",
            "sEnveloppe": "",
            "bFraisRecurrent": "",
            "sFreqPrelevement": "",
            "dtOuverture": None,
            "sNumero": "",
            "nFrais": None,
            "sCptCible": [],
            "SRRI": "",
            "sNomCptTitre": "",
            "nFraisEntree": None,
            "nFraisArbitrage": None,
        }
        r_create = sess.post(
            f"{QUANTALYS_BASE_URL}/Portefeuille/CreationManuelle",
            json=create_payload,
            headers={**ajax_headers, "Content-Type": "application/json; charset=UTF-8"},
            timeout=30,
        )
        r_create.raise_for_status()
        create_data = r_create.json() or {}
        if not create_data.get("ID_Port"):
            raise RuntimeError(f"Échec de la création de l'allocation Quantalys : {r_create.text[:300]}")
        id_port = int(create_data["ID_Port"])

    _notify(4, total_steps, f"Ajout de {len(unique_products)} support(s) dans l'allocation #{id_port}...")
    lst_produits_add = [
        {
            "ID_Produit": p["ID_Produit"],
            "cTypeFinancialItem": p["cTypeFinancialItem"],
            "cClasseFinancialItem": p["cClasseFinancialItem"],
            "nModeCalcul": 0,
        }
        for p in unique_products
    ]
    r_add = sess.post(
        f"{QUANTALYS_BASE_URL}/Portefeuille/AddProduits",
        json={"id": id_port, "lstProduits": lst_produits_add},
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": QUANTALYS_STELLIUM_URL,
        },
        timeout=max(timeout, 90),
    )
    r_add.raise_for_status()

    row_pattern = (
        r'class="text-vertical-middle js-ventilation-item"\s+data-produit-id="(\d+)"\s+'
        r'data-produit-type="([^"]+)"\s+data-produit-classe="([^"]+)"'
    )
    added_rows = re.findall(row_pattern, r_add.text, re.S)
    if not added_rows:
        r_compo2 = sess.get(
            f"{QUANTALYS_BASE_URL}/Portefeuille/ReloadTableauComposition",
            params={"id": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
            timeout=30,
        )
        r_compo2.raise_for_status()
        added_rows = re.findall(row_pattern, r_compo2.text, re.S)

    if not added_rows:
        raise RuntimeError("Aucun produit n'a pu être ajouté dans l'allocation Quantalys Optimiz-Portfolio.")

    dedup_added: list[tuple[str, str, str]] = []
    added_pids: set[int] = set()
    for pid_s, ptype, pcls in added_rows:
        pid_i = int(pid_s)
        if pid_i not in added_pids:
            added_pids.add(pid_i)
            dedup_added.append((pid_s, ptype, pcls))

    n_added = len(dedup_added)
    _notify(
        5,
        total_steps,
        f"Application de la pondération iso-weight ({100.0 / n_added:.2f} % par fonds)...",
    )
    base_bp = 10000 // n_added
    rem_bp = 10000 - (base_bp * n_added)
    list_produits_weights = []
    for idx, (pid_s, ptype, pcls) in enumerate(dedup_added):
        bp = base_bp + (1 if idx < rem_bp else 0)
        list_produits_weights.append(
            {
                "cProduit": {
                    "cProduitIdentifier": {
                        "ID_Produit": int(pid_s),
                        "cTypeFinancialItem": ptype,
                        "cClasseFinancialItem": pcls,
                    },
                    "sNom": "",
                    "sCodeISIN": "",
                    "sCurrency": "",
                    "nNbEtoile": 0,
                    "nSRRI": 0,
                    "cGroupeCat": 0,
                },
                "nPoids": round(bp / 10000.0, 6),
                "nMontant": 0,
            }
        )

    r_upd = sess.post(
        f"{QUANTALYS_BASE_URL}/Portefeuille/UpdateProduitMontantAndPoids",
        json={"idPort": id_port, "listProduits": list_produits_weights},
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": QUANTALYS_STELLIUM_URL,
        },
        timeout=timeout,
    )
    r_upd.raise_for_status()

    sess.get(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/RemoveFromCache",
        params={"portfolioId": id_port},
        headers=ajax_headers,
        timeout=30,
    )

    _notify(6, total_steps, "Téléchargement de l'historique des performances (CSV)...")
    sess.get(
        f"{QUANTALYS_BASE_URL}/Portefeuille/Synthese/{id_port}",
        headers={"Referer": QUANTALYS_STELLIUM_URL},
        timeout=timeout,
    )
    dt_visu = datetime.now().strftime("%m/%d/%Y 00:00:00")
    r_exp = sess.get(
        f"{QUANTALYS_BASE_URL}/Portefeuille/ExportPerfs",
        params={
            "Areas": "Portefeuille",
            "ID_Port": id_port,
            "cTypeFinancialItem": "PORTEFEUILLE",
            "dtVisualisation": dt_visu,
            "currency": "EUR",
        },
        headers={"Referer": f"{QUANTALYS_BASE_URL}/Portefeuille/Synthese/{id_port}"},
        timeout=max(timeout, 90),
    )
    r_exp.raise_for_status()

    raw_csv_bytes = r_exp.content
    csv_text = raw_csv_bytes.decode("utf-8-sig", errors="replace")
    if not csv_text.startswith("Code ISIN;"):
        raise RuntimeError(
            f"Le contenu téléchargé depuis Quantalys n'est pas un export CSV valide : {csv_text[:200]}"
        )

    csv_text, alias_rows_added = _append_alias_isin_rows_to_csv(csv_text, resolution["alias_mappings"])

    target_dir = Path(save_dir) if save_dir is not None else Path(REAL_DATA_FONDS_MODELES_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(list_id or "").strip()).strip("_") or "liste"
    csv_path = target_dir / f"{slug}.csv"
    meta_path = target_dir / f"{slug}.meta.json"

    encoded_bytes = csv_text.encode("latin-1", errors="replace")
    csv_path.write_bytes(encoded_bytes)

    lines = csv_text.splitlines()
    all_dates: list[datetime] = []
    for line in lines[1:]:
        parts = line.split(";")
        if len(parts) >= 4:
            isin_col = parts[0].strip().upper()
            if isin_col in ("", "PORTEFEUILLE", "AA"):
                continue
            try:
                all_dates.append(datetime.strptime(parts[3].strip(), "%d/%m/%Y"))
            except ValueError:
                pass

    min_date_str = min(all_dates).strftime("%d/%m/%Y") if all_dates else None
    max_date_str = max(all_dates).strftime("%d/%m/%Y") if all_dates else None

    result = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "list_id": str(list_id or slug),
        "list_name": str(list_name or "").strip(),
        "allocation_id": id_port,
        "allocation_name": clean_alloc_name,
        "csv_path": str(csv_path),
        "file_path": str(csv_path),
        "meta_path": str(meta_path),
        "size_bytes": len(encoded_bytes),
        "line_count": len(lines),
        "unique_products_count": n_added,
        "resolved_funds": resolution["resolved_funds"],
        "unresolved_funds": resolution["unresolved_funds"],
        "alias_mappings": resolution["alias_mappings"],
        "alias_rows_added": alias_rows_added,
        "min_date": min_date_str,
        "max_date": max_date_str,
    }
    meta_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _normalize_fund_label(text: str) -> str:
    """Normalise un libellé de fonds (sans accents, minuscules, espaces condensés)."""
    cleaned = html_lib.unescape(str(text or "")).strip()
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_str = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_str).strip().lower()


def _parse_fr_float(raw: str) -> float:
    """Convertit un nombre formaté FR (espaces insécables, virgule) en float."""
    cleaned = (
        html_lib.unescape(str(raw or ""))
        .replace("\u202f", "")
        .replace("\xa0", "")
        .replace(" ", "")
        .replace("%", "")
        .replace("€", "")
        .strip()
        .replace(",", ".")
    )
    if not cleaned:
        return 0.0
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _strip_html_tags(raw: str) -> str:
    """Supprime les balises HTML d'un fragment et nettoie les espaces."""
    text = re.sub(r"<[^>]+>", " ", str(raw or ""))
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _extract_attr(tag_html: str, attr_name: str, default: str = "") -> str:
    """Extrait la valeur d'un attribut HTML dans une balise."""
    m = re.search(rf'{re.escape(attr_name)}\s*=\s*"([^"]*)"', tag_html, re.I)
    if not m:
        m = re.search(rf"{re.escape(attr_name)}\s*=\s*'([^']*)'", tag_html, re.I)
    return html_lib.unescape(m.group(1)) if m else default


def _parse_projection_header_html(html_text: str) -> dict:
    """Extrait les métadonnées d'en-tête depuis `/Stellium/Projection/GetProjectionHeader`."""
    def _input_val(field_id: str) -> str:
        m = re.search(rf'<input[^>]*\bid\s*=\s*"{re.escape(field_id)}"[^>]*>', html_text, re.I)
        return _extract_attr(m.group(0), "value") if m else ""

    return {
        "contrat_name": _input_val("ContratName").strip(),
        "contract_number": _input_val("ContractNumber").strip(),
        "contract_valuation": _parse_fr_float(_input_val("ContractValuation")),
    }


def _parse_projection_composition_html(html_text: str) -> list[dict]:
    """
    Parse les lignes `<tr class="... js-ventilation-item">` retournées par
    `POST /Stellium/Projection/GetComposition`.
    """
    items: list[dict] = []
    pattern = re.compile(r'(<tr\b[^>]*\bjs-ventilation-item\b[^>]*>)(.*?)</tr>', re.S | re.I)
    for m in pattern.finditer(html_text):
        open_tag, inner = m.group(1), m.group(2)
        pid_str = _extract_attr(open_tag, "data-produit-id")
        if not pid_str.isdigit():
            continue
        id_produit = int(pid_str)
        type_produit = _extract_attr(open_tag, "data-produit-type").strip()
        classe_produit = _extract_attr(open_tag, "data-produit-classe").strip()
        compo_str = _extract_attr(open_tag, "data-compo-id")
        compo_id = int(compo_str) if compo_str.isdigit() else 0
        fonds_ferme = _extract_attr(open_tag, "data-produit-ferme").strip().lower() == "true"

        tds = re.findall(r"<td\b[^>]*>(.*?)</td>", inner, re.S | re.I)
        nom = ""
        m_nom = re.search(r'<a[^>]*href="/Produit/\d+"[^>]*>(.*?)</a>', inner, re.S | re.I)
        if m_nom:
            nom = _strip_html_tags(m_nom.group(1))
        elif len(tds) >= 3:
            nom = _strip_html_tags(tds[2])

        isin = _strip_html_tags(tds[3]) if len(tds) >= 4 else ""
        sri = _strip_html_tags(tds[4]) if len(tds) >= 5 else ""
        categorie = _strip_html_tags(tds[5]) if len(tds) >= 6 else ""

        m_poids = re.search(
            r'<input[^>]*\bjs-ventilation-item-poids-actual\b[^>]*>',
            inner,
            re.S | re.I,
        )
        poids_actuel = (
            _parse_fr_float(_extract_attr(m_poids.group(0), "value"))
            if m_poids
            else _parse_fr_float(_extract_attr(open_tag, "data-produit-poids"))
        )

        m_amt = re.search(
            r'<input[^>]*\bjs-ventilation-item-amount-actual\b[^>]*>',
            inner,
            re.S | re.I,
        )
        montant_actuel = (
            _parse_fr_float(_extract_attr(m_amt.group(0), "value"))
            if m_amt
            else _parse_fr_float(_extract_attr(open_tag, "data-produit-montant"))
        )

        items.append(
            {
                "id_produit": id_produit,
                "type_produit": type_produit,
                "classe_produit": classe_produit,
                "compo_id": compo_id,
                "fonds_ferme": fonds_ferme,
                "nom": nom,
                "isin": isin.strip().upper(),
                "sri": sri,
                "categorie": categorie,
                "poids_actuel": poids_actuel,
                "montant_actuel": montant_actuel,
            }
        )
    return items


def _quantalys_import_contract(
    sess: requests.Session,
    numero_contrat: str,
    timeout: int = 90,
) -> dict:
    """
    Remonte un contrat Proxeema sur Optimiz-Portfolio via `/Stellium/ContratImport/Import`
    et retourne `{id_port_origin, id_contrat, nom_contrat, numero_contrat_utilise}`.
    """
    raw_num = str(numero_contrat or "").strip()
    if not raw_num:
        raise ValueError("Le numéro de contrat Proxeema est requis pour l'import Quantalys.")

    candidates = [raw_num]
    if " " in raw_num:
        candidates.append(raw_num.replace(" ", ""))

    last_error = ""
    for cand in dict.fromkeys(candidates):
        r_form = sess.get(f"{QUANTALYS_BASE_URL}/Stellium/ContratImport", timeout=timeout)
        r_form.raise_for_status()
        m_tok = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', r_form.text)
        if not m_tok:
            raise RuntimeError("Jeton CSRF introuvable sur la page d'import contrat Optimiz-Portfolio.")

        r_imp = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/ContratImport/Import",
            data={"__RequestVerificationToken": m_tok.group(1), "NumeroContrat": cand},
            timeout=timeout,
            allow_redirects=True,
        )
        r_imp.raise_for_status()

        m_port = re.search(r"/Portefeuille/Synthese/(\d+)", r_imp.url, re.I)
        if m_port:
            id_port_origin = int(m_port.group(1))
            m_contrat = re.search(r'<input[^>]*\bid="ID_Contrat"[^>]*>', r_imp.text, re.I)
            id_contrat = int(_extract_attr(m_contrat.group(0), "value") or 0) if m_contrat else 0
            m_nom = re.search(r'class="nomContrat"[^>]*>(.*?)</', r_imp.text, re.S | re.I)
            nom_contrat = _strip_html_tags(m_nom.group(1)) if m_nom else ""
            return {
                "id_port_origin": id_port_origin,
                "id_contrat": id_contrat,
                "nom_contrat": nom_contrat,
                "numero_contrat_utilise": cand,
            }

        m_alert = re.search(
            r'class="[^"]*alert-danger[^"]*"[^>]*>(.*?)</div>',
            r_imp.text,
            re.S | re.I,
        )
        last_error = _strip_html_tags(m_alert.group(1)) if m_alert else f"Redirection inattendue vers {r_imp.url}"

    raise RuntimeError(
        f"Impossible d'importer le contrat '{raw_num}' sur Quantalys Optimiz-Portfolio : {last_error}"
    )


def _quantalys_open_projection(
    sess: requests.Session,
    id_port_origin: int,
    timeout: int = 90,
    nature_operation: str = "VersementComplementaire",
) -> dict:
    """
    Ouvre un portefeuille de projection à partir de `id_port_origin` et lit son en-tête
    et sa composition initiale.
    """
    r_proj = sess.get(
        f"{QUANTALYS_BASE_URL}/Stellium/Allocation/Projection",
        params={"ID_Port": int(id_port_origin)},
        headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"{QUANTALYS_BASE_URL}/Portefeuille/Synthese/{id_port_origin}"},
        timeout=timeout,
    )
    r_proj.raise_for_status()
    proj_json = r_proj.json() or {}
    redir = str(proj_json.get("redirectUrl") or proj_json.get("RedirectUrl") or "")
    m_id = re.search(r"Id_Port=(\d+)", redir, re.I)
    if not m_id:
        raise RuntimeError(f"Réponse inattendue de /Stellium/Allocation/Projection : {r_proj.text[:300]}")
    id_port = int(m_id.group(1))

    proj_referer = urljoin(QUANTALYS_BASE_URL, redir)
    r_hdr = sess.get(
        f"{QUANTALYS_BASE_URL}/Stellium/Projection/GetProjectionHeader",
        params={"Id_Port": id_port, "Id_PortOrigin": int(id_port_origin)},
        headers={"X-Requested-With": "XMLHttpRequest", "Referer": proj_referer},
        timeout=timeout,
    )
    r_hdr.raise_for_status()
    header_info = _parse_projection_header_html(r_hdr.text)

    r_comp = sess.post(
        f"{QUANTALYS_BASE_URL}/Stellium/Projection/GetComposition",
        json={
            "Id_Port": id_port,
            "Id_PortOrigin": int(id_port_origin),
            "ProjectionIdentity": {
                "ContractValuation": 0,
                "OperationAmount": 0,
                "TotalDinvest": 0,
                "TotalInvest": 0,
                "TotalSituationCible": 0,
                "NatureOperation": nature_operation,
                "Fees": 0,
            },
        },
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": proj_referer,
        },
        timeout=timeout,
    )
    r_comp.raise_for_status()
    lignes = _parse_projection_composition_html(r_comp.text)

    return {
        "id_port": id_port,
        "id_port_origin": int(id_port_origin),
        "proj_referer": proj_referer,
        "header": header_info,
        "lignes": lignes,
    }


def _quantalys_delete_projected_portefeuille(
    sess: requests.Session,
    id_port: int,
    timeout: int = 30,
) -> None:
    """Supprime un portefeuille projeté temporaire sur Optimiz-Portfolio."""
    try:
        sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Projection/DeleteProjectedPortefeuille",
            data={"Id_Port": int(id_port)},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": QUANTALYS_STELLIUM_URL},
            timeout=timeout,
        )
    except Exception:
        pass


def search_quantalys_funds(
    username: str,
    password: str,
    query: str,
    id_contrat: int | None = None,
    limit: int = 25,
    open_to_buy_only: bool = True,
    timeout: int = 45,
) -> list[dict]:
    """
    Recherche des supports dans Quantalys Optimiz-Portfolio (optionnellement filtrés
    sur le bassin d'un contrat via `id_contrat`).
    """
    clean_query = str(query or "").strip()
    if not clean_query:
        return []
    sess = authenticate_quantalys(username, password, timeout=timeout)
    rows = _query_quantalys_recherche_data(
        sess,
        clean_query,
        timeout=timeout,
        id_contrat=id_contrat,
        length=limit,
        open_to_buy_only=open_to_buy_only,
    )
    results: list[dict] = []
    for row in rows:
        pid = row.get("ID_Produit")
        if pid is None:
            continue
        results.append(
            {
                "id_produit": int(pid),
                "isin": str(row.get("sCodeISIN") or "").strip().upper(),
                "nom": str(row.get("sNom") or "").strip(),
                "categorie": str(row.get("sNomCategorie") or "").strip(),
                "sri": str(row.get("nSRRI") or "").strip(),
                "c_type": int(row.get("cTypeFinancialItem") or 1),
                "c_classe": int(row.get("cClasseFinancialItem") or 0),
            }
        )
    return results


def import_quantalys_contract_allocation(
    username: str,
    password: str,
    numero_contrat: str,
    timeout: int = 90,
) -> dict:
    """
    Remonte un contrat Proxeema dans Optimiz-Portfolio, lit son allocation détaillée et son
    identifiant bassin (`id_contrat`), puis supprime la projection temporaire ouverte.
    """
    sess = authenticate_quantalys(username, password, timeout=timeout)
    imported = _quantalys_import_contract(sess, numero_contrat, timeout=timeout)
    id_port_tmp = 0
    try:
        proj = _quantalys_open_projection(sess, imported["id_port_origin"], timeout=timeout)
        id_port_tmp = proj["id_port"]
        return {
            "id_port_origin": imported["id_port_origin"],
            "id_contrat": imported["id_contrat"],
            "contrat_name": proj["header"]["contrat_name"] or imported["nom_contrat"],
            "contract_number": proj["header"]["contract_number"] or imported["numero_contrat_utilise"],
            "contract_valuation": proj["header"]["contract_valuation"],
            "lignes": proj["lignes"],
        }
    finally:
        if id_port_tmp > 0:
            _quantalys_delete_projected_portefeuille(sess, id_port_tmp)


def _query_quantalys_contract_funds_status(
    sess: requests.Session,
    isins: list[str],
    id_contrat: int,
    timeout: int = 45,
) -> dict[str, str]:
    """
    Vérifie sur Quantalys Optimiz-Portfolio le statut de commercialisation d'une liste d'ISIN
    pour un contrat donné (`id_contrat`) :
    - `"ouvert"` : disponible sur le contrat et ouvert à l'achat / l'arbitrage ;
    - `"ferme"` : présent sur le contrat mais fermé à la commercialisation / souscription ;
    - `"indisponible"` : absent du référentiel éligible de ce contrat.
    """
    clean_isins: list[str] = []
    seen_i: set[str] = set()
    for raw in isins:
        code = str(raw or "").strip().upper()
        if code and code not in seen_i:
            seen_i.add(code)
            clean_isins.append(code)

    if not clean_isins or int(id_contrat or 0) <= 0:
        return {}

    cols = ["ID_Produit", "sNom", "sCodeISIN", "bFerme"]
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": QUANTALYS_STELLIUM_URL,
    }

    def _run_batch(batch: list[str], extra_params: dict[str, str]) -> list[dict]:
        search_txt = "\n".join(batch)
        payload: dict[str, str] = {
            "draw": "1",
            "start": "0",
            "length": str(max(200, len(batch) * 2)),
            "order[0][column]": "1",
            "order[0][dir]": "asc",
            "Values.isTypeProduitV2": "true",
            "Values.sNomOrISIN": search_txt,
            "sNomOrISIN": search_txt,
            "Values.isForProposition": "false",
            "Values.lstContrats[0]": str(int(id_contrat)),
        }
        payload.update(extra_params)
        for idx, col in enumerate(cols):
            payload[f"columns[{idx}][name]"] = col
        resp = sess.post(
            f"{QUANTALYS_BASE_URL}/Recherche/Data",
            data=payload,
            headers=headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        return (resp.json() or {}).get("data") or []

    statuses: dict[str, str] = {code: "indisponible" for code in clean_isins}
    chunk_size = 80
    for start in range(0, len(clean_isins), chunk_size):
        chunk = clean_isins[start : start + chunk_size]
        rows_open = _run_batch(
            chunk,
            {"Values.bOuvertAchat": "false", "Values.bExcludeClosedShares": "true"},
        )
        rows_all = _run_batch(chunk, {"Values.bOuvertAchat": "true"})

        open_set = {
            str(r.get("sCodeISIN") or "").strip().upper()
            for r in rows_open
            if str(r.get("sCodeISIN") or "").strip() and r.get("bFerme") is not True
        }
        all_set = {
            str(r.get("sCodeISIN") or "").strip().upper()
            for r in rows_all
            if str(r.get("sCodeISIN") or "").strip()
        }

        for code in chunk:
            if code in open_set:
                statuses[code] = "ouvert"
            elif code in all_set:
                statuses[code] = "ferme"
            else:
                statuses[code] = "indisponible"

    return statuses


def check_quantalys_funds_contract_eligibility(
    username: str,
    password: str,
    funds: list[dict],
    contracts: list[dict],
    existing_data: dict | None = None,
    force_resolve_contracts: bool = False,
    progress_callback=None,
    timeout: int = 60,
) -> dict:
    """
    Interroge Quantalys Optimiz-Portfolio pour vérifier sur chaque contrat la disponibilité
    et le statut ouvert/fermé des supports des allocations types.
    """
    def _notify(step: int, total: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total, message)

    clean_funds: list[dict[str, str]] = []
    seen_isins: set[str] = set()
    for f in (funds or []):
        isin = str(f.get("isin") or f.get("Code ISIN") or "").strip().upper()
        nom = str(f.get("nom") or f.get("Nom") or "").strip()
        if not isin or isin in seen_isins:
            continue
        seen_isins.add(isin)
        clean_funds.append({"isin": isin, "nom": nom or isin})

    clean_contracts: list[dict] = []
    seen_ctrs: set[str] = set()
    for c in (contracts or []):
        lbl = str(c.get("contrat_label") or c.get("Contrat") or "").strip()
        if not lbl or lbl in seen_ctrs:
            continue
        seen_ctrs.add(lbl)
        clean_contracts.append(
            {
                "contrat_label": lbl,
                "partenaire": str(c.get("partenaire") or c.get("Partenaire") or "").strip(),
                "enveloppe": str(c.get("enveloppe") or c.get("Enveloppe") or "").strip(),
                "sample_contract_ref": str(c.get("sample_contract_ref") or "").strip(),
                "id_contrat": c.get("id_contrat"),
            }
        )

    if not clean_contracts:
        raise ValueError("Aucun contrat distinct fourni pour vérifier l'éligibilité.")
    if not clean_funds:
        raise ValueError("Aucun support avec code ISIN à vérifier.")

    existing = existing_data if isinstance(existing_data, dict) else {}
    existing_contrats = existing.get("contrats") if isinstance(existing.get("contrats"), dict) else {}
    existing_fonds = existing.get("fonds") if isinstance(existing.get("fonds"), dict) else {}

    total_steps = 1 + len(clean_contracts) * 2
    _notify(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio...")
    sess = authenticate_quantalys(username, password, timeout=timeout)

    contrats_out: dict[str, dict] = {}
    for c_label, c_meta in existing_contrats.items():
        if isinstance(c_meta, dict):
            contrats_out[str(c_label)] = dict(c_meta)

    now_iso = datetime.now().isoformat(timespec="seconds")
    step_idx = 1

    # 1. Résolution des id_contrat Quantalys
    resolved_contracts: list[dict] = []
    for c in clean_contracts:
        c_label = c["contrat_label"]
        cached = contrats_out.get(c_label) or {}
        cached_idc = cached.get("id_contrat") or c.get("id_contrat")
        try:
            idc_int = int(cached_idc or 0)
        except (TypeError, ValueError):
            idc_int = 0

        step_idx += 1
        if idc_int > 0 and not force_resolve_contracts:
            _notify(step_idx, total_steps, f"Contrat « {c_label} » (ID Quantalys en cache : {idc_int})...")
            contrats_out[c_label] = {
                "id_contrat": idc_int,
                "nom_contrat_quantalys": str(cached.get("nom_contrat_quantalys") or c_label),
                "partenaire": c["partenaire"] or str(cached.get("partenaire") or ""),
                "enveloppe": c["enveloppe"] or str(cached.get("enveloppe") or ""),
                "sample_contract_ref": c["sample_contract_ref"] or str(cached.get("sample_contract_ref") or ""),
            }
            resolved_contracts.append({"contrat_label": c_label, "id_contrat": idc_int})
            continue

        sample_ref = c["sample_contract_ref"]
        if not sample_ref:
            raise ValueError(
                f"Impossible de résoudre l'ID Quantalys du contrat « {c_label} » sans numéro de contrat exemple."
            )
        _notify(step_idx, total_steps, f"Résolution du bassin Quantalys pour « {c_label} » ({sample_ref})...")
        imported = _quantalys_import_contract(sess, sample_ref, timeout=timeout)
        idc_int = int(imported.get("id_contrat") or 0)
        if idc_int <= 0:
            raise RuntimeError(f"Identifiant Quantalys introuvable pour le contrat « {c_label} » ({sample_ref}).")
        contrats_out[c_label] = {
            "id_contrat": idc_int,
            "nom_contrat_quantalys": str(imported.get("nom_contrat") or c_label),
            "partenaire": c["partenaire"],
            "enveloppe": c["enveloppe"],
            "sample_contract_ref": sample_ref,
        }
        resolved_contracts.append({"contrat_label": c_label, "id_contrat": idc_int})

    # 2. Contrôle des ISIN contrat par contrat
    fonds_out: dict[str, dict] = {}
    for k_isin, k_meta in existing_fonds.items():
        if isinstance(k_meta, dict):
            fonds_out[str(k_isin).strip().upper()] = {
                "nom": str(k_meta.get("nom") or k_isin),
                "statuts": dict(k_meta.get("statuts") or {}),
                "checked_at": str(k_meta.get("checked_at") or ""),
            }

    target_isins = [f["isin"] for f in clean_funds]
    for f in clean_funds:
        cur = fonds_out.get(f["isin"], {"nom": f["nom"], "statuts": {}, "checked_at": now_iso})
        cur["nom"] = f["nom"] or cur.get("nom") or f["isin"]
        cur["checked_at"] = now_iso
        fonds_out[f["isin"]] = cur

    for rc in resolved_contracts:
        c_label = rc["contrat_label"]
        idc_int = rc["id_contrat"]
        step_idx += 1
        _notify(
            step_idx,
            total_steps,
            f"Vérification de {len(target_isins)} support(s) sur « {c_label} » (ID {idc_int})...",
        )
        statuses_map = _query_quantalys_contract_funds_status(
            sess,
            target_isins,
            id_contrat=idc_int,
            timeout=timeout,
        )
        for isin, st_val in statuses_map.items():
            fonds_out[isin]["statuts"][c_label] = st_val

    anomalies: list[dict[str, str]] = []
    for f in clean_funds:
        isin = f["isin"]
        st_dict = fonds_out[isin].get("statuts") or {}
        for rc in resolved_contracts:
            c_label = rc["contrat_label"]
            st_val = st_dict.get(c_label)
            if st_val in ("ferme", "indisponible"):
                anomalies.append(
                    {
                        "isin": isin,
                        "nom": fonds_out[isin].get("nom") or isin,
                        "contrat": c_label,
                        "statut": st_val,
                    }
                )

    return {
        "updated_at": now_iso,
        "source": "Quantalys Optimiz-Portfolio",
        "contrats": contrats_out,
        "fonds": fonds_out,
        "summary": {
            "nb_contrats": len(resolved_contracts),
            "nb_fonds": len(clean_funds),
            "anomalies": anomalies,
        },
    }


def _match_requested_fund_in_rows(fund_req: dict, rows: list[dict]) -> dict | None:
    """
    Apparie un support demandé (`{isin, nom, type}`) avec les lignes actuelles
    de la composition Optimiz-Portfolio (ISIN exact, nom normalisé, ou fonds euro).
    """
    req_isin = str(fund_req.get("isin") or "").strip().upper()
    req_nom = str(fund_req.get("nom") or "").strip()
    req_type = str(fund_req.get("type") or "").strip()
    req_nom_norm = _normalize_fund_label(req_nom)

    if req_isin:
        for row in rows:
            if str(row.get("isin") or "").strip().upper() == req_isin:
                return row

    if req_nom_norm:
        for row in rows:
            if _normalize_fund_label(row.get("nom")) == req_nom_norm:
                return row

    is_euro = (
        "euro" in _normalize_fund_label(req_type)
        or "fonds euro" in req_nom_norm
        or "actif general" in req_nom_norm
        or req_isin in {"VIE00000CESR", "SUR000004095", "EFLEX0000001", "EURO0000FEFF"}
    )
    if is_euro:
        euro_rows = [r for r in rows if str(r.get("type_produit") or "").upper() == "FONDS_EURO"]
        if len(euro_rows) == 1:
            return euro_rows[0]
        if len(euro_rows) > 1 and req_nom_norm:
            req_tokens = set(re.findall(r"[a-z0-9]+", req_nom_norm)) - {"fonds", "euro", "support", "en"}
            best_row = None
            best_score = -1
            for er in euro_rows:
                er_tokens = set(re.findall(r"[a-z0-9]+", _normalize_fund_label(er.get("nom"))))
                score = len(req_tokens & er_tokens)
                if score > best_score:
                    best_score = score
                    best_row = er
            if best_row is not None:
                return best_row
    return None


def _resolve_eligible_fund_for_contract(
    sess: requests.Session,
    fund_req: dict,
    id_contrat: int,
    timeout: int = 45,
) -> dict:
    """
    Résout un support absent du contrat dans le référentiel Quantalys du contrat (`id_contrat`),
    ou lève une `ValueError` explicite s'il n'est pas éligible.
    """
    req_isin = str(fund_req.get("isin") or "").strip().upper()
    req_nom = str(fund_req.get("nom") or "").strip()

    candidates: list[dict] = []
    if req_isin:
        candidates = _query_quantalys_recherche_data(
            sess,
            req_isin,
            timeout=timeout,
            id_contrat=id_contrat if id_contrat > 0 else None,
            length=50,
            open_to_buy_only=True,
        )
        for cand in candidates:
            if str(cand.get("sCodeISIN") or "").strip().upper() == req_isin and cand.get("ID_Produit"):
                return cand

    if req_nom:
        req_nom_norm = _normalize_fund_label(req_nom)
        candidates = _query_quantalys_recherche_data(
            sess,
            req_nom,
            timeout=timeout,
            id_contrat=id_contrat if id_contrat > 0 else None,
            length=50,
            open_to_buy_only=True,
        )
        for cand in candidates:
            if _normalize_fund_label(cand.get("sNom")) == req_nom_norm and cand.get("ID_Produit"):
                return cand
        for cand in candidates:
            if req_nom_norm in _normalize_fund_label(cand.get("sNom")) and cand.get("ID_Produit"):
                return cand

    # Vérifier si le fonds existe hors bassin du contrat pour fournir un message précis
    in_global_universe = False
    if req_isin and id_contrat > 0:
        global_cands = _query_quantalys_recherche_data(
            sess,
            req_isin,
            timeout=timeout,
            id_contrat=None,
            length=20,
            open_to_buy_only=False,
        )
        in_global_universe = any(
            str(c.get("sCodeISIN") or "").strip().upper() == req_isin for c in global_cands
        )

    label = f"{req_nom} ({req_isin})".strip()
    if in_global_universe:
        raise ValueError(
            f"Le support '{label}' existe dans Quantalys mais n'est pas éligible ou ouvert à "
            "l'investissement sur ce contrat dans Optimiz-Portfolio."
        )
    raise ValueError(
        f"Le support '{label}' est introuvable ou fermé à l'achat pour ce contrat dans Optimiz-Portfolio."
    )


def project_versement_complementaire_annexe(
    username: str,
    password: str,
    numero_contrat: str,
    titulaire: str,
    montant_brut: float,
    taux_frais: float,
    repartition_fonds: list[dict],
    cotitulaire: str = "",
    cleanup_projection: bool = True,
    progress_callback=None,
    timeout: int = 90,
) -> dict:
    """
    Automatise le workflow complet d'un versement complémentaire sur Quantalys Optimiz-Portfolio :
    1. Authentification CAS Prodemial / Quantalys.
    2. Remontée de l'allocation du contrat via `/Stellium/ContratImport/Import`.
    3. Ouverture de la projection (`VersementComplementaire`).
    4. Appariement des supports cibles et ajout des nouveaux supports éligibles.
    5. Enregistrement des montants, droits d'entrée et poids cibles, puis validation d'éligibilité.
    6. Génération et téléchargement du PDF « Annexe à la fiche conseil ».
    """
    def _notify(step: int, total_steps: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total_steps, message)

    clean_titulaire = str(titulaire or "").strip()
    if not clean_titulaire:
        raise ValueError("Le nom du titulaire est obligatoire pour l'annexe à la fiche conseil.")

    gross = round(float(montant_brut), 2)
    fee_rate = round(float(taux_frais), 4)
    if gross <= 0:
        raise ValueError("Le montant brut du versement doit être strictement positif.")
    if fee_rate < 0 or fee_rate >= 100:
        raise ValueError("Le taux de frais d'entrée doit être compris entre 0 et 100 %.")

    active_alloc = [
        {
            "isin": str(f.get("isin") or "").strip().upper(),
            "nom": str(f.get("nom") or "").strip(),
            "type": str(f.get("type") or "").strip(),
            "pourcentage": float(f.get("pourcentage") or 0.0),
        }
        for f in (repartition_fonds or [])
        if float(f.get("pourcentage") or 0.0) > 0
    ]
    if not active_alloc:
        raise ValueError("Aucun support avec un pourcentage supérieur à 0 % n'a été renseigné.")

    total_pct = sum(f["pourcentage"] for f in active_alloc)
    if abs(total_pct - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de versement doit être égale à 100 % (actuellement {total_pct:.2f} %)."
        )

    # Normalisation exacte des poids d'investissement pour éviter tout écart d'arrondi
    raw_weights = [f["pourcentage"] / total_pct for f in active_alloc]
    rounded_weights = [round(w, 6) for w in raw_weights]
    diff_w = round(1.0 - sum(rounded_weights), 6)
    if diff_w != 0.0:
        max_idx = max(range(len(rounded_weights)), key=lambda i: rounded_weights[i])
        rounded_weights[max_idx] = round(rounded_weights[max_idx] + diff_w, 6)
    for f, w in zip(active_alloc, rounded_weights):
        f["weight_invest"] = w

    total_steps = 6
    _notify(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio...")
    sess = authenticate_quantalys(username, password, timeout=timeout)

    _notify(2, total_steps, f"Remontée du contrat {numero_contrat} depuis Proxeema...")
    imported = _quantalys_import_contract(sess, numero_contrat, timeout=timeout)
    id_port_origin = imported["id_port_origin"]
    id_contrat = imported["id_contrat"]

    id_port = 0
    try:
        _notify(3, total_steps, "Ouverture de la projection d'opération sur Optimiz-Portfolio...")
        proj = _quantalys_open_projection(sess, id_port_origin, timeout=timeout)
        id_port = proj["id_port"]
        proj_referer = proj["proj_referer"]
        header_info = proj["header"]
        compo_rows = proj["lignes"]
        contrat_name = header_info["contrat_name"] or imported["nom_contrat"]
        contract_number = header_info["contract_number"] or imported["numero_contrat_utilise"]
        contract_valuation = header_info["contract_valuation"] or round(
            sum(r["montant_actuel"] for r in compo_rows), 2
        )

        _notify(4, total_steps, "Appariement et ajout des supports cibles du versement...")
        to_add_products: list[dict] = []
        pending_requests: list[dict] = []
        matched_weights_by_pid: dict[int, float] = {}

        for fund_req in active_alloc:
            matched_row = _match_requested_fund_in_rows(fund_req, compo_rows)
            if matched_row is not None:
                if matched_row.get("fonds_ferme"):
                    raise ValueError(
                        f"Le support '{matched_row['nom']}' ({matched_row['isin']}) est indiqué comme "
                        "fermé sur ce contrat dans Optimiz-Portfolio."
                    )
                pid = matched_row["id_produit"]
                matched_weights_by_pid[pid] = round(
                    matched_weights_by_pid.get(pid, 0.0) + fund_req["weight_invest"],
                    6,
                )
            else:
                q_cand = _resolve_eligible_fund_for_contract(sess, fund_req, id_contrat, timeout=timeout)
                pid = int(q_cand["ID_Produit"])
                existing_added = any(p["ID_Produit"] == pid for p in to_add_products)
                if not existing_added:
                    to_add_products.append(
                        {
                            "ID_Produit": pid,
                            "cTypeFinancialItem": int(q_cand.get("cTypeFinancialItem") or 1),
                            "cClasseFinancialItem": int(q_cand.get("cClasseFinancialItem") or 0),
                            "nModeCalcul": 0,
                        }
                    )
                pending_requests.append({**fund_req, "resolved_id_produit": pid})

        if to_add_products:
            r_add = sess.post(
                f"{QUANTALYS_BASE_URL}/Portefeuille/AddProduits",
                json={"id": id_port, "lstProduits": to_add_products},
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/json; charset=UTF-8",
                    "Referer": proj_referer,
                },
                timeout=timeout,
            )
            r_add.raise_for_status()

            r_comp2 = sess.post(
                f"{QUANTALYS_BASE_URL}/Stellium/Projection/GetComposition",
                json={
                    "Id_Port": id_port,
                    "Id_PortOrigin": id_port_origin,
                    "ProjectionIdentity": {
                        "ContractValuation": contract_valuation,
                        "OperationAmount": 0,
                        "TotalDinvest": 0,
                        "TotalInvest": 0,
                        "TotalSituationCible": 0,
                        "NatureOperation": "VersementComplementaire",
                        "Fees": 0,
                    },
                },
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/json; charset=UTF-8",
                    "Referer": proj_referer,
                },
                timeout=timeout,
            )
            r_comp2.raise_for_status()
            compo_rows = _parse_projection_composition_html(r_comp2.text)

            for req in pending_requests:
                pid = req["resolved_id_produit"]
                row = next((r for r in compo_rows if r["id_produit"] == pid), None)
                if row is None:
                    raise RuntimeError(
                        f"Le support '{req['nom']}' ({req['isin']}) a été ajouté mais n'apparaît pas "
                        "dans la composition projetée."
                    )
                if row.get("fonds_ferme"):
                    raise ValueError(
                        f"Le support '{row['nom']}' ({row['isin']}) est fermé sur ce contrat dans Optimiz-Portfolio."
                    )
                matched_weights_by_pid[pid] = round(
                    matched_weights_by_pid.get(pid, 0.0) + req["weight_invest"],
                    6,
                )

        if not compo_rows:
            raise RuntimeError("Aucune ligne de portefeuille disponible après l'ouverture de la projection.")

        _notify(5, total_steps, "Calcul et sauvegarde de la projection sur Optimiz-Portfolio...")
        amount_net = round(gross * (1.0 - fee_rate / 100.0), 2)
        fee_amount = round(gross - amount_net, 2)
        total_actual = round(sum(r["montant_actuel"] for r in compo_rows), 2)
        if total_actual <= 0:
            total_actual = contract_valuation
        total_cible = round(total_actual + amount_net, 2)

        # Préparer les montants investis et cibles par ligne
        calc_rows: list[dict] = []
        raw_amt_invs: list[float] = []
        for row in compo_rows:
            w_inv = matched_weights_by_pid.get(row["id_produit"], 0.0)
            amt_inv = round(w_inv * amount_net, 2)
            raw_amt_invs.append(amt_inv)
            calc_rows.append({**row, "w_inv": w_inv, "amt_inv": amt_inv})

        # Réconcilier le centime d'arrondi sur montant investi afin que sum(amt_inv) == amount_net
        diff_inv = round(amount_net - sum(r["amt_inv"] for r in calc_rows), 2)
        if diff_inv != 0.0:
            invested_indices = [i for i, r in enumerate(calc_rows) if r["w_inv"] > 0]
            if invested_indices:
                idx_max_inv = max(invested_indices, key=lambda i: calc_rows[i]["w_inv"])
                calc_rows[idx_max_inv]["amt_inv"] = round(calc_rows[idx_max_inv]["amt_inv"] + diff_inv, 2)

        for r in calc_rows:
            r["amt_cible"] = round(r["montant_actuel"] + r["amt_inv"], 2)
            r["w_cible"] = round(r["amt_cible"] / total_cible, 6) if total_cible > 0 else 0.0

        # Ajuster le poids cible résiduel sur la plus grosse ligne pour garantir sum(nPoids) == 1.0
        diff_wc = round(1.0 - sum(r["w_cible"] for r in calc_rows), 6)
        if diff_wc != 0.0 and calc_rows:
            idx_max_cible = max(range(len(calc_rows)), key=lambda i: calc_rows[i]["amt_cible"])
            calc_rows[idx_max_cible]["w_cible"] = round(calc_rows[idx_max_cible]["w_cible"] + diff_wc, 6)

        json_headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": proj_referer,
        }

        r_id = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Projection/SaveProjectionIdentity",
            json={
                "PortId": id_port,
                "ContratName": contrat_name,
                "ContractNumber": contract_number,
                "NatureOperation": "VersementComplementaire",
                "ContractValuation": total_actual,
                "OperationAmount": gross,
                "AmountNet": amount_net,
                "Fees": fee_rate,
            },
            headers=json_headers,
            timeout=timeout,
        )
        r_id.raise_for_status()

        list_produits = [
            {
                "cProduit": {
                    "cProduitIdentifier": {
                        "ID_Produit": r["id_produit"],
                        "cTypeFinancialItem": r["type_produit"],
                        "cClasseFinancialItem": r["classe_produit"],
                    },
                    "sNom": "",
                    "sCodeISIN": "",
                    "sCurrency": "",
                    "nNbEtoile": 0,
                    "nSRRI": 0,
                    "cGroupeCat": 0,
                },
                "nPoids": r["w_cible"],
                "nMontant": r["amt_cible"],
            }
            for r in calc_rows
        ]
        r_upd = sess.post(
            f"{QUANTALYS_BASE_URL}/Portefeuille/UpdateProduitMontantAndPoids",
            json={"idPort": id_port, "listProduits": list_produits},
            headers=json_headers,
            timeout=timeout,
        )
        r_upd.raise_for_status()

        port_compos = [
            {
                "PortId": id_port,
                "PortPoidsCompoElementId": r["compo_id"],
                "WeightDivest": 0,
                "AmountToDivest": 0,
                "WeightInvest": r["w_inv"],
                "AmountToInvest": r["amt_inv"],
            }
            for r in calc_rows
        ]
        r_save = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Projection/SaveProjectionComposition",
            json={"portCompos": port_compos},
            headers=json_headers,
            timeout=timeout,
        )
        r_save.raise_for_status()

        # Charger la comparaison et valider l'éligibilité
        comparaison_url = (
            f"{QUANTALYS_BASE_URL}/Stellium/ComparaisonProjection/Index"
            f"?Id_Port={id_port}&Id_PortOrigin={id_port_origin}"
        )
        r_val = sess.get(
            f"{QUANTALYS_BASE_URL}/Stellium/Allocation/isPortefeuilleValid",
            params={"idport": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": comparaison_url},
            timeout=timeout,
        )
        r_val.raise_for_status()
        is_valid = True
        try:
            is_valid = bool(r_val.json())
        except Exception:
            is_valid = r_val.text.strip().lower() != "false"
        if not is_valid:
            raise ValueError(
                "Optimiz-Portfolio signale que l'allocation projetée contient un ou plusieurs fonds "
                "non éligibles à ce contrat ; l'annexe à la fiche conseil ne peut pas être générée."
            )

        _notify(6, total_steps, "Génération et téléchargement du PDF « Annexe à la fiche conseil »...")
        r_annexe = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Allocation/DownloadPDFAnnexeFicheConseil",
            json={
                "Id_Port": id_port,
                "Id_PortOrigin": id_port_origin,
                "idContrat": id_contrat,
                "NumeroContratClient": contract_number,
                "NomContrat": contrat_name,
                "NatureOperationProjection": "VersementComplementaire",
                "MontantBrut": gross,
                "DroitEntree": fee_rate,
                "Titulaire": clean_titulaire,
                "Cotitulaire": str(cotitulaire or "").strip(),
                "IsProjection": True,
            },
            headers={**json_headers, "Referer": comparaison_url},
            timeout=timeout,
        )
        r_annexe.raise_for_status()
        s_file_path = str(r_annexe.text or "").strip().strip('"')
        if not s_file_path or s_file_path.startswith("<"):
            raise RuntimeError(
                f"Échec de la génération du PDF Annexe à la fiche conseil : {r_annexe.text[:300]}"
            )

        r_pdf = sess.get(
            f"{QUANTALYS_BASE_URL}/Common/DownloadPDF/getCreatedPdf",
            params={"sFilePath": s_file_path},
            headers={"Referer": comparaison_url},
            timeout=timeout,
        )
        r_pdf.raise_for_status()
        pdf_bytes = r_pdf.content
        if not pdf_bytes.startswith(b"%PDF"):
            raise RuntimeError(
                "Le fichier téléchargé depuis Quantalys n'est pas un PDF valide."
            )

        cd = r_pdf.headers.get("Content-Disposition", "")
        m_fn = re.search(r'filename="?([^";]+)"?', cd, re.I)
        if m_fn:
            filename = m_fn.group(1).strip()
        else:
            safe_num = re.sub(r"[^A-Za-z0-9_-]+", "_", contract_number)
            safe_tit = re.sub(r"[^A-Za-z0-9_-]+", "_", clean_titulaire)
            filename = f"Annexe_Fiche_Conseil_{safe_num}_{safe_tit}.pdf"

        composition_cible = [
            {
                "Support": r["nom"],
                "Code ISIN": r["isin"],
                "Catégorie": r["categorie"],
                "SRI": r["sri"],
                "Encours avant (€)": round(r["montant_actuel"], 2),
                "Poids avant (%)": round((r["montant_actuel"] / total_actual * 100.0) if total_actual > 0 else 0.0, 2),
                "Versement (%)": round(r["w_inv"] * 100.0, 2),
                "Versement net (€)": round(r["amt_inv"], 2),
                "Encours après (€)": round(r["amt_cible"], 2),
                "Poids après (%)": round(r["w_cible"] * 100.0, 2),
            }
            for r in calc_rows
        ]

        return {
            "pdf_bytes": pdf_bytes,
            "filename": filename,
            "id_port": id_port,
            "id_port_origin": id_port_origin,
            "id_contrat": id_contrat,
            "contrat_name": contrat_name,
            "contract_number": contract_number,
            "contract_valuation": total_actual,
            "projected_valuation": total_cible,
            "montant_brut": gross,
            "taux_frais": fee_rate,
            "montant_frais": fee_amount,
            "montant_net": amount_net,
            "titulaire": clean_titulaire,
            "cotitulaire": str(cotitulaire or "").strip(),
            "composition_cible": composition_cible,
            "comparaison_url": comparaison_url,
            "cleaned_up": cleanup_projection,
        }
    finally:
        if cleanup_projection and id_port > 0:
            _quantalys_delete_projected_portefeuille(sess, id_port)


def project_arbitrage_annexe(
    username: str,
    password: str,
    numero_contrat: str,
    titulaire: str,
    desinvestissements: list[dict],
    reinvestissements: list[dict],
    cotitulaire: str = "",
    cleanup_projection: bool = True,
    progress_callback=None,
    timeout: int = 90,
) -> dict:
    """
    Automatise le workflow complet d'un arbitrage (`ArbitrageLibreIV`) sur Quantalys Optimiz-Portfolio :
    1. Authentification CAS Prodemial / Quantalys.
    2. Remontée de l'allocation du contrat via `/Stellium/ContratImport/Import`.
    3. Ouverture de la projection (`ArbitrageLibreIV`).
    4. Appariement des supports désinvestis et réinvestis (+ ajout des nouveaux supports éligibles).
    5. Enregistrement des poids/montants désinvestis, réinvestis et cibles, puis validation d'éligibilité.
    6. Génération et téléchargement du PDF « Annexe à la fiche conseil ».
    """
    def _notify(step: int, total_steps: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total_steps, message)

    clean_titulaire = str(titulaire or "").strip()
    if not clean_titulaire:
        raise ValueError("Le nom du titulaire est obligatoire pour l'annexe à la fiche conseil.")

    active_divest = [
        {
            "isin": str(f.get("isin") or "").strip().upper(),
            "nom": str(f.get("nom") or "").strip(),
            "type": str(f.get("type") or "").strip(),
            "pourcentage": float(f.get("pourcentage") or 0.0),
        }
        for f in (desinvestissements or [])
        if float(f.get("pourcentage") or 0.0) > 0
    ]
    if not active_divest:
        raise ValueError("Aucun support avec un pourcentage de désinvestissement supérieur à 0 % n'a été renseigné.")
    for f in active_divest:
        if f["pourcentage"] > 100.0 + 0.05:
            raise ValueError(
                f"Le pourcentage de désinvestissement de '{f['nom'] or f['isin']}' ne peut pas dépasser 100 %."
            )

    active_reinvest = [
        {
            "isin": str(f.get("isin") or "").strip().upper(),
            "nom": str(f.get("nom") or "").strip(),
            "type": str(f.get("type") or "").strip(),
            "pourcentage": float(f.get("pourcentage") or 0.0),
        }
        for f in (reinvestissements or [])
        if float(f.get("pourcentage") or 0.0) > 0
    ]
    if not active_reinvest:
        raise ValueError("Aucun support avec un pourcentage de réinvestissement supérieur à 0 % n'a été renseigné.")

    total_reinvest_pct = sum(f["pourcentage"] for f in active_reinvest)
    if abs(total_reinvest_pct - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de réinvestissement doit être égale à 100 % (actuellement {total_reinvest_pct:.2f} %)."
        )

    # Normalisation exacte des poids de réinvestissement à somme 1.0
    raw_weights = [f["pourcentage"] / total_reinvest_pct for f in active_reinvest]
    rounded_weights = [round(w, 6) for w in raw_weights]
    diff_w = round(1.0 - sum(rounded_weights), 6)
    if diff_w != 0.0:
        max_idx = max(range(len(rounded_weights)), key=lambda i: rounded_weights[i])
        rounded_weights[max_idx] = round(rounded_weights[max_idx] + diff_w, 6)
    for f, w in zip(active_reinvest, rounded_weights):
        f["weight_invest"] = w

    total_steps = 6
    _notify(1, total_steps, "Authentification CAS sur Quantalys Optimiz-Portfolio...")
    sess = authenticate_quantalys(username, password, timeout=timeout)

    _notify(2, total_steps, f"Remontée du contrat {numero_contrat} depuis Proxeema...")
    imported = _quantalys_import_contract(sess, numero_contrat, timeout=timeout)
    id_port_origin = imported["id_port_origin"]
    id_contrat = imported["id_contrat"]

    id_port = 0
    try:
        _notify(3, total_steps, "Ouverture de la projection d'arbitrage sur Optimiz-Portfolio...")
        proj = _quantalys_open_projection(
            sess,
            id_port_origin,
            timeout=timeout,
            nature_operation="ArbitrageLibreIV",
        )
        id_port = proj["id_port"]
        proj_referer = proj["proj_referer"]
        header_info = proj["header"]
        compo_rows = proj["lignes"]
        contrat_name = header_info["contrat_name"] or imported["nom_contrat"]
        contract_number = header_info["contract_number"] or imported["numero_contrat_utilise"]
        contract_valuation = header_info["contract_valuation"] or round(
            sum(r["montant_actuel"] for r in compo_rows), 2
        )

        _notify(4, total_steps, "Appariement des supports désinvestis et réinvestis...")
        divest_weights_by_pid: dict[int, float] = {}
        for fund_div in active_divest:
            matched_row = _match_requested_fund_in_rows(fund_div, compo_rows)
            if matched_row is None:
                raise ValueError(
                    f"Le support à désinvestir '{fund_div['nom'] or fund_div['isin']}' est introuvable "
                    "dans le contrat sur Optimiz-Portfolio."
                )
            if float(matched_row.get("montant_actuel") or 0.0) <= 0:
                raise ValueError(
                    f"Le support à désinvestir '{matched_row['nom']}' a un encours nul dans Optimiz-Portfolio."
                )
            pid = int(matched_row["id_produit"])
            w_div = min(1.0, round(fund_div["pourcentage"] / 100.0, 6))
            divest_weights_by_pid[pid] = max(divest_weights_by_pid.get(pid, 0.0), w_div)

        to_add_products: list[dict] = []
        pending_requests: list[dict] = []
        reinvest_weights_by_pid: dict[int, float] = {}

        for fund_req in active_reinvest:
            matched_row = _match_requested_fund_in_rows(fund_req, compo_rows)
            if matched_row is not None:
                if matched_row.get("fonds_ferme"):
                    raise ValueError(
                        f"Le support '{matched_row['nom']}' ({matched_row['isin']}) est indiqué comme "
                        "fermé sur ce contrat dans Optimiz-Portfolio."
                    )
                pid = int(matched_row["id_produit"])
                reinvest_weights_by_pid[pid] = round(
                    reinvest_weights_by_pid.get(pid, 0.0) + fund_req["weight_invest"],
                    6,
                )
            else:
                q_cand = _resolve_eligible_fund_for_contract(sess, fund_req, id_contrat, timeout=timeout)
                pid = int(q_cand["ID_Produit"])
                existing_added = any(p["ID_Produit"] == pid for p in to_add_products)
                if not existing_added:
                    to_add_products.append(
                        {
                            "ID_Produit": pid,
                            "cTypeFinancialItem": int(q_cand.get("cTypeFinancialItem") or 1),
                            "cClasseFinancialItem": int(q_cand.get("cClasseFinancialItem") or 0),
                            "nModeCalcul": 0,
                        }
                    )
                pending_requests.append({**fund_req, "resolved_id_produit": pid})

        if to_add_products:
            r_add = sess.post(
                f"{QUANTALYS_BASE_URL}/Portefeuille/AddProduits",
                json={"id": id_port, "lstProduits": to_add_products},
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/json; charset=UTF-8",
                    "Referer": proj_referer,
                },
                timeout=timeout,
            )
            r_add.raise_for_status()

            r_comp2 = sess.post(
                f"{QUANTALYS_BASE_URL}/Stellium/Projection/GetComposition",
                json={
                    "Id_Port": id_port,
                    "Id_PortOrigin": id_port_origin,
                    "ProjectionIdentity": {
                        "ContractValuation": contract_valuation,
                        "OperationAmount": 0,
                        "TotalDinvest": 0,
                        "TotalInvest": 0,
                        "TotalSituationCible": 0,
                        "NatureOperation": "ArbitrageLibreIV",
                        "Fees": 0,
                    },
                },
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/json; charset=UTF-8",
                    "Referer": proj_referer,
                },
                timeout=timeout,
            )
            r_comp2.raise_for_status()
            compo_rows = _parse_projection_composition_html(r_comp2.text)

            for req in pending_requests:
                pid = int(req["resolved_id_produit"])
                row = next((r for r in compo_rows if int(r["id_produit"]) == pid), None)
                if row is None:
                    raise RuntimeError(
                        f"Le support '{req['nom']}' ({req['isin']}) a été ajouté mais n'apparaît pas "
                        "dans la composition projetée."
                    )
                if row.get("fonds_ferme"):
                    raise ValueError(
                        f"Le support '{row['nom']}' ({row['isin']}) est fermé sur ce contrat dans Optimiz-Portfolio."
                    )
                reinvest_weights_by_pid[pid] = round(
                    reinvest_weights_by_pid.get(pid, 0.0) + req["weight_invest"],
                    6,
                )

        if not compo_rows:
            raise RuntimeError("Aucune ligne de portefeuille disponible après l'ouverture de la projection.")

        overlap_pids = [
            pid
            for pid, w_div in divest_weights_by_pid.items()
            if w_div > 0 and reinvest_weights_by_pid.get(pid, 0.0) > 0
        ]
        if overlap_pids:
            raise ValueError(
                "Un même support ne peut pas être simultanément désinvesti et réinvesti dans Optimiz-Portfolio."
            )

        _notify(5, total_steps, "Calcul et sauvegarde de la projection d'arbitrage sur Optimiz-Portfolio...")
        total_actual = round(sum(float(r["montant_actuel"]) for r in compo_rows), 2)
        if total_actual <= 0:
            total_actual = contract_valuation

        calc_rows: list[dict] = []
        for row in compo_rows:
            pid = int(row["id_produit"])
            enc_av = round(float(row["montant_actuel"]), 2)
            w_div = divest_weights_by_pid.get(pid, 0.0)
            if w_div >= 0.9999:
                w_div = 1.0
                amt_div = enc_av
            elif w_div > 0:
                amt_div = round(enc_av * w_div, 2)
            else:
                amt_div = 0.0
            calc_rows.append({**row, "montant_actuel": enc_av, "w_div": w_div, "amt_div": amt_div})

        total_divest = round(sum(r["amt_div"] for r in calc_rows), 2)
        if total_divest <= 0:
            raise ValueError("Le montant total désinvesti est nul ; impossible de projeter l'arbitrage.")

        for r in calc_rows:
            pid = int(r["id_produit"])
            w_inv = reinvest_weights_by_pid.get(pid, 0.0)
            r["w_inv"] = w_inv
            r["amt_inv"] = round(total_divest * w_inv, 2)

        # Réconcilier le centime d'arrondi sur montant investi afin que sum(amt_inv) == total_divest
        diff_inv = round(total_divest - sum(r["amt_inv"] for r in calc_rows), 2)
        if diff_inv != 0.0:
            invested_indices = [i for i, r in enumerate(calc_rows) if r["w_inv"] > 0]
            if invested_indices:
                idx_max_inv = max(invested_indices, key=lambda i: calc_rows[i]["w_inv"])
                calc_rows[idx_max_inv]["amt_inv"] = round(calc_rows[idx_max_inv]["amt_inv"] + diff_inv, 2)

        for r in calc_rows:
            r["amt_cible"] = round(max(0.0, r["montant_actuel"] - r["amt_div"]) + r["amt_inv"], 2)

        total_cible = round(sum(r["amt_cible"] for r in calc_rows), 2)
        for r in calc_rows:
            r["w_cible"] = round(r["amt_cible"] / total_cible, 6) if total_cible > 0 else 0.0

        diff_wc = round(1.0 - sum(r["w_cible"] for r in calc_rows), 6)
        if diff_wc != 0.0 and calc_rows:
            idx_max_cible = max(range(len(calc_rows)), key=lambda i: calc_rows[i]["amt_cible"])
            calc_rows[idx_max_cible]["w_cible"] = round(calc_rows[idx_max_cible]["w_cible"] + diff_wc, 6)

        json_headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/json; charset=UTF-8",
            "Referer": proj_referer,
        }

        r_id = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Projection/SaveProjectionIdentity",
            json={
                "PortId": id_port,
                "ContratName": contrat_name,
                "ContractNumber": contract_number,
                "NatureOperation": "ArbitrageLibreIV",
                "ContractValuation": total_actual,
                "OperationAmount": 0,
                "AmountNet": 0,
                "Fees": 0,
            },
            headers=json_headers,
            timeout=timeout,
        )
        r_id.raise_for_status()

        list_produits = [
            {
                "cProduit": {
                    "cProduitIdentifier": {
                        "ID_Produit": r["id_produit"],
                        "cTypeFinancialItem": r["type_produit"],
                        "cClasseFinancialItem": r["classe_produit"],
                    },
                    "sNom": "",
                    "sCodeISIN": "",
                    "sCurrency": "",
                    "nNbEtoile": 0,
                    "nSRRI": 0,
                    "cGroupeCat": 0,
                },
                "nPoids": r["w_cible"],
                "nMontant": r["amt_cible"],
            }
            for r in calc_rows
        ]
        r_upd = sess.post(
            f"{QUANTALYS_BASE_URL}/Portefeuille/UpdateProduitMontantAndPoids",
            json={"idPort": id_port, "listProduits": list_produits},
            headers=json_headers,
            timeout=timeout,
        )
        r_upd.raise_for_status()

        port_compos = [
            {
                "PortId": id_port,
                "PortPoidsCompoElementId": r["compo_id"],
                "WeightDivest": r["w_div"],
                "AmountToDivest": r["amt_div"],
                "WeightInvest": r["w_inv"],
                "AmountToInvest": r["amt_inv"],
            }
            for r in calc_rows
        ]
        r_save = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Projection/SaveProjectionComposition",
            json={"portCompos": port_compos},
            headers=json_headers,
            timeout=timeout,
        )
        r_save.raise_for_status()

        comparaison_url = (
            f"{QUANTALYS_BASE_URL}/Stellium/ComparaisonProjection/Index"
            f"?Id_Port={id_port}&Id_PortOrigin={id_port_origin}"
        )
        r_val = sess.get(
            f"{QUANTALYS_BASE_URL}/Stellium/Allocation/isPortefeuilleValid",
            params={"idport": id_port},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": comparaison_url},
            timeout=timeout,
        )
        r_val.raise_for_status()
        is_valid = True
        try:
            is_valid = bool(r_val.json())
        except Exception:
            is_valid = r_val.text.strip().lower() != "false"
        if not is_valid:
            raise ValueError(
                "Optimiz-Portfolio signale que l'allocation projetée contient un ou plusieurs fonds "
                "non éligibles à ce contrat ; l'annexe à la fiche conseil ne peut pas être générée."
            )

        _notify(6, total_steps, "Génération et téléchargement du PDF « Annexe à la fiche conseil »...")
        r_annexe = sess.post(
            f"{QUANTALYS_BASE_URL}/Stellium/Allocation/DownloadPDFAnnexeFicheConseil",
            json={
                "Id_Port": id_port,
                "Id_PortOrigin": id_port_origin,
                "idContrat": id_contrat,
                "NumeroContratClient": contract_number,
                "NomContrat": contrat_name,
                "NatureOperationProjection": "ArbitrageLibreIV",
                "MontantBrut": 0,
                "DroitEntree": 0,
                "Titulaire": clean_titulaire,
                "Cotitulaire": str(cotitulaire or "").strip(),
                "IsProjection": True,
            },
            headers={**json_headers, "Referer": comparaison_url},
            timeout=timeout,
        )
        r_annexe.raise_for_status()
        s_file_path = str(r_annexe.text or "").strip().strip('"')
        if not s_file_path or s_file_path.startswith("<"):
            raise RuntimeError(
                f"Échec de la génération du PDF Annexe à la fiche conseil : {r_annexe.text[:300]}"
            )

        r_pdf = sess.get(
            f"{QUANTALYS_BASE_URL}/Common/DownloadPDF/getCreatedPdf",
            params={"sFilePath": s_file_path},
            headers={"Referer": comparaison_url},
            timeout=timeout,
        )
        r_pdf.raise_for_status()
        pdf_bytes = r_pdf.content
        if not pdf_bytes.startswith(b"%PDF"):
            raise RuntimeError(
                "Le fichier téléchargé depuis Quantalys n'est pas un PDF valide."
            )

        cd = r_pdf.headers.get("Content-Disposition", "")
        m_fn = re.search(r'filename="?([^";]+)"?', cd, re.I)
        if m_fn:
            filename = m_fn.group(1).strip()
        else:
            safe_num = re.sub(r"[^A-Za-z0-9_-]+", "_", contract_number)
            safe_tit = re.sub(r"[^A-Za-z0-9_-]+", "_", clean_titulaire)
            filename = f"Annexe_Fiche_Conseil_Arbitrage_{safe_num}_{safe_tit}.pdf"

        composition_cible = [
            {
                "Support": r["nom"],
                "Code ISIN": r["isin"],
                "Catégorie": r["categorie"],
                "SRI": r["sri"],
                "Encours avant (€)": round(r["montant_actuel"], 2),
                "Poids avant (%)": round((r["montant_actuel"] / total_actual * 100.0) if total_actual > 0 else 0.0, 2),
                "Désinvest (%)": round(r["w_div"] * 100.0, 2),
                "Désinvest (€)": round(r["amt_div"], 2),
                "Réinvest (%)": round(r["w_inv"] * 100.0, 2),
                "Réinvest (€)": round(r["amt_inv"], 2),
                "Encours après (€)": round(r["amt_cible"], 2),
                "Poids après (%)": round(r["w_cible"] * 100.0, 2),
            }
            for r in calc_rows
        ]

        return {
            "pdf_bytes": pdf_bytes,
            "filename": filename,
            "id_port": id_port,
            "id_port_origin": id_port_origin,
            "id_contrat": id_contrat,
            "contrat_name": contrat_name,
            "contract_number": contract_number,
            "contract_valuation": total_actual,
            "projected_valuation": total_cible,
            "montant_arbitre": total_divest,
            "titulaire": clean_titulaire,
            "cotitulaire": str(cotitulaire or "").strip(),
            "composition_cible": composition_cible,
            "comparaison_url": comparaison_url,
            "cleaned_up": cleanup_projection,
        }
    finally:
        if cleanup_projection and id_port > 0:
            _quantalys_delete_projected_portefeuille(sess, id_port)


# =============================================================================
# Suravenir Oriadys — Préparation et mise en attente d'un versement complémentaire
# =============================================================================


class OriadysApiError(RuntimeError):
    """Erreur Oriadys enrichie d'un contexte technique masqué (`debug_info`)."""

    def __init__(self, message: str, debug_info: dict | None = None):
        super().__init__(message)
        self.debug_info = debug_info or {}


def _mask_oriadys_debug_payload(payload):
    """Retourne une copie du payload Oriadys avec `numeroBban` et `document` masqués."""
    if payload is None:
        return None
    if isinstance(payload, dict):
        masked: dict = {}
        for k, v in payload.items():
            if k == "numeroBban" and isinstance(v, str):
                masked[k] = "***MASKED***"
            elif k == "document" and isinstance(v, str):
                masked[k] = f"***BASE64({len(v)} chars)***"
            else:
                masked[k] = _mask_oriadys_debug_payload(v)
        return masked
    if isinstance(payload, list):
        return [_mask_oriadys_debug_payload(item) for item in payload]
    return payload


def _oriadys_json_number(value: float) -> int | float:
    """Convertit un flottant entier exact (ex: 1000.0, 100.0) en `int` pour le JSON."""
    num = float(value)
    return int(num) if num.is_integer() else num


def _raise_oriadys_http_error(
    resp: requests.Response,
    step_name: str,
    request_payload: dict | None = None,
) -> None:
    """Lève une `OriadysApiError` détaillée en français si Oriadys renvoie un code HTTP >= 400."""
    if resp.status_code < 400:
        return
    detail = ""
    try:
        err_json = resp.json()
        if isinstance(err_json, dict):
            parts = []
            for key in ("title", "detail", "message", "error", "error_description", "code", "status"):
                val = err_json.get(key)
                if val is not None and val != "":
                    parts.append(str(val))
            for m in (err_json.get("listeMessage") or []):
                if isinstance(m, dict) and m.get("libelleMessage"):
                    parts.append(str(m["libelleMessage"]))
            detail = " | ".join(dict.fromkeys(parts))
    except Exception:
        pass
    raw_text = (resp.text or "").strip()[:2000]
    if not detail:
        detail = raw_text[:600]
    elif detail.strip().lower() == "internal server error" and raw_text and raw_text.strip().lower() != "internal server error":
        detail = f"{detail} | {raw_text[:600]}"

    safe_resp_headers = {
        h: resp.headers.get(h)
        for h in ("content-type", "date", "x-request-id", "x-correlation-id", "x-trace-id")
        if resp.headers.get(h)
    }
    debug_info = {
        "step": step_name,
        "status_code": resp.status_code,
        "url": str(getattr(resp, "url", "") or ""),
        "response_headers": safe_resp_headers,
        "response_body": raw_text,
        "request_payload_masked": _mask_oriadys_debug_payload(request_payload),
    }
    raise OriadysApiError(
        f"Erreur Oriadys ({step_name}, HTTP {resp.status_code}) : {detail}",
        debug_info=debug_info,
    )


def _oriadys_payment_headers(ctx: dict, extra: dict | None = None) -> dict:
    """Construit les en-têtes HTTP standards pour les appels REST du portlet paiement Oriadys."""
    portal_url = str(ctx.get("portal_url") or ORIADYS_BASE_URL).rstrip("/")
    headers = {
        "Authorization": f"Bearer {ctx['access_token']}",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": portal_url,
        "Referer": ORIADYS_CLIENTS_CONTRATS_URL,
        "GROUP_ID": str(ctx["group_id"]),
        "PAGE_LAYOUT_ID": str(ctx["plid"]),
    }
    if extra:
        headers.update(extra)
    return headers


def _oriadys_fetch_contract_meta(ctx: dict, contract_reference: str, timeout: int = 30) -> dict:
    """Récupère les métadonnées Oriadys du contrat (`externalPersonId`, `productCode`, `productLabel`)."""
    ref_clean = str(contract_reference or "").strip()
    if not ref_clean:
        raise ValueError("La référence du contrat Suravenir est requise.")
    ref_enc = urllib.parse.quote(ref_clean, safe="")
    url = f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_enc}"
    params = {"partnerCode": str(ctx["partner_code"]), "applicationId": str(ctx.get("application_id") or "PV")}
    resp = ctx["session"].get(
        url,
        headers=_oriadys_payment_headers(ctx),
        params=params,
        timeout=timeout,
    )
    if resp.status_code in (401, 403) and ctx.get("username") and ctx.get("password"):
        cache_key = ctx.get("_cache_key")
        if cache_key:
            _ORIADYS_PAYMENT_CTX_CACHE.pop(cache_key, None)
        refreshed = authenticate_oriadys_payment(
            ctx["username"],
            ctx["password"],
            timeout=timeout,
            force_refresh=True,
        )
        ctx.update(refreshed)
        url = f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_enc}"
        resp = ctx["session"].get(
            url,
            headers=_oriadys_payment_headers(ctx),
            params=params,
            timeout=timeout,
        )
    _raise_oriadys_http_error(resp, "contract-details")
    data = resp.json() or {}
    participants = data.get("contractParticipants") or []
    ext_pid = ""
    for part in participants:
        if part.get("externalPersonId"):
            ext_pid = str(part["externalPersonId"]).strip()
            break
    if not ext_pid:
        raise RuntimeError(
            f"Impossible d'identifier le souscripteur (`externalPersonId`) pour le contrat Suravenir '{ref_clean}'."
        )
    product = data.get("product") or {}
    return {
        "contract_reference": ref_clean,
        "external_person_id": ext_pid,
        "product_code": str(product.get("productCode") or "").strip(),
        "product_label": str(product.get("productLabel") or "").strip(),
        "bipoche": bool(product.get("bipocheManagementIndicator")),
    }


def _oriadys_fetch_ve_settings_and_date(
    ctx: dict,
    contract_meta: dict,
    timeout: int = 30,
) -> tuple[dict, dict, str, str, str]:
    """
    Appelle `settings-exceptional-payment` puis `calculate-effect-date-exceptional-payment`
    et retourne `(settings_json, signature_sead_mode_p, date_operation, date_depot_fonds, date_effet)`.
    """
    portal_url = ctx["portal_url"]
    headers = _oriadys_payment_headers(ctx)
    base_ids = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
    }

    r_set = ctx["session"].post(
        f"{portal_url}/o/arkea-rest-endpoint-payment-life/v1.0/settings-exceptional-payment",
        headers=headers,
        json=base_ids,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_set, "settings-exceptional-payment")
    settings_json = r_set.json() or {}
    pve = settings_json.get("parametrageVE") or {}
    if not pve:
        msgs = [
            m.get("libelleMessage")
            for m in (settings_json.get("listeMessage") or [])
            if m.get("libelleMessage")
        ]
        detail = " ; ".join(msgs) if msgs else "aucun paramétrage retourné"
        raise ValueError(f"Paramétrage de versement exceptionnel indisponible sur Suravenir : {detail}")

    err_msgs = [
        m.get("libelleMessage")
        for m in (settings_json.get("listeMessage") or [])
        if str(m.get("niveauMessage") or "").upper() == "ERREUR" and m.get("libelleMessage")
    ]
    if err_msgs:
        raise ValueError("Blocage Suravenir sur ce contrat : " + " ; ".join(err_msgs))

    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00.000Z")
    date_op = str((settings_json.get("parametrageDateOperation") or {}).get("dateMinimum") or today_iso)
    date_depot = str((settings_json.get("parametrageDepotFonds") or {}).get("dateMinimum") or today_iso)

    sig_sead = next(
        (x for x in (pve.get("listeTypeSignature") or []) if x.get("typeSignature") == "ELECTRONIQUE_A_DISTANCE"),
        None,
    )
    if not sig_sead:
        raise ValueError(
            "La signature électronique à distance (SEAD) n'est pas autorisée pour ce contrat Suravenir."
        )
    mode_p = next(
        (m for m in (sig_sead.get("listeModeReglement") or []) if m.get("codeModeReglement") == "P"),
        None,
    )
    if not mode_p:
        raise ValueError(
            "Le règlement par prélèvement en signature électronique à distance n'est pas disponible sur ce contrat."
        )

    r_dt = ctx["session"].post(
        f"{portal_url}/o/arkea-rest-endpoint-payment-life/v1.0/calculate-effect-date-exceptional-payment",
        headers=headers,
        json={
            **base_ids,
            "codeModeReglement": "P",
            "dateDepotFonds": date_depot,
            "typeVersement": "NORMAL",
        },
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_dt, "calculate-effect-date-exceptional-payment")
    date_effet = str((r_dt.json() or {}).get("dateEffet") or date_depot)
    return settings_json, mode_p, date_op, date_depot, date_effet


def _match_fund_in_oriadys_supports(fund_req: dict, oriadys_supports: list[dict]) -> dict | None:
    """
    Apparie un support demandé (`{isin, nom, type}`) avec un élément de `listeSupport`
    retourné par `list-supports-exceptional-payment` sur Oriadys Suravenir.
    """
    req_isin = str(fund_req.get("isin") or "").strip().upper()
    req_nom = str(fund_req.get("nom") or "").strip()
    req_type = str(fund_req.get("type") or "").strip()
    req_nom_norm = _normalize_fund_label(req_nom)

    if req_isin:
        for sup in oriadys_supports:
            if str(sup.get("codeISIN") or "").strip().upper() == req_isin:
                return sup

    if req_nom_norm:
        for sup in oriadys_supports:
            if _normalize_fund_label(sup.get("libelleSupport")) == req_nom_norm:
                return sup

    is_euro = (
        "euro" in _normalize_fund_label(req_type)
        or "fonds euro" in req_nom_norm
        or "actif general" in req_nom_norm
        or req_isin in {"QUA000001322", "VIE00000CESR", "SUR000004095"}
    )
    if is_euro:
        euro_sups = [
            sup
            for sup in oriadys_supports
            if str((sup.get("categorieSupport") or {}).get("codeCategorie") or "").strip().upper() == "FF"
        ]
        if len(euro_sups) == 1:
            return euro_sups[0]
        if len(euro_sups) > 1 and req_nom_norm:
            req_tokens = set(re.findall(r"[a-z0-9]+", req_nom_norm)) - {"fonds", "euro", "support", "en"}
            best_sup = None
            best_score = -1
            for es in euro_sups:
                es_tokens = set(re.findall(r"[a-z0-9]+", _normalize_fund_label(es.get("libelleSupport"))))
                score = len(req_tokens & es_tokens)
                if score > best_score:
                    best_score = score
                    best_sup = es
            if best_sup is not None:
                return best_sup
    return None


def _oriadys_upload_sead_attachment(
    ctx: dict,
    contract_meta: dict,
    montant_brut: float,
    filename: str,
    file_bytes: bytes,
    piece_type: str = "DIVERS",
    rang: int = 30,
    exchange_id: str | None = None,
    timeout: int = 60,
) -> str:
    """
    Envoie une pièce justificative PDF sur l'endpoint transaction-life Oriadys SEAD
    et retourne l'`exchangeId` à associer au versement sauvegardé.
    """
    clean_name = Path(str(filename or "justificatif.pdf")).name
    ext = clean_name.rsplit(".", 1)[-1].lower() if "." in clean_name else "pdf"
    encoded_doc = base64.b64encode(file_bytes).decode("ascii")
    payload = {
        "rang": str(int(rang)),
        "referenceContrat": contract_meta["contract_reference"],
        "codeProduit": contract_meta["product_code"],
        "codeModeReglement": "P",
        "codeTypeTransaction": "VE",
        "montantBrut": round(float(montant_brut), 2),
        "pieceJustificative": {
            "libelle": clean_name,
            "identifiantPiece": piece_type,
            "codePartenaire": str(ctx["partner_code"]),
            "identifiantPersonneExterne": contract_meta["external_person_id"],
            "rubrique": "JUSTIFICATIF_VE",
            "pieceComplementaire": False,
            "typeMime": "application/pdf" if ext == "pdf" else "application/octet-stream",
            "extension": ext,
            "document": encoded_doc,
            "nombreMinDocuments": 1,
            "nombreMaxDocuments": 1,
        },
    }
    if exchange_id:
        payload["exchangeId"] = exchange_id

    headers = _oriadys_payment_headers(
        ctx,
        extra={
            "MEDIATION_DOMAIN": "VERSEMENT EXCEPTIONNEL",
            "APPLICATION_ID": str(ctx.get("application_id") or "PV"),
            "PARTNER_CODE": str(ctx["partner_code"]),
        },
    )
    resp = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-transaction-life/v1.0/upload-document",
        headers=headers,
        json=payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(resp, "upload-document")
    data = resp.json() or {}
    new_exchange_id = str(data.get("exchangeId") or "").strip()
    if not new_exchange_id:
        raise RuntimeError(f"Oriadys n'a pas retourné d'identifiant d'échange après l'upload de '{clean_name}'.")
    return new_exchange_id


def _oriadys_is_per_deductible_allowed(pve: dict) -> bool:
    """
    Détermine si un contrat Suravenir permet la saisie de déductibilité PER,
    conformément au getter `IS_DEDUCTIBLE_PER` d'Oriadys (`cadreFiscal == "PERIN"`,
    `isDeductiblePER !== false`, et présence de `listeRegimeFiscalPER`).
    """
    cadre = str(pve.get("cadreFiscal") or "").strip().upper()
    if cadre != "PERIN":
        return False
    if pve.get("isDeductiblePER") is False:
        return False
    return bool(pve.get("listeRegimeFiscalPER"))


def _oriadys_resolve_investor_profile_code(
    ctx: dict,
    contract_meta: dict,
    settings_json: dict,
    timeout: int = 20,
) -> str:
    """
    Résout `codeProfilInvestisseur` requis dans `versement.conseilInvestissement` :
    1. Profil renseigné sur le contrat (`settings_json["profilInvestisseurContrat"]`).
    2. Sinon profil actif du souscripteur via `/o/arkea-rest-endpoint-person/v1.0/person2`.
    3. Sinon `"9998"` (code par défaut utilisé par le frontend Oriadys).
    """
    contract_prof = settings_json.get("profilInvestisseurContrat")
    if isinstance(contract_prof, dict):
        label = str(contract_prof.get("libelleProfilInvestisseur") or "").strip()
        code = str(contract_prof.get("codeProfilInvestisseur") or "").strip()
        if label and code:
            return code

    try:
        app_id = str(ctx.get("application_id") or "PV")
        headers = _oriadys_payment_headers(ctx, extra={"APPLICATION_ID": app_id})
        resp = ctx["session"].get(
            f"{ctx['portal_url']}/o/arkea-rest-endpoint-person/v1.0/person2",
            headers=headers,
            params={
                "partnerCode": str(ctx["partner_code"]),
                "externalPersonId": contract_meta["external_person_id"],
                "applicationId": app_id,
                "actorNumber": 0,
                "synchronizationType": "CLIENT",
            },
            timeout=timeout,
        )
        if resp.status_code < 400:
            person_data = (resp.json() or {}).get("person") or {}
            active_prof = person_data.get("activeInvestorProfile") or {}
            prof_code = str(active_prof.get("code") or "").strip()
            prof_label = str(active_prof.get("label") or "").strip()
            if prof_code and (prof_label or prof_code != "9998"):
                return prof_code
    except Exception:
        pass

    return "9998"


def fetch_suravenir_ve_context(
    username: str,
    password: str,
    contract_reference: str,
    timeout: int = 45,
) -> dict:
    """
    Charge en lecture seule les paramètres de versement exceptionnel Suravenir
    (IBANs enregistrés, motifs, taux de frais min/max, montant minimum, cadre fiscal, date d'effet).
    """
    ctx = authenticate_oriadys_payment(username, password, timeout=timeout)
    contract_meta = _oriadys_fetch_contract_meta(ctx, contract_reference, timeout=timeout)
    settings_json, mode_p, date_op, date_depot, date_effet = _oriadys_fetch_ve_settings_and_date(
        ctx, contract_meta, timeout=timeout
    )
    pve = settings_json.get("parametrageVE") or {}
    liste_taux = pve.get("listeTauxFrais") or []
    taux_min = min((float(t.get("tauxMinimum", 0.0)) for t in liste_taux), default=0.0)
    taux_max = max((float(t.get("tauxStandard", 5.0)) for t in liste_taux), default=5.0)
    liste_motifs = (pve.get("motifVersement") or {}).get("listeMotifVersement") or []

    return {
        "contract_reference": contract_meta["contract_reference"],
        "external_person_id": contract_meta["external_person_id"],
        "product_code": contract_meta["product_code"],
        "product_label": contract_meta["product_label"],
        "cadre_fiscal": str(pve.get("cadreFiscal") or "").strip(),
        "deductible_per": _oriadys_is_per_deductible_allowed(pve),
        "liste_regime_fiscal_per": pve.get("listeRegimeFiscalPER") or [],
        "montant_brut_minimum": float(pve.get("montantBrutMinimum") or 0.0),
        "taux_frais_min": taux_min,
        "taux_frais_max": taux_max,
        "date_operation": date_op,
        "date_depot_fonds": date_depot,
        "date_effet": date_effet,
        "liste_iban": mode_p.get("listeIban") or [],
        "liste_motifs": liste_motifs,
        "messages": [
            m.get("libelleMessage")
            for m in (settings_json.get("listeMessage") or [])
            if m.get("libelleMessage")
        ],
    }


def prepare_and_save_suravenir_versement_draft(
    username: str,
    password: str,
    contract_reference: str,
    montant_brut: float,
    taux_frais: float,
    repartition_fonds: list[dict],
    code_motif_versement: str = "22",
    iban_id: str | None = None,
    per_deductible: bool | None = None,
    per_code_regime_fiscal: str | None = None,
    attachments: list[dict] | None = None,
    dry_run: bool = False,
    progress_callback=None,
    timeout: int = 60,
) -> dict:
    """
    Prépare et contrôle un versement complémentaire sur l'extranet Suravenir (Oriadys),
    puis le sauvegarde EN ATTENTE (`typeEnregistrement="MISE_EN_ATTENTE"`) sans jamais
    l'envoyer au client (aucun mail/SMS déclenché).
    Lorsque `dry_run=True`, exécute uniquement jusqu'au contrôle serveur (`control-entry-ve`).
    """
    def _notify(step: int, total: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total, message)

    gross = round(float(montant_brut), 2)
    fee_rate = round(float(taux_frais), 2)
    if gross <= 0:
        raise ValueError("Le montant brut du versement doit être strictement positif.")
    if fee_rate < 0 or fee_rate >= 100:
        raise ValueError("Le taux de frais d'entrée doit être compris entre 0 et 100 %.")

    active_alloc = [
        {
            "isin": str(f.get("isin") or "").strip().upper(),
            "nom": str(f.get("nom") or "").strip(),
            "type": str(f.get("type") or "").strip(),
            "pourcentage": round(float(f.get("pourcentage") or 0.0), 2),
        }
        for f in (repartition_fonds or [])
        if float(f.get("pourcentage") or 0.0) > 0
    ]
    if not active_alloc:
        raise ValueError("Aucun support avec un pourcentage supérieur à 0 % n'a été fourni.")

    total_pct = sum(f["pourcentage"] for f in active_alloc)
    if abs(total_pct - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de versement doit être égale à 100 % (actuellement {total_pct:.2f} %)."
        )

    # Ajuster l'éventuel centième résiduel pour que la somme vaille exactement 100.00 %
    scaled_pcts = [round(f["pourcentage"] / total_pct * 100.0, 2) for f in active_alloc]
    diff_pct = round(100.0 - sum(scaled_pcts), 2)
    if diff_pct != 0.0 and scaled_pcts:
        idx_max = max(range(len(scaled_pcts)), key=lambda i: scaled_pcts[i])
        scaled_pcts[idx_max] = round(scaled_pcts[idx_max] + diff_pct, 2)
    for f, p in zip(active_alloc, scaled_pcts):
        f["pourcentage"] = p

    total_steps = 5 if dry_run else 6
    _notify(1, total_steps, "Authentification sur l'extranet Oriadys Suravenir...")
    ctx = authenticate_oriadys_payment(username, password, timeout=timeout)

    _notify(2, total_steps, f"Récupération des caractéristiques du contrat {contract_reference}...")
    contract_meta = _oriadys_fetch_contract_meta(ctx, contract_reference, timeout=timeout)

    _notify(3, total_steps, "Chargement du paramétrage, IBAN et date d'effet Suravenir...")
    settings_json, mode_p, date_op, date_depot, date_effet = _oriadys_fetch_ve_settings_and_date(
        ctx, contract_meta, timeout=timeout
    )
    pve = settings_json.get("parametrageVE") or {}
    cadre_fiscal = str(pve.get("cadreFiscal") or "").strip().upper()

    min_brut = float(pve.get("montantBrutMinimum") or 0.0)
    if min_brut > 0 and gross < min_brut:
        raise ValueError(
            f"Le montant brut ({gross:,.2f} €) est inférieur au minimum Suravenir ({min_brut:,.2f} €)."
        )

    liste_taux = pve.get("listeTauxFrais") or []
    taux_min = min((float(t.get("tauxMinimum", 0.0)) for t in liste_taux), default=0.0)
    taux_max = max((float(t.get("tauxStandard", 10.0)) for t in liste_taux), default=10.0)
    if fee_rate < taux_min or fee_rate > taux_max:
        raise ValueError(
            f"Le taux de frais ({fee_rate:.2f} %) doit être compris entre {taux_min:.2f} % et {taux_max:.2f} %."
        )

    ibans = mode_p.get("listeIban") or []
    if not ibans:
        raise ValueError(
            "Aucun IBAN de prélèvement n'est enregistré sur ce contrat Suravenir ; "
            "veuillez d'abord enregistrer un RIB sur Oriadys."
        )
    chosen_iban = None
    if iban_id:
        chosen_iban = next((x for x in ibans if str(x.get("idIban")) == str(iban_id)), None)
    if chosen_iban is None:
        chosen_iban = ibans[0]

    liste_motifs = (pve.get("motifVersement") or {}).get("listeMotifVersement") or []
    motif_obj = next(
        (m for m in liste_motifs if str(m.get("codeMotifVersement")) == str(code_motif_versement)),
        None,
    )
    if motif_obj is None and liste_motifs:
        motif_obj = next((m for m in liste_motifs if str(m.get("codeMotifVersement")) == "22"), liste_motifs[0])
    chosen_motif_code = str(motif_obj.get("codeMotifVersement") if motif_obj else code_motif_versement)
    chosen_motif_label = str(motif_obj.get("libelleMotifVersement") if motif_obj else chosen_motif_code)

    _notify(4, total_steps, "Récupération et appariement des supports éligibles Suravenir...")
    headers = _oriadys_payment_headers(ctx)
    r_sup = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/list-supports-exceptional-payment",
        headers=headers,
        json={
            "identifiantPersonneExterne": contract_meta["external_person_id"],
            "referenceContrat": contract_meta["contract_reference"],
            "codePartenaire": str(ctx["partner_code"]),
            "applicationId": str(ctx.get("application_id") or "PV"),
            "codeModeReglement": "P",
            "dateDepotFonds": date_depot,
        },
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_sup, "list-supports-exceptional-payment")
    oriadys_supports = (r_sup.json() or {}).get("listeSupport") or []
    if not oriadys_supports:
        raise RuntimeError("Oriadys Suravenir n'a retourné aucun support éligible pour ce versement.")

    matched_by_isin: dict[str, dict] = {}
    summary_supports: list[dict] = []
    for fund_req in active_alloc:
        sup = _match_fund_in_oriadys_supports(fund_req, oriadys_supports)
        if sup is None:
            raise ValueError(
                f"Le support '{fund_req['nom']} ({fund_req['isin']})' est introuvable ou non éligible "
                "au versement sur l'extranet Suravenir pour ce contrat."
            )
        sup_isin = str(sup.get("codeISIN") or "").strip().upper()
        if sup_isin in matched_by_isin:
            new_pct = round(matched_by_isin[sup_isin]["pourcentageRepartition"] + fund_req["pourcentage"], 2)
            matched_by_isin[sup_isin]["pourcentageRepartition"] = _oriadys_json_number(new_pct)
        else:
            sup_copy = json.loads(json.dumps(sup))
            sup_copy["pourcentageRepartition"] = _oriadys_json_number(fund_req["pourcentage"])
            matched_by_isin[sup_isin] = sup_copy

        summary_supports.append(
            {
                "Support": str(sup.get("libelleSupport") or fund_req["nom"]).strip(),
                "Code ISIN Suravenir": sup_isin,
                "Catégorie": str((sup.get("categorieSupport") or {}).get("libelleCategorie") or "").strip(),
                "Versement (%)": fund_req["pourcentage"],
            }
        )

    selected_supports = list(matched_by_isin.values())

    per_allowed = _oriadys_is_per_deductible_allowed(pve)
    effective_per_deductible = per_allowed if per_deductible is None else (bool(per_deductible) and per_allowed)

    carac_per: dict = {
        "deductibiliteVersement": False,
        "absencePrecisionClient": False,
    }
    if effective_per_deductible:
        regimes = pve.get("listeRegimeFiscalPER") or []
        reg_obj = None
        if per_code_regime_fiscal:
            reg_obj = next(
                (r for r in regimes if str(r.get("codeRegimeFiscal")) == str(per_code_regime_fiscal)),
                None,
            )
        if reg_obj is None:
            reg_obj = next(
                (r for r in regimes if str(r.get("codeRegimeFiscal")) == "1"),
                regimes[0] if regimes else None,
            )
        carac_per = {
            "deductibiliteVersement": True,
            "absencePrecisionClient": False,
        }
        if reg_obj:
            carac_per["codeRegimeFiscal"] = reg_obj["codeRegimeFiscal"]
            carac_per["libelleRegimeFiscal"] = reg_obj.get("libelleRegimeFiscal", "")

    investor_profile_code = _oriadys_resolve_investor_profile_code(
        ctx=ctx,
        contract_meta=contract_meta,
        settings_json=settings_json,
        timeout=min(timeout, 20),
    )

    versement_obj = {
        "dateOperation": date_op,
        "dateDepotFonds": date_depot,
        "dateEffet": date_effet,
        "typeVersement": "NORMAL",
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
        "codeModeReglement": "P",
        "iban": chosen_iban,
        "codeMotifVersement": chosen_motif_code,
        "montantBrut": _oriadys_json_number(gross),
        "montantNet": 0,
        "montantFrais": 0,
        "tauxFrais": {"tauxFrais": fee_rate, "typeTauxFrais": "STANDARD"},
        "dequalificationVolontaireDSK": False,
        "transfertEntree": False,
        "securisationPERP": False,
        "conseilInvestissement": {
            "codeProfilInvestisseur": investor_profile_code,
            "refusConseilDistributeur": False,
        },
        "caracteristiquesPER": carac_per,
        "listeSupport": selected_supports,
    }

    _notify(5, total_steps, "Contrôle métier des règles Suravenir (`control-entry-ve`)...")
    control_types = [
        "DATES",
        "MONTANTS",
        "SIGNATURE",
        "PROPO",
        "IBAN",
        "CHOIX_SUPPORTS",
        "REPARTITION_SUPPORTS",
    ]
    if cadre_fiscal == "PERIN":
        control_types.append("CARACTERISTIQUES_PER")

    ctrl_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
        "listeTypeControle": control_types,
        "versementExceptionnel": versement_obj,
    }
    r_ctrl = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/control-entry-ve",
        headers=headers,
        json=ctrl_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_ctrl, "control-entry-ve", request_payload=ctrl_payload)
    ctrl_data = r_ctrl.json() or {}
    ctrl_errors = ctrl_data.get("listeErreurControle") or []
    if ctrl_errors:
        err_labels = [
            str(e.get("libelle") or e.get("code") or e)
            for e in ctrl_errors
        ]
        raise ValueError("Erreur(s) de contrôle Suravenir : " + " | ".join(err_labels))

    iban_masked = (
        f"{chosen_iban.get('codePays', 'FR')}{chosen_iban.get('codeControle', '')} "
        f"{chosen_iban.get('numeroBban', '')}"
    ).strip()
    montant_net_estime = round(gross * (1.0 - fee_rate / 100.0), 2)

    clients_contrats_url = ORIADYS_CLIENTS_CONTRATS_URL or f"{ctx['portal_url']}/clients-contrats"
    redirect_target = (
        f"{clients_contrats_url}"
        f"?rp_portletId=com_arkea_suravenir_portal_common_payment_PaymentPortlet"
        f"&rp_typeEvent=RETOUR_SIGNATURE_VERSEMENT_EXCEPTIONNEL"
        f"&rp_originalTypeEvent=CREATION_VERSEMENT_EXCEPTIONNEL"
        f"&rp_operationNumber="
        f"&rp_from=com_arkea_suravenir_portal_common_person_management_PersonManagementPortlet"
        f"&rp_previousFrom=undefined"
        f"&rp_personId={urllib.parse.quote(contract_meta['external_person_id'], safe='')}"
        f"&rp_partnerCode={urllib.parse.quote(str(ctx['partner_code']), safe='')}"
        f"&rp_contractReference={urllib.parse.quote(contract_meta['contract_reference'], safe='')}"
        f"&rp_productCode={urllib.parse.quote(contract_meta['product_code'], safe='')}"
    )
    callback_base = ctx.get("callback_url") or f"{ctx['portal_url']}/web/partenaire/callback"
    url_retour = f"{callback_base}?redirect={urllib.parse.quote(redirect_target, safe='')}"

    # SÉCURITÉ : toujours MISE_EN_ATTENTE (ne déclenche ni e-mail ni SMS client)
    save_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
        "versement": versement_obj,
        "identifiantEneUpload": None,
        "urlRetourSignatureElectronique": url_retour,
        "typeEnregistrement": "MISE_EN_ATTENTE",
    }

    if dry_run:
        return {
            "saved": False,
            "dry_run": True,
            "registration_type": "MISE_EN_ATTENTE",
            "contract_reference": contract_meta["contract_reference"],
            "external_person_id": contract_meta["external_person_id"],
            "product_code": contract_meta["product_code"],
            "product_label": contract_meta["product_label"],
            "cadre_fiscal": cadre_fiscal,
            "investor_profile_code": investor_profile_code,
            "per_deductible": effective_per_deductible,
            "montant_brut": gross,
            "taux_frais": fee_rate,
            "montant_net_estime": montant_net_estime,
            "date_operation": date_op,
            "date_depot_fonds": date_depot,
            "date_effet": date_effet,
            "iban_masked": iban_masked,
            "motif_code": chosen_motif_code,
            "motif_label": chosen_motif_label,
            "supports": summary_supports,
            "control_response": ctrl_data,
            "save_payload_preview": save_payload,
            "save_response": None,
            "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
        }

    # Upload optionnel des pièces jointes SEAD puis sauvegarde EN ATTENTE uniquement
    exchange_id: str | None = None
    if attachments:
        _notify(6, total_steps, "Envoi des pièces jointes puis mise en attente sur Suravenir...")
        next_rank_by_type = {"RIB": 10, "ORIGINE_FONDS": 20, "DIVERS": 30}
        for att in attachments:
            att_bytes = att.get("content") or b""
            if not att_bytes:
                continue
            p_type = str(att.get("piece_type") or "DIVERS").strip().upper()
            if p_type not in next_rank_by_type:
                p_type = "DIVERS"
            rang = next_rank_by_type[p_type]
            next_rank_by_type[p_type] = rang + 1
            exchange_id = _oriadys_upload_sead_attachment(
                ctx=ctx,
                contract_meta=contract_meta,
                montant_brut=gross,
                filename=str(att.get("filename") or "piece_jointe.pdf"),
                file_bytes=att_bytes,
                piece_type=p_type,
                rang=rang,
                exchange_id=exchange_id,
                timeout=timeout,
            )
    else:
        _notify(6, total_steps, "Sauvegarde en attente (`MISE_EN_ATTENTE`, non envoyée) sur Suravenir...")

    save_payload["identifiantEneUpload"] = exchange_id

    r_save = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/save-exceptional-payment",
        headers=headers,
        json=save_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_save, "save-exceptional-payment", request_payload=save_payload)
    save_data = r_save.json() or {}
    save_errors = [
        m.get("libelleMessage")
        for m in (save_data.get("listeMessage") or [])
        if str(m.get("niveauMessage") or "").upper() == "ERREUR" and m.get("libelleMessage")
    ]
    if save_errors:
        raise ValueError("Erreur(s) lors de la mise en attente Suravenir : " + " | ".join(save_errors))

    donnees_edition = save_data.get("donneesEdition") or {}
    versement_edition = donnees_edition.get("versementEdition") or {}
    cle_cro_mouvement = str(donnees_edition.get("cleCroMouvement") or "").strip()
    rum = str(versement_edition.get("identifiantReferenceUniqueMandat") or "").strip()

    edition_pdf_bytes: bytes | None = None
    raw_pdf_b64 = save_data.get("editionPdf")
    if isinstance(raw_pdf_b64, str) and raw_pdf_b64.strip():
        try:
            edition_pdf_bytes = base64.b64decode(raw_pdf_b64.strip())
        except Exception:
            edition_pdf_bytes = None

    safe_ref = re.sub(r"[^A-Za-z0-9_-]+", "_", contract_meta["contract_reference"]).strip("_")
    edition_pdf_filename = f"Recapitulatif_VE_Suravenir_{safe_ref}.pdf"
    save_response_compact = {k: v for k, v in save_data.items() if k != "editionPdf"}

    return {
        "saved": True,
        "dry_run": False,
        "registration_type": "MISE_EN_ATTENTE",
        "contract_reference": contract_meta["contract_reference"],
        "external_person_id": contract_meta["external_person_id"],
        "product_code": contract_meta["product_code"],
        "product_label": contract_meta["product_label"],
        "cadre_fiscal": cadre_fiscal,
        "investor_profile_code": investor_profile_code,
        "per_deductible": effective_per_deductible,
        "montant_brut": gross,
        "taux_frais": fee_rate,
        "montant_net_estime": montant_net_estime,
        "date_operation": date_op,
        "date_depot_fonds": date_depot,
        "date_effet": date_effet,
        "iban_masked": iban_masked,
        "motif_code": chosen_motif_code,
        "motif_label": chosen_motif_label,
        "exchange_id": exchange_id,
        "cle_cro_mouvement": cle_cro_mouvement,
        "rum": rum,
        "edition_pdf_bytes": edition_pdf_bytes,
        "edition_pdf_filename": edition_pdf_filename,
        "supports": summary_supports,
        "control_response": ctrl_data,
        "save_response": save_response_compact,
        "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
    }


# =============================================================================
# Suravenir Oriadys — Préparation et mise en attente d'un versement programmé
# =============================================================================

_VP_PERIODICITIES = ("MENSUELLE", "TRIMESTRIELLE", "SEMESTRIELLE", "ANNUELLE")


def _oriadys_normalize_vp_date_iso(raw_date: str) -> str:
    txt = str(raw_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt):
        return f"{txt}T00:00:00.000Z"
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", txt):
        dt_obj = datetime.strptime(txt, "%d/%m/%Y")
        return dt_obj.strftime("%Y-%m-%dT00:00:00.000Z")
    if txt:
        return txt
    raise ValueError("La date d'effet du prochain prélèvement est requise.")


def _oriadys_fetch_vp_settings(
    ctx: dict,
    contract_meta: dict,
    timeout: int = 30,
) -> tuple[dict, dict]:
    """
    Appelle `settings-scheduled-payment` et retourne `(settings_json, mode_p)`
    pour la signature électronique à distance par prélèvement (`ELECTRONIQUE_A_DISTANCE`, `P`).
    """
    portal_url = ctx["portal_url"]
    headers = _oriadys_payment_headers(ctx)
    base_ids = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
    }

    r_set = ctx["session"].post(
        f"{portal_url}/o/arkea-rest-endpoint-payment-life/v1.0/settings-scheduled-payment",
        headers=headers,
        json=base_ids,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_set, "settings-scheduled-payment")
    settings_json = r_set.json() or {}
    pvp = settings_json.get("parametrageVP") or {}
    if not pvp:
        msgs = [
            m.get("libelleMessage")
            for m in (settings_json.get("listeMessage") or [])
            if m.get("libelleMessage")
        ]
        detail = " ; ".join(msgs) if msgs else "aucun paramétrage retourné"
        raise ValueError(f"Paramétrage de versement programmé indisponible sur Suravenir : {detail}")

    err_msgs = [
        m.get("libelleMessage")
        for m in (settings_json.get("listeMessage") or [])
        if str(m.get("niveauMessage") or "").upper() == "ERREUR" and m.get("libelleMessage")
    ]
    if err_msgs:
        raise ValueError("Paramétrage de versement programmé bloqué par Suravenir : " + " ; ".join(err_msgs))

    sig_sead = next(
        (x for x in (pvp.get("listeTypeSignature") or []) if x.get("typeSignature") == "ELECTRONIQUE_A_DISTANCE"),
        None,
    )
    if not sig_sead:
        raise ValueError(
            "La signature électronique à distance (SEAD) n'est pas autorisée pour les versements programmés sur ce contrat."
        )
    mode_p = next(
        (m for m in (sig_sead.get("listeModeReglement") or []) if m.get("codeModeReglement") == "P"),
        None,
    )
    if not mode_p:
        raise ValueError(
            "Le règlement par prélèvement en signature électronique à distance n'est pas disponible sur ce contrat."
        )
    return settings_json, mode_p


def _oriadys_upload_vp_attachment(
    ctx: dict,
    contract_meta: dict,
    montant_brut: float,
    filename: str,
    file_bytes: bytes,
    piece_type: str = "DIVERS",
    rang: int = 30,
    exchange_id: str | None = None,
    timeout: int = 60,
) -> str:
    """Envoie une pièce justificative PDF sur `upload-scheduled-payment-files` et retourne `exchangeId`."""
    clean_name = Path(str(filename or "justificatif.pdf")).name
    ext = clean_name.rsplit(".", 1)[-1].lower() if "." in clean_name else "pdf"
    encoded_doc = base64.b64encode(file_bytes).decode("ascii")
    payload = {
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
        "exchangeId": exchange_id,
        "rang": int(rang),
        "codeProduit": contract_meta["product_code"],
        "pieceJustificative": {
            "libelle": clean_name,
            "identifiantPiece": piece_type,
            "codePartenaire": str(ctx["partner_code"]),
            "identifiantPersonneExterne": contract_meta["external_person_id"],
            "rubrique": "JUSTIFICATIF_VE",
            "pieceComplementaire": False,
            "typeMime": "application/pdf" if ext == "pdf" else "application/octet-stream",
            "extension": ext,
            "document": encoded_doc,
            "nombreMinDocuments": 1,
            "nombreMaxDocuments": 1,
        },
        "codeModeReglement": "P",
        "montantBrut": round(float(montant_brut), 2),
    }

    resp = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/upload-scheduled-payment-files",
        headers=_oriadys_payment_headers(ctx),
        json=payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(resp, "upload-scheduled-payment-files", request_payload=payload)
    data = resp.json() or {}
    err_msgs = [
        m.get("libelleMessage")
        for m in (data.get("listeMessage") or [])
        if str(m.get("niveauMessage") or "").upper() == "ERREUR" and m.get("libelleMessage")
    ]
    if err_msgs:
        raise ValueError("Erreur lors de l'envoi de la pièce jointe VP : " + " | ".join(err_msgs))

    new_exchange_id = str(data.get("exchangeId") or exchange_id or "").strip()
    if not new_exchange_id:
        raise RuntimeError(f"Oriadys n'a pas retourné d'identifiant d'échange après l'upload de '{clean_name}'.")
    return new_exchange_id


def fetch_suravenir_vp_context(
    username: str,
    password: str,
    contract_reference: str,
    timeout: int = 30,
) -> dict:
    """
    Charge en lecture seule les paramètres de versement programmé Suravenir
    (VP en cours, périodicités et montants minimum, IBAN, frais, régime PER).
    """
    ctx = authenticate_oriadys_payment(username, password, timeout=timeout)
    contract_meta = _oriadys_fetch_contract_meta(ctx, contract_reference, timeout=timeout)
    settings_json, mode_p = _oriadys_fetch_vp_settings(ctx, contract_meta, timeout=timeout)
    pvp = settings_json.get("parametrageVP") or {}
    taux_info = (pvp.get("listeTauxFrais") or [{}])[0] or {}
    vp_en_cours = settings_json.get("versementProgrammeEnCours")
    has_active_vp = bool(
        isinstance(vp_en_cours, dict)
        and str(vp_en_cours.get("periodiciteVersement") or "").strip().upper() not in ("", "SUSPENDUE")
    )

    return {
        "contract_reference": contract_meta["contract_reference"],
        "external_person_id": contract_meta["external_person_id"],
        "product_code": contract_meta["product_code"],
        "product_label": contract_meta["product_label"],
        "cadre_fiscal": str(pvp.get("cadreFiscal") or "").strip(),
        "deductible_per": _oriadys_is_per_deductible_allowed(pvp),
        "taux_frais_min": float(taux_info.get("tauxMinimum") or 0.0),
        "taux_frais_max": float(taux_info.get("tauxMaximum") or 5.0),
        "taux_frais_standard": float(taux_info.get("tauxStandard") or 0.0),
        "liste_periodicites": pvp.get("listePeriodiciteParametrage") or [],
        "liste_iban": mode_p.get("listeIban") or [],
        "liste_regime_fiscal_per": pvp.get("listeRegimeFiscalPER") or [],
        "has_active_vp": has_active_vp,
        "versement_programme_en_cours": vp_en_cours,
        "date_effet_dernier_vp": settings_json.get("dateEffetDernierVP"),
    }


def prepare_and_save_suravenir_vp_draft(
    username: str,
    password: str,
    contract_reference: str,
    periodicite_versement: str,
    date_effet_prochain_versement: str,
    montant_brut: float,
    taux_frais: float = 0.0,
    repartition_fonds: list[dict] | None = None,
    iban_id: str | None = None,
    ajustement_vp: bool = False,
    per_deductible: bool | None = None,
    per_code_regime_fiscal: str | None = None,
    attachments: list[dict] | None = None,
    dry_run: bool = False,
    progress_callback=None,
    timeout: int = 45,
) -> dict:
    """
    Prépare et contrôle un versement programmé (mise en place ou modification) sur
    l'extranet Suravenir (Oriadys), puis le sauvegarde EN ATTENTE (`typeEnregistrement="MISE_EN_ATTENTE"`)
    sans jamais l'envoyer ni déclencher d'e-mail ou SMS au client.
    """
    total_steps = 6

    def _notify(step: int, message: str) -> None:
        if progress_callback is not None:
            progress_callback(step, total_steps, message)

    chosen_periodicity = str(periodicite_versement or "").strip().upper()
    if chosen_periodicity not in _VP_PERIODICITIES:
        raise ValueError(
            f"Périodicité invalide '{periodicite_versement}'. Valeurs attendues : {', '.join(_VP_PERIODICITIES)}."
        )

    date_effet_iso = _oriadys_normalize_vp_date_iso(date_effet_prochain_versement)

    gross = round(float(montant_brut or 0.0), 2)
    if gross <= 0:
        raise ValueError("Le montant brut du versement programmé doit être strictement positif.")

    fee_rate = round(float(taux_frais or 0.0), 4)
    if fee_rate < 0:
        raise ValueError("Le taux de frais ne peut pas être négatif.")

    active_alloc = [
        {
            "isin": str(f.get("isin") or f.get("Code ISIN") or "").strip().upper(),
            "nom": str(f.get("nom") or f.get("Support") or "").strip(),
            "type": str(f.get("type") or f.get("Type") or "").strip(),
            "pourcentage": round(float(f.get("pourcentage") or f.get("Versement (%)") or 0.0), 2),
        }
        for f in (repartition_fonds or [])
        if float(f.get("pourcentage") or f.get("Versement (%)") or 0.0) > 0
    ]
    if not active_alloc:
        raise ValueError("Sélectionnez au moins un support avec un pourcentage > 0 %.")

    total_pct = round(sum(f["pourcentage"] for f in active_alloc), 2)
    if abs(total_pct - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de répartition doit être égale à 100 % (actuellement {total_pct:.2f} %)."
        )

    _notify(1, "Authentification sur l'extranet Oriadys Suravenir...")
    ctx = authenticate_oriadys_payment(username, password, timeout=min(timeout, 30))

    _notify(2, f"Lecture des caractéristiques du contrat '{contract_reference}'...")
    contract_meta = _oriadys_fetch_contract_meta(ctx, contract_reference, timeout=min(timeout, 30))

    _notify(3, "Chargement des règles de versement programmé et des IBAN...")
    settings_json, mode_p = _oriadys_fetch_vp_settings(ctx, contract_meta, timeout=min(timeout, 30))
    pvp = settings_json.get("parametrageVP") or {}
    cadre_fiscal = str(pvp.get("cadreFiscal") or "").strip().upper()
    vp_en_cours = settings_json.get("versementProgrammeEnCours")
    has_active_vp = bool(
        isinstance(vp_en_cours, dict)
        and str(vp_en_cours.get("periodiciteVersement") or "").strip().upper() not in ("", "SUSPENDUE")
    )

    periodicities = pvp.get("listePeriodiciteParametrage") or []
    if periodicities:
        per_obj = next(
            (p for p in periodicities if str(p.get("periodicite") or "").strip().upper() == chosen_periodicity),
            None,
        )
        if not per_obj:
            allowed_labels = [str(p.get("periodicite") or "") for p in periodicities if p.get("periodicite")]
            raise ValueError(
                f"La périodicité '{chosen_periodicity}' n'est pas autorisée sur ce contrat "
                f"(autorisées : {', '.join(allowed_labels)})."
            )
        min_gross = float(per_obj.get("montantMinimum") or 0.0)
        if min_gross > 0 and gross < min_gross:
            raise ValueError(
                f"Le montant brut ({gross:.2f} €) est inférieur au minimum Suravenir ({min_gross:.2f} €) "
                f"pour la périodicité {chosen_periodicity}."
            )

    taux_info = (pvp.get("listeTauxFrais") or [{}])[0] or {}
    min_fee = float(taux_info.get("tauxMinimum") or 0.0)
    max_fee = float(taux_info.get("tauxMaximum") or 5.0)
    if fee_rate < min_fee or fee_rate > max_fee:
        raise ValueError(
            f"Le taux de frais ({fee_rate:.2f} %) doit être compris entre {min_fee:.2f} % et {max_fee:.2f} %."
        )

    ibans = mode_p.get("listeIban") or []
    if not ibans:
        raise ValueError("Aucun IBAN de prélèvement n'est enregistré sur ce contrat Suravenir.")
    chosen_iban = None
    if iban_id:
        chosen_iban = next((ib for ib in ibans if str(ib.get("idIban")) == str(iban_id)), None)
    if chosen_iban is None:
        chosen_iban = ibans[0]

    _notify(4, "Récupération des supports éligibles au versement programmé sur Suravenir...")
    headers = _oriadys_payment_headers(ctx)
    r_sup = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/list-supports-scheduled-payment",
        headers=headers,
        json={
            "identifiantPersonneExterne": contract_meta["external_person_id"],
            "referenceContrat": contract_meta["contract_reference"],
            "codePartenaire": str(ctx["partner_code"]),
            "applicationId": str(ctx.get("application_id") or "PV"),
            "compartiment": None,
        },
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_sup, "list-supports-scheduled-payment")
    oriadys_supports = (r_sup.json() or {}).get("listeSupport") or []
    if not oriadys_supports:
        raise RuntimeError("Oriadys Suravenir n'a retourné aucun support éligible pour ce versement programmé.")

    matched_by_isin: dict[str, dict] = {}
    summary_supports: list[dict] = []
    for fund_req in active_alloc:
        sup = _match_fund_in_oriadys_supports(fund_req, oriadys_supports)
        if sup is None:
            raise ValueError(
                f"Le support '{fund_req['nom']} ({fund_req['isin']})' est introuvable ou non éligible "
                "aux versements programmés sur l'extranet Suravenir pour ce contrat."
            )
        sup_isin = str(sup.get("codeISIN") or "").strip().upper()
        if sup_isin in matched_by_isin:
            new_pct = round(matched_by_isin[sup_isin]["pourcentageRepartition"] + fund_req["pourcentage"], 2)
            matched_by_isin[sup_isin]["pourcentageRepartition"] = _oriadys_json_number(new_pct)
        else:
            sup_copy = json.loads(json.dumps(sup))
            sup_copy["pourcentageRepartition"] = _oriadys_json_number(fund_req["pourcentage"])
            matched_by_isin[sup_isin] = sup_copy

        summary_supports.append(
            {
                "Support": str(sup.get("libelleSupport") or fund_req["nom"]).strip(),
                "Code ISIN Suravenir": sup_isin,
                "Catégorie": str((sup.get("categorieSupport") or {}).get("libelleCategorie") or "").strip(),
                "Versement (%)": fund_req["pourcentage"],
            }
        )

    selected_supports = list(matched_by_isin.values())

    per_allowed = _oriadys_is_per_deductible_allowed(pvp)
    effective_per_deductible = per_allowed if per_deductible is None else (bool(per_deductible) and per_allowed)

    carac_per: dict = {
        "deductibiliteVersement": False,
        "absencePrecisionClient": False,
    }
    if effective_per_deductible:
        regimes = pvp.get("listeRegimeFiscalPER") or []
        reg_obj = None
        if per_code_regime_fiscal:
            reg_obj = next(
                (r for r in regimes if str(r.get("codeRegimeFiscal")) == str(per_code_regime_fiscal)),
                None,
            )
        if reg_obj is None:
            reg_obj = next(
                (r for r in regimes if str(r.get("codeRegimeFiscal")) == "1"),
                regimes[0] if regimes else None,
            )
        carac_per = {
            "deductibiliteVersement": True,
            "absencePrecisionClient": False,
        }
        if reg_obj:
            carac_per["codeRegimeFiscal"] = reg_obj["codeRegimeFiscal"]
            carac_per["libelleRegimeFiscal"] = reg_obj.get("libelleRegimeFiscal", "")

    investor_profile_code = _oriadys_resolve_investor_profile_code(
        ctx=ctx,
        contract_meta=contract_meta,
        settings_json=settings_json,
        timeout=min(timeout, 20),
    )

    # IMPORTANT : ne pas inclure `montantNet` (cf. cloneAndCleanVPAmount dans le portlet Oriadys)
    versement_programme_obj = {
        "periodiciteVersement": chosen_periodicity,
        "dateEffetProchainVersement": date_effet_iso,
        "ajustementVP": bool(ajustement_vp),
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
        "codeModeReglement": "P",
        "iban": chosen_iban,
        "montantBrut": _oriadys_json_number(gross),
        "tauxFrais": {"tauxFrais": fee_rate, "typeTauxFrais": "STANDARD"},
        "dequalificationVolontaireDSK": False,
        "conseilInvestissement": {
            "codeProfilInvestisseur": investor_profile_code,
            "refusConseilDistributeur": False,
        },
        "caracteristiquesPER": carac_per,
        "listeSupport": selected_supports,
    }

    _notify(5, "Contrôle métier des règles Suravenir (`control-entry-vp`)...")
    control_types = [
        "DATES",
        "MONTANTS",
        "PERIODICITE",
        "PROPO",
        "IBAN",
        "CHOIX_SUPPORTS",
        "REPARTITION_SUPPORTS",
    ]
    if cadre_fiscal == "PERIN":
        control_types.append("CARACTERISTIQUES_PER")

    ctrl_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
        "listeTypeControle": control_types,
        "versementProgramme": versement_programme_obj,
    }
    r_ctrl = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/control-entry-vp",
        headers=headers,
        json=ctrl_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_ctrl, "control-entry-vp", request_payload=ctrl_payload)
    ctrl_data = r_ctrl.json() or {}
    ctrl_errors = [
        e
        for e in (ctrl_data.get("listeErreurControle") or [])
        if str(e.get("codeMessage") or "").strip() != "4F9136"
    ]
    if ctrl_errors:
        err_labels = [
            str(e.get("libelle") or e.get("code") or e)
            for e in ctrl_errors
        ]
        raise ValueError("Erreur(s) de contrôle Suravenir : " + " | ".join(err_labels))

    iban_masked = (
        f"{chosen_iban.get('codePays', 'FR')}{chosen_iban.get('codeControle', '')} "
        f"{chosen_iban.get('numeroBban', '')}"
    ).strip()
    montant_net_estime = round(gross * (1.0 - fee_rate / 100.0), 2)

    clients_contrats_url = ORIADYS_CLIENTS_CONTRATS_URL or f"{ctx['portal_url']}/clients-contrats"
    orig_op = "MODIFICATION" if has_active_vp else "CREATION"
    redirect_target = (
        f"{clients_contrats_url}"
        f"?rp_portletId=com_arkea_suravenir_portal_common_payment_PaymentPortlet"
        f"&rp_typeEvent=RETOUR_SIGNATURE_VERSEMENT_PROGRAMME"
        f"&rp_originalTypeEvent=MEP_VERSEMENT_PROGRAMME"
        f"&rp_operationNumber="
        f"&rp_originalEventOperation={orig_op}"
        f"&rp_from=com_arkea_suravenir_portal_common_person_management_PersonManagementPortlet"
        f"&rp_previousFrom=undefined"
        f"&rp_personId={urllib.parse.quote(contract_meta['external_person_id'], safe='')}"
        f"&rp_partnerCode={urllib.parse.quote(str(ctx['partner_code']), safe='')}"
        f"&rp_contractReference={urllib.parse.quote(contract_meta['contract_reference'], safe='')}"
        f"&rp_productCode={urllib.parse.quote(contract_meta['product_code'], safe='')}"
    )
    callback_base = ctx.get("callback_url") or f"{ctx['portal_url']}/web/partenaire/callback"
    url_retour = f"{callback_base}?redirect={urllib.parse.quote(redirect_target, safe='')}"

    # SÉCURITÉ : toujours MISE_EN_ATTENTE (ne déclenche ni e-mail ni SMS client)
    save_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
        "exchangeId": None,
        "versementProgramme": versement_programme_obj,
        "referenceMouvementExterne": None,
        "identifiantEneUpload": None,
        "urlRetourSignatureElectronique": url_retour,
        "typeEnregistrement": "MISE_EN_ATTENTE",
    }

    if dry_run:
        return {
            "saved": False,
            "dry_run": True,
            "registration_type": "MISE_EN_ATTENTE",
            "operation_mode": orig_op,
            "contract_reference": contract_meta["contract_reference"],
            "external_person_id": contract_meta["external_person_id"],
            "product_code": contract_meta["product_code"],
            "product_label": contract_meta["product_label"],
            "cadre_fiscal": cadre_fiscal,
            "investor_profile_code": investor_profile_code,
            "per_deductible": effective_per_deductible,
            "periodicite": chosen_periodicity,
            "date_effet_prochain_versement": date_effet_iso,
            "ajustement_vp": bool(ajustement_vp),
            "montant_brut": gross,
            "taux_frais": fee_rate,
            "montant_net_estime": montant_net_estime,
            "iban_masked": iban_masked,
            "supports": summary_supports,
            "control_response": ctrl_data,
            "save_payload_preview": save_payload,
            "save_response": None,
            "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
        }

    exchange_id: str | None = None
    if attachments:
        _notify(6, "Envoi des pièces jointes puis mise en attente sur Suravenir...")
        next_rank_by_type = {"RIB": 10, "ORIGINE_FONDS": 20, "DIVERS": 30}
        for att in attachments:
            att_bytes = att.get("content") or b""
            if not att_bytes:
                continue
            p_type = str(att.get("piece_type") or "DIVERS").strip().upper()
            if p_type not in next_rank_by_type:
                p_type = "DIVERS"
            rang = next_rank_by_type[p_type]
            next_rank_by_type[p_type] = rang + 1
            exchange_id = _oriadys_upload_vp_attachment(
                ctx=ctx,
                contract_meta=contract_meta,
                montant_brut=gross,
                filename=str(att.get("filename") or "piece_jointe.pdf"),
                file_bytes=att_bytes,
                piece_type=p_type,
                rang=rang,
                exchange_id=exchange_id,
                timeout=timeout,
            )
    else:
        _notify(6, "Sauvegarde en attente (`MISE_EN_ATTENTE`, non envoyée) sur Suravenir...")

    save_payload["exchangeId"] = exchange_id
    save_payload["identifiantEneUpload"] = exchange_id

    r_save = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/save-scheduled-payment",
        headers=headers,
        json=save_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_save, "save-scheduled-payment", request_payload=save_payload)
    save_data = r_save.json() or {}
    save_errors = [
        m.get("libelleMessage")
        for m in (save_data.get("listeMessage") or [])
        if str(m.get("niveauMessage") or "").upper() == "ERREUR" and m.get("libelleMessage")
    ]
    if save_errors:
        raise ValueError("Erreur(s) lors de la mise en attente VP Suravenir : " + " | ".join(save_errors))

    donnees_edition = save_data.get("donneesEdition") or {}
    versement_edition = donnees_edition.get("versementEdition") or {}
    cle_cro_mouvement = str(donnees_edition.get("cleCroMouvement") or "").strip()
    rum = str(versement_edition.get("identifiantReferenceUniqueMandat") or "").strip()

    edition_pdf_bytes: bytes | None = None
    raw_pdf_b64 = save_data.get("editionPdf")
    if isinstance(raw_pdf_b64, str) and raw_pdf_b64.strip():
        try:
            edition_pdf_bytes = base64.b64decode(raw_pdf_b64.strip())
        except Exception:
            edition_pdf_bytes = None

    safe_ref = re.sub(r"[^A-Za-z0-9_-]+", "_", contract_meta["contract_reference"]).strip("_")
    edition_pdf_filename = f"Recapitulatif_VP_Suravenir_{safe_ref}.pdf"
    save_response_compact = {k: v for k, v in save_data.items() if k != "editionPdf"}

    return {
        "saved": True,
        "dry_run": False,
        "registration_type": "MISE_EN_ATTENTE",
        "operation_mode": orig_op,
        "contract_reference": contract_meta["contract_reference"],
        "external_person_id": contract_meta["external_person_id"],
        "product_code": contract_meta["product_code"],
        "product_label": contract_meta["product_label"],
        "cadre_fiscal": cadre_fiscal,
        "investor_profile_code": investor_profile_code,
        "per_deductible": effective_per_deductible,
        "periodicite": chosen_periodicity,
        "date_effet_prochain_versement": date_effet_iso,
        "ajustement_vp": bool(ajustement_vp),
        "montant_brut": gross,
        "taux_frais": fee_rate,
        "montant_net_estime": montant_net_estime,
        "iban_masked": iban_masked,
        "exchange_id": exchange_id,
        "cle_cro_mouvement": cle_cro_mouvement,
        "rum": rum,
        "edition_pdf_bytes": edition_pdf_bytes,
        "edition_pdf_filename": edition_pdf_filename,
        "supports": summary_supports,
        "control_response": ctrl_data,
        "save_response": save_response_compact,
        "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
    }


def suspend_suravenir_vp_draft(
    username: str,
    password: str,
    contract_reference: str,
    dry_run: bool = False,
    timeout: int = 30,
) -> dict:
    """
    Prépare et met EN ATTENTE (`MISE_EN_ATTENTE`) la suspension des versements programmés
    d'un contrat sur Oriadys Suravenir, sans jamais déclencher d'envoi client.
    """
    ctx = authenticate_oriadys_payment(username, password, timeout=timeout)
    contract_meta = _oriadys_fetch_contract_meta(ctx, contract_reference, timeout=timeout)
    settings_json, _mode_p = _oriadys_fetch_vp_settings(ctx, contract_meta, timeout=timeout)
    vp_en_cours = settings_json.get("versementProgrammeEnCours")
    has_active_vp = bool(
        isinstance(vp_en_cours, dict)
        and str(vp_en_cours.get("periodiciteVersement") or "").strip().upper() not in ("", "SUSPENDUE")
    )
    if not has_active_vp:
        raise ValueError("Aucun versement programmé actif n'est en cours sur ce contrat Suravenir.")

    clients_contrats_url = ORIADYS_CLIENTS_CONTRATS_URL or f"{ctx['portal_url']}/clients-contrats"
    redirect_target = (
        f"{clients_contrats_url}"
        f"?rp_portletId=com_arkea_suravenir_portal_common_payment_PaymentPortlet"
        f"&rp_typeEvent=RETOUR_SIGNATURE_VERSEMENT_PROGRAMME"
        f"&rp_originalTypeEvent=MEP_VERSEMENT_PROGRAMME"
        f"&rp_operationNumber="
        f"&rp_originalEventOperation=SUSPENSION"
        f"&rp_from=com_arkea_suravenir_portal_common_person_management_PersonManagementPortlet"
        f"&rp_previousFrom=undefined"
        f"&rp_personId={urllib.parse.quote(contract_meta['external_person_id'], safe='')}"
        f"&rp_partnerCode={urllib.parse.quote(str(ctx['partner_code']), safe='')}"
        f"&rp_contractReference={urllib.parse.quote(contract_meta['contract_reference'], safe='')}"
        f"&rp_productCode={urllib.parse.quote(contract_meta['product_code'], safe='')}"
    )
    callback_base = ctx.get("callback_url") or f"{ctx['portal_url']}/web/partenaire/callback"
    url_retour = f"{callback_base}?redirect={urllib.parse.quote(redirect_target, safe='')}"

    # SÉCURITÉ : toujours MISE_EN_ATTENTE
    suspend_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "codePartenaire": str(ctx["partner_code"]),
        "applicationId": str(ctx.get("application_id") or "PV"),
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
        "urlRetourSignatureElectronique": url_retour,
        "typeEnregistrement": "MISE_EN_ATTENTE",
    }
    if dry_run:
        return {
            "saved": False,
            "dry_run": True,
            "registration_type": "MISE_EN_ATTENTE",
            "contract_reference": contract_meta["contract_reference"],
            "suspend_payload_preview": suspend_payload,
            "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
        }

    resp = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-payment-life/v1.0/suspend-scheduled-payment",
        headers=_oriadys_payment_headers(ctx),
        json=suspend_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(resp, "suspend-scheduled-payment", request_payload=suspend_payload)
    data = resp.json() or {}
    err_msgs = [
        m.get("libelleMessage")
        for m in (data.get("listeMessage") or [])
        if str(m.get("niveauMessage") or "").upper() == "ERREUR" and m.get("libelleMessage")
    ]
    if err_msgs:
        raise ValueError("Erreur(s) lors de la suspension VP Suravenir : " + " | ".join(err_msgs))

    donnees_edition = data.get("donneesEdition") or {}
    cle_cro_mouvement = str(donnees_edition.get("cleCroMouvement") or "").strip()
    edition_pdf_bytes: bytes | None = None
    raw_pdf_b64 = data.get("editionPdf")
    if isinstance(raw_pdf_b64, str) and raw_pdf_b64.strip():
        try:
            edition_pdf_bytes = base64.b64decode(raw_pdf_b64.strip())
        except Exception:
            edition_pdf_bytes = None

    safe_ref = re.sub(r"[^A-Za-z0-9_-]+", "_", contract_meta["contract_reference"]).strip("_")
    return {
        "saved": True,
        "dry_run": False,
        "registration_type": "MISE_EN_ATTENTE",
        "contract_reference": contract_meta["contract_reference"],
        "cle_cro_mouvement": cle_cro_mouvement,
        "edition_pdf_bytes": edition_pdf_bytes,
        "edition_pdf_filename": f"Recapitulatif_Suspension_VP_Suravenir_{safe_ref}.pdf",
        "save_response": {k: v for k, v in data.items() if k != "editionPdf"},
        "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
    }


# =============================================================================
# Suravenir Oriadys — Préparation et mise en attente d'un arbitrage
# =============================================================================

_ORIADYS_ARBITRATION_CTX_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_ORIADYS_ARBITRATION_CACHE_TTL_SECONDS = 420.0


def authenticate_oriadys_arbitration(
    username: str,
    password: str,
    timeout: int = 30,
    force_refresh: bool = False,
) -> dict:
    """
    Authentifie l'utilisateur sur Oriadys Suravenir pour le portlet d'arbitrage
    (`ArbitrationPortlet`) et récupère deux jetons OAuth2 PKCE sur la même session Liferay :
    - `access_token` (client `ArbitrationPortlet`) pour `/o/arkea-rest-endpoint-arbitration/v1.0/*` et `/person2`
    - `contract_access_token` (client `LifeConsultationPortlet`) pour `/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/*`
    """
    clean_user = (username or "").strip()
    pw_hash = hashlib.sha256((password or "").encode("utf-8")).hexdigest()
    cache_key = (clean_user, pw_hash)
    now_ts = time.monotonic()

    if not force_refresh and cache_key in _ORIADYS_ARBITRATION_CTX_CACHE:
        cached_at, cached_ctx = _ORIADYS_ARBITRATION_CTX_CACHE[cache_key]
        if (now_ts - cached_at) < _ORIADYS_ARBITRATION_CACHE_TTL_SECONDS:
            return cached_ctx
    elif force_refresh:
        _ORIADYS_ARBITRATION_CTX_CACHE.pop(cache_key, None)

    sess, cc_html, plid, group_id = _oriadys_liferay_login(clean_user, password, timeout=timeout)
    lp_arb = _oriadys_extract_portlet_params(
        cc_html,
        "com_arkea_suravenir_portal_common_arbitration_ArbitrationPortlet",
    )
    lp_lc = _oriadys_extract_portlet_params(
        cc_html,
        "com_arkea_suravenir_portal_common_life_consultation_LifeConsultationPortlet",
    )

    portal_url = str(lp_arb.get("portalUrl") or lp_lc.get("portalUrl") or ORIADYS_BASE_URL).rstrip("/")
    arb_client_id = str(lp_arb.get("clientId") or "id-be39285a-6d86-4211-b92b-49449353c")
    lc_client_id = str(lp_lc.get("clientId") or "id-d0911cf6-926a-b386-9e52-995c71d5aa61")

    partner_code = str(lp_arb.get("userPartnerCode") or lp_lc.get("partnerCode") or "00344")
    application_id = str(lp_arb.get("applicationId") or "PA")
    callback_url = str(lp_arb.get("callbackURL") or f"{portal_url}/web/partenaire/callback")
    can_free_arbitration = bool(lp_arb.get("hasPermissionEa2DrgGt", True))

    access_token = _oriadys_oauth2_pkce_token(sess, portal_url, arb_client_id, timeout=timeout)
    contract_access_token = _oriadys_oauth2_pkce_token(sess, portal_url, lc_client_id, timeout=timeout)

    ctx = {
        "session": sess,
        "access_token": access_token,
        "contract_access_token": contract_access_token,
        "portal_url": portal_url,
        "partner_code": partner_code,
        "application_id": application_id,
        "callback_url": callback_url,
        "can_free_arbitration": can_free_arbitration,
        "group_id": group_id,
        "plid": plid,
        "username": clean_user,
        "password": password,
        "_cache_key": cache_key,
    }
    _ORIADYS_ARBITRATION_CTX_CACHE[cache_key] = (time.monotonic(), ctx)
    return ctx


def _oriadys_arbitration_headers(ctx: dict, extra: dict | None = None) -> dict:
    """En-têtes HTTP standards pour les endpoints `/o/arkea-rest-endpoint-arbitration/v1.0/*`."""
    merged_extra = {
        "APPLICATION_ID": str(ctx.get("application_id") or "PA"),
        "PARTNER_CODE": str(ctx["partner_code"]),
    }
    if extra:
        merged_extra.update(extra)
    return _oriadys_payment_headers(ctx, extra=merged_extra)


def _oriadys_fetch_arbitration_contract_meta(
    ctx: dict,
    contract_reference: str,
    timeout: int = 30,
) -> dict:
    """Récupère les métadonnées Oriadys du contrat avec le jeton `LifeConsultationPortlet`."""
    ref_clean = str(contract_reference or "").strip()
    if not ref_clean:
        raise ValueError("La référence du contrat Suravenir est requise.")
    ref_enc = urllib.parse.quote(ref_clean, safe="")
    url = f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_enc}"
    lc_ctx = {**ctx, "access_token": ctx.get("contract_access_token") or ctx["access_token"]}
    params = {"partnerCode": str(ctx["partner_code"])}
    resp = ctx["session"].get(
        url,
        headers=_oriadys_payment_headers(lc_ctx),
        params=params,
        timeout=timeout,
    )
    if resp.status_code in (401, 403) and ctx.get("username") and ctx.get("password"):
        cache_key = ctx.get("_cache_key")
        if cache_key:
            _ORIADYS_ARBITRATION_CTX_CACHE.pop(cache_key, None)
        refreshed = authenticate_oriadys_arbitration(
            ctx["username"],
            ctx["password"],
            timeout=timeout,
            force_refresh=True,
        )
        ctx.update(refreshed)
        lc_ctx = {**ctx, "access_token": ctx.get("contract_access_token") or ctx["access_token"]}
        resp = ctx["session"].get(
            f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_enc}",
            headers=_oriadys_payment_headers(lc_ctx),
            params=params,
            timeout=timeout,
        )
    _raise_oriadys_http_error(resp, "contract-details")
    data = resp.json() or {}
    ext_pid = next(
        (
            str(part["externalPersonId"]).strip()
            for part in (data.get("contractParticipants") or [])
            if part.get("externalPersonId")
        ),
        "",
    )
    if not ext_pid:
        raise RuntimeError(
            f"Impossible d'identifier le souscripteur (`externalPersonId`) pour le contrat Suravenir '{ref_clean}'."
        )
    product = data.get("product") or {}
    return {
        "contract_reference": ref_clean,
        "external_person_id": ext_pid,
        "product_code": str(product.get("productCode") or "").strip(),
        "product_label": str(product.get("productLabel") or "").strip(),
        "bipoche": bool(product.get("bipocheManagementIndicator")),
    }


def _oriadys_arbitration_extract_errors(data: dict) -> list[str]:
    """Extrait les messages d'erreur fonctionnels d'une réponse `/arkea-rest-endpoint-arbitration/v1.0/*`."""
    errors: list[str] = []
    for err in (data.get("listeMessagesErreur") or []):
        if isinstance(err, dict):
            msg = str(err.get("libelleMessage") or err.get("libelle") or err.get("message") or "").strip()
        else:
            msg = str(err or "").strip()
        if msg and msg not in errors:
            errors.append(msg)
    for m in (data.get("listeMessages") or []):
        if isinstance(m, dict) and str(m.get("niveauMessage") or "").upper() == "ERREUR":
            msg = str(m.get("libelleMessage") or m.get("libelle") or "").strip()
            if msg and msg not in errors:
                errors.append(msg)
    return errors


def _match_fund_in_oriadys_arbitration_supports(fund_req: dict, supports: list[dict]) -> dict | None:
    """
    Apparie un support demandé (`{isin, nom, type}`) avec un élément de `listeSupports`
    retourné par `output-support-list` ou `input-support-list` sur Oriadys Suravenir.
    """
    req_isin = str(fund_req.get("isin") or "").strip().upper()
    req_nom = str(fund_req.get("nom") or "").strip()
    req_type = str(fund_req.get("type") or "").strip()
    req_nom_norm = _normalize_fund_label(req_nom)

    if req_isin:
        for sup in supports:
            if str(sup.get("codeISIN") or "").strip().upper() == req_isin:
                return sup

    if req_nom_norm:
        for sup in supports:
            if _normalize_fund_label(sup.get("libelleSupport")) == req_nom_norm:
                return sup

    is_euro = (
        "euro" in _normalize_fund_label(req_type)
        or "fonds euro" in req_nom_norm
        or "actif general" in req_nom_norm
        or req_isin in {"QUA000001322", "VIE00000CESR", "SUR000004095"}
    )
    if is_euro:
        euro_sups = [
            sup
            for sup in supports
            if str(sup.get("typeSupport") or "").strip().upper() == "FONDS_EURO"
            or str((sup.get("categorieSupport") or {}).get("codeCategorie") or "").strip().upper() == "FF"
        ]
        if len(euro_sups) == 1:
            return euro_sups[0]
        if len(euro_sups) > 1 and req_nom_norm:
            req_tokens = set(re.findall(r"[a-z0-9]+", req_nom_norm)) - {"fonds", "euro", "support", "en"}
            best_sup = None
            best_score = -1
            for es in euro_sups:
                es_tokens = set(re.findall(r"[a-z0-9]+", _normalize_fund_label(es.get("libelleSupport"))))
                score = len(req_tokens & es_tokens)
                if score > best_score:
                    best_score = score
                    best_sup = es
            if best_sup is not None:
                return best_sup
    return None


def fetch_suravenir_arbitrage_context(
    username: str,
    password: str,
    contract_reference: str,
    timeout: int = 45,
) -> dict:
    """
    Charge en lecture seule les paramètres d'arbitrage Suravenir
    (`output-support-list` : soldes arbitrables, montant minimum d'arbitrage,
    nombre d'arbitrages gratuits restants, types de signature autorisés).
    """
    ctx = authenticate_oriadys_arbitration(username, password, timeout=timeout)
    contract_meta = _oriadys_fetch_arbitration_contract_meta(ctx, contract_reference, timeout=timeout)
    today_ymd = datetime.now().strftime("%Y-%m-%d")
    headers = _oriadys_arbitration_headers(ctx)
    req_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "typeArbitrage": "ARBITRAGE",
        "dateOperation": today_ymd,
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
    }
    r_out = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-arbitration/v1.0/output-support-list",
        headers=headers,
        json=req_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_out, "output-support-list", request_payload=req_payload)
    out_data = r_out.json() or {}
    out_errors = _oriadys_arbitration_extract_errors(out_data)
    if out_errors:
        raise ValueError("Blocage Suravenir sur ce contrat : " + " | ".join(out_errors))

    return {
        "contract_reference": contract_meta["contract_reference"],
        "external_person_id": contract_meta["external_person_id"],
        "product_code": contract_meta["product_code"],
        "product_label": contract_meta["product_label"] or str(out_data.get("libelleProduit") or "").strip(),
        "date_operation": today_ymd,
        "montant_minimum_arbitrage": float(out_data.get("montantMinimumArbitrage") or 0.0),
        "nombre_arbitrage_gratuit": int(out_data.get("nombreArbitrageGratuit") or 0),
        "liste_arbitrage_gratuit": out_data.get("listeArbitrageGratuitContrat") or [],
        "liste_type_signature": out_data.get("listeTypeSignature") or [],
        "can_free_arbitration": bool(ctx.get("can_free_arbitration", True)),
        "output_supports": out_data.get("listeSupports") or [],
        "messages": [
            m.get("libelleMessage")
            for m in (out_data.get("listeMessages") or [])
            if isinstance(m, dict) and m.get("libelleMessage")
        ],
    }


def prepare_and_save_suravenir_arbitrage_draft(
    username: str,
    password: str,
    contract_reference: str,
    supports_desinvestissement: list[dict],
    supports_reinvestissement: list[dict],
    arbitrage_gratuit: bool = False,
    dry_run: bool = False,
    progress_callback=None,
    timeout: int = 60,
) -> dict:
    """
    Prépare et contrôle un arbitrage sur l'extranet Suravenir (Oriadys),
    puis crée la demande EN ATTENTE (`typeAction="MISE_EN_ATTENTE"`,
    `typeArbitrage="PROPOSITION"`, `typeSignature="ELECTRONIQUE_A_DISTANCE"`)
    sans jamais l'envoyer au client (aucun mail/SMS déclenché).
    Lorsque `dry_run=True`, s'arrête après `control-arbitration`.
    """
    def _notify(step: int, total: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total, message)

    active_out = [
        {
            "isin": str(f.get("isin") or "").strip().upper(),
            "nom": str(f.get("nom") or "").strip(),
            "type": str(f.get("type") or "").strip(),
            "pourcentage": round(float(f.get("pourcentage") or 0.0), 2),
        }
        for f in (supports_desinvestissement or [])
        if float(f.get("pourcentage") or 0.0) > 0
    ]
    if not active_out:
        raise ValueError("Aucun support à désinvestir (> 0 %) n'a été sélectionné.")
    for f_out in active_out:
        if f_out["pourcentage"] > 100.0 + 1e-6:
            raise ValueError(
                f"Le pourcentage de désinvestissement de '{f_out['nom'] or f_out['isin']}' dépasse 100 %."
            )

    active_in = [
        {
            "isin": str(f.get("isin") or "").strip().upper(),
            "nom": str(f.get("nom") or "").strip(),
            "type": str(f.get("type") or "").strip(),
            "pourcentage": round(float(f.get("pourcentage") or 0.0), 2),
        }
        for f in (supports_reinvestissement or [])
        if float(f.get("pourcentage") or 0.0) > 0
    ]
    if not active_in:
        raise ValueError("Aucun support à réinvestir (> 0 %) n'a été sélectionné.")

    total_in_pct = sum(f["pourcentage"] for f in active_in)
    if abs(total_in_pct - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de réinvestissement doit être égale à 100 % (actuellement {total_in_pct:.2f} %)."
        )
    scaled_in = [round(f["pourcentage"] / total_in_pct * 100.0, 2) for f in active_in]
    diff_in = round(100.0 - sum(scaled_in), 2)
    if diff_in != 0.0 and scaled_in:
        idx_max = max(range(len(scaled_in)), key=lambda i: scaled_in[i])
        scaled_in[idx_max] = round(scaled_in[idx_max] + diff_in, 2)
    for f_in, p_in in zip(active_in, scaled_in):
        f_in["pourcentage"] = p_in

    total_steps = 5 if dry_run else 6
    _notify(1, total_steps, "Authentification sur l'extranet Oriadys Suravenir...")
    ctx = authenticate_oriadys_arbitration(username, password, timeout=timeout)

    _notify(2, total_steps, f"Récupération des caractéristiques du contrat {contract_reference}...")
    contract_meta = _oriadys_fetch_arbitration_contract_meta(ctx, contract_reference, timeout=timeout)

    today_ymd = datetime.now().strftime("%Y-%m-%d")
    headers = _oriadys_arbitration_headers(ctx)

    _notify(3, total_steps, "Récupération des supports arbitrables et vérification du désinvestissement...")
    out_req_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "typeArbitrage": "ARBITRAGE",
        "dateOperation": today_ymd,
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
    }
    r_out = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-arbitration/v1.0/output-support-list",
        headers=headers,
        json=out_req_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_out, "output-support-list", request_payload=out_req_payload)
    out_data = r_out.json() or {}
    out_errors = _oriadys_arbitration_extract_errors(out_data)
    if out_errors:
        raise ValueError("Blocage Suravenir sur ce contrat : " + " | ".join(out_errors))

    sig_types = out_data.get("listeTypeSignature") or []
    if sig_types and "ELECTRONIQUE_A_DISTANCE" not in sig_types:
        raise ValueError(
            "La signature électronique à distance (SEAD) n'est pas autorisée en arbitrage sur ce contrat Suravenir."
        )

    out_supports = out_data.get("listeSupports") or []
    if not out_supports:
        raise RuntimeError("Oriadys Suravenir n'a retourné aucun support disponible à la sortie.")

    selected_out_by_key: dict[tuple[str, str], dict] = {}
    summary_out: list[dict] = []
    montant_brut_estime = 0.0
    for f_out in active_out:
        sup = _match_fund_in_oriadys_arbitration_supports(f_out, out_supports)
        if sup is None:
            raise ValueError(
                f"Le support à désinvestir '{f_out['nom']} ({f_out['isin']})' est introuvable sur ce contrat Suravenir."
            )
        solde_arb = float(sup.get("montantSoldeArbitrable") or 0.0)
        if solde_arb <= 0:
            raise ValueError(
                f"Le support '{sup.get('libelleSupport') or f_out['nom']}' a un solde arbitrable nul sur Suravenir."
            )
        sup_isin = str(sup.get("codeISIN") or "").strip().upper()
        comp = str(sup.get("compartiment") or "LIBRE").strip()
        key = (sup_isin, comp)
        pct_val = f_out["pourcentage"]
        if key in selected_out_by_key:
            merged_pct = min(100.0, round(float(selected_out_by_key[key]["pourcentageRepartitionVente"]) + pct_val, 2))
            selected_out_by_key[key]["pourcentageRepartitionVente"] = _oriadys_json_number(merged_pct)
        else:
            selected_out_by_key[key] = {
                "codeISIN": sup_isin,
                "compartiment": comp,
                "typeRepartition": "POURCENTAGE",
                "pourcentageRepartitionVente": _oriadys_json_number(pct_val),
                "montantVente": 0,
                "nombrePartsVente": 0,
            }
        est_eur = round(solde_arb * pct_val / 100.0, 2)
        montant_brut_estime = round(montant_brut_estime + est_eur, 2)
        summary_out.append(
            {
                "Support": str(sup.get("libelleSupport") or f_out["nom"]).strip(),
                "Code ISIN Suravenir": sup_isin,
                "Solde arbitrable (€)": round(solde_arb, 2),
                "Désinvest (%)": pct_val,
                "Montant estimé (€)": est_eur,
            }
        )

    selected_out = list(selected_out_by_key.values())
    min_arb = float(out_data.get("montantMinimumArbitrage") or 0.0)
    if min_arb > 0 and montant_brut_estime < min_arb:
        raise ValueError(
            f"Le montant estimé de l'arbitrage ({montant_brut_estime:,.2f} €) est inférieur au minimum Suravenir ({min_arb:,.2f} €)."
        )

    _notify(4, total_steps, "Récupération des supports éligibles au réinvestissement et frais...")
    in_req_payload = {
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "typeArbitrage": "ARBITRAGE",
        "dateOperation": today_ymd,
        "listeSupports": selected_out,
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
    }
    r_in = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-arbitration/v1.0/input-support-list",
        headers=headers,
        json=in_req_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_in, "input-support-list", request_payload=in_req_payload)
    in_data = r_in.json() or {}
    in_errors = _oriadys_arbitration_extract_errors(in_data)
    if in_errors:
        raise ValueError("Erreur Suravenir lors du chargement des supports d'entrée : " + " | ".join(in_errors))

    in_supports = in_data.get("listeSupports") or []
    if not in_supports:
        raise RuntimeError("Oriadys Suravenir n'a retourné aucun support éligible au réinvestissement.")

    selected_in_by_key: dict[tuple[str, str], dict] = {}
    summary_in: list[dict] = []
    for f_in in active_in:
        sup = _match_fund_in_oriadys_arbitration_supports(f_in, in_supports)
        if sup is None:
            raise ValueError(
                f"Le support à réinvestir '{f_in['nom']} ({f_in['isin']})' est introuvable ou non éligible sur ce contrat Suravenir."
            )
        sup_isin = str(sup.get("codeISIN") or "").strip().upper()
        comp = str(sup.get("compartiment") or "LIBRE").strip()
        key = (sup_isin, comp)
        pct_val = f_in["pourcentage"]
        if key in selected_in_by_key:
            merged_pct = round(float(selected_in_by_key[key]["pourcentageRepartitionEntree"]) + pct_val, 2)
            selected_in_by_key[key]["pourcentageRepartitionEntree"] = _oriadys_json_number(merged_pct)
        else:
            selected_in_by_key[key] = {
                "pourcentageRepartitionEntree": _oriadys_json_number(pct_val),
                "codeISIN": sup_isin,
                "libelleSupport": str(sup.get("libelleSupport") or f_in["nom"]).strip(),
                "libelleSocieteGestion": str(sup.get("libelleSocieteGestion") or "").strip(),
                "produitComplexe": bool(sup.get("produitComplexe", False)),
                "compartiment": comp,
                "identifiantSessionQuestionnaire": "",
            }
        summary_in.append(
            {
                "Support": str(sup.get("libelleSupport") or f_in["nom"]).strip(),
                "Code ISIN Suravenir": sup_isin,
                "Catégorie": str((sup.get("categorieSupport") or {}).get("libelleCategorie") or "").strip(),
                "Réinvest (%)": pct_val,
                "Montant estimé (€)": round(montant_brut_estime * pct_val / 100.0, 2),
            }
        )

    selected_in = list(selected_in_by_key.values())

    pf = in_data.get("parametrageFrais") or {}
    code_frais = str(pf.get("codeTypeFrais") or "POURCENTAGE").strip().upper()
    effective_free = bool(arbitrage_gratuit and ctx.get("can_free_arbitration", True))
    if code_frais == "FORFAIT":
        fee_flat = 0 if effective_free else _oriadys_json_number(float(pf.get("montantForfaitFrais") or 0.0))
        frais_obj = {"codeTypeFrais": "FORFAIT", "montantForfaitFrais": fee_flat}
        frais_estimes = float(fee_flat)
    else:
        fee_rate_val = 0 if effective_free else _oriadys_json_number(float(pf.get("tauxFrais") or 0.0))
        frais_obj = {"codeTypeFrais": code_frais, "tauxFrais": fee_rate_val}
        frais_estimes = (
            0.0
            if effective_free
            else float(pf.get("montantFraisCalcules") or round(montant_brut_estime * float(fee_rate_val) / 100.0, 2))
        )

    investor_profile_code = _oriadys_resolve_investor_profile_code(
        ctx=ctx,
        contract_meta=contract_meta,
        settings_json=out_data,
        timeout=min(timeout, 20),
    )

    arbitrage_obj = {
        "typeSignature": "ELECTRONIQUE_A_DISTANCE",
        "dateEffet": today_ymd,
        "dateOperation": today_ymd,
        "conseilInvestissement": {
            "codeProfilInvestisseur": investor_profile_code,
            "identifiantSessionQuestionnaire": False,
            "profilInvestisseurMisAJour": False,
            "refusConseilDistributeur": False,
        },
        "frais": frais_obj,
        "montantBrutArbitrage": 0,
        "montantNetArbitrage": 0,
        "signatureProtocole": False,
        "listeSupportsEntreeChoisis": selected_in,
        "listeSupportsSortieChoisis": selected_out,
        "dequalificationDSK": False,
    }

    _notify(5, total_steps, "Contrôle métier de l'arbitrage Suravenir (`control-arbitration`)...")
    ctrl_payload = {
        "arbitrage": arbitrage_obj,
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "typeArbitrage": "ARBITRAGE",
        "listeTypeControle": ["PROPO", "SUPPORTS_SORTIE", "SUPPORTS_ENTREE", "FRAIS"],
    }
    r_ctrl = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-arbitration/v1.0/control-arbitration",
        headers=headers,
        json=ctrl_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_ctrl, "control-arbitration", request_payload=ctrl_payload)
    ctrl_data = r_ctrl.json() or {}
    ctrl_errors = _oriadys_arbitration_extract_errors(ctrl_data)
    if ctrl_errors:
        raise ValueError("Erreur(s) de contrôle Suravenir : " + " | ".join(ctrl_errors))

    frais_calcules = float(ctrl_data.get("montantFraisCalcules") or frais_estimes)

    clients_contrats_url = ORIADYS_CLIENTS_CONTRATS_URL or f"{ctx['portal_url']}/clients-contrats"
    redirect_target = (
        f"{clients_contrats_url}"
        f"?rp_portletId=com_arkea_suravenir_portal_common_arbitration_ArbitrationPortlet"
        f"&rp_typeEvent=RETOUR_SIGNATURE_ARBITRAGE"
        f"&rp_originalTypeEvent=CREATION_ARBITRAGE"
        f"&rp_from=com_arkea_suravenir_portal_common_life_consultation_LifeConsultationPortlet"
        f"&rp_previousFrom=CREATION_ARBITRAGE"
        f"&rp_personId={urllib.parse.quote(contract_meta['external_person_id'], safe='')}"
        f"&rp_partnerCode={urllib.parse.quote(str(ctx['partner_code']), safe='')}"
        f"&rp_contractReference={urllib.parse.quote(contract_meta['contract_reference'], safe='')}"
        f"&rp_featureCode={urllib.parse.quote(str(ctx.get('application_id') or 'PA'), safe='')}"
        f"&rp_productCode={urllib.parse.quote(contract_meta['product_code'], safe='')}"
        f"&rp_operationNumber="
    )
    callback_base = ctx.get("callback_url") or f"{ctx['portal_url']}/web/partenaire/callback"
    url_retour = f"{callback_base}?redirect={urllib.parse.quote(redirect_target, safe='')}"

    # SÉCURITÉ : toujours MISE_EN_ATTENTE + PROPOSITION (n'envoie ni e-mail ni SMS au client)
    save_payload = {
        "arbitrage": arbitrage_obj,
        "identifiantPersonneExterne": contract_meta["external_person_id"],
        "referenceContrat": contract_meta["contract_reference"],
        "typeArbitrage": "PROPOSITION",
        "typeAction": "MISE_EN_ATTENTE",
        "urlRetourSignatureElectronique": url_retour,
    }

    if dry_run:
        return {
            "saved": False,
            "dry_run": True,
            "type_action": "MISE_EN_ATTENTE",
            "type_arbitrage": "PROPOSITION",
            "contract_reference": contract_meta["contract_reference"],
            "external_person_id": contract_meta["external_person_id"],
            "product_code": contract_meta["product_code"],
            "product_label": contract_meta["product_label"] or str(out_data.get("libelleProduit") or "").strip(),
            "investor_profile_code": investor_profile_code,
            "date_operation": today_ymd,
            "montant_brut_estime": montant_brut_estime,
            "frais_estimes": round(frais_calcules, 2),
            "arbitrage_gratuit": effective_free,
            "supports_sortie": summary_out,
            "supports_entree": summary_in,
            "control_response": ctrl_data,
            "save_payload_preview": save_payload,
            "save_response": None,
            "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
        }

    _notify(6, total_steps, "Sauvegarde en attente (`MISE_EN_ATTENTE`, non envoyée) sur Suravenir...")
    r_save = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-arbitration/v1.0/save-arbitration",
        headers=headers,
        json=save_payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_save, "save-arbitration", request_payload=save_payload)
    save_data = r_save.json() or {}
    save_errors = _oriadys_arbitration_extract_errors(save_data)
    if save_errors:
        raise ValueError("Erreur(s) lors de la mise en attente de l'arbitrage Suravenir : " + " | ".join(save_errors))

    numero_operation = str(
        save_data.get("numeroOperation")
        or (save_data.get("donneesEdition") or {}).get("cleCroMouvement")
        or ""
    ).strip()

    edition_pdf_bytes: bytes | None = None
    raw_pdf_b64 = save_data.get("fluxEditionPDF") or save_data.get("editionPdf")
    if isinstance(raw_pdf_b64, str) and raw_pdf_b64.strip():
        try:
            edition_pdf_bytes = base64.b64decode(raw_pdf_b64.strip())
        except Exception:
            edition_pdf_bytes = None

    safe_ref = re.sub(r"[^A-Za-z0-9_-]+", "_", contract_meta["contract_reference"]).strip("_")
    edition_pdf_filename = f"Recapitulatif_Arbitrage_Suravenir_{safe_ref}.pdf"
    save_response_compact = {k: v for k, v in save_data.items() if k not in ("fluxEditionPDF", "editionPdf")}

    return {
        "saved": True,
        "dry_run": False,
        "type_action": "MISE_EN_ATTENTE",
        "type_arbitrage": "PROPOSITION",
        "contract_reference": contract_meta["contract_reference"],
        "external_person_id": contract_meta["external_person_id"],
        "product_code": contract_meta["product_code"],
        "product_label": contract_meta["product_label"] or str(out_data.get("libelleProduit") or "").strip(),
        "investor_profile_code": investor_profile_code,
        "date_operation": today_ymd,
        "montant_brut_estime": montant_brut_estime,
        "frais_estimes": round(frais_calcules, 2),
        "arbitrage_gratuit": effective_free,
        "numero_operation": numero_operation,
        "edition_pdf_bytes": edition_pdf_bytes,
        "edition_pdf_filename": edition_pdf_filename,
        "supports_sortie": summary_out,
        "supports_entree": summary_in,
        "control_response": ctrl_data,
        "save_response": save_response_compact,
        "oriadys_url": ORIADYS_GROUP_CONTRATS_URL,
    }


# ---------------------------------------------------------------------------
# Extranet APICIL / Stellium (https://hub-stellium.avepargne.fr)
# ---------------------------------------------------------------------------


class ApicilOtpRequiredError(RuntimeError):
    """Exception levée lorsqu'APICIL demande un code de sécurité 2FA (errorCode 902)."""

    def __init__(
        self,
        message: str,
        contact: str = "",
        type_contact: str = "EMAIL",
        period_days: int = 90,
        error_code: int = 902,
    ):
        super().__init__(message)
        self.message = str(message or "")
        self.contact = str(contact or "")
        self.type_contact = str(type_contact or "EMAIL")
        self.period_days = int(period_days or 90)
        self.error_code = int(error_code or 902)


def load_apicil_device_cookies(vault_path: Path = APICIL_DEVICE_VAULT_PATH) -> dict:
    """Charge les cookies d'appareil de confiance APICIL (`SAID_*`) depuis le coffre chiffré."""
    if not vault_path.exists():
        return {"cookies": {}, "saved_at": None}
    try:
        token = vault_path.read_bytes()
        data = json.loads(get_fernet().decrypt(token).decode("utf-8"))
        cookies = data.get("cookies") if isinstance(data, dict) else {}
        if not isinstance(cookies, dict):
            cookies = {}
        clean_cookies = {
            str(k): str(v)
            for k, v in cookies.items()
            if k and v is not None
        }
        return {
            "cookies": clean_cookies,
            "saved_at": data.get("saved_at") if isinstance(data, dict) else None,
        }
    except (OSError, InvalidToken, ValueError, json.JSONDecodeError):
        return {"cookies": {}, "saved_at": None}


def save_apicil_device_cookies(
    cookies: dict[str, str],
    vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> Path:
    """Chiffre et enregistre les cookies d'appareil de confiance APICIL (chmod 0600)."""
    clean_cookies = {
        str(k): str(v)
        for k, v in (cookies or {}).items()
        if k and v is not None and str(v).strip()
    }
    if vault_path == APICIL_DEVICE_VAULT_PATH:
        ensure_secret_dir()
    else:
        vault_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "cookies": clean_cookies,
            "saved_at": datetime.now(timezone.utc).isoformat(),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    token = get_fernet().encrypt(payload)
    vault_path.write_bytes(token)
    try:
        vault_path.chmod(0o600)
    except OSError:
        pass
    return vault_path


def delete_apicil_device_cookies(vault_path: Path = APICIL_DEVICE_VAULT_PATH) -> None:
    """Supprime les cookies d'appareil de confiance APICIL du coffre local."""
    if vault_path.exists():
        vault_path.unlink()


def apicil_device_cookies_exist(vault_path: Path = APICIL_DEVICE_VAULT_PATH) -> bool:
    """Indique si des cookies d'appareil de confiance APICIL sont enregistrés."""
    if not vault_path.exists():
        return False
    loaded = load_apicil_device_cookies(vault_path=vault_path)
    return bool(loaded.get("cookies"))


def _apicil_build_jeton(timestamp: int, username: str) -> str:
    """Construit le jeton CSRF HS256 attendu par `POST /auth` (Base64 standard)."""
    header_b = json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    payload_b = json.dumps({"iat": int(timestamp), "sub": (username or "").strip()}, separators=(",", ":")).encode("utf-8")
    hdr = base64.b64encode(header_b).decode("ascii")
    pld = base64.b64encode(payload_b).decode("ascii")
    signing_input = f"{hdr}.{pld}"
    sig = base64.b64encode(
        hmac.new(APICIL_CSRF_KEY, signing_input.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")
    return f"{signing_input}.{sig}"


def _apicil_base_headers() -> dict[str, str]:
    return {
        "source-api": "COSY3",
        "Origin": APICIL_FRONT_ORIGIN,
        "Referer": f"{APICIL_FRONT_ORIGIN}/",
        "x-contexte-traduction": "",
        "Accept": "application/json, text/plain, */*",
    }


def authenticate_apicil(
    username: str,
    password: str,
    otp: str | None = None,
    remember_device: bool = True,
    timeout: int = 20,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """
    Authentifie l'utilisateur sur `https://hub-stellium.avepargne.fr/auth`.
    Charge et persiste le cookie d'appareil de confiance `SAID_*` (90 jours) si `remember_device=True`.
    Lève `ApicilOtpRequiredError` si l'API renvoie errorCode=902 (code 2FA requis).
    """
    clean_user = (username or "").strip()
    raw_password = password or ""
    if not clean_user or not raw_password:
        raise ValueError("Identifiant et mot de passe APICIL requis.")

    session = requests.Session()
    session.headers.update(_apicil_base_headers())

    saved_device = load_apicil_device_cookies(vault_path=device_vault_path)
    for cname, cval in (saved_device.get("cookies") or {}).items():
        session.cookies.set(cname, cval, domain=".avepargne.fr", path="/")

    r_ts = session.get(
        f"{APICIL_HUB_BASE}/interne/timestamp",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    r_ts.raise_for_status()
    ts_data = r_ts.json() or {}
    timestamp = int(ts_data.get("timestamp") or time.time())

    jeton = _apicil_build_jeton(timestamp, clean_user)
    auth_payload: dict[str, object] = {
        "username": clean_user,
        "password": raw_password,
        "jeton": jeton,
    }
    clean_otp = (otp or "").strip()
    if clean_otp:
        auth_payload["otp"] = clean_otp
        auth_payload["navigateurConfiance"] = bool(remember_device)

    r_auth = session.post(
        f"{APICIL_HUB_BASE}/auth",
        headers={
            "correlation": secrets.token_hex(8),
            "Content-Type": "application/json",
        },
        json=auth_payload,
        timeout=timeout,
    )

    if r_auth.status_code == 400:
        try:
            err_data = r_auth.json() or {}
        except ValueError:
            err_data = {}
        err_code = err_data.get("errorCode")
        err_msg = str(err_data.get("message") or r_auth.text or "Requête invalide")
        if str(err_code) == "902":
            raise ApicilOtpRequiredError(
                message=err_msg,
                contact=str(err_data.get("contact") or ""),
                type_contact=str(err_data.get("typeContact") or "EMAIL"),
                period_days=int(err_data.get("periodeRenouvellementAuthForte") or 90),
                error_code=902,
            )
        raise RuntimeError(f"Erreur authentification APICIL ({err_code}) : {err_msg}")

    r_auth.raise_for_status()
    auth_data = r_auth.json() or {}
    access_token = str(auth_data.get("accessToken") or "").strip()
    if not access_token:
        raise RuntimeError("Jeton d'accès APICIL absent dans la réponse /auth.")

    session.headers["Authorization"] = f"Bearer {access_token}"

    said_cookies: dict[str, str] = {}
    for ck in r_auth.cookies:
        if ck.name.startswith("SAID_") and ck.value:
            said_cookies[ck.name] = ck.value
    for ck in session.cookies:
        if ck.name.startswith("SAID_") and ck.value:
            said_cookies[ck.name] = ck.value

    trusted_device_saved = False
    if remember_device and said_cookies:
        merged_cookies = dict(saved_device.get("cookies") or {})
        merged_cookies.update(said_cookies)
        save_apicil_device_cookies(merged_cookies, vault_path=device_vault_path)
        trusted_device_saved = True

    return {
        "session": session,
        "access_token": access_token,
        "trusted_device_saved": trusted_device_saved,
    }


def resend_apicil_otp(username: str, password: str, timeout: int = 20) -> dict:
    """Demande le renvoi du code de sécurité 2FA APICIL par email/SMS."""
    clean_user = (username or "").strip()
    raw_password = password or ""
    if not clean_user or not raw_password:
        raise ValueError("Identifiant et mot de passe APICIL requis.")

    headers = _apicil_base_headers()
    headers["correlation"] = secrets.token_hex(8)
    headers["Content-Type"] = "application/json"

    resp = requests.post(
        f"{APICIL_HUB_BASE}/interne/authforte/otp/renvoyer",
        headers=headers,
        json={"username": clean_user, "password": raw_password},
        timeout=timeout,
    )
    resp.raise_for_status()
    try:
        return resp.json() or {"sent": True}
    except ValueError:
        return {"sent": True}


def fetch_apicil_contracts_list(apicil_ctx: dict, timeout: int = 20) -> list[dict]:
    """Récupère la liste paginée de tous les contrats actifs sur APICIL Hub."""
    session = apicil_ctx["session"]
    results: list[dict] = []
    page = 1
    total = None

    while True:
        resp = session.get(
            f"{APICIL_HUB_BASE}/contrats",
            params={
                "exclureContratRachetesOuDenouesOuClos": "true",
                "codesTypeProduitsAExclure": "PRDEF,ART39,RENTE,CT,NOMI",
                "motCle": "",
                "pageEnCours": page,
                "champTri": "CONTRATID",
                "ordreTri": "DESC",
            },
            headers={"correlation": secrets.token_hex(8)},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        items = payload.get("contrats") or []
        pagination = payload.get("pagination") or {}
        if pagination.get("total") is not None:
            try:
                total = int(pagination["total"])
            except (TypeError, ValueError):
                pass

        if not items:
            break
        results.extend(items)
        if total is not None and len(results) >= total:
            break
        if page >= 50:
            break
        page += 1

    return results


def _sanitize_apicil_detail(detail: dict) -> dict:
    """Supprime les informations sensibles (IBAN, email, téléphone, adresse) avant persistance."""
    if not isinstance(detail, dict):
        return {}
    cleaned = dict(detail)
    cleaned.pop("listeIban", None)
    sub = cleaned.get("souscripteur")
    if isinstance(sub, dict):
        safe_sub = {}
        for k in ("nom", "prenom", "civilite", "libelleCivilite"):
            if k in sub and sub[k] is not None:
                safe_sub[k] = sub[k]
        cleaned["souscripteur"] = safe_sub
    return cleaned


def fetch_apicil_contract_bundle(
    apicil_ctx: dict,
    contrat_id: str,
    list_item: dict | None = None,
    timeout: int = 20,
) -> dict:
    """Récupère caractéristiques, indicateurs et historique complet des mouvements d'un contrat APICIL."""
    session = apicil_ctx["session"]
    cid = str(contrat_id).strip()

    r_det = session.get(
        f"{APICIL_HUB_BASE}/contrat/{cid}",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    r_det.raise_for_status()
    detail = _sanitize_apicil_detail(r_det.json() or {})

    r_ind = session.get(
        f"{APICIL_HUB_BASE}/contrat/{cid}/indicateurs",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    r_ind.raise_for_status()
    indicateurs = r_ind.json() or {}

    r_mvs = session.get(
        f"{APICIL_HUB_BASE}/contrat/{cid}/mouvements",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    r_mvs.raise_for_status()
    mouvements = r_mvs.json()
    if not isinstance(mouvements, list):
        mouvements = []

    return {
        "contratId": cid,
        "list_item": dict(list_item or {}),
        "detail": detail,
        "indicateurs": indicateurs if isinstance(indicateurs, dict) else {},
        "mouvements": mouvements,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


def _summarize_apicil_contract_movements(mouvements: list[dict]) -> dict[str, float]:
    """Calcule un résumé rapide des versements, frais et intérêts APICIL pour l'affichage de sync."""
    vb = 0.0
    vn = 0.0
    fe = 0.0
    fg_uc = 0.0
    fg_eur = 0.0
    int_brut = 0.0
    ps = 0.0

    for mv in mouvements or []:
        t_raw = str(mv.get("typeOperation") or mv.get("typeMouvement") or "").upper()
        if "ENCOURS ANNUEL" in t_raw:
            continue
        amt = float(mv.get("montantOperation") or 0.0)
        subs = mv.get("sousOperations") or []
        if (
            "VERSEMENT" in t_raw
            or "SOUSCRIPTION" in t_raw
            or "ADHESION" in t_raw
            or "ADHÉSION" in t_raw
            or ("TRANSFERT" in t_raw and "SORTANT" not in t_raw and amt > 0)
        ):
            gross = abs(amt)
            fee = sum(
                abs(float(so.get("montantOperation") or 0.0))
                for so in subs
                if "FRAIS" in str(so.get("typeOperation") or so.get("typeMouvement") or "").upper()
            )
            net_subs = [
                float(so.get("montantOperation") or 0.0)
                for so in subs
                if "FRAIS" not in str(so.get("typeOperation") or so.get("typeMouvement") or "").upper()
                and float(so.get("montantOperation") or 0.0) > 0
            ]
            net = sum(net_subs) if net_subs else max(gross - fee, 0.0)
            if fee == 0.0 and gross > net > 0:
                fee = gross - net
            vb += gross
            vn += net
            fe += fee
        elif "FRAIS" in t_raw and "GESTION" in t_raw:
            if "EURO" in t_raw:
                fg_eur += abs(amt)
            else:
                fg_uc += abs(amt)
        elif "INTERET" in t_raw or "INTÉRÊT" in t_raw:
            int_brut += amt
        elif "PRELEVEMENT" in t_raw or "PRÉLÈVEMENT" in t_raw:
            ps += abs(amt)

    return {
        "versements_bruts": round(vb, 2),
        "versements_nets": round(vn, 2),
        "frais_entree": round(fe, 2),
        "frais_gestion_uc": round(fg_uc, 2),
        "interets_fonds_euros_nets": round(int_brut - fg_eur - ps, 2),
    }


def fetch_and_save_apicil_operations(
    apicil_username: str,
    apicil_password: str,
    otp: str | None = None,
    remember_device: bool = True,
    progress_callback=None,
    output_dir: Path | None = None,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """
    Authentifie sur APICIL Hub, récupère tous les contrats actifs + indicateurs + mouvements
    et sauvegarde atomiquement dans `00_Exports/04_Opérations/apicil_operations.json`.
    """
    apicil_ctx = authenticate_apicil(
        apicil_username,
        apicil_password,
        otp=otp,
        remember_device=remember_device,
        device_vault_path=device_vault_path,
    )
    contracts = fetch_apicil_contracts_list(apicil_ctx)

    target_dir = Path(output_dir) if output_dir else Path(DEFAULT_PDF_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / APICIL_OPERATIONS_FILENAME

    bundles: list[dict] = []
    synced: list[dict] = []
    errors: list[dict] = []
    total = len(contracts)

    for idx, item in enumerate(contracts, start=1):
        cid = str(item.get("contratId") or "").strip()
        nom = str(item.get("nom") or "").strip()
        prenom = str(item.get("prenom") or "").strip()
        titulaire = " ".join(p for p in (nom, prenom) if p).strip()
        if progress_callback:
            progress_callback(idx, total, cid, titulaire)

        try:
            bundle = fetch_apicil_contract_bundle(apicil_ctx, cid, list_item=item)
            bundles.append(bundle)
            detail = bundle.get("detail") or {}
            metrics = _summarize_apicil_contract_movements(bundle.get("mouvements") or [])
            synced.append(
                {
                    "contrat_id": cid,
                    "titulaire": titulaire,
                    "produit": str(detail.get("nomContrat") or item.get("produit") or "").strip(),
                    "type_produit": str(detail.get("typeProduit") or item.get("codeTypeProduit") or "").strip(),
                    "nb_mouvements": len(bundle.get("mouvements") or []),
                    **metrics,
                }
            )
        except Exception as exc:
            errors.append(
                {
                    "contrat_id": cid,
                    "titulaire": titulaire,
                    "error": str(exc),
                }
            )

    payload = {
        "schema_version": 1,
        "source": "hub-stellium.avepargne.fr",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "contracts_count": len(bundles),
        "contracts": bundles,
    }
    tmp_path = target_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(target_path)

    return {
        "total": total,
        "synced": synced,
        "errors": errors,
        "operations_path": target_path,
        "trusted_device_saved": bool(apicil_ctx.get("trusted_device_saved")),
    }


def _extract_apicil_error_message(resp: requests.Response) -> str:
    """Extrait un message lisible d'une réponse d'erreur APICIL Hub."""
    raw_text = (resp.text or "").strip()
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        for key in ("message", "errorMessage", "erreur", "error", "detail", "description"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                err_code = payload.get("errorCode") or payload.get("code")
                return f"{val.strip()} (code {err_code})" if err_code not in (None, "") else val.strip()
        if isinstance(payload.get("errors"), list) and payload["errors"]:
            parts = []
            for item in payload["errors"][:5]:
                if isinstance(item, dict):
                    parts.append(str(item.get("message") or item.get("defaultMessage") or item))
                else:
                    parts.append(str(item))
            if parts:
                return " | ".join(parts)
    if raw_text:
        return raw_text[:400]
    return f"HTTP {resp.status_code}"


def _raise_apicil_http_error(
    resp: requests.Response,
    step_label: str,
    request_payload: dict | None = None,
) -> None:
    """Lève une RuntimeError enrichie d'un attribut `debug_info` si la réponse APICIL échoue."""
    if 200 <= resp.status_code < 300:
        return
    msg = _extract_apicil_error_message(resp)
    exc = RuntimeError(f"Erreur APICIL [{step_label}] (HTTP {resp.status_code}) : {msg}")
    exc.debug_info = {
        "step": step_label,
        "status_code": resp.status_code,
        "url": str(getattr(resp, "url", "")),
        "response_text": (resp.text or "")[:3000],
        "request_payload": request_payload,
    }
    raise exc


def _apicil_build_arbitrage_recap_url(
    contrat_id: str,
    type_signature: str = "ELECTRONIQUE",
    code_fiscal: str = "",
) -> str:
    """Construit l'URL directe de l'écran récapitulatif d'arbitrage sur APICIL Front."""
    params = {
        "operation": "arbitrage",
        "contratId": str(contrat_id).strip(),
        "typeSignature": str(type_signature or "ELECTRONIQUE").strip().upper(),
    }
    cf = str(code_fiscal or "").strip()
    if cf:
        params["compartment"] = cf
    return f"{APICIL_FRONT_ORIGIN}/#/recapitulatif-operation?{urllib.parse.urlencode(params)}"


def _apicil_normalize_existing_drafts(payload) -> list[dict]:
    """Normalise le retour de `GET /arbitrage/contrat/{id}/existe` en liste de brouillons."""
    if not payload:
        return []
    if isinstance(payload, list):
        return [d for d in payload if isinstance(d, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("actesEncours"), list):
            return [d for d in payload["actesEncours"] if isinstance(d, dict)]
        if payload.get("id") or payload.get("operationId"):
            return [payload]
    return []


def _apicil_find_matching_draft(drafts: list[dict], code_fiscal: str = "") -> dict | None:
    """Retrouve un brouillon d'arbitrage APICIL correspondant au compartiment demandé."""
    cf_norm = str(code_fiscal or "").strip().upper()
    if not drafts:
        return None
    if cf_norm:
        for d in drafts:
            d_cf = str(d.get("codeFiscal") or d.get("compartiment") or "").strip().upper()
            if d_cf == cf_norm:
                return d
        return None
    return drafts[0]


def _apicil_get_draft_id(draft: dict | None) -> str:
    if not isinstance(draft, dict):
        return ""
    for k in ("id", "operationId", "arbitrageId"):
        v = draft.get(k)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _apicil_select_compartment_portfolio(
    detail: dict,
    code_fiscal: str | None = None,
) -> tuple[str, list[dict]]:
    """Sélectionne le compartiment fiscal et son portefeuille (AV sans compartiment ou PERIN)."""
    compartiments = [c for c in (detail.get("compartiments") or []) if isinstance(c, dict)]
    if not compartiments:
        return "", [s for s in (detail.get("portefeuille") or []) if isinstance(s, dict)]

    requested = str(code_fiscal or "").strip().upper()
    if requested:
        for comp in compartiments:
            if str(comp.get("code") or "").strip().upper() == requested:
                ptf = [s for s in (comp.get("portefeuille") or []) if isinstance(s, dict)]
                return str(comp.get("code") or "").strip(), ptf
        valid_codes = ", ".join(str(c.get("code") or "") for c in compartiments if c.get("code"))
        raise ValueError(
            f"Compartiment fiscal APICIL « {requested} » introuvable sur ce contrat "
            f"(compartiments disponibles : {valid_codes})."
        )

    # Défaut : compartiment avec le plus gros encours > 0
    best_comp = max(
        compartiments,
        key=lambda c: float(c.get("montantEncours") or 0.0),
    )
    return (
        str(best_comp.get("code") or "").strip(),
        [s for s in (best_comp.get("portefeuille") or []) if isinstance(s, dict)],
    )


def _apicil_fetch_eligible_support_detail(
    session: requests.Session,
    contrat_id: str,
    code_isin: str,
    timeout: int = 20,
) -> dict | None:
    """Interroge `/interne/arbitrage/support/investissement/details/{cid}` pour un ISIN précis."""
    r = session.get(
        f"{APICIL_HUB_BASE}/interne/arbitrage/support/investissement/details/{contrat_id}",
        params={"codeIsin": code_isin},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    if r.status_code != 200:
        return None
    try:
        groups = r.json() or []
    except ValueError:
        return None
    if not isinstance(groups, list):
        return None
    isin_u = code_isin.strip().upper()
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        for item in (grp.get("data") or []):
            if not isinstance(item, dict):
                continue
            item_isin = str(item.get("isinCode") or item.get("code") or "").strip().upper()
            if item_isin == isin_u:
                return {
                    "code": item_isin,
                    "libelle": str(item.get("libelle") or item.get("nomSupport") or isin_u).strip(),
                    "typeSupport": str(item.get("typeSupport") or "").strip(),
                    "sri": item.get("sri"),
                    "specifique": bool(item.get("specifique")),
                }
    return None


def fetch_apicil_arbitrage_context(
    apicil_username: str,
    apicil_password: str,
    contrat_id: str,
    otp: str | None = None,
    remember_device: bool = True,
    timeout: int = 25,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """Charge le contexte complet d'arbitrage APICIL Hub pour un contrat AV ou PERIN."""
    cid = str(contrat_id or "").strip()
    if not cid:
        raise ValueError("L'identifiant de contrat APICIL (contratId) est requis.")

    apicil_ctx = authenticate_apicil(
        apicil_username,
        apicil_password,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    session = apicil_ctx["session"]
    corr_hdr = {"correlation": secrets.token_hex(8)}

    r_det = session.get(f"{APICIL_HUB_BASE}/contrat/{cid}", headers=corr_hdr, timeout=timeout)
    _raise_apicil_http_error(r_det, f"GET /contrat/{cid}")
    detail = _sanitize_apicil_detail(r_det.json() or {})

    r_elig = session.get(
        f"{APICIL_HUB_BASE}/arbitrage/contrat/{cid}/eligible",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_elig, f"GET /arbitrage/contrat/{cid}/eligible")
    eligible_payload = r_elig.json() or {}
    if not isinstance(eligible_payload, dict):
        eligible_payload = {}

    r_ex = session.get(
        f"{APICIL_HUB_BASE}/arbitrage/contrat/{cid}/existe",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    existing_drafts: list[dict] = []
    if r_ex.status_code == 200 and (r_ex.text or "").strip():
        try:
            existing_drafts = _apicil_normalize_existing_drafts(r_ex.json())
        except ValueError:
            existing_drafts = []
    elif r_ex.status_code not in (200, 204, 404):
        _raise_apicil_http_error(r_ex, f"GET /arbitrage/contrat/{cid}/existe")

    r_sup = session.get(
        f"{APICIL_HUB_BASE}/arbitrage/support/investissement/{cid}",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_sup, f"GET /arbitrage/support/investissement/{cid}")
    sup_payload = r_sup.json() or {}
    eligible_input_supports = [
        s for s in (sup_payload.get("supportDtoImpls") or []) if isinstance(s, dict)
    ]

    compartiments = [c for c in (detail.get("compartiments") or []) if isinstance(c, dict)]
    default_cf, output_supports = _apicil_select_compartment_portfolio(detail, code_fiscal=None)
    existing_draft = _apicil_find_matching_draft(existing_drafts, default_cf)

    return {
        "contrat_id": cid,
        "nom_contrat": str(detail.get("nomContrat") or "").strip(),
        "type_produit": str(detail.get("typeProduit") or "").strip(),
        "typelibre": bool(detail.get("typelibre", True)),
        "statut": str(detail.get("statut") or "").strip(),
        "montant_encours": float(detail.get("montantEncours") or 0.0),
        "taux_frais_arbitrage": float(detail.get("tauxFraisArbitrage") or 0.0),
        "souscripteur": detail.get("souscripteur") or {},
        "eligible": bool(eligible_payload.get("eligible")),
        "eligible_payload": eligible_payload,
        "existing_draft": existing_draft,
        "existing_drafts": existing_drafts,
        "compartiments": compartiments,
        "default_code_fiscal": default_cf,
        "output_supports": output_supports,
        "eligible_input_supports": eligible_input_supports,
        "eligible_input_count": int(sup_payload.get("totalSupports") or len(eligible_input_supports)),
        "trusted_device_saved": bool(apicil_ctx.get("trusted_device_saved")),
        "_session": session,
    }


def prepare_and_save_apicil_arbitrage_draft(
    apicil_username: str,
    apicil_password: str,
    contrat_id: str,
    supports_desinvestissement: list[dict],
    supports_reinvestissement: list[dict],
    code_fiscal: str | None = None,
    taux_arbitrage: float | None = None,
    type_signature: str = "ELECTRONIQUE",
    dry_run: bool = False,
    overwrite_existing: bool = True,
    otp: str | None = None,
    remember_device: bool = True,
    progress_callback=None,
    timeout: int = 25,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """
    Contrôle et enregistre un brouillon d'arbitrage (« À signer ») sur APICIL Hub.
    N'appelle JAMAIS `/transmettre` : aucun email/SMS n'est envoyé au client.
    """
    def _notify(step: int, total_steps: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total_steps, message)

    sig_norm = str(type_signature or "ELECTRONIQUE").strip().upper()
    if sig_norm not in ("ELECTRONIQUE", "PAPIER", "PRESENTIEL"):
        raise ValueError(
            f"Mode de signature APICIL invalide : {type_signature!r} "
            "(attendu : ELECTRONIQUE, PAPIER ou PRESENTIEL)."
        )
    if not supports_desinvestissement:
        raise ValueError("Aucun support à désinvestir fourni.")
    if not supports_reinvestissement:
        raise ValueError("Aucun support à réinvestir fourni.")

    cid = str(contrat_id or "").strip()
    total_steps = 5
    _notify(1, total_steps, f"Authentification et lecture du contrat APICIL {cid}...")
    ctx = fetch_apicil_arbitrage_context(
        apicil_username=apicil_username,
        apicil_password=apicil_password,
        contrat_id=cid,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    session: requests.Session = ctx["_session"]

    _notify(2, total_steps, "Vérification de l'éligibilité et du compartiment fiscal...")
    if not ctx["eligible"]:
        elig_msg = (
            (ctx.get("eligible_payload") or {}).get("message")
            or f"code {(ctx.get('eligible_payload') or {}).get('code')}"
        )
        raise RuntimeError(f"Le contrat APICIL {cid} n'est pas éligible à l'arbitrage ({elig_msg}).")

    compartiments = ctx.get("compartiments") or []
    effective_cf = ""
    if compartiments:
        requested_cf = str(code_fiscal or ctx.get("default_code_fiscal") or "").strip().upper()
        matched_comp = next(
            (c for c in compartiments if str(c.get("code") or "").strip().upper() == requested_cf),
            None,
        )
        if not matched_comp:
            valid_codes = ", ".join(str(c.get("code") or "") for c in compartiments if c.get("code"))
            raise ValueError(
                f"Compartiment fiscal APICIL « {requested_cf} » introuvable ({valid_codes})."
            )
        effective_cf = str(matched_comp.get("code") or "").strip()
        portfolio = [s for s in (matched_comp.get("portefeuille") or []) if isinstance(s, dict)]
    else:
        portfolio = list(ctx.get("output_supports") or [])

    warnings: list[str] = []

    _notify(3, total_steps, "Contrôle et résolution des supports à désinvestir...")
    by_isin_out: dict[str, dict] = {}
    by_label_out: dict[str, dict] = {}
    for sup in portfolio:
        s_isin = str(sup.get("code") or "").strip().upper()
        s_lbl = _normalize_fund_label(sup.get("libelle") or "")
        if s_isin:
            by_isin_out[s_isin] = sup
        if s_lbl:
            by_label_out[s_lbl] = sup

    desinvest_api: list[dict] = []
    desinvest_resolved: list[dict] = []
    desinvest_isins: set[str] = set()
    montant_total_arbitre = 0.0

    for item in supports_desinvestissement:
        raw_isin = str(item.get("isin") or item.get("code_isin") or item.get("Code ISIN") or "").strip().upper()
        raw_nom = str(item.get("nom") or item.get("support") or item.get("Support") or raw_isin).strip()
        raw_pct = item.get("pourcentage")
        if raw_pct is None:
            raw_pct = item.get("pct", item.get("poids_pct", 0.0))
        pct = float(raw_pct or 0.0)
        if pct <= 0.0:
            continue
        if pct > 100.0 + 1e-4:
            raise ValueError(f"Pourcentage de désinvestissement invalide ({pct:.2f} %) pour {raw_nom}.")
        pct = min(pct, 100.0)

        matched = by_isin_out.get(raw_isin) if raw_isin else None
        if matched is None and raw_nom:
            matched = by_label_out.get(_normalize_fund_label(raw_nom))
        if matched is None:
            raise ValueError(
                f"Support à désinvestir introuvable dans le portefeuille APICIL : {raw_nom} ({raw_isin})."
            )

        if matched.get("desinvestissement") is False:
            raise ValueError(
                f"Le support « {matched.get('libelle') or raw_nom} » ({matched.get('code')}) "
                "n'est pas autorisé au désinvestissement sur APICIL."
            )

        valo = float(matched.get("valorisation") or 0.0)
        if valo <= 0.0:
            raise ValueError(
                f"Valorisation nulle pour le support « {matched.get('libelle') or raw_nom} » ({matched.get('code')})."
            )

        s_isin = str(matched.get("code") or raw_isin).strip().upper()
        if s_isin in desinvest_isins:
            raise ValueError(f"Support désinvesti en doublon : {s_isin}.")
        desinvest_isins.add(s_isin)

        if pct >= 99.99:
            pct_out = 100.0
            amt = round(valo, 2)
        else:
            pct_out = round(pct, 2)
            amt = round(valo * pct_out / 100.0, 2)

        montant_total_arbitre = round(montant_total_arbitre + amt, 2)
        desinvest_api.append(
            {
                "codeIsinSupport": s_isin,
                "pourcentage": pct_out,
                "montant": amt,
            }
        )
        desinvest_resolved.append(
            {
                "code_isin": s_isin,
                "libelle": str(matched.get("libelle") or raw_nom).strip(),
                "valorisation": round(valo, 2),
                "pourcentage": pct_out,
                "montant": amt,
            }
        )

    if not desinvest_api or montant_total_arbitre <= 0.0:
        raise ValueError("Montant total désinvesti nul : vérifiez les lignes à désinvestir.")

    _notify(4, total_steps, "Contrôle et résolution des supports à réinvestir...")
    by_isin_in: dict[str, dict] = {}
    for sup in (ctx.get("eligible_input_supports") or []):
        s_isin = str(sup.get("code") or "").strip().upper()
        if s_isin:
            by_isin_in[s_isin] = sup

    clean_reinv: list[dict] = []
    for item in supports_reinvestissement:
        raw_isin = str(item.get("isin") or item.get("code_isin") or item.get("Code ISIN") or "").strip().upper()
        raw_nom = str(item.get("nom") or item.get("support") or item.get("Support") or raw_isin).strip()
        raw_pct = item.get("pourcentage")
        if raw_pct is None:
            raw_pct = item.get("pct", item.get("poids_pct", 0.0))
        pct = float(raw_pct or 0.0)
        if pct <= 0.0:
            continue
        if not raw_isin:
            raise ValueError(f"Code ISIN requis pour le support à réinvestir : {raw_nom}.")
        if raw_isin in desinvest_isins:
            raise ValueError(
                f"Chevauchement interdit : {raw_nom} ({raw_isin}) est à la fois désinvesti et réinvesti."
            )
        clean_reinv.append({"isin": raw_isin, "nom": raw_nom, "pct": pct})

    if not clean_reinv:
        raise ValueError("Aucun support à réinvestir avec un pourcentage > 0 %.")

    pct_sum = sum(r["pct"] for r in clean_reinv)
    if abs(pct_sum - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de réinvestissement doit valoir 100 % (actuel : {pct_sum:.2f} %)."
        )

    # Renormalisation exacte au centième si écart résiduel minime
    pcts_rounded = [round(r["pct"] / pct_sum * 100.0, 2) for r in clean_reinv]
    pct_diff = round(100.0 - sum(pcts_rounded), 2)
    if abs(pct_diff) > 0.0:
        idx_max_p = max(range(len(pcts_rounded)), key=lambda i: pcts_rounded[i])
        pcts_rounded[idx_max_p] = round(pcts_rounded[idx_max_p] + pct_diff, 2)

    reinvest_api: list[dict] = []
    reinvest_resolved: list[dict] = []
    seen_reinv_isins: set[str] = set()
    for entry, pct_out in zip(clean_reinv, pcts_rounded):
        isin_u = entry["isin"]
        if isin_u in seen_reinv_isins:
            raise ValueError(f"Support réinvesti en doublon : {isin_u}.")
        seen_reinv_isins.add(isin_u)

        matched_in = by_isin_in.get(isin_u)
        if matched_in is None:
            matched_in = _apicil_fetch_eligible_support_detail(session, cid, isin_u, timeout=timeout)
        if matched_in is None:
            raise ValueError(
                f"Le support « {entry['nom']} » ({isin_u}) n'est pas éligible au réinvestissement "
                f"sur le contrat APICIL {cid}."
            )
        if matched_in.get("specifique"):
            warnings.append(
                f"Support spécifique détecté : {matched_in.get('libelle') or isin_u} ({isin_u})."
            )

        amt = round(montant_total_arbitre * pct_out / 100.0, 2)
        reinvest_api.append(
            {
                "codeIsinSupport": isin_u,
                "pourcentage": pct_out,
                "montant": amt,
            }
        )
        reinvest_resolved.append(
            {
                "code_isin": isin_u,
                "libelle": str(matched_in.get("libelle") or entry["nom"]).strip(),
                "type_support": str(matched_in.get("typeSupport") or "").strip(),
                "pourcentage": pct_out,
                "montant": amt,
            }
        )

    # Réconciliation exacte du centime résiduel sur la plus grosse ligne
    sum_reinv_amt = round(sum(r["montant"] for r in reinvest_api), 2)
    amt_diff = round(montant_total_arbitre - sum_reinv_amt, 2)
    if abs(amt_diff) > 0.0 and reinvest_api:
        idx_max_a = max(range(len(reinvest_api)), key=lambda i: reinvest_api[i]["montant"])
        reinvest_api[idx_max_a]["montant"] = round(reinvest_api[idx_max_a]["montant"] + amt_diff, 2)
        reinvest_resolved[idx_max_a]["montant"] = reinvest_api[idx_max_a]["montant"]

    save_payload: dict = {
        "contratId": cid,
        "typeSignature": sig_norm,
        "repartitionDesinvestissement": desinvest_api,
        "repartitionInvestissement": reinvest_api,
    }
    if effective_cf:
        save_payload["codeFiscal"] = effective_cf
    if taux_arbitrage is not None:
        taux_val = float(taux_arbitrage)
        if taux_val > 0.0:
            save_payload["tauxArbitrage"] = round(taux_val, 4)

    existing_draft = _apicil_find_matching_draft(ctx.get("existing_drafts") or [], effective_cf)
    existing_draft_id = _apicil_get_draft_id(existing_draft)
    recap_url = _apicil_build_arbitrage_recap_url(cid, type_signature=sig_norm, code_fiscal=effective_cf)

    if dry_run:
        return {
            "status": "DRY_RUN_VALIDATED",
            "mode": "dry_run",
            "contrat_id": cid,
            "nom_contrat": ctx.get("nom_contrat", ""),
            "type_produit": ctx.get("type_produit", ""),
            "code_fiscal": effective_cf,
            "type_signature": sig_norm,
            "montant_arbitre": montant_total_arbitre,
            "existing_draft_id": existing_draft_id,
            "recap_url": recap_url,
            "warnings": warnings,
            "desinvestissements_resolus": desinvest_resolved,
            "reinvestissements_resolus": reinvest_resolved,
            "save_payload_preview": save_payload,
            "trusted_device_saved": bool(ctx.get("trusted_device_saved")),
        }

    if existing_draft_id and not overwrite_existing:
        raise RuntimeError(
            f"Un brouillon d'arbitrage APICIL existe déjà sur ce contrat (ID {existing_draft_id}). "
            "Activez la mise à jour du brouillon existant ou supprimez-le avant de créer un nouvel arbitrage."
        )

    _notify(
        5,
        total_steps,
        (
            f"Mise à jour du brouillon APICIL #{existing_draft_id} (sans envoi client)..."
            if existing_draft_id
            else "Enregistrement du brouillon d'arbitrage sur APICIL (sans envoi client)..."
        ),
    )
    req_headers = {
        "correlation": secrets.token_hex(8),
        "Content-Type": "application/json",
    }
    if existing_draft_id:
        mode = "updated"
        r_save = session.put(
            f"{APICIL_HUB_BASE}/arbitrage/asigner/{existing_draft_id}",
            json=save_payload,
            headers=req_headers,
            timeout=timeout,
        )
        _raise_apicil_http_error(r_save, f"PUT /arbitrage/asigner/{existing_draft_id}", request_payload=save_payload)
    else:
        mode = "created"
        r_save = session.post(
            f"{APICIL_HUB_BASE}/arbitrage/asigner",
            json=save_payload,
            headers=req_headers,
            timeout=timeout,
        )
        _raise_apicil_http_error(r_save, "POST /arbitrage/asigner", request_payload=save_payload)

    operation_id = existing_draft_id
    try:
        save_resp_data = r_save.json() if (r_save.text or "").strip() else {}
    except ValueError:
        save_resp_data = {}
    if isinstance(save_resp_data, dict):
        new_id = _apicil_get_draft_id(save_resp_data)
        if new_id:
            operation_id = new_id

    if not operation_id:
        r_conf = session.get(
            f"{APICIL_HUB_BASE}/arbitrage/contrat/{cid}/existe",
            headers={"correlation": secrets.token_hex(8)},
            timeout=timeout,
        )
        if r_conf.status_code == 200 and (r_conf.text or "").strip():
            try:
                conf_drafts = _apicil_normalize_existing_drafts(r_conf.json())
                conf_match = _apicil_find_matching_draft(conf_drafts, effective_cf)
                operation_id = _apicil_get_draft_id(conf_match)
            except ValueError:
                pass

    bulletin_pdf_bytes: bytes | None = None
    bulletin_pdf_filename = ""
    if operation_id:
        # Positionne le brouillon sur l'étape récapitulatif dans le parcours conseiller (best-effort)
        try:
            session.post(
                f"{APICIL_HUB_BASE}/interne/operation/{operation_id}/etape",
                json={"etape": "recapitulatif_operation"},
                headers={
                    "correlation": secrets.token_hex(8),
                    "Content-Type": "application/json",
                },
                timeout=timeout,
            )
        except Exception:
            pass

        # Téléchargement du bulletin PDF en best-effort
        try:
            r_bul = session.get(
                f"{APICIL_HUB_BASE}/arbitrage/{operation_id}/bulletin",
                headers={
                    "correlation": secrets.token_hex(8),
                    "Accept": "application/pdf",
                },
                timeout=timeout,
            )
            if r_bul.status_code == 200 and r_bul.content and r_bul.content.startswith(b"%PDF"):
                bulletin_pdf_bytes = r_bul.content
                bulletin_pdf_filename = f"Bulletin_Arbitrage_APICIL_{cid}_{operation_id}.pdf"
        except Exception:
            pass

    return {
        "status": "SAVED_DRAFT",
        "mode": mode,
        "operation_id": operation_id,
        "contrat_id": cid,
        "nom_contrat": ctx.get("nom_contrat", ""),
        "type_produit": ctx.get("type_produit", ""),
        "code_fiscal": effective_cf,
        "type_signature": sig_norm,
        "montant_arbitre": montant_total_arbitre,
        "recap_url": recap_url,
        "bulletin_pdf_bytes": bulletin_pdf_bytes,
        "bulletin_pdf_filename": bulletin_pdf_filename,
        "warnings": warnings,
        "desinvestissements_resolus": desinvest_resolved,
        "reinvestissements_resolus": reinvest_resolved,
        "save_payload_preview": save_payload,
        "trusted_device_saved": bool(ctx.get("trusted_device_saved")),
    }


def delete_apicil_arbitrage_draft(
    apicil_username: str,
    apicil_password: str,
    operation_id: str | int,
    supprimer_activite: bool = True,
    otp: str | None = None,
    remember_device: bool = True,
    timeout: int = 20,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """Supprime/abandonne un brouillon d'arbitrage existant sur APICIL Hub."""
    op_id = str(operation_id or "").strip()
    if not op_id:
        raise ValueError("L'identifiant de l'opération APICIL (operation_id) est requis.")

    apicil_ctx = authenticate_apicil(
        apicil_username,
        apicil_password,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    session: requests.Session = apicil_ctx["session"]
    r_del = session.delete(
        f"{APICIL_HUB_BASE}/arbitrage/{op_id}",
        params={"supprimerActivite": "true" if supprimer_activite else "false"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_del, f"DELETE /arbitrage/{op_id}")
    return {"deleted": True, "operation_id": op_id}


def _apicil_mask_iban(iban: str) -> str:
    """Masque un IBAN pour affichage sécurisé (ex. `FR76 **** **** 1234`)."""
    cleaned = re.sub(r"\s+", "", str(iban or "")).upper()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]} **** **** {cleaned[-4:]}"


def _apicil_normalize_periodicite(val: str) -> tuple[str, str]:
    """Convertit une périodicité en `(CODE_UPPER, label_apicil)`."""
    raw = unicodedata.normalize("NFKD", str(val or "")).encode("ascii", "ignore").decode("ascii").strip().upper()
    mapping = {
        "MENSUELLE": ("MENSUELLE", "Mensuelle"),
        "MENSUEL": ("MENSUELLE", "Mensuelle"),
        "TRIMESTRIELLE": ("TRIMESTRIELLE", "Trimestrielle"),
        "TRIMESTRIEL": ("TRIMESTRIELLE", "Trimestrielle"),
        "SEMESTRIELLE": ("SEMESTRIELLE", "Semestrielle"),
        "SEMESTRIEL": ("SEMESTRIELLE", "Semestrielle"),
        "ANNUELLE": ("ANNUELLE", "Annuelle"),
        "ANNUEL": ("ANNUELLE", "Annuelle"),
    }
    if raw not in mapping:
        raise ValueError(
            f"Périodicité APICIL invalide : {val!r} "
            "(attendu : MENSUELLE, TRIMESTRIELLE, SEMESTRIELLE ou ANNUELLE)."
        )
    return mapping[raw]


def _apicil_build_vp_recap_url(
    contrat_id: str,
    type_signature: str = "ELECTRONIQUE",
    suspend: bool = False,
) -> str:
    """Construit l'URL directe du récapitulatif VP ou suppression VP sur APICIL Front."""
    cid = str(contrat_id).strip()
    if suspend:
        params = {"operation": "suppression-programme", "contratId": cid}
        return f"{APICIL_FRONT_ORIGIN}/#/operation/resiliation-option/recapitulatif?{urllib.parse.urlencode(params)}"
    params = {
        "operation": "versement-programme",
        "contratId": cid,
        "typeSignature": str(type_signature or "ELECTRONIQUE").strip().upper(),
    }
    return f"{APICIL_FRONT_ORIGIN}/#/recapitulatif-operation?{urllib.parse.urlencode(params)}"


def fetch_apicil_vp_context(
    apicil_username: str,
    apicil_password: str,
    contrat_id: str,
    otp: str | None = None,
    remember_device: bool = True,
    timeout: int = 25,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """Charge le contexte complet de versement programmé APICIL Hub pour un contrat AV ou PERIN."""
    cid = str(contrat_id or "").strip()
    if not cid:
        raise ValueError("L'identifiant de contrat APICIL (contratId) est requis.")

    apicil_ctx = authenticate_apicil(
        apicil_username,
        apicil_password,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    session: requests.Session = apicil_ctx["session"]

    r_det = session.get(f"{APICIL_HUB_BASE}/contrat/{cid}", headers={"correlation": secrets.token_hex(8)}, timeout=timeout)
    _raise_apicil_http_error(r_det, f"GET /contrat/{cid}")
    raw_detail = r_det.json() or {}
    raw_ibans = [it for it in (raw_detail.get("listeIban") or []) if isinstance(it, dict)]
    detail = _sanitize_apicil_detail(raw_detail)

    masked_ibans = [
        {
            "index": idx,
            "iban_masked": _apicil_mask_iban(it.get("iban") or ""),
            "bic": str(it.get("bic") or "").strip(),
            "titulaire": str(it.get("titulaire") or "").strip(),
        }
        for idx, it in enumerate(raw_ibans)
    ]

    r_elig = session.get(
        f"{APICIL_HUB_BASE}/versement/contrat/{cid}/eligible",
        params={"type": "PROGRAMME"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_elig, f"GET /versement/contrat/{cid}/eligible?type=PROGRAMME")
    eligible_payload = r_elig.json() or {}
    if not isinstance(eligible_payload, dict):
        eligible_payload = {}

    r_ex = session.get(
        f"{APICIL_HUB_BASE}/versement/contrat/{cid}/existe",
        params={"type": "PROGRAMME"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    existing_drafts: list[dict] = []
    if r_ex.status_code == 200 and (r_ex.text or "").strip():
        try:
            existing_drafts = _apicil_normalize_existing_drafts(r_ex.json())
        except ValueError:
            existing_drafts = []
    elif r_ex.status_code not in (200, 204, 404):
        _raise_apicil_http_error(r_ex, f"GET /versement/contrat/{cid}/existe?type=PROGRAMME")

    r_opt = session.get(
        f"{APICIL_HUB_BASE}/versement/contrat/{cid}/option",
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    active_vp = None
    if r_opt.status_code == 200 and (r_opt.text or "").strip():
        try:
            opt_data = r_opt.json()
            if isinstance(opt_data, dict) and (opt_data.get("montant") or opt_data.get("periodicite")):
                active_vp = opt_data
        except ValueError:
            active_vp = None
    elif r_opt.status_code not in (200, 204, 404):
        _raise_apicil_http_error(r_opt, f"GET /versement/contrat/{cid}/option")

    r_mm = session.get(
        f"{APICIL_HUB_BASE}/versement/contrat/{cid}/montantminmax",
        params={"type": "PROGRAMME"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_mm, f"GET /versement/contrat/{cid}/montantminmax?type=PROGRAMME")
    mm_payload = r_mm.json() or {}
    vp_mins_obj = (mm_payload.get("versementMinProfilGestion") or {}) if isinstance(mm_payload, dict) else {}
    min_by_periodicite = {
        "MENSUELLE": float(vp_mins_obj.get("minVersementProgrammeMensuel") or 0.0),
        "TRIMESTRIELLE": float(vp_mins_obj.get("minVersementProgrammeTrimestriel") or 0.0),
        "SEMESTRIELLE": float(vp_mins_obj.get("minVersementProgrammeSemestriel") or 0.0),
        "ANNUELLE": float(vp_mins_obj.get("minVersementProgrammeAnnuel") or 0.0),
    }

    r_tx = session.get(
        f"{APICIL_HUB_BASE}/versement/contrat/{cid}/tauxminmax",
        params={"type": "PROGRAMME"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_tx, f"GET /versement/contrat/{cid}/tauxminmax?type=PROGRAMME")
    tx_payload = r_tx.json() or {}
    if not isinstance(tx_payload, dict):
        tx_payload = {}

    r_sup = session.get(
        f"{APICIL_HUB_BASE}/versement/support/investissement/{cid}",
        params={"isInvestissementProgramme": "true"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_sup, f"GET /versement/support/investissement/{cid}")
    sup_payload = r_sup.json() or {}
    eligible_input_supports = [
        s for s in (sup_payload.get("supportDtoImpls") or []) if isinstance(s, dict)
    ]

    return {
        "contrat_id": cid,
        "nom_contrat": str(detail.get("nomContrat") or "").strip(),
        "type_produit": str(detail.get("typeProduit") or "").strip(),
        "typelibre": bool(detail.get("typelibre", True)),
        "statut": str(detail.get("statut") or "").strip(),
        "montant_encours": float(detail.get("montantEncours") or 0.0),
        "souscripteur": detail.get("souscripteur") or {},
        "eligible": bool(eligible_payload.get("eligible")),
        "eligible_payload": eligible_payload,
        "depasse_limite_age_deductibilite": bool(
            eligible_payload.get("estSouscripteurDepasseLimiteAgeDeductibilitePerinOuPerob")
        ),
        "has_active_vp": active_vp is not None,
        "active_vp": active_vp,
        "existing_draft": existing_drafts[0] if existing_drafts else None,
        "existing_drafts": existing_drafts,
        "liste_iban": masked_ibans,
        "min_by_periodicite": min_by_periodicite,
        "montant_minmax_raw": mm_payload if isinstance(mm_payload, dict) else {},
        "taux_frais_min": float(tx_payload.get("min") or 0.0),
        "taux_frais_max": float(tx_payload.get("max") or 4.5),
        "taux_derogatoire_autorise": bool(tx_payload.get("tauxDerogatoireAutorise", True)),
        "taux_minmax_raw": tx_payload,
        "eligible_input_supports": eligible_input_supports,
        "eligible_input_count": int(sup_payload.get("totalSupports") or len(eligible_input_supports)),
        "trusted_device_saved": bool(apicil_ctx.get("trusted_device_saved")),
        "_session": session,
        "_raw_ibans": raw_ibans,
    }


def prepare_and_save_apicil_vp_draft(
    apicil_username: str,
    apicil_password: str,
    contrat_id: str,
    periodicite_versement: str,
    montant_brut: float,
    repartition_fonds: list[dict],
    quantieme: int | None = None,
    taux_frais: float = 0.0,
    origine_fonds_key: str = "ofRevenusPro",
    origine_fonds_commentaire: str | None = None,
    iban_index: int = 0,
    per_deductible: bool | None = None,
    per_type_deductibilite: str = "1",
    type_signature: str = "ELECTRONIQUE",
    dry_run: bool = False,
    overwrite_existing: bool = True,
    otp: str | None = None,
    remember_device: bool = True,
    progress_callback=None,
    timeout: int = 25,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """
    Contrôle et enregistre un brouillon de versement programmé sur APICIL Hub.
    N'appelle JAMAIS `/transmettre` : aucun email/SMS n'est envoyé au client.
    """
    def _notify(step: int, total_steps: int, message: str) -> None:
        if progress_callback:
            progress_callback(step, total_steps, message)

    sig_norm = str(type_signature or "ELECTRONIQUE").strip().upper()
    if sig_norm not in ("ELECTRONIQUE", "PAPIER", "PRESENTIEL"):
        raise ValueError(
            f"Mode de signature APICIL invalide : {type_signature!r} "
            "(attendu : ELECTRONIQUE, PAPIER ou PRESENTIEL)."
        )
    per_code, per_label = _apicil_normalize_periodicite(periodicite_versement)

    if quantieme is not None:
        q_check = int(quantieme)
        if not (1 <= q_check <= 28):
            raise ValueError(f"Quantième invalide ({q_check}) : attendu entre 1 et 28.")

    gross_amt = round(float(montant_brut or 0.0), 2)
    if gross_amt <= 0.0:
        raise ValueError("Le montant brut du versement programmé doit être strictement positif.")

    fee_rate = round(float(taux_frais or 0.0), 4)
    if not repartition_fonds:
        raise ValueError("Aucun support fourni pour la répartition du versement programmé.")

    cid = str(contrat_id or "").strip()
    total_steps = 4
    _notify(1, total_steps, f"Authentification et lecture des paramètres VP APICIL ({cid})...")
    ctx = fetch_apicil_vp_context(
        apicil_username=apicil_username,
        apicil_password=apicil_password,
        contrat_id=cid,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    session: requests.Session = ctx["_session"]
    raw_ibans: list[dict] = ctx["_raw_ibans"]

    active_q = (ctx.get("active_vp") or {}).get("quantieme") if isinstance(ctx.get("active_vp"), dict) else None
    q_int = int(quantieme) if quantieme is not None else int(active_q or 10)
    if not (1 <= q_int <= 28):
        q_int = 10

    _notify(2, total_steps, "Contrôle d'éligibilité, des minimums et des frais...")
    if not ctx["eligible"]:
        elig_msg = (
            (ctx.get("eligible_payload") or {}).get("message")
            or f"code {(ctx.get('eligible_payload') or {}).get('code')}"
        )
        raise RuntimeError(f"Le contrat APICIL {cid} n'est pas éligible au versement programmé ({elig_msg}).")

    min_amt = float((ctx.get("min_by_periodicite") or {}).get(per_code) or 0.0)
    if min_amt > 0.0 and gross_amt < min_amt:
        raise ValueError(
            f"Montant ({gross_amt:.2f} €) inférieur au minimum APICIL pour la périodicité "
            f"{per_label} ({min_amt:.2f} €)."
        )

    tx_min = float(ctx.get("taux_frais_min") or 0.0)
    tx_max = float(ctx.get("taux_frais_max") or 5.0)
    if fee_rate < tx_min - 1e-6 or fee_rate > tx_max + 1e-6:
        raise ValueError(
            f"Taux de frais ({fee_rate:.2f} %) hors bornes APICIL [{tx_min:.2f} % ; {tx_max:.2f} %]."
        )

    _notify(3, total_steps, "Vérification des supports éligibles au versement programmé...")
    by_isin_in: dict[str, dict] = {}
    for sup in (ctx.get("eligible_input_supports") or []):
        s_isin = str(sup.get("code") or "").strip().upper()
        if s_isin:
            by_isin_in[s_isin] = sup

    clean_alloc: list[dict] = []
    for item in repartition_fonds:
        raw_isin = str(item.get("isin") or item.get("code_isin") or item.get("Code ISIN") or "").strip().upper()
        raw_nom = str(item.get("nom") or item.get("support") or item.get("Support") or raw_isin).strip()
        raw_pct = item.get("pourcentage")
        if raw_pct is None:
            raw_pct = item.get("pct", item.get("poids_pct", 0.0))
        pct = float(raw_pct or 0.0)
        if pct <= 0.0:
            continue
        if not raw_isin:
            raise ValueError(f"Code ISIN requis pour le support : {raw_nom}.")
        clean_alloc.append({"isin": raw_isin, "nom": raw_nom, "pct": pct})

    if not clean_alloc:
        raise ValueError("Aucun support avec un pourcentage > 0 %.")

    pct_sum = sum(r["pct"] for r in clean_alloc)
    if abs(pct_sum - 100.0) > 0.05:
        raise ValueError(
            f"La somme des pourcentages de répartition doit valoir 100 % (actuel : {pct_sum:.2f} %)."
        )

    pcts_rounded = [round(r["pct"] / pct_sum * 100.0, 2) for r in clean_alloc]
    pct_diff = round(100.0 - sum(pcts_rounded), 2)
    if abs(pct_diff) > 0.0:
        idx_max_p = max(range(len(pcts_rounded)), key=lambda i: pcts_rounded[i])
        pcts_rounded[idx_max_p] = round(pcts_rounded[idx_max_p] + pct_diff, 2)

    warnings: list[str] = []
    reinvest_api: list[dict] = []
    supports_out: list[dict] = []
    seen_isins: set[str] = set()
    net_amt = round(gross_amt * (1.0 - fee_rate / 100.0), 2)

    for entry, pct_out in zip(clean_alloc, pcts_rounded):
        isin_u = entry["isin"]
        if isin_u in seen_isins:
            raise ValueError(f"Support en doublon dans la répartition : {isin_u}.")
        seen_isins.add(isin_u)

        matched_in = by_isin_in.get(isin_u)
        if matched_in is None:
            raise ValueError(
                f"Le support « {entry['nom']} » ({isin_u}) n'est pas éligible au versement programmé "
                f"sur le contrat APICIL {cid}."
            )
        if matched_in.get("specifique"):
            warnings.append(
                f"Support spécifique détecté : {matched_in.get('libelle') or isin_u} ({isin_u})."
            )
        reinvest_api.append({"codeIsinSupport": isin_u, "pourcentage": pct_out})
        supports_out.append(
            {
                "code_isin": isin_u,
                "libelle": str(matched_in.get("libelle") or entry["nom"]).strip(),
                "type_support": str(matched_in.get("typeSupport") or "").strip(),
                "pourcentage": pct_out,
                "montant_net_estime": round(net_amt * pct_out / 100.0, 2),
            }
        )

    # IBAN de prélèvement (en mémoire pour POST/PUT, masqué dans les previews)
    donnees_bancaires: dict[str, str] = {}
    iban_masked = ""
    if raw_ibans:
        eff_idx = iban_index if 0 <= iban_index < len(raw_ibans) else 0
        chosen_iban = raw_ibans[eff_idx]
        raw_iban_str = str(chosen_iban.get("iban") or "").strip()
        donnees_bancaires = {
            "bic": str(chosen_iban.get("bic") or "").strip(),
            "iban": raw_iban_str,
            "titulaire": str(chosen_iban.get("titulaire") or "").strip(),
        }
        iban_masked = _apicil_mask_iban(raw_iban_str)
    else:
        warnings.append(
            "Aucun IBAN pré-enregistré retourné par /contrat/{id} : vérifiez le mandat SEPA dans APICIL Hub."
        )

    of_key = str(origine_fonds_key or "ofRevenusPro").strip()
    valid_of_keys = {
        "ofRevenusPro",
        "ofAutresPlacements",
        "ofVenteImmobiliere",
        "ofCessionActifs",
        "ofBiensMobiliers",
        "ofSuccessionDonation",
        "ofDonation",
        "ofTresorerieEntreprise",
        "ofAutre",
    }
    if of_key not in valid_of_keys:
        of_key = "ofRevenusPro"
    origine_payload: dict = {
        of_key: gross_amt,
        "ofAutreCommentaire": (str(origine_fonds_commentaire or "").strip() or None) if of_key == "ofAutre" else None,
    }

    save_payload: dict = {
        "contratId": cid,
        "typeVersement": "PROGRAMME",
        "modePaiement": "P",
        "modeInvestissement": "CHOIX",
        "montant": gross_amt,
        "periodicite": per_label,
        "quantieme": q_int,
        "fraisPartTaux": {"apporteur": 0, "compagnie": 0},
        "tauxDerogatoire": fee_rate,
        "typeDerogation": "DEROGATION_SUR_TOUTE_PART_AM" if fee_rate > 0.0 else None,
        "origineDesFonds": origine_payload,
        "typeSignature": sig_norm,
        "donneesBancaires": donnees_bancaires,
    }
    if ctx.get("typelibre", True):
        save_payload["repartitionInvestissement"] = reinvest_api

    # IMPORTANT (bundle officiel EEe) : sur PERIN, `deduction` = renoncerDeductibiliteVP !
    if str(ctx.get("type_produit") or "").upper() == "PERIN":
        if ctx.get("depasse_limite_age_deductibilite"):
            renoncer = True
        elif per_deductible is None:
            renoncer = False
        else:
            renoncer = not bool(per_deductible)
        save_payload["deduction"] = renoncer
        save_payload["typeDeductibilite"] = "" if renoncer else str(per_type_deductibilite or "1")

    preview_payload = json.loads(json.dumps(save_payload))
    if isinstance(preview_payload.get("donneesBancaires"), dict) and preview_payload["donneesBancaires"].get("iban"):
        preview_payload["donneesBancaires"]["iban"] = iban_masked

    existing_draft = ctx.get("existing_draft")
    existing_draft_id = _apicil_get_draft_id(existing_draft)
    recap_url = _apicil_build_vp_recap_url(cid, type_signature=sig_norm, suspend=False)

    if dry_run:
        return {
            "status": "DRY_RUN_VALIDATED",
            "saved": False,
            "mode": "dry_run",
            "contrat_id": cid,
            "nom_contrat": ctx.get("nom_contrat", ""),
            "type_produit": ctx.get("type_produit", ""),
            "periodicite": per_label,
            "quantieme": q_int,
            "montant_brut": gross_amt,
            "taux_frais": fee_rate,
            "montant_net_estime": net_amt,
            "type_signature": sig_norm,
            "iban_masked": iban_masked,
            "existing_draft_id": existing_draft_id,
            "recap_url": recap_url,
            "warnings": warnings,
            "supports": supports_out,
            "save_payload_preview": preview_payload,
            "trusted_device_saved": bool(ctx.get("trusted_device_saved")),
        }

    if existing_draft_id and not overwrite_existing:
        raise RuntimeError(
            f"Un brouillon de versement programmé APICIL existe déjà (ID {existing_draft_id}). "
            "Activez la mise à jour du brouillon existant ou supprimez-le avant d'en créer un nouveau."
        )

    _notify(
        4,
        total_steps,
        (
            f"Mise à jour du brouillon VP APICIL #{existing_draft_id} (sans envoi client)..."
            if existing_draft_id
            else "Enregistrement du brouillon VP sur APICIL Hub (sans envoi client)..."
        ),
    )
    req_headers = {"correlation": secrets.token_hex(8), "Content-Type": "application/json"}
    if existing_draft_id:
        mode = "updated"
        r_save = session.put(
            f"{APICIL_HUB_BASE}/versement/asigner/{existing_draft_id}",
            json=save_payload,
            headers=req_headers,
            timeout=timeout,
        )
        _raise_apicil_http_error(r_save, f"PUT /versement/asigner/{existing_draft_id}", request_payload=preview_payload)
    else:
        mode = "created"
        r_save = session.post(
            f"{APICIL_HUB_BASE}/versement/asigner",
            json=save_payload,
            headers=req_headers,
            timeout=timeout,
        )
        _raise_apicil_http_error(r_save, "POST /versement/asigner", request_payload=preview_payload)

    operation_id = existing_draft_id
    try:
        save_resp_data = r_save.json() if (r_save.text or "").strip() else {}
    except ValueError:
        save_resp_data = {}
    if isinstance(save_resp_data, dict):
        new_id = _apicil_get_draft_id(save_resp_data)
        if new_id:
            operation_id = new_id

    if not operation_id:
        r_conf = session.get(
            f"{APICIL_HUB_BASE}/versement/contrat/{cid}/existe",
            params={"type": "PROGRAMME"},
            headers={"correlation": secrets.token_hex(8)},
            timeout=timeout,
        )
        if r_conf.status_code == 200 and (r_conf.text or "").strip():
            try:
                conf_drafts = _apicil_normalize_existing_drafts(r_conf.json())
                operation_id = _apicil_get_draft_id(conf_drafts[0] if conf_drafts else None)
            except ValueError:
                pass

    bulletin_pdf_bytes: bytes | None = None
    bulletin_pdf_filename = ""
    if operation_id:
        try:
            session.post(
                f"{APICIL_HUB_BASE}/interne/operation/{operation_id}/etape",
                json={"etape": "recapitulatif_operation"},
                headers={"correlation": secrets.token_hex(8), "Content-Type": "application/json"},
                timeout=timeout,
            )
        except Exception:
            pass

        try:
            r_bul = session.get(
                f"{APICIL_HUB_BASE}/versement/{operation_id}/bulletin",
                headers={"correlation": secrets.token_hex(8), "Accept": "application/pdf"},
                timeout=timeout,
            )
            if r_bul.status_code == 200 and r_bul.content and r_bul.content.startswith(b"%PDF"):
                bulletin_pdf_bytes = r_bul.content
                bulletin_pdf_filename = f"Bulletin_VP_APICIL_{cid}_{operation_id}.pdf"
        except Exception:
            pass

    return {
        "status": "SAVED_DRAFT",
        "saved": True,
        "mode": mode,
        "operation_id": operation_id,
        "contrat_id": cid,
        "nom_contrat": ctx.get("nom_contrat", ""),
        "type_produit": ctx.get("type_produit", ""),
        "periodicite": per_label,
        "quantieme": q_int,
        "montant_brut": gross_amt,
        "taux_frais": fee_rate,
        "montant_net_estime": net_amt,
        "type_signature": sig_norm,
        "iban_masked": iban_masked,
        "recap_url": recap_url,
        "bulletin_pdf_bytes": bulletin_pdf_bytes,
        "bulletin_pdf_filename": bulletin_pdf_filename,
        "warnings": warnings,
        "supports": supports_out,
        "save_payload_preview": preview_payload,
        "trusted_device_saved": bool(ctx.get("trusted_device_saved")),
    }


def suspend_apicil_vp_draft(
    apicil_username: str,
    apicil_password: str,
    contrat_id: str,
    type_signature: str = "ELECTRONIQUE",
    dry_run: bool = False,
    otp: str | None = None,
    remember_device: bool = True,
    timeout: int = 25,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """
    Prépare et enregistre en brouillon la suppression/suspension d'un versement programmé actif
    sur APICIL Hub (`POST /versement/retireroption/asigner`). N'appelle JAMAIS `/transmettre`.
    """
    sig_norm = str(type_signature or "ELECTRONIQUE").strip().upper()
    if sig_norm not in ("ELECTRONIQUE", "PAPIER", "PRESENTIEL"):
        raise ValueError(
            f"Mode de signature APICIL invalide : {type_signature!r} "
            "(attendu : ELECTRONIQUE, PAPIER ou PRESENTIEL)."
        )

    cid = str(contrat_id or "").strip()
    ctx = fetch_apicil_vp_context(
        apicil_username=apicil_username,
        apicil_password=apicil_password,
        contrat_id=cid,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    if not ctx.get("has_active_vp"):
        raise RuntimeError(f"Aucun versement programmé actif détecté sur le contrat APICIL {cid}.")

    save_payload = {
        "contratId": int(cid) if cid.isdigit() else cid,
        "typeSignature": sig_norm,
    }
    recap_url = _apicil_build_vp_recap_url(cid, type_signature=sig_norm, suspend=True)

    if dry_run:
        return {
            "status": "DRY_RUN_VALIDATED",
            "saved": False,
            "action": "suspend",
            "contrat_id": cid,
            "type_signature": sig_norm,
            "active_vp": ctx.get("active_vp"),
            "recap_url": recap_url,
            "save_payload_preview": save_payload,
            "trusted_device_saved": bool(ctx.get("trusted_device_saved")),
        }

    session: requests.Session = ctx["_session"]
    r_save = session.post(
        f"{APICIL_HUB_BASE}/versement/retireroption/asigner",
        json=save_payload,
        headers={"correlation": secrets.token_hex(8), "Content-Type": "application/json"},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_save, "POST /versement/retireroption/asigner", request_payload=save_payload)

    operation_id = ""
    try:
        data = r_save.json() if (r_save.text or "").strip() else {}
        if isinstance(data, dict):
            operation_id = _apicil_get_draft_id(data)
    except ValueError:
        pass

    bulletin_pdf_bytes: bytes | None = None
    bulletin_pdf_filename = ""
    if operation_id:
        try:
            session.post(
                f"{APICIL_HUB_BASE}/interne/operation/{operation_id}/etape",
                json={"etape": "recapitulatif_operation"},
                headers={"correlation": secrets.token_hex(8), "Content-Type": "application/json"},
                timeout=timeout,
            )
        except Exception:
            pass
        try:
            r_bul = session.get(
                f"{APICIL_HUB_BASE}/versement/{operation_id}/bulletin",
                headers={"correlation": secrets.token_hex(8), "Accept": "application/pdf"},
                timeout=timeout,
            )
            if r_bul.status_code == 200 and r_bul.content and r_bul.content.startswith(b"%PDF"):
                bulletin_pdf_bytes = r_bul.content
                bulletin_pdf_filename = f"Bulletin_Suspension_VP_APICIL_{cid}_{operation_id}.pdf"
        except Exception:
            pass

    return {
        "status": "SAVED_DRAFT",
        "saved": True,
        "action": "suspend",
        "operation_id": operation_id,
        "contrat_id": cid,
        "type_signature": sig_norm,
        "recap_url": recap_url,
        "bulletin_pdf_bytes": bulletin_pdf_bytes,
        "bulletin_pdf_filename": bulletin_pdf_filename,
        "save_payload_preview": save_payload,
        "trusted_device_saved": bool(ctx.get("trusted_device_saved")),
    }


def delete_apicil_vp_draft(
    apicil_username: str,
    apicil_password: str,
    operation_id: str | int,
    supprimer_activite: bool = True,
    otp: str | None = None,
    remember_device: bool = True,
    timeout: int = 20,
    device_vault_path: Path = APICIL_DEVICE_VAULT_PATH,
) -> dict:
    """Supprime/abandonne un brouillon de versement programmé existant sur APICIL Hub."""
    op_id = str(operation_id or "").strip()
    if not op_id:
        raise ValueError("L'identifiant de l'opération APICIL (operation_id) est requis.")

    apicil_ctx = authenticate_apicil(
        apicil_username,
        apicil_password,
        otp=otp,
        remember_device=remember_device,
        timeout=timeout,
        device_vault_path=device_vault_path,
    )
    session: requests.Session = apicil_ctx["session"]
    r_del = session.delete(
        f"{APICIL_HUB_BASE}/versement/{op_id}",
        params={"supprimerActivite": "true" if supprimer_activite else "false"},
        headers={"correlation": secrets.token_hex(8)},
        timeout=timeout,
    )
    _raise_apicil_http_error(r_del, f"DELETE /versement/{op_id}")
    return {"deleted": True, "operation_id": op_id}


# =============================================================================
# Suravenir Oriadys — Formulaire E-Signature (Investissement progressif IPRO1)
# =============================================================================

_ORIADYS_EFORM_CTX_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_ORIADYS_EFORM_CACHE_TTL_SECONDS = 420.0


def authenticate_oriadys_eform(
    username: str,
    password: str,
    timeout: int = 30,
    force_refresh: bool = False,
) -> dict:
    """
    Authentifie l'utilisateur sur Oriadys Suravenir pour le portlet Formulaire E-Signature
    (`EFormPortlet`) et récupère le profil courtier + les jetons OAuth2 PKCE (`EFormPortlet`
    et `LifeConsultationPortlet`).
    """
    clean_user = (username or "").strip()
    pw_hash = hashlib.sha256((password or "").encode("utf-8")).hexdigest()
    cache_key = (clean_user, pw_hash)
    now_ts = time.monotonic()

    if not force_refresh and cache_key in _ORIADYS_EFORM_CTX_CACHE:
        cached_at, cached_ctx = _ORIADYS_EFORM_CTX_CACHE[cache_key]
        if (now_ts - cached_at) < _ORIADYS_EFORM_CACHE_TTL_SECONDS:
            return cached_ctx
    elif force_refresh:
        _ORIADYS_EFORM_CTX_CACHE.pop(cache_key, None)

    sess, cc_html, _plid, _group_id = _oriadys_liferay_login(clean_user, password, timeout=timeout)
    lp_lc = _oriadys_extract_portlet_params(
        cc_html,
        "com_arkea_suravenir_portal_common_life_consultation_LifeConsultationPortlet",
    )

    r_eform = sess.get(ORIADYS_EFORM_URL, timeout=timeout)
    r_eform.raise_for_status()
    lp_ef = _oriadys_extract_portlet_params(r_eform.text, ORIADYS_EFORM_PORTLET_ID)

    portal_url = str(lp_ef.get("portalUrl") or lp_lc.get("portalUrl") or ORIADYS_BASE_URL).rstrip("/")
    ef_client_id = str(lp_ef.get("clientId") or "id-1ab1b515-9380-7aaf-32e3-451be6b3c668")
    lc_client_id = str(lp_lc.get("clientId") or "id-d0911cf6-926a-b386-9e52-995c71d5aa61")

    access_token = _oriadys_oauth2_pkce_token(sess, portal_url, ef_client_id, timeout=timeout)
    contract_access_token = _oriadys_oauth2_pkce_token(sess, portal_url, lc_client_id, timeout=timeout)

    api_forms_url = str(lp_ef.get("apiFormsUrl") or "http://apiforms.s.arkea.com:8080/apiforms/api/v1").rstrip("/")
    partner_code = str(lp_ef.get("partnerCode") or lp_ef.get("userPartnerCode") or "00344")
    actor_number = str(lp_ef.get("actorNumber") or "").strip()
    person_number = str(lp_ef.get("personNumber") or "").strip()
    application_id = str(lp_ef.get("applicationId") or "PF").strip()
    docusign_url = str(lp_ef.get("docusignUrl") or f"{portal_url}/suivi-des-demandes-e-formulaire#/suivi").strip()

    broker: dict = {}
    if person_number.isdigit():
        r_broker = sess.post(
            f"{portal_url}/o/arkea-rest-endpoint-person-management/v1.0/person-data-by-no-pse",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": portal_url,
                "Referer": ORIADYS_EFORM_URL,
            },
            json={
                "numeroPersonne": int(person_number),
                "codeActeur": "CLIENT",
                "lstTypeEnsembleDonnees": ["PERSONNE_REPRESENTANTS_LEGAUX"],
            },
            timeout=timeout,
        )
        _raise_oriadys_http_error(r_broker, "person-data-by-no-pse")
        broker = (r_broker.json() or {}).get("person") or {}

    ctx = {
        "session": sess,
        "access_token": access_token,
        "contract_access_token": contract_access_token,
        "portal_url": portal_url,
        "api_forms_url": api_forms_url,
        "partner_code": partner_code,
        "actor_number": actor_number,
        "person_number": person_number,
        "application_id": application_id,
        "docusign_url": docusign_url,
        "broker": broker,
        "username": clean_user,
        "password": password,
        "_cache_key": cache_key,
    }
    _ORIADYS_EFORM_CTX_CACHE[cache_key] = (time.monotonic(), ctx)
    return ctx


def _oriadys_eform_auth_headers(ctx: dict, token_override: str | None = None) -> dict:
    tok = token_override or ctx["access_token"]
    return {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": ctx["portal_url"],
        "Referer": ORIADYS_EFORM_URL,
    }


def _oriadys_eform_proxy_get(ctx: dict, resource_url: str, timeout: int = 20):
    resp = ctx["session"].get(
        f"{ctx['portal_url']}/o/arkea/rest",
        params={"_targetUrl": resource_url},
        headers={"Accept": "application/json", "Content-Type": "application/json", "Origin": ctx["portal_url"], "Referer": ORIADYS_EFORM_URL},
        timeout=timeout,
    )
    if resp.status_code == 404:
        return None
    _raise_oriadys_http_error(resp, resource_url.split("/")[-1])
    return resp.json()


def _oriadys_eform_proxy_post(ctx: dict, resource_url: str, payload: dict, timeout: int = 25):
    resp = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea/rest",
        params={"_targetUrl": resource_url},
        headers=_oriadys_eform_auth_headers(ctx),
        json=payload,
        timeout=timeout,
    )
    _raise_oriadys_http_error(resp, resource_url.split("/")[-1], request_payload=payload)
    return resp.json()


def _oriadys_eform_broker_dict(
    ctx: dict,
    motif_code: str = "",
    name_override: str | None = None,
    no_pse: str = "",
    numero_structure: str = "",
    return_url_override: str | None = None,
) -> dict:
    broker = ctx.get("broker") or {}
    telecoms = broker.get("telecomsContact") or {}
    tels = ((telecoms.get("telephones") or {}).get("telephones")) or []
    mob = next((str(t.get("number") or "") for t in tels if t.get("telephoneType") == "MOBILE"), "")
    pro = next((str(t.get("number") or "") for t in tels if t.get("telephoneType") == "PROFESSIONAL"), "")
    default_name = f"{broker.get('firstname') or ''} {broker.get('lastname') or ''}".strip()
    return {
        "codePartenaire": str(ctx["partner_code"]),
        "email": str(telecoms.get("email") or ""),
        "motifDemande": str(motif_code or ""),
        "name": str(name_override or default_name),
        "noPse": str(no_pse or ""),
        "numeroActeur": str(ctx.get("actor_number") or ""),
        "numeroStructure": str(numero_structure or ""),
        "returnUrl": str(return_url_override or ctx.get("docusign_url") or ""),
        "role": "COURTIER",
        "telephonePortable": mob,
        "telephoneProfessionnel": pro,
    }


def fetch_suravenir_eform_motifs(
    username: str,
    password: str,
    form_type: str = "SE",
    timeout: int = 20,
) -> list[dict]:
    """Liste les motifs disponibles dans Oriadys Formulaire E-Signature (ex: `IPRO1`)."""
    ctx = authenticate_oriadys_eform(username, password, timeout=timeout)
    target = f"{ctx['api_forms_url']}/gesparam/partnerMotif/{ctx['partner_code']}/{form_type}"
    data = _oriadys_eform_proxy_get(ctx, target, timeout=timeout)
    return data if isinstance(data, list) else []


def fetch_suravenir_eform_context(
    username: str,
    password: str,
    contract_reference: str,
    timeout: int = 25,
) -> dict:
    """
    Charge le contexte complet Formulaire E-Signature Suravenir pour un contrat donné :
    conformité client, coordonnées du contrat, date d'ouverture et raison sociale courtier.
    """
    ref_clean = str(contract_reference or "").strip()
    if not ref_clean:
        raise ValueError("La référence du contrat Suravenir est requise.")

    ctx = authenticate_oriadys_eform(username, password, timeout=timeout)
    ref_enc = urllib.parse.quote(ref_clean, safe="")

    # 1. Résoudre externalPersonId via contract-details (token LifeConsultationPortlet)
    r_cd = ctx["session"].get(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_enc}",
        headers=_oriadys_eform_auth_headers(ctx, token_override=ctx["contract_access_token"]),
        params={"partnerCode": ctx["partner_code"]},
        timeout=timeout,
    )
    if r_cd.status_code in (401, 403):
        ctx = authenticate_oriadys_eform(username, password, timeout=timeout, force_refresh=True)
        r_cd = ctx["session"].get(
            f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract-life/v1.0/contract-details/{ref_enc}",
            headers=_oriadys_eform_auth_headers(ctx, token_override=ctx["contract_access_token"]),
            params={"partnerCode": ctx["partner_code"]},
            timeout=timeout,
        )
    _raise_oriadys_http_error(r_cd, "contract-details")
    cd_data = r_cd.json() or {}
    ext_id = ""
    for part in (cd_data.get("contractParticipants") or []):
        if part.get("externalPersonId"):
            ext_id = str(part["externalPersonId"]).strip()
            break
    if not ext_id:
        raise RuntimeError(f"Souscripteur (`externalPersonId`) introuvable pour '{ref_clean}'.")

    # 2. Récupérer raisonSocialeActeur via person-domain/search-common-person
    ext_padded = ext_id.zfill(25)[-25:]
    r_pd = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-person-domain/v1.0/person-domain/search-common-person",
        headers=_oriadys_eform_auth_headers(ctx),
        json={
            "codePartenaire": ctx["partner_code"],
            "identifiantPersonneExterne": ext_padded,
            "typeRecherche": "BASE_CLIENT",
        },
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_pd, "search-common-person")
    pd_list = (r_pd.json() or {}).get("listeDonneesPersonne") or []
    person_domain = pd_list[0] if pd_list else {}
    raison_sociale = str(person_domain.get("raisonSocialeActeur") or "").strip()

    # 3. Liste des contrats E-Form pour récupérer nomContrat + souscriptionDate
    r_ctrs = ctx["session"].get(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-contract/v1.0/get-list-contracts",
        headers=_oriadys_eform_auth_headers(ctx),
        params={
            "partnerCode": ctx["partner_code"],
            "applicationId": ctx["application_id"],
            "externalPersonId": ext_id,
        },
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_ctrs, "get-list-contracts")
    ctrs = r_ctrs.json() if isinstance(r_ctrs.json(), list) else []
    digits_target = re.sub(r"\D", "", ref_clean)
    matched_ctr = None
    for c in ctrs:
        ext_cid = str(c.get("externalContractId") or "").strip()
        if ext_cid == ref_clean or (digits_target and re.sub(r"\D", "", ext_cid) == digits_target):
            matched_ctr = c
            break
    if not matched_ctr:
        matched_ctr = {
            "externalContractId": ref_clean,
            "longLabelProduct": str(((cd_data.get("product") or {}).get("productLabel")) or "").strip(),
            "souscriptionDate": None,
        }

    raw_sub_date = matched_ctr.get("souscriptionDate")
    date_ouverture_fr = ""
    if raw_sub_date:
        ts_sub = str(raw_sub_date).split("T")[0]
        m_dt = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", ts_sub)
        if m_dt:
            date_ouverture_fr = f"{m_dt.group(3)}/{m_dt.group(2)}/{m_dt.group(1)}"

    # 4. Vérification conformité & DTO client via POST /client/
    broker_req = _oriadys_eform_broker_dict(ctx)
    client_dto = _oriadys_eform_proxy_post(
        ctx,
        f"{ctx['api_forms_url']}/client/",
        {"courtier": broker_req, "idtPseExtClient": ext_id},
        timeout=timeout,
    ) or {}

    return_url = f"{ctx['portal_url']}/suivi-des-demandes-e-formulaire#/suivi"
    return {
        "contract_reference": str(matched_ctr.get("externalContractId") or ref_clean).strip(),
        "product_label": str(matched_ctr.get("longLabelProduct") or "").strip(),
        "souscription_date": date_ouverture_fr,
        "external_person_id": str(client_dto.get("id") or ext_id),
        "raison_sociale_acteur": raison_sociale,
        "is_compliant": bool(client_dto.get("isCompliant")),
        "compliance_messages": list(client_dto.get("complianceMessages") or []),
        "return_url": return_url,
        "client_summary": {
            "civilite": client_dto.get("civilite"),
            "name": client_dto.get("name"),
            "lastName": client_dto.get("lastName"),
            "ville": client_dto.get("ville"),
        },
        "_internal": {
            "ctx": ctx,
            "client_dto": client_dto,
        },
    }


def create_suravenir_eform_envelope(
    username: str,
    password: str,
    contract_reference: str,
    motif_code: str = "IPRO1",
    dry_run: bool = True,
    progress_callback=None,
    timeout: int = 30,
) -> dict:
    """
    Crée l'enveloppe DocuSign sur Oriadys Formulaire E-Signature (`POST /signer/docusign`)
    pour le motif donné (par défaut `IPRO1` = Investissement progressif).
    Si `dry_run=True`, vérifie la conformité et construit l'aperçu sans créer d'enveloppe.
    """
    def _notify(step: int, total: int, msg: str):
        if progress_callback:
            progress_callback(step, total, msg)

    _notify(1, 3, "Authentification et chargement du dossier E-Formulaire Suravenir...")
    ef_ctx = fetch_suravenir_eform_context(username, password, contract_reference, timeout=timeout)

    if not ef_ctx["is_compliant"]:
        msgs = "; ".join(str(m) for m in (ef_ctx.get("compliance_messages") or [])) or "Client non conforme dans Oriadys"
        raise ValueError(f"Dossier client non éligible au Formulaire E-Signature Suravenir : {msgs}")

    _notify(2, 3, "Préparation de la demande Investissement progressif (IPRO1)...")
    internal = ef_ctx["_internal"]
    ctx = internal["ctx"]
    client_dto = json.loads(json.dumps(internal["client_dto"]))
    client_dto["role"] = "CLIENT1"

    return_url = ef_ctx["return_url"]
    base_courtier = dict(client_dto.get("courtier") or _oriadys_eform_broker_dict(ctx))
    courtier_payload = {
        **base_courtier,
        "name": ef_ctx["raison_sociale_acteur"] or base_courtier.get("name") or "",
        "motifDemande": str(motif_code or "IPRO1").strip(),
        "returnUrl": return_url,
        "telephonePortable": base_courtier.get("telephonePortable") or "",
        "telephoneProfessionnel": base_courtier.get("telephoneProfessionnel") or "",
    }
    if isinstance(client_dto.get("courtier"), dict):
        client_dto["courtier"]["returnUrl"] = return_url

    contrat_payload = {
        "nomContrat": ef_ctx["product_label"],
        "numeroContrat": ef_ctx["contract_reference"],
        "dateOuvertureContrat": ef_ctx["souscription_date"],
    }
    envelope_payload = {
        "clientList": [client_dto],
        "courtier": courtier_payload,
        "contrat": contrat_payload,
    }

    safe_preview = {
        "motifDemande": courtier_payload["motifDemande"],
        "courtier_name": courtier_payload["name"],
        "codePartenaire": courtier_payload.get("codePartenaire"),
        "numeroActeur": courtier_payload.get("numeroActeur"),
        "returnUrl": return_url,
        "contrat": contrat_payload,
        "client": {
            "id": ef_ctx["external_person_id"],
            "role": client_dto["role"],
            "isCompliant": ef_ctx["is_compliant"],
            **ef_ctx["client_summary"],
        },
    }

    if dry_run:
        _notify(3, 3, "Mode vérification (dry-run) terminé sans création d'enveloppe DocuSign.")
        return {
            "created": False,
            "dry_run": True,
            "motif_code": courtier_payload["motifDemande"],
            "contract_reference": ef_ctx["contract_reference"],
            "product_label": ef_ctx["product_label"],
            "souscription_date": ef_ctx["souscription_date"],
            "is_compliant": ef_ctx["is_compliant"],
            "payload_preview": safe_preview,
            "eform_url": ORIADYS_EFORM_URL,
        }

    _notify(3, 3, "Génération du formulaire DocuSign Suravenir...")
    resp_data = _oriadys_eform_proxy_post(
        ctx,
        f"{ctx['api_forms_url']}/signer/docusign",
        envelope_payload,
        timeout=timeout,
    )
    envelope_uri = ""
    envelope_id = ""
    if isinstance(resp_data, dict):
        envelope_uri = str(resp_data.get("uri") or resp_data.get("url") or "").strip()
        envelope_id = str(resp_data.get("envelopeId") or resp_data.get("identifiantEnveloppe") or "").strip()
    elif isinstance(resp_data, str):
        envelope_uri = resp_data.strip()

    return {
        "created": True,
        "dry_run": False,
        "motif_code": courtier_payload["motifDemande"],
        "contract_reference": ef_ctx["contract_reference"],
        "product_label": ef_ctx["product_label"],
        "souscription_date": ef_ctx["souscription_date"],
        "is_compliant": ef_ctx["is_compliant"],
        "envelope_uri": envelope_uri,
        "envelope_id": envelope_id,
        "raw_response": resp_data,
        "eform_url": ORIADYS_EFORM_URL,
    }


def fetch_suravenir_eform_followups(
    username: str,
    password: str,
    form_type: str = "SE",
    contract_reference: str | None = None,
    motif_filter: str | None = None,
    timeout: int = 20,
) -> list[dict]:
    """Récupère l'historique des demandes Formulaire E-Signature Suravenir."""
    ctx = authenticate_oriadys_eform(username, password, timeout=timeout)
    target = (
        f"{ctx['api_forms_url']}/historisation/getDemandesNonPageable/"
        f"{ctx['partner_code']}/{ctx['actor_number']}/{ctx['person_number']}/{form_type}"
    )
    raw_items = _oriadys_eform_proxy_get(ctx, target, timeout=timeout)
    if not isinstance(raw_items, list):
        return []

    contract_digits = re.sub(r"\D", "", contract_reference or "")
    motif_low = (motif_filter or "").strip().lower()

    results: list[dict] = []
    for item in raw_items:
        h = (item or {}).get("historisationDTO") or {}
        clients = (item or {}).get("demandeClientDTO") or []
        first_cli = clients[0] if clients else {}
        ctr_str = " ".join(str(h.get("identifiantContratExterne") or "").split())
        motif_str = str(h.get("motifDemande") or "").strip()

        if contract_digits and re.sub(r"\D", "", ctr_str) != contract_digits:
            continue
        if motif_low and motif_low not in motif_str.lower():
            continue

        results.append(
            {
                "identifiant_demande": h.get("identifiantDemande"),
                "envelope_id": str(h.get("identifiantEnveloppe") or "").strip(),
                "date_demande": str(h.get("dateDemande") or "")[:10],
                "timestamp": str(h.get("timestamp") or "")[:19].replace("T", " "),
                "motif": motif_str,
                "contrat": ctr_str,
                "statut": str(h.get("codeStatut") or "").strip(),
                "client_nom": str(first_cli.get("nomComplet") or "").strip(),
                "external_person_id": str(first_cli.get("identifiantPersonneExterne") or "").strip(),
                "partner_code": str(h.get("codePartenaire") or ctx["partner_code"]).strip(),
            }
        )
    return results


def get_suravenir_eform_envelope_url(
    username: str,
    password: str,
    envelope_id: str,
    external_person_id: str,
    motif_code: str = "IPRO1",
    partner_code: str | None = None,
    timeout: int = 20,
) -> str:
    """Régénère l'URL DocuSign d'une demande E-Formulaire existante."""
    ctx = authenticate_oriadys_eform(username, password, timeout=timeout)
    pcode = str(partner_code or ctx["partner_code"]).strip()
    ext_padded = str(external_person_id or "").strip().zfill(25)[-25:]

    r_pd = ctx["session"].post(
        f"{ctx['portal_url']}/o/arkea-rest-endpoint-person-domain/v1.0/person-domain/search-common-person",
        headers=_oriadys_eform_auth_headers(ctx),
        json={
            "codePartenaire": pcode,
            "identifiantPersonneExterne": ext_padded,
            "typeRecherche": "BASE_CLIENT",
        },
        timeout=timeout,
    )
    _raise_oriadys_http_error(r_pd, "search-common-person")
    pd_list = (r_pd.json() or {}).get("listeDonneesPersonne") or []
    person_domain = pd_list[0] if pd_list else {}

    no_pse = str(person_domain.get("numeroPersonne") or "")
    structure = str(((person_domain.get("acteur") or {}).get("structure")) or "")
    return_url = f"{ctx['portal_url']}/suivi-des-demandes-e-formulaire#/suivi"

    courtier_payload = _oriadys_eform_broker_dict(
        ctx,
        motif_code=motif_code,
        no_pse=no_pse,
        numero_structure=structure,
        return_url_override=return_url,
    )
    resp = _oriadys_eform_proxy_post(
        ctx,
        f"{ctx['api_forms_url']}/signer/docusign/getEnvelopeURL/{str(envelope_id).strip()}",
        courtier_payload,
        timeout=timeout,
    )
    if isinstance(resp, str):
        return resp.strip()
    if isinstance(resp, dict):
        return str(resp.get("uri") or resp.get("url") or "").strip()
    return ""







