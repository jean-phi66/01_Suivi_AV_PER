from __future__ import annotations

import html
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

import requests
import streamlit as st

from config import (
    APP_DIR,
    APP_VERSION,
    BASE_EXPORTS_DIR,
    DATA_DIR,
    DEFAULTS_SEED_DIR,
    MANDATAIRE_FILE,
    REAL_DATA_ALLOCATIONS_PATH,
    REAL_DATA_CONTRATS_PATH,
    REAL_DATA_FONDS_PATH,
    REAL_DATA_OPERATIONS_PATH,
    UPDATE_CONFIG_FILE,
    ensure_data_structure,
)

_INSTALLER_RE = re.compile(r"^Setup_Suivi_AV_PER_v(?P<version>\d+(?:\.\d+)*)\.exe$", re.IGNORECASE)
DEFAULT_UPDATE_FOLDER = "https://drive.google.com/drive/folders/1X2fzSREHIQdqcvFUPD7TW5p1ZgqR0nw4"
_GDRIVE_FOLDER_RE = re.compile(
    r"https?://drive\.google\.com/(?:drive/(?:u/\d+/)?folders/|embeddedfolderview\?id=)([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
_GDRIVE_ENTRY_RE = re.compile(
    r'id="entry-([A-Za-z0-9_-]+)"[^>]*>.*?class="flip-entry-title"[^>]*>([^<]+)<',
    re.DOTALL | re.IGNORECASE,
)


def _open_path_in_os(target: Path) -> None:
    target_str = str(target)
    if os.name == "nt":
        os.startfile(target_str)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target_str])
    else:
        subprocess.Popen(["xdg-open", target_str])


def _open_folder_in_os(folder: Path) -> None:
    ensure_data_structure()
    _open_path_in_os(folder)


def _count_files(directory: str | Path, extensions: tuple[str, ...]) -> int:
    path = Path(directory)
    if not path.is_dir():
        return 0
    try:
        return sum(
            1
            for entry in path.iterdir()
            if entry.is_file() and entry.suffix.lower() in extensions
        )
    except OSError:
        return 0


def _load_mandataire() -> dict[str, str]:
    for candidate in (MANDATAIRE_FILE, DEFAULTS_SEED_DIR / "mandataire.json"):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {
                        "prenom": str(data.get("prenom", "")).strip(),
                        "nom": str(data.get("nom", "")).strip(),
                        "raison_sociale": str(data.get("raison_sociale", "")).strip(),
                    }
            except (OSError, json.JSONDecodeError):
                pass
    return {"prenom": "", "nom": "", "raison_sociale": ""}


def _save_mandataire(prenom: str, nom: str, raison_sociale: str) -> None:
    MANDATAIRE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "nom": nom.strip(),
        "prenom": prenom.strip(),
        "raison_sociale": raison_sociale.strip(),
    }
    MANDATAIRE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_update_config() -> dict[str, str]:
    if UPDATE_CONFIG_FILE.is_file():
        try:
            data = json.loads(UPDATE_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                folder = str(data.get("update_folder", "")).strip()
                return {"update_folder": folder or DEFAULT_UPDATE_FOLDER}
        except (OSError, json.JSONDecodeError):
            pass
    return {"update_folder": DEFAULT_UPDATE_FOLDER}


def _save_update_config(update_folder: str) -> None:
    UPDATE_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"update_folder": update_folder.strip()}
    UPDATE_CONFIG_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _parse_semver(version: str) -> tuple[int, ...]:
    cleaned = str(version or "").strip().lstrip("vV")
    parts: list[int] = []
    for token in cleaned.split("."):
        match = re.match(r"^(\d+)", token.strip())
        if not match:
            break
        parts.append(int(match.group(1)))
    return tuple(parts)


def _extract_gdrive_folder_id(source: str) -> str | None:
    match = _GDRIVE_FOLDER_RE.search(str(source or "").strip())
    return match.group(1) if match else None


def _download_gdrive_file(file_id: str, dest_path: Path | None = None, timeout: int = 120) -> bytes:
    """Télécharge un fichier Google Drive public/partagé (gère l'avertissement antivirus sur les .exe)."""
    url = "https://drive.usercontent.google.com/download"
    params = {"id": file_id, "export": "download", "confirm": "t"}
    with requests.get(url, params=params, stream=dest_path is not None, timeout=timeout) as resp:
        resp.raise_for_status()
        content_type = str(resp.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type and dest_path is not None:
            raise RuntimeError(
                "Google Drive a renvoyé une page HTML au lieu de l'installeur. "
                "Vérifiez que le fichier est partagé en « Tous les utilisateurs disposant du lien »."
            )
        if dest_path is None:
            return resp.content
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with dest_path.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    fh.write(chunk)
        return b""


def _check_gdrive_folder_update(folder_url: str, folder_id: str) -> dict[str, object]:
    """Vérifie la présence d'une mise à jour dans un dossier Google Drive partagé."""
    list_url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    try:
        resp = requests.get(list_url, timeout=15)
    except requests.RequestException as exc:
        return {"ok": False, "error": f"Impossible d'accéder au dossier Google Drive : {exc}"}

    if resp.status_code in (401, 403) or "accounts.google.com" in str(resp.url or "").lower():
        return {
            "ok": False,
            "error": (
                "Accès refusé au dossier Google Drive. Vérifiez que le partage est réglé sur "
                "« Tous les utilisateurs disposant du lien (Lecteur) » ou utilisez un dossier synchronisé localement."
            ),
        }
    if resp.status_code >= 400:
        return {"ok": False, "error": f"Erreur Google Drive (HTTP {resp.status_code})."}

    entries = [
        {"id": m.group(1), "name": html.unescape(m.group(2)).strip()}
        for m in _GDRIVE_ENTRY_RE.finditer(resp.text)
    ]
    if not entries:
        return {
            "ok": False,
            "error": "Aucun fichier visible dans ce dossier Google Drive (ou dossier non public).",
        }

    by_name = {e["name"].lower(): e for e in entries}
    latest_entry = by_name.get("latest.json")
    if latest_entry:
        try:
            raw_json = _download_gdrive_file(latest_entry["id"], dest_path=None, timeout=30)
            meta = json.loads(raw_json.decode("utf-8-sig"))
        except Exception as exc:
            return {"ok": False, "error": f"Impossible de lire latest.json sur Google Drive : {exc}"}

        if isinstance(meta, dict):
            version = str(meta.get("version", "")).strip().lstrip("vV")
            installer_name = str(meta.get("installer", "")).strip()
            notes = str(meta.get("notes", "")).strip()
            if version and installer_name:
                inst_entry = by_name.get(installer_name.lower())
                if not inst_entry:
                    return {
                        "ok": False,
                        "error": f"latest.json référence '{installer_name}', mais ce fichier est absent du dossier Drive.",
                    }
                return {
                    "ok": True,
                    "source_type": "gdrive",
                    "folder_url": folder_url,
                    "version": version,
                    "installer_name": inst_entry["name"],
                    "installer_file_id": inst_entry["id"],
                    "notes": notes,
                    "is_newer": _parse_semver(version) > _parse_semver(APP_VERSION),
                }

    candidates: list[tuple[tuple[int, ...], str, dict[str, str]]] = []
    for entry in entries:
        m = _INSTALLER_RE.match(entry["name"])
        if m:
            ver_str = m.group("version")
            candidates.append((_parse_semver(ver_str), ver_str, entry))

    if not candidates:
        return {
            "ok": False,
            "error": "Aucun fichier latest.json ni installeur Setup_Suivi_AV_PER_v*.exe trouvé sur Google Drive.",
        }

    candidates.sort(key=lambda row: row[0], reverse=True)
    best_tuple, best_ver, best_entry = candidates[0]
    return {
        "ok": True,
        "source_type": "gdrive",
        "folder_url": folder_url,
        "version": best_ver,
        "installer_name": best_entry["name"],
        "installer_file_id": best_entry["id"],
        "notes": "",
        "is_newer": best_tuple > _parse_semver(APP_VERSION),
    }


def _check_update_source(source_str: str) -> dict[str, object]:
    folder_id = _extract_gdrive_folder_id(source_str)
    if folder_id:
        return _check_gdrive_folder_update(source_str, folder_id)
    return _check_shared_folder_update(Path(source_str).expanduser())


def _check_shared_folder_update(folder: Path) -> dict[str, object]:
    """Vérifie la présence d'une version plus récente dans un dossier partagé."""
    if not folder.exists() or not folder.is_dir():
        return {"ok": False, "error": f"Le dossier spécifié est introuvable : {folder}"}

    latest_json = folder / "latest.json"
    if latest_json.is_file():
        try:
            meta = json.loads(latest_json.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": f"Impossible de lire latest.json : {exc}"}

        if isinstance(meta, dict):
            version = str(meta.get("version", "")).strip().lstrip("vV")
            installer_name = str(meta.get("installer", "")).strip()
            notes = str(meta.get("notes", "")).strip()
            if version and installer_name:
                installer_path = folder / installer_name
                if not installer_path.is_file():
                    return {
                        "ok": False,
                        "error": f"latest.json référence '{installer_name}', mais ce fichier est absent du dossier.",
                    }
                return {
                    "ok": True,
                    "version": version,
                    "installer_path": installer_path,
                    "notes": notes,
                    "is_newer": _parse_semver(version) > _parse_semver(APP_VERSION),
                }

    candidates: list[tuple[tuple[int, ...], str, Path]] = []
    try:
        for item in folder.iterdir():
            if not item.is_file():
                continue
            m = _INSTALLER_RE.match(item.name)
            if m:
                ver_str = m.group("version")
                candidates.append((_parse_semver(ver_str), ver_str, item))
    except OSError as exc:
        return {"ok": False, "error": f"Erreur lors du parcours du dossier : {exc}"}

    if not candidates:
        return {
            "ok": False,
            "error": "Aucun fichier latest.json ni installeur Setup_Suivi_AV_PER_v*.exe trouvé dans ce dossier.",
        }

    candidates.sort(key=lambda row: row[0], reverse=True)
    best_tuple, best_ver, best_path = candidates[0]
    return {
        "ok": True,
        "version": best_ver,
        "installer_path": best_path,
        "notes": "",
        "is_newer": best_tuple > _parse_semver(APP_VERSION),
    }


st.title("⚙️ Application & Mises à jour")

# --- 1. Informations & Dossier de données ---
st.subheader("1. Informations & Dossier de données")

col_info_1, col_info_2 = st.columns(2)
with col_info_1:
    st.metric("Version installée", f"v{APP_VERSION}")
with col_info_2:
    st.metric("Système", f"{platform.system()} ({platform.machine()})")

st.caption(f"Dossier de données persistant : `{DATA_DIR}`")
st.caption(f"Dossier des exports (`00_Exports`) : `{BASE_EXPORTS_DIR}`")

col_btn_data, col_btn_doc = st.columns([1, 1])
with col_btn_data:
    if st.button("📂 Ouvrir le dossier des données", use_container_width=False):
        try:
            _open_folder_in_os(BASE_EXPORTS_DIR)
            st.success("Dossier ouvert dans l'explorateur de fichiers.")
        except Exception as exc:
            st.error(f"Impossible d'ouvrir le dossier : {exc}")
with col_btn_doc:
    user_guide_pdf = APP_DIR / "Mode_Emploi_Suivi_AV_PER.pdf"
    if user_guide_pdf.is_file() and st.button("📖 Ouvrir le mode d'emploi (PDF)", use_container_width=False):
        try:
            _open_path_in_os(user_guide_pdf)
            st.success("Mode d'emploi ouvert.")
        except Exception as exc:
            st.error(f"Impossible d'ouvrir le mode d'emploi : {exc}")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Contrats (CSV)", _count_files(REAL_DATA_CONTRATS_PATH, (".csv",)))
c2.metric("Situations détaillées", _count_files(REAL_DATA_ALLOCATIONS_PATH, (".csv",)))
c3.metric("Performances fonds", _count_files(REAL_DATA_FONDS_PATH, (".csv",)))
c4.metric("Relevés PDF (TRI)", _count_files(REAL_DATA_OPERATIONS_PATH, (".pdf",)))

st.divider()

# --- 2. Identité du conseiller (mandataire.json) ---
st.subheader("2. Identité du conseiller (rapports PDF / PowerPoint & fiches conseil)")
st.caption(f"Fichier enregistré dans : `{MANDATAIRE_FILE}`")

current_mandataire = _load_mandataire()
with st.form("mandataire_form"):
    col_m1, col_m2, col_m3 = st.columns(3)
    with col_m1:
        prenom_input = st.text_input("Prénom", value=current_mandataire["prenom"])
    with col_m2:
        nom_input = st.text_input("Nom", value=current_mandataire["nom"])
    with col_m3:
        raison_input = st.text_input("Raison sociale / Cabinet", value=current_mandataire["raison_sociale"])

    submitted_mandataire = st.form_submit_button("💾 Enregistrer l'identité du conseiller")
    if submitted_mandataire:
        try:
            _save_mandataire(prenom_input, nom_input, raison_input)
            st.success("Identité du conseiller enregistrée dans votre dossier de données.")
        except Exception as exc:
            st.error(f"Erreur lors de l'enregistrement : {exc}")

st.divider()

# --- 3. Mises à jour ---
st.subheader("3. Mises à jour (Google Drive / dossier partagé)")
st.caption(
    "URL du dossier Google Drive ou chemin d'un dossier synchronisé contenant les nouveaux installeurs "
    "`Setup_Suivi_AV_PER_v*.exe` (et éventuellement `latest.json`). Les mises à jour conservent l'intégralité de vos données clients."
)

update_cfg = _load_update_config()
update_folder_input = st.text_input(
    "URL Google Drive ou chemin du dossier des mises à jour",
    value=update_cfg["update_folder"],
    placeholder=DEFAULT_UPDATE_FOLDER,
)

is_http_source = update_folder_input.strip().lower().startswith(("http://", "https://"))
col_u1, col_u2, col_u3 = st.columns([1, 1, 1])
with col_u1:
    if st.button("💾 Enregistrer ce dossier"):
        try:
            _save_update_config(update_folder_input)
            st.success("Source enregistrée.")
        except Exception as exc:
            st.error(f"Erreur lors de l'enregistrement : {exc}")

with col_u2:
    check_clicked = st.button("🔄 Vérifier les mises à jour", type="primary")

with col_u3:
    if is_http_source:
        st.link_button("📂 Ouvrir le dossier Google Drive", update_folder_input.strip())

if check_clicked:
    folder_str = update_folder_input.strip()
    if not folder_str:
        st.warning("Veuillez renseigner une URL Google Drive ou un chemin de dossier.")
    else:
        _save_update_config(folder_str)
        st.session_state["last_update_check"] = _check_update_source(folder_str)

last_check = st.session_state.get("last_update_check")
if isinstance(last_check, dict):
    if not last_check.get("ok"):
        st.error(str(last_check.get("error", "Erreur inconnue lors de la vérification.")))
    elif not last_check.get("is_newer"):
        st.success(
            f"✅ Vous disposez déjà de la dernière version disponible (installée : v{APP_VERSION}, "
            f"source : v{last_check.get('version')})."
        )
    else:
        new_ver = str(last_check.get("version"))
        is_gdrive = last_check.get("source_type") == "gdrive"
        notes = str(last_check.get("notes") or "").strip()

        st.info(f"🆕 Nouvelle version disponible : **v{new_ver}** (version actuelle : v{APP_VERSION})")
        if notes:
            st.markdown(f"**Notes de version :**\n\n{notes}")

        if os.name == "nt":
            if st.button("⬇️ Installer la mise à jour", type="primary"):
                try:
                    if is_gdrive:
                        inst_name = str(last_check.get("installer_name") or f"Setup_Suivi_AV_PER_v{new_ver}.exe")
                        inst_id = str(last_check.get("installer_file_id") or "")
                        dest_path = Path(tempfile.gettempdir()) / inst_name
                        with st.spinner(f"Téléchargement de {inst_name} depuis Google Drive..."):
                            _download_gdrive_file(inst_id, dest_path=dest_path)
                        installer_path = dest_path
                    else:
                        installer_path = Path(str(last_check.get("installer_path")))
                    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                    )
                    subprocess.Popen(
                        [str(installer_path), "/SILENT", "/RELAUNCH"],
                        creationflags=creation_flags,
                    )
                    st.info(
                        "La mise à jour démarre en arrière-plan. L'application va se fermer puis "
                        "redémarrer automatiquement avec la nouvelle version."
                    )
                except Exception as exc:
                    st.error(f"Impossible de lancer l'installeur : {exc}")
        else:
            if is_gdrive:
                st.caption(f"Installeur Windows disponible sur Google Drive : `{last_check.get('installer_name')}`")
            else:
                st.caption(f"Installeur Windows disponible : `{last_check.get('installer_path')}`")
