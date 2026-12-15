"""
Pré-remplissage automatique via Chrome DevTools Protocol (CDP) des formulaires
DocuSign Suravenir (ex: Investissement progressif IPRO1) sans dépendance externe
(utilise uniquement la bibliothèque standard + `tornado.websocket`).

RÈGLE DE SÉCURITÉ : ne clique jamais sur Signature, Terminer ou Envoyer.
Laisse l'onglet Chrome ouvert afin que le conseiller relise et signe à l'écran.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from tornado.websocket import websocket_connect


def _format_docusign_number(val: float, max_decimals: int = 2) -> str:
    """Formate un nombre pour les champs numériques DocuSign FR (virgule si décimales)."""
    rounded = round(float(val or 0.0), max_decimals)
    if abs(rounded) < 1e-9:
        rounded = 0.0
    if max_decimals == 0 or abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    txt = f"{rounded:.{max_decimals}f}".rstrip("0").rstrip(".")
    return txt.replace(".", ",")


def find_chromium_binary() -> str:
    """Localise un binaire Chrome, Chromium ou Edge disponible sur le poste (retourne '' si absent)."""
    env_bin = os.environ.get("CHROME_BIN", "").strip()
    candidates = [
        env_bin,
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("google-chrome") or "",
        shutil.which("chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chromium-browser") or "",
    ]
    if os.name == "nt":
        program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(program_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(local_app_data, "Google", "Chrome", "Application", "chrome.exe") if local_app_data else "",
                os.path.join(program_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(program_files, "Microsoft", "Edge", "Application", "msedge.exe"),
                shutil.which("msedge") or "",
            ]
        )
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return ""


def find_chrome_binary() -> str:
    """Localise le binaire Google Chrome / Chromium disponible sur le poste."""
    path = find_chromium_binary()
    if path:
        return path
    raise FileNotFoundError(
        "Google Chrome est introuvable pour le pré-remplissage automatique. "
        "Utilisez le lien DocuSign manuel."
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def build_docusign_ipro1_js(params: dict[str, Any]) -> str:
    """
    Construit le script JavaScript asynchrone à exécuter dans l'onglet DocuSign
    pour pré-remplir le formulaire Investissement progressif (SURAVENIR-PP-INVESTISSEMENT PROGRESSIF).
    """
    op_type = str(params.get("operation_type") or "Mise en place").strip()
    op_low = op_type.lower()
    if "suppr" in op_low or "résil" in op_low or "resil" in op_low:
        op_idx = 2
    elif "modif" in op_low:
        op_idx = 1
    else:
        op_idx = 0

    per_raw = str(params.get("periodicite") or "Mensuelle").strip().lower()
    if "ann" in per_raw:
        per_idx = 3
    elif "sem" in per_raw:
        per_idx = 2
    elif "trim" in per_raw:
        per_idx = 1
    else:
        per_idx = 0

    montant_global_str = _format_docusign_number(float(params.get("montant_global") or 0.0), 2)
    nb_arbitrages_str = str(int(params.get("nb_arbitrages") or 12))
    first_month_str = str(params.get("first_month") or "").strip().zfill(2)[:2]
    first_year_str = str(params.get("first_year") or "").strip()[:4]

    depart_clean = [
        {
            "nom": str(item.get("nom") or "").strip()[:68],
            "isin": str(item.get("isin") or "").strip().upper()[:12],
            "montant": _format_docusign_number(float(item.get("montant") or 0.0), 2),
        }
        for item in (params.get("supports_depart") or [])[:2]
    ]
    arrivee_clean = [
        {
            "nom": str(item.get("nom") or "").strip()[:68],
            "isin": str(item.get("isin") or "").strip().upper()[:12],
            "pourcentage": _format_docusign_number(float(item.get("pourcentage") or 0.0), 2),
        }
        for item in (params.get("supports_arrivee") or [])[:37]
    ]

    cfg_json = json.dumps(
        {
            "opIdx": op_idx,
            "opType": op_type,
            "perIdx": per_idx,
            "periodicite": str(params.get("periodicite") or "Mensuelle"),
            "montantGlobal": montant_global_str,
            "nbArbitrages": nb_arbitrages_str,
            "firstMonth": first_month_str,
            "firstYear": first_year_str,
            "depart": depart_clean,
            "arrivee": arrivee_clean,
        },
        ensure_ascii=False,
    )

    return f"""
(async () => {{
  const cfg = {cfg_json};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const warnings = [];
  const filledSummary = [];

  const getCoord = (el, prop) => {{
    const page = el.closest('.page');
    if (el.offsetParent !== null && page) {{
      const tr = el.getBoundingClientRect();
      const pr = page.getBoundingClientRect();
      return prop === 'top' ? (tr.top - pr.top) : (tr.left - pr.left);
    }}
    const tab = el.closest('[data-type], .doc-tab, [id^="tab-"]:not([id^="tab-form-"])') || el.parentElement || el;
    const raw = tab.style && tab.style[prop] ? parseFloat(tab.style[prop]) : NaN;
    if (!Number.isNaN(raw)) return raw;
    if (!page) return 0;
    const tr = tab.getBoundingClientRect();
    const pr = page.getBoundingClientRect();
    return prop === 'top' ? (tr.top - pr.top) : (tr.left - pr.left);
  }};

  const getEditableTextInputs = (container) => {{
    if (!container) return [];
    let list = Array.from(container.querySelectorAll('input[data-qa^="text-single-input-tab-"]:not([disabled])'));
    if (!list.length) {{
      list = Array.from(container.querySelectorAll('input[type="text"]:not([disabled])'));
    }}
    return list;
  }};

  const nativeSet = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const setInputValue = (input, val) => {{
    if (!input) return false;
    input.focus();
    nativeSet.call(input, String(val));
    input.dispatchEvent(new Event('input', {{ bubbles: true }}));
    input.dispatchEvent(new Event('change', {{ bubbles: true }}));
    input.dispatchEvent(new Event('blur', {{ bubbles: true }}));
    return true;
  }};

  const clickRadio = (radio) => {{
    if (!radio) return false;
    radio.scrollIntoView({{ block: 'center', behavior: 'instant' }});
    radio.click();
    radio.dispatchEvent(new Event('change', {{ bubbles: true }}));
    return true;
  }};

  const findOpRadios = () => {{
    const list = Array.from(document.querySelectorAll('input[type="radio"]')).filter((el) => {{
      const n = el.name || '';
      return n.startsWith('Type d’opération_') || n.startsWith("Type d'opération_") || /type.*op/i.test(n);
    }});
    return list.sort((a, b) => getCoord(a, 'top') - getCoord(b, 'top'));
  }};

  const findWelcomeContinueBtn = () => {{
    const disclosure = document.querySelector('#disclosureAccepted');
    if (disclosure && disclosure.checked === false) return null;
    const byAttr = document.querySelector('#action-bar-btn-continue, button[data-qa="action-bar-btn-continue"]');
    if (byAttr && byAttr.offsetParent !== null && !byAttr.disabled) {{
      const txt = (byAttr.innerText || byAttr.textContent || '').trim();
      if (!/terminer|signer|finish/i.test(txt)) return byAttr;
    }}
    const btns = Array.from(document.querySelectorAll('button'));
    for (const b of btns) {{
      if (b.offsetParent === null || b.disabled) continue;
      const txt = (b.innerText || b.textContent || '').trim();
      if (/^(poursuivre|continuer)$/i.test(txt)) return b;
    }}
    return null;
  }};

  // 1. Attendre le montage des pages, fermer le bandeau d'accueil "Poursuivre" si présent, puis attendre Type d'opération
  let opRadios = [];
  let welcomeClicked = false;
  for (let i = 0; i < 90; i++) {{
    if (!welcomeClicked) {{
      const btnContinue = findWelcomeContinueBtn();
      if (btnContinue) {{
        btnContinue.click();
        welcomeClicked = true;
        filledSummary.push("Bandeau d'accueil « Poursuivre » validé");
        await sleep(800);
        continue;
      }}
    }}
    opRadios = findOpRadios();
    if (opRadios.length >= 2) break;
    await sleep(400);
  }}
  if (!opRadios.length) {{
    return {{ ok: false, error: "Formulaire Investissement progressif non détecté dans la page DocuSign.", filled_count: 0, filled_summary: [], warnings }};
  }}

  const page3 = opRadios[0].closest('.page');
  const allPages = Array.from(document.querySelectorAll('.page'));
  const page3Idx = allPages.indexOf(page3);
  const page4 = page3Idx >= 0 && page3Idx + 1 < allPages.length ? allPages[page3Idx + 1] : null;

  // 2. Sélectionner Type d'opération (0 = Mise en place, 1 = Modification, 2 = Suppression)
  const targetOp = opRadios[Math.min(cfg.opIdx, opRadios.length - 1)];
  clickRadio(targetOp);
  filledSummary.push("Type d'opération : " + cfg.opType);

  if (cfg.opIdx === 2) {{
    await sleep(600);
    page3.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    return {{ ok: true, filled_count: filledSummary.length, filled_summary: filledSummary, warnings }};
  }}

  // Attendre l'affichage conditionnel des champs sur page 3 (max 3.2s)
  let p3Inputs = [];
  for (let i = 0; i < 16; i++) {{
    p3Inputs = getEditableTextInputs(page3)
      .filter((el) => getCoord(el, 'top') > 750 && el.offsetParent !== null)
      .sort((a, b) => (getCoord(a, 'top') - getCoord(b, 'top')) || (getCoord(a, 'left') - getCoord(b, 'left')));
    if (p3Inputs.length >= 2) break;
    await sleep(200);
  }}
  if (!p3Inputs.length) {{
    p3Inputs = getEditableTextInputs(page3)
      .filter((el) => getCoord(el, 'top') > 750)
      .sort((a, b) => (getCoord(a, 'top') - getCoord(b, 'top')) || (getCoord(a, 'left') - getCoord(b, 'left')));
  }}

  let inpMontantGlobal = p3Inputs.find((el) => el.getAttribute('maxlength') === '20');
  let inpNbArb = p3Inputs.find((el) => el.getAttribute('maxlength') === '2' && getCoord(el, 'top') < 915);
  let inpMonth = p3Inputs.find((el) => el.getAttribute('maxlength') === '2' && getCoord(el, 'top') >= 915);
  let inpYear = p3Inputs.find((el) => el.getAttribute('maxlength') === '4');

  if (!inpMontantGlobal && p3Inputs.length >= 1) inpMontantGlobal = p3Inputs[0];
  if (!inpNbArb && p3Inputs.length >= 2) inpNbArb = p3Inputs[1];
  if (!inpMonth && p3Inputs.length >= 3) inpMonth = p3Inputs[2];
  if (!inpYear && p3Inputs.length >= 4) inpYear = p3Inputs[3];

  if (inpMontantGlobal && setInputValue(inpMontantGlobal, cfg.montantGlobal)) {{
    filledSummary.push("Montant global (€) : " + cfg.montantGlobal);
  }} else {{
    warnings.push("Champ Montant global introuvable sur la page 3.");
  }}
  await sleep(120);

  let perRadios = Array.from(page3.querySelectorAll('input[type="radio"][name^="Periodicite_"]'))
    .sort((a, b) => getCoord(a, 'left') - getCoord(b, 'left'));
  if (!perRadios.length) {{
    perRadios = Array.from(page3.querySelectorAll('input[type="radio"]'))
      .filter((el) => /periodic/i.test(el.name || ''))
      .sort((a, b) => getCoord(a, 'left') - getCoord(b, 'left'));
  }}
  if (perRadios.length) {{
    const targetPer = perRadios[Math.min(cfg.perIdx, perRadios.length - 1)];
    clickRadio(targetPer);
    filledSummary.push("Périodicité : " + cfg.periodicite);
  }} else {{
    warnings.push("Boutons radio Périodicité introuvables.");
  }}
  await sleep(120);

  if (inpNbArb && setInputValue(inpNbArb, cfg.nbArbitrages)) {{
    filledSummary.push("Nombre d'arbitrages : " + cfg.nbArbitrages);
  }} else {{
    warnings.push("Champ Nombre d'arbitrages introuvable.");
  }}
  await sleep(120);

  if (inpMonth && cfg.firstMonth && setInputValue(inpMonth, cfg.firstMonth)) {{
    filledSummary.push("1er arbitrage mois : " + cfg.firstMonth);
  }}
  await sleep(120);
  if (inpYear && cfg.firstYear && setInputValue(inpYear, cfg.firstYear)) {{
    filledSummary.push("1er arbitrage année : " + cfg.firstYear);
  }}

  await sleep(300);

  // 4. Remplir Page 4 : Support(s) de départ (top < 250) + Support(s) d'arrivée (top > 280)
  if (!page4) {{
    warnings.push("Page 4 (Répartition des supports) introuvable.");
  }} else {{
    const p4Inputs = getEditableTextInputs(page4)
      .sort((a, b) => (getCoord(a, 'top') - getCoord(b, 'top')) || (getCoord(a, 'left') - getCoord(b, 'left')));

    const rows = [];
    for (const inp of p4Inputs) {{
      const t = getCoord(inp, 'top');
      if (rows.length && Math.abs(t - rows[rows.length - 1].top) <= 12) {{
        rows[rows.length - 1].inputs.push(inp);
      }} else {{
        rows.push({{ top: t, inputs: [inp] }});
      }}
    }}
    for (const r of rows) {{
      r.inputs.sort((a, b) => getCoord(a, 'left') - getCoord(b, 'left'));
    }}

    const departRows = rows.filter((r) => r.top < 250 && r.inputs.length >= 3);
    const arriveeRows = rows.filter((r) => r.top > 280 && r.inputs.length >= 3);

    for (let idx = 0; idx < cfg.depart.length; idx++) {{
      const item = cfg.depart[idx];
      if (idx >= departRows.length) {{
        warnings.push("Ligne départ #" + (idx + 1) + " indisponible dans le formulaire.");
        continue;
      }}
      const [cNom, cIsin, cMontant] = departRows[idx].inputs;
      const nomVal = item.nom || item.isin;
      if (nomVal) {{
        setInputValue(cNom, nomVal);
        await sleep(250);
      }}
      if (item.isin) {{
        setInputValue(cIsin, item.isin);
        await sleep(120);
      }}
      if (item.montant) {{
        setInputValue(cMontant, item.montant);
        await sleep(120);
      }}
      filledSummary.push("Départ #" + (idx + 1) + " : " + (item.isin || item.nom) + " (" + item.montant + " €)");
    }}

    for (let idx = 0; idx < cfg.arrivee.length; idx++) {{
      const item = cfg.arrivee[idx];
      if (idx >= arriveeRows.length) {{
        warnings.push("Ligne arrivée #" + (idx + 1) + " indisponible dans le formulaire.");
        continue;
      }}
      const [cNom, cIsin, cPct] = arriveeRows[idx].inputs;
      const nomVal = item.nom || item.isin;
      if (nomVal) {{
        setInputValue(cNom, nomVal);
        await sleep(250);
      }}
      if (item.isin) {{
        setInputValue(cIsin, item.isin);
        await sleep(120);
      }}
      if (item.pourcentage) {{
        setInputValue(cPct, item.pourcentage);
        await sleep(120);
      }}
      filledSummary.push("Arrivée #" + (idx + 1) + " : " + (item.isin || item.nom) + " (" + item.pourcentage + " %)");
    }}
  }}

  page3.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
  return {{
    ok: true,
    filled_count: filledSummary.length,
    filled_summary: filledSummary,
    warnings,
  }};
}})()
"""


async def _cdp_eval_async(ws_url: str, js_expression: str, timeout_seconds: float) -> dict[str, Any]:
    conn = await websocket_connect(ws_url, max_message_size=16 * 1024 * 1024)
    try:
        deadline = time.monotonic() + timeout_seconds
        req_id = 0
        while time.monotonic() < deadline:
            req_id += 1
            await conn.write_message(
                json.dumps(
                    {
                        "id": req_id,
                        "method": "Runtime.evaluate",
                        "params": {
                            "expression": js_expression,
                            "awaitPromise": True,
                            "returnByValue": True,
                        },
                    }
                )
            )
            retry_context = False
            while time.monotonic() < deadline:
                remaining = max(0.5, deadline - time.monotonic())
                raw = await asyncio.wait_for(conn.read_message(), timeout=remaining)
                if raw is None:
                    raise RuntimeError("Connexion CDP Chrome fermée prématurément.")
                msg = json.loads(raw)
                if msg.get("id") != req_id:
                    continue
                if "error" in msg:
                    err_obj = msg["error"] or {}
                    err_code = err_obj.get("code")
                    err_msg = str(err_obj.get("message") or "")
                    if err_code == -32000 or any(
                        tok in err_msg for tok in ("Execution context was destroyed", "Cannot find context", "navigated")
                    ):
                        retry_context = True
                        break
                    raise RuntimeError(f"Erreur CDP Runtime.evaluate : {err_obj}")
                result_obj = (msg.get("result") or {}).get("result") or {}
                exc_details = (msg.get("result") or {}).get("exceptionDetails")
                if exc_details:
                    exc_text = str(exc_details.get("text") or exc_details)
                    if any(tok in exc_text for tok in ("Execution context was destroyed", "Cannot find context", "navigated")):
                        retry_context = True
                        break
                    raise RuntimeError(f"Exception JS dans DocuSign : {exc_text}")
                val = result_obj.get("value")
                return val if isinstance(val, dict) else {"ok": True, "value": val}
            if not retry_context:
                break
            await asyncio.sleep(1.0)
        raise TimeoutError("Délai dépassé lors de l'exécution du pré-remplissage DocuSign.")
    finally:
        conn.close()


def _run_cdp_eval(ws_url: str, js_expression: str, timeout_seconds: float) -> dict[str, Any]:
    result_box: dict[str, Any] = {}
    error_box: list[BaseException] = []

    def _worker() -> None:
        try:
            result_box["value"] = asyncio.run(_cdp_eval_async(ws_url, js_expression, timeout_seconds))
        except BaseException as exc:
            error_box.append(exc)

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    thread.join(timeout=timeout_seconds + 5.0)
    if thread.is_alive():
        raise TimeoutError("Le thread CDP DocuSign n'a pas terminé dans les temps.")
    if error_box:
        raise error_box[0]
    return result_box.get("value") or {}


def _wait_for_docusign_ws_url(port: int, timeout_seconds: float = 20.0) -> str:
    deadline = time.monotonic() + timeout_seconds
    endpoint = f"http://127.0.0.1:{port}/json/list"
    fallback_ws = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(endpoint, timeout=2.0) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            if isinstance(targets, list):
                insession_ws = ""
                docusign_ws = ""
                for tgt in targets:
                    if tgt.get("type") != "page":
                        continue
                    ws_url = str(tgt.get("webSocketDebuggerUrl") or "").strip()
                    page_url = str(tgt.get("url") or "").lower()
                    if ws_url and "docusign" in page_url:
                        if "insession=1" in page_url:
                            insession_ws = ws_url
                        elif not docusign_ws:
                            docusign_ws = ws_url
                    elif ws_url and not fallback_ws and page_url.startswith("http"):
                        fallback_ws = ws_url
                if insession_ws:
                    return insession_ws
                if docusign_ws:
                    return docusign_ws
                if fallback_ws and time.monotonic() + 5.0 < deadline:
                    return fallback_ws
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(0.4)
    if fallback_ws:
        return fallback_ws
    raise TimeoutError("Impossible de contacter l'onglet DocuSign dans Chrome via DevTools.")


def launch_chrome_and_autofill_docusign_ipro1(
    envelope_uri: str,
    params: dict[str, Any],
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    """
    Ouvre l'URL DocuSign dans une fenêtre Chrome visible dédiée (avec port CDP isolé)
    et pré-remplit automatiquement les champs Investissement progressif (sans jamais signer).
    """
    clean_uri = str(envelope_uri or "").strip()
    if not clean_uri:
        raise ValueError("URL DocuSign manquante.")

    chrome_bin = find_chrome_binary()
    port = _find_free_port()
    user_data_dir = tempfile.mkdtemp(prefix="docusign_ipro1_")

    cmd = [
        chrome_bin,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        clean_uri,
    ]
    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **popen_kwargs)

    ws_url = _wait_for_docusign_ws_url(port, timeout_seconds=min(20.0, timeout_seconds))
    js_code = build_docusign_ipro1_js(params)
    eval_res = _run_cdp_eval(ws_url, js_code, timeout_seconds=timeout_seconds)
    return {
        **eval_res,
        "chrome_port": port,
        "envelope_uri": clean_uri,
    }
