"""Tests de fumée pour vérifier la portabilité Windows et l'intégrité du packaging."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import py_compile
import sys
import tempfile


APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


REQUIRED_MODULES = [
    "streamlit",
    "pandas",
    "numpy",
    "plotly",
    "kaleido",
    "fpdf",
    "PyPDF2",
    "pypdf",
    "pdfrw",
    "requests",
    "cryptography",
    "pptx",
    "xlsxwriter",
    "scipy",
    "tornado",
    "PIL",
]


def _check_imports(strict_scipy: bool) -> None:
    for mod in REQUIRED_MODULES:
        try:
            __import__(mod)
        except ImportError as exc:
            if mod == "scipy" and not strict_scipy:
                print(f"[INFO] Module optionnel absent en dev local macOS : {mod} ({exc})")
                continue
            raise AssertionError(f"Module requis introuvable : {mod} ({exc})") from exc
    print("[OK] Dépendances Python importées.")


def _check_config_and_data() -> None:
    import config

    assert config.APP_VERSION, "APP_VERSION ne doit pas être vide"
    config.ensure_data_structure()
    assert Path(config.DEMO_DATA_CONTRATS_FILE).is_file(), f"Demo contrats manquant : {config.DEMO_DATA_CONTRATS_FILE}"
    assert Path(config.DEMO_DATA_ALLOCATIONS_FILE).is_file(), f"Demo allocations manquant : {config.DEMO_DATA_ALLOCATIONS_FILE}"

    if os.getenv("SUIVI_AV_PER_DATA_DIR", "").strip():
        assert config.DATA_DIR.resolve() != config.APP_DIR.resolve(), "SUIVI_AV_PER_DATA_DIR non pris en compte"
        for expected_subdir in (
            config.REAL_DATA_CONTRATS_PATH,
            config.REAL_DATA_ALLOCATIONS_PATH,
            config.REAL_DATA_FONDS_PATH,
            config.REAL_DATA_OPERATIONS_PATH,
            config.REAL_DATA_ANNEXES_PATH,
            config.REAL_DATA_OLD_PATH,
        ):
            assert Path(expected_subdir).is_dir(), f"Sous-dossier de données manquant : {expected_subdir}"
        for expected_json in (
            config.CONTRACT_FILTERS_FILE,
            config.FONDS_CATALOGUE_FILE,
            config.FONDS_ELIGIBILITE_CONTRATS_FILE,
            config.LISTES_FONDS_TYPES_FILE,
            config.MANDATAIRE_FILE,
            config.TYPAGE_FONDS_FILE,
        ):
            assert expected_json.is_file(), f"Fichier defaults non initialisé : {expected_json}"
    print(f"[OK] Configuration et données vérifiées (version={config.APP_VERSION}, data_dir={config.DATA_DIR}).")


def _check_kaleido() -> None:
    import plotly.graph_objects as go
    from pptx_report_generator import convert_figure_to_png_bytes

    fig = go.Figure(data=[go.Bar(x=["A", "B"], y=[10, 20])])
    png_bytes = convert_figure_to_png_bytes(fig, width_px=400, height_px=250, scale=1)
    assert png_bytes is not None and png_bytes.startswith(b"\x89PNG"), "Échec export PNG Kaleido"
    print(f"[OK] Export PNG Kaleido fonctionnel ({len(png_bytes)} octets).")


def _check_calibri_fonts_from_temp_cwd() -> None:
    import pandas as pd
    from report_generator import PDF

    orig_cwd = Path.cwd()
    try:
        os.chdir(tempfile.gettempdir())
        pdf = PDF("Client Test", "123456", pd.DataFrame())
        assert pdf.font_family == "Calibri", f"Police attendue 'Calibri', obtenue '{pdf.font_family}'"
    finally:
        os.chdir(orig_cwd)
    print("[OK] Polices Calibri résolues indépendamment du répertoire courant.")


def _check_windows_browser() -> None:
    if os.name != "nt":
        return
    from docusign_autofill import find_chrome_binary

    browser_path = find_chrome_binary()
    assert browser_path and Path(browser_path).is_file(), f"Navigateur Chromium introuvable : {browser_path}"
    print(f"[OK] Navigateur détecté sous Windows : {browser_path}")


def _check_py_compile() -> None:
    targets = list(APP_DIR.glob("*.py")) + list((APP_DIR / "views").glob("*.py")) + list((APP_DIR / "windows").glob("*.py"))
    for py_file in sorted(targets):
        py_compile.compile(str(py_file), doraise=True)
    print(f"[OK] Syntaxe Python validée sur {len(targets)} fichiers.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test Suivi AV-PER")
    parser.add_argument("--strict", action="store_true", help="Exiger toutes les dépendances y compris scipy")
    args = parser.parse_args()

    strict_scipy = bool(args.strict or os.name == "nt" or os.getenv("CI"))
    _check_imports(strict_scipy=strict_scipy)
    _check_config_and_data()
    _check_kaleido()
    _check_calibri_fonts_from_temp_cwd()
    _check_windows_browser()
    _check_py_compile()
    print("[SUCCESS] Tous les smoke tests sont passés.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
