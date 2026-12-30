"""
Configuration pour l'application Suivi AV/PER
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import unicodedata

# Déterminer si le mode demo est activé
DEMO_MODE = "--demo" in sys.argv or os.getenv("DEMO_MODE", "False").lower() == "true"

APP_DIR = Path(__file__).resolve().parent


def _read_app_version() -> str:
    version_file = APP_DIR / "VERSION"
    if version_file.is_file():
        try:
            text = version_file.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    return "dev"


APP_VERSION = _read_app_version()


def resolve_data_dir() -> Path:
    """Résout le dossier persistant des données utilisateur.

    Ordre de priorité :
    1. Variable d'environnement `SUIVI_AV_PER_DATA_DIR`
    2. Fichier `data_dir.txt` à côté du dossier `app` (installation Windows)
    3. `APP_DIR` (mode développement local macOS / rétrocompatibilité)
    """
    env_dir = os.getenv("SUIVI_AV_PER_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    marker_file = APP_DIR.parent / "data_dir.txt"
    if marker_file.is_file():
        try:
            text = marker_file.read_text(encoding="utf-8-sig").strip()
            if text:
                return Path(text).expanduser().resolve()
        except OSError:
            pass

    return APP_DIR


def _resolve_subdir(parent: Path, name: str) -> Path:
    """Résout un sous-répertoire en tolérant NFD (macOS) et NFC (Windows/Linux)."""
    direct = parent / name
    if direct.exists():
        return direct

    target_norm = unicodedata.normalize("NFC", name).casefold()
    if parent.exists():
        try:
            for entry in parent.iterdir():
                if entry.is_dir() and unicodedata.normalize("NFC", entry.name).casefold() == target_norm:
                    return entry
        except OSError:
            pass

    return parent / unicodedata.normalize("NFC", name)


DATA_DIR = resolve_data_dir()
DEFAULTS_SEED_DIR = APP_DIR / "defaults"
DEFAULTS_DIR = DATA_DIR / "defaults"
BASE_EXPORTS_DIR = DATA_DIR / "00_Exports"

_CONTRATS_DIR = _resolve_subdir(BASE_EXPORTS_DIR, "1_Selection_Actifs")
_ALLOCATIONS_DIR = _resolve_subdir(BASE_EXPORTS_DIR, "2_Situations_Detaillées")
_FONDS_DIR = _resolve_subdir(BASE_EXPORTS_DIR, "3_Fonds")
_OPERATIONS_DIR = _resolve_subdir(BASE_EXPORTS_DIR, "04_Opérations")
_ANNEXES_DIR = _resolve_subdir(BASE_EXPORTS_DIR, "05_Annexes_Fiche_Conseil")
_OLD_DIR = _resolve_subdir(BASE_EXPORTS_DIR, "old")

# Chemins des fichiers (conservés en str avec séparateur final pour rétrocompatibilité)
BASE_EXPORTS_PATH = str(BASE_EXPORTS_DIR) + os.sep

# Chemins pour les données réelles
REAL_DATA_CONTRATS_PATH = str(_CONTRATS_DIR) + os.sep
REAL_DATA_ALLOCATIONS_PATH = str(_ALLOCATIONS_DIR) + os.sep
REAL_DATA_FONDS_PATH = str(_FONDS_DIR) + os.sep
REAL_DATA_OPERATIONS_PATH = str(_OPERATIONS_DIR) + os.sep
REAL_DATA_ANNEXES_PATH = str(_ANNEXES_DIR) + os.sep
REAL_DATA_OLD_PATH = str(_OLD_DIR) + os.sep
_FONDS_MODELES_DIR = _FONDS_DIR / "listes_types"
REAL_DATA_FONDS_MODELES_DIR = _FONDS_MODELES_DIR
_FONDS_DOCS_DIR = _FONDS_DIR / "documents"
REAL_DATA_FONDS_DOCS_DIR = _FONDS_DOCS_DIR
FONDS_DOCUMENTS_INDEX_FILE = _FONDS_DOCS_DIR / "index.json"
FONDS_EXPOSITIONS_FILE = _FONDS_DIR / "expositions_fonds.json"


def _resolve_demo_file(filename: str) -> str:
    data_candidate = BASE_EXPORTS_DIR / filename
    if data_candidate.exists():
        return str(data_candidate)
    seed_candidate = DEFAULTS_SEED_DIR / "demo" / filename
    if seed_candidate.exists():
        return str(seed_candidate)
    return str(data_candidate)


# Chemins pour les données de démo
DEMO_DATA_CONTRATS_FILE = _resolve_demo_file("DEMO_Export_selection_actifs.csv")
DEMO_DATA_ALLOCATIONS_FILE = _resolve_demo_file("DEMO_Export_situations_detaillees.csv")

# Fichiers de paramétrage persistants
CONTRACT_FILTERS_FILE = DEFAULTS_DIR / "contract_filters.json"
FONDS_CATALOGUE_FILE = DEFAULTS_DIR / "fonds_catalogue.json"
FONDS_ELIGIBILITE_CONTRATS_FILE = DEFAULTS_DIR / "fonds_eligibilite_contrats.json"
LISTES_FONDS_TYPES_FILE = DEFAULTS_DIR / "listes_fonds_types.json"
MANDATAIRE_FILE = DEFAULTS_DIR / "mandataire.json"
PRIVACY_CONFIG_FILE = DEFAULTS_DIR / "privacy_config.json"
ANONYMIZE_VAULT_FILE = (
    Path(os.getenv("SUIVI_ANONYMIZE_VAULT", "")).expanduser().resolve()
    if os.getenv("SUIVI_ANONYMIZE_VAULT", "").strip()
    else (DEFAULTS_DIR / "anonymize_vault.json")
)
TYPAGE_FONDS_FILE = DEFAULTS_DIR / "typage_fonds_portefeuille.json"
UPDATE_CONFIG_FILE = DATA_DIR / "update_config.json"

# Modèles PDF AcroForm accessibles à l'utilisateur
PDF_TEMPLATES_SEED_DIR = APP_DIR / "pdf"
PDF_TEMPLATES_DIR = DATA_DIR / "pdf"


def resolve_pdf_template_path(relative_path: str) -> Path:
    """Résout un modèle PDF en cherchant d'abord dans `PDF_TEMPLATES_DIR`, puis dans `PDF_TEMPLATES_SEED_DIR`."""
    rel = Path(relative_path)
    user_candidate = PDF_TEMPLATES_DIR / rel
    if user_candidate.is_file():
        return user_candidate
    seed_candidate = PDF_TEMPLATES_SEED_DIR / rel
    if seed_candidate.is_file():
        return seed_candidate
    return user_candidate


def ensure_data_structure() -> None:
    """Initialise l'arborescence de données persistante sans écraser l'existant."""
    BASE_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    for subdir_name in (
        "1_Selection_Actifs",
        "2_Situations_Detaillées",
        "3_Fonds",
        "04_Opérations",
        "05_Annexes_Fiche_Conseil",
        "old",
    ):
        _resolve_subdir(BASE_EXPORTS_DIR, subdir_name).mkdir(parents=True, exist_ok=True)
    _FONDS_DOCS_DIR.mkdir(parents=True, exist_ok=True)

    DEFAULTS_DIR.mkdir(parents=True, exist_ok=True)

    if DEFAULTS_DIR.resolve() != DEFAULTS_SEED_DIR.resolve() and DEFAULTS_SEED_DIR.exists():
        for src in DEFAULTS_SEED_DIR.glob("*.json"):
            dst = DEFAULTS_DIR / src.name
            if not dst.exists():
                shutil.copy2(src, dst)

    if PDF_TEMPLATES_DIR.resolve() != PDF_TEMPLATES_SEED_DIR.resolve() and PDF_TEMPLATES_SEED_DIR.exists():
        for sub_name in ("AV", "PER"):
            src_sub = PDF_TEMPLATES_SEED_DIR / sub_name
            if not src_sub.is_dir():
                continue
            dst_sub = PDF_TEMPLATES_DIR / sub_name
            dst_sub.mkdir(parents=True, exist_ok=True)
            for src_pdf in src_sub.glob("*.pdf"):
                dst_pdf = dst_sub / src_pdf.name
                if not dst_pdf.exists():
                    shutil.copy2(src_pdf, dst_pdf)


if DATA_DIR.resolve() != APP_DIR.resolve():
    ensure_data_structure()
