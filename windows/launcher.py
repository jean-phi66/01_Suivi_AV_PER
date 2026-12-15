"""Lanceur autonome Windows pour Suivi AV-PER (exécuté via pythonw.exe)."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser


APP_DIR = Path(__file__).resolve().parents[1]
INSTALL_ROOT = APP_DIR.parent
LOGS_DIR = INSTALL_ROOT / "logs"
RUNTIME_FILE = INSTALL_ROOT / "runtime.json"
BROWSER_PROFILE_DIR = INSTALL_ROOT / "browser_profile"


def _setup_logging() -> logging.Logger:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("suivi_launcher")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.FileHandler(LOGS_DIR / "launcher.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def _show_error(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    sys.stderr.write(f"{title}: {message}\n")


def _resolve_data_dir() -> Path:
    env_val = os.getenv("SUIVI_AV_PER_DATA_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()

    marker = INSTALL_ROOT / "data_dir.txt"
    if marker.is_file():
        try:
            txt = marker.read_text(encoding="utf-8-sig").strip()
            if txt:
                return Path(txt).expanduser().resolve()
        except OSError:
            pass

    return (Path.home() / "Documents" / "Suivi_AV_PER_Donnees").resolve()


def _find_browser_for_app_mode() -> str:
    """Cherche Microsoft Edge ou Google Chrome pour ouvrir l'app en fenêtre dédiée."""
    candidates: list[str] = []
    if os.name == "nt":
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe") if local_app else "",
            ]
        )
    candidates.extend(
        [
            shutil.which("msedge") or "",
            shutil.which("chrome") or "",
            shutil.which("google-chrome") or "",
            shutil.which("chromium") or "",
        ]
    )
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return ""


def _find_chrome_for_kaleido() -> str:
    if os.name == "nt":
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        for p in (
            os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe") if local_app else "",
            os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
        ):
            if p and os.path.exists(p):
                return p
    return _find_browser_for_app_mode()


def _check_health(port: int) -> bool:
    url = f"http://127.0.0.1:{port}/_stcore/health"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _find_free_port(preferred: int = 8501) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _read_runtime() -> dict | None:
    if not RUNTIME_FILE.is_file():
        return None
    try:
        data = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_runtime(pid: int, port: int, demo: bool) -> None:
    try:
        RUNTIME_FILE.write_text(
            json.dumps({"pid": pid, "port": port, "demo": demo}, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def _remove_runtime() -> None:
    try:
        if RUNTIME_FILE.exists():
            RUNTIME_FILE.unlink()
    except OSError:
        pass


def _launch_browser_window(url: str, force_default_browser: bool) -> subprocess.Popen | None:
    if force_default_browser:
        webbrowser.open(url)
        return None

    browser_bin = _find_browser_for_app_mode()
    if not browser_bin:
        webbrowser.open(url)
        return None

    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        browser_bin,
        f"--app={url}",
        f"--user-data-dir={BROWSER_PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1440,900",
    ]
    return subprocess.Popen(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Lanceur Suivi AV-PER")
    parser.add_argument("--demo", action="store_true", help="Lancer en mode démonstration")
    parser.add_argument("--browser", action="store_true", help="Ouvrir dans le navigateur par défaut")
    args = parser.parse_args()

    logger = _setup_logging()
    data_dir = _resolve_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ["SUIVI_AV_PER_DATA_DIR"] = str(data_dir)
    if args.demo:
        os.environ["DEMO_MODE"] = "true"
    else:
        os.environ.pop("DEMO_MODE", None)

    if not os.environ.get("BROWSER_PATH"):
        browser_for_kaleido = _find_chrome_for_kaleido()
        if browser_for_kaleido:
            os.environ["BROWSER_PATH"] = browser_for_kaleido

    # Vérifier si une instance est déjà active dans le même mode
    existing = _read_runtime()
    if existing and bool(existing.get("demo")) == bool(args.demo):
        existing_port = int(existing.get("port", 0) or 0)
        if existing_port and _check_health(existing_port):
            url = f"http://127.0.0.1:{existing_port}"
            logger.info("Instance existante détectée sur %s, ouverture fenêtre.", url)
            _launch_browser_window(url, force_default_browser=args.browser)
            return 0

    python_exe = Path(sys.executable)
    if os.name == "nt" and python_exe.name.lower() == "pythonw.exe":
        console_python = python_exe.with_name("python.exe")
        if console_python.is_file():
            python_exe = console_python

    port = _find_free_port(8501)
    cmd = [
        str(python_exe),
        "-m",
        "streamlit",
        "run",
        str(APP_DIR / "app.py"),
        "--server.headless=true",
        "--server.address=127.0.0.1",
        f"--server.port={port}",
        "--browser.gatherUsageStats=false",
        "--server.fileWatcherType=none",
    ]
    if args.demo:
        cmd.extend(["--", "--demo"])

    streamlit_log_path = LOGS_DIR / "streamlit.log"
    logger.info("Démarrage Streamlit sur port %s (demo=%s, data_dir=%s)", port, args.demo, data_dir)

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    with streamlit_log_path.open("w", encoding="utf-8") as log_handle:
        proc = subprocess.Popen(
            cmd,
            cwd=str(APP_DIR),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
        )

        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 45.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                logger.error("Streamlit s'est arrêté prématurément (code=%s).", proc.returncode)
                _show_error(
                    "Suivi AV-PER - Erreur de démarrage",
                    f"Le serveur applicatif s'est arrêté de manière inattendue (code {proc.returncode}).\n\n"
                    f"Consultez le journal : {streamlit_log_path}",
                )
                return 1
            if _check_health(port):
                ready = True
                break
            time.sleep(0.4)

        if not ready:
            logger.error("Délai dépassé en attendant Streamlit sur %s.", url)
            proc.terminate()
            _show_error(
                "Suivi AV-PER - Délai dépassé",
                "L'application n'a pas démarré dans le délai imparti (45 secondes).\n\n"
                f"Consultez le journal : {streamlit_log_path}",
            )
            return 1

        _write_runtime(proc.pid, port, bool(args.demo))
        browser_proc = _launch_browser_window(url, force_default_browser=args.browser)

        try:
            if browser_proc is not None:
                browser_proc.wait()
            else:
                proc.wait()
        finally:
            _remove_runtime()
            if proc.poll() is None:
                logger.info("Arrêt de Streamlit (pid=%s).", proc.pid)
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
