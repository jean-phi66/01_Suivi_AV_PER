#!/usr/bin/env python3
"""Serveur MCP stdio JSON-RPC 2.0 (stdlib uniquement) pour Suivi AV/PER.

Permet de piloter `cli_suivi.py` depuis LM Studio (MLX), OpenCode, Cherry Studio ou
tout client MCP local, en partageant exactement les mêmes outils typés et garde-fous
d'écriture que la vue Streamlit (`suivi_local_tools.py`).

Modes disponibles :
- Standard (18 outils `suivi_*`) : optimal pour clients MCP directs (OpenCode, Claude Code, etc.).
- Compact (`--compact`, 3 outils : `suivi_consulter`, `suivi_listes`, `suivi_operation`) :
  recommandé pour LM Studio Bionic afin de réduire drastiquement la découverte d'outils.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from suivi_local_tools import (
    MCP_ROUTING_INSTRUCTIONS,
    TOOL_SPECS_BY_NAME,
    build_cli_command,
    execute_tool,
    format_cli_preview,
    get_mcp_tool_schemas,
    is_write_action,
)

SERVER_NAME = "suivi-av-per-local"
SERVER_VERSION = "1.1.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
TOKEN_TTL_SECONDS = 600
DEFAULT_BIONIC_SKILL_PATH = APP_DIR / "bionic_skill" / "suivi-av-per-mcp" / "SKILL.md"

# Jeton en mémoire : token -> {"fingerprint": str, "expires_at": float}
_PENDING_TOKENS: dict[str, dict[str, Any]] = {}

COMPACT_MCP_INSTRUCTIONS = """Serveur MCP local RGPD « Suivi AV/PER » (mode compact : 3 outils uniquement).
N'appelle JAMAIS list_mcp_tools plus d'une seule fois : tu connais déjà les 3 outils :
1. `suivi_consulter` : lecture/analyse/synchro (`action`: clients, contrats_par_fonds, analyse_360, summary, perfo, composition, projection, export_bilan, search_funds, sync, sync_apicil).
2. `suivi_listes` : paniers modèles de fonds types UNIQUEMENT, jamais les contrats clients (`action`: list, show, save, delete, eligibility, check-eligibility, push-quantalys).
3. `suivi_operation` : opérations et fiches conseil (`action`: versement_context, versement [Annexe Quantalys: annexe_pdf="auto"], versement_programme_context, versement_programme [Fiche Conseil VP: fiche_conseil_pdf="auto"], arbitrage_context, arbitrage [Fiche Conseil: fiche_conseil_pdf="auto"], arbitrage_progressif).
Règles : omets tout paramètre inconnu (jamais "à déterminer"). Ne passe JAMAIS save=true ni create=true sans accord explicite de l'utilisateur."""

_CONSULT_ACTION_MAP: dict[str, str] = {
    "clients": "suivi_clients",
    "contrats_par_fonds": "suivi_contrats_par_fonds",
    "analyse_360": "suivi_analyse_360",
    "summary": "suivi_summary",
    "perfo": "suivi_perfo",
    "composition": "suivi_composition",
    "projection": "suivi_projection",
    "export_bilan": "suivi_export_bilan",
    "search_funds": "suivi_search_funds",
    "sync": "suivi_sync",
    "sync_apicil": "suivi_sync_apicil",
}

_LISTES_ACTIONS: tuple[str, ...] = (
    "list",
    "show",
    "save",
    "delete",
    "eligibility",
    "check-eligibility",
    "push-quantalys",
)

_OPERATION_ACTION_MAP: dict[str, str] = {
    "versement_context": "suivi_versement_context",
    "versement": "suivi_versement",
    "versement_programme_context": "suivi_versement_programme_context",
    "versement_programme": "suivi_versement_programme",
    "arbitrage_context": "suivi_arbitrage_context",
    "arbitrage": "suivi_arbitrage",
    "arbitrage_progressif": "suivi_arbitrage_progressif",
}

COMPACT_TOOL_NAMES: frozenset[str] = frozenset(
    {"suivi_consulter", "suivi_listes", "suivi_operation"}
)


def _strip_accents_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", str(text or "").strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").casefold()


def get_compact_mcp_tool_schemas() -> list[dict[str, Any]]:
    """Retourne les 3 schémas d'outils compacts pour clients MCP à découverte paresseuse (LM Studio Bionic)."""
    return [
        {
            "name": "suivi_consulter",
            "description": (
                "Lire/analyser clients, contrats AV/PER, détenteurs d'un fonds, synthèse, perfo/TRI, "
                "composition/SRI, projection, bilan PPTX/PDF, recherche de fonds ou synchronisation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(_CONSULT_ACTION_MAP.keys())},
                    "client": {"type": "string"},
                    "contrat": {"type": "string"},
                    "search": {"type": "string"},
                    "enveloppe": {"type": "string"},
                    "query": {"type": "string"},
                    "years": {"type": "integer"},
                    "monthly": {"type": "number"},
                    "format": {"type": "string", "enum": ["pptx", "pdf", "both"]},
                    "generate_charts": {"type": "boolean"},
                    "options": {"type": "object", "description": "Paramètres CLI supplémentaires."},
                },
                "required": ["action"],
            },
        },
        {
            "name": "suivi_listes",
            "description": (
                "Gérer les paniers modèles de fonds types UNIQUEMENT (ne liste PAS les contrats clients). "
                "delete et push-quantalys requièrent une confirmation humaine."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(_LISTES_ACTIONS)},
                    "id": {"type": "string"},
                    "nom": {"type": "string"},
                    "operation": {"type": "string"},
                    "fonds": {"type": "array", "items": {"type": "string"}},
                    "equiponderer": {"type": "boolean"},
                    "confirmation_token": {"type": "string"},
                    "options": {"type": "object", "description": "Paramètres CLI supplémentaires."},
                },
                "required": ["action"],
            },
        },
        {
            "name": "suivi_operation",
            "description": (
                "Préparer ou simuler une opération contrat et sa fiche conseil PDF : "
                "versement (ponctuel, annexe_pdf='auto'), versement_programme (mensuel, fiche_conseil_pdf='auto'), "
                "arbitrage (fiche_conseil_pdf='auto'), arbitrage_progressif. save=true/create=true requiert confirmation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(_OPERATION_ACTION_MAP.keys())},
                    "client": {"type": "string"},
                    "contrat": {"type": "string"},
                    "montant": {"type": "number"},
                    "frais": {"type": "number", "description": "Frais d'entrée (%)"},
                    "periodicite": {"type": "string", "enum": ["mensuelle", "trimestrielle", "semestrielle", "annuelle"]},
                    "date_effet": {"type": "string"},
                    "suspend": {"type": "boolean"},
                    "prorata": {"type": "boolean"},
                    "desinvest_all": {"type": "boolean"},
                    "desinvest": {"type": "array", "items": {"type": "string"}},
                    "reinvest": {"type": "array", "items": {"type": "string"}},
                    "alloc": {"type": "array", "items": {"type": "string"}},
                    "liste_type": {"type": "string"},
                    "equiponderer": {"type": "boolean"},
                    "skip_blocked": {"type": "boolean"},
                    "profil": {"type": "string"},
                    "annexe_pdf": {"type": "string"},
                    "fiche_conseil_pdf": {"type": "string"},
                    "gratuit": {"type": "boolean"},
                    "taux_arbitrage": {"type": "number"},
                    "per_deductible": {"type": "boolean"},
                    "suravenir": {"type": "boolean"},
                    "apicil": {"type": "boolean"},
                    "save": {"type": "boolean"},
                    "create": {"type": "boolean"},
                    "otp": {"type": "string"},
                    "confirmation_token": {"type": "string"},
                    "options": {"type": "object", "description": "Paramètres CLI supplémentaires."},
                },
                "required": ["action"],
            },
        },
    ]


def _resolve_compact_call(name: str, raw_args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Traduit un appel d'outil compact (`suivi_consulter`/`suivi_listes`/`suivi_operation`) vers un outil `suivi_*`."""
    merged = dict(raw_args)
    extra_opts = merged.pop("options", None)
    if isinstance(extra_opts, str) and extra_opts.strip():
        try:
            extra_opts = json.loads(extra_opts)
        except json.JSONDecodeError:
            extra_opts = None
    if isinstance(extra_opts, dict):
        # Les paramètres explicites au premier niveau restent prioritaires
        for k, v in extra_opts.items():
            merged.setdefault(k, v)

    action = str(merged.pop("action", "") or "").strip()
    if not action:
        raise ValueError(f"Le paramètre 'action' est requis pour '{name}'.")

    if name == "suivi_consulter":
        target = _CONSULT_ACTION_MAP.get(action)
        if not target:
            raise ValueError(
                f"Action inconnue '{action}' pour suivi_consulter. "
                f"Autorisées : {', '.join(_CONSULT_ACTION_MAP.keys())}."
            )
        return target, merged

    if name == "suivi_listes":
        if action not in _LISTES_ACTIONS:
            raise ValueError(
                f"Action inconnue '{action}' pour suivi_listes. "
                f"Autorisées : {', '.join(_LISTES_ACTIONS)}."
            )
        merged["action"] = action
        return "suivi_listes_fonds", merged

    if name == "suivi_operation":
        target = _OPERATION_ACTION_MAP.get(action)
        if not target:
            raise ValueError(
                f"Action inconnue '{action}' pour suivi_operation. "
                f"Autorisées : {', '.join(_OPERATION_ACTION_MAP.keys())}."
            )
        for alias in ("frais_entree", "frais_d_entree"):
            if alias in merged:
                val = merged.pop(alias)
                if "frais" not in merged and val is not None:
                    merged["frais"] = val
        if action == "versement_programme" and "profil" in merged:
            profil_val = merged.pop("profil")
            if profil_val and "fiche_profil" not in merged:
                merged["fiche_profil"] = _strip_accents_lower(str(profil_val))
        elif action == "arbitrage" and "profil" in merged and merged["profil"]:
            profil_map = {
                "securise": "Securise",
                "prudent": "Prudent",
                "equilibre": "Equilibre",
                "dynamique": "Dynamique",
            }
            norm_p = _strip_accents_lower(str(merged["profil"]))
            if norm_p in profil_map:
                merged["profil"] = profil_map[norm_p]
        return target, merged

    raise ValueError(f"Outil compact inconnu : '{name}'.")


def render_bionic_skill_markdown() -> str:
    """Génère le SKILL.md synchronisé automatiquement avec le mode compact du serveur MCP."""
    schemas = {s["name"]: s for s in get_compact_mcp_tool_schemas()}
    consult_params = ", ".join(f"`{k}`" for k in schemas["suivi_consulter"]["inputSchema"]["properties"].keys())
    listes_params = ", ".join(f"`{k}`" for k in schemas["suivi_listes"]["inputSchema"]["properties"].keys())
    op_params = ", ".join(f"`{k}`" for k in schemas["suivi_operation"]["inputSchema"]["properties"].keys())

    consult_actions = ", ".join(f"`{a}`" for a in _CONSULT_ACTION_MAP.keys())
    listes_actions = ", ".join(f"`{a}`" for a in _LISTES_ACTIONS)
    op_actions = ", ".join(f"`{a}`" for a in _OPERATION_ACTION_MAP.keys())

    return f"""---
name: suivi-av-per-mcp
description: >-
  Pilote localement Suivi AV/PER en conformité RGPD exclusivement via les 3 outils du
  serveur MCP {SERVER_NAME} (--compact : suivi_consulter, suivi_listes, suivi_operation).
  À utiliser pour lister clients/contrats AV et PER, trouver les détenteurs d'un fonds,
  produire synthèses, perf/TRI, compositions, projections, bilans PPTX/PDF, gérer les
  listes de fonds types et préparer opérations ou fiches conseil PDF sans jamais lancer bash.
---

# Suivi AV/PER — Guide MCP compact (`{SERVER_NAME}` v{SERVER_VERSION})

> **Règles absolues**
> - Pilote **exclusivement** le serveur MCP **`{SERVER_NAME}`** (mode `--compact`, **3 outils**). **N'exécute jamais** `cli_suivi.py` en bash/terminal.
> - **N'appelle jamais** `list_mcp_tools` plus d'une seule fois : les 3 outils et leurs actions exactes sont déjà ci-dessous.
> - **Règle d'or RGPD & chiffres** : réponds en français concis, n'invente jamais de valeur (valorisation, plus-value, TRA, TRI, allocation, projection) et cite uniquement les données retournées par le MCP.
> - **Paramètres inconnus** : omets-les (ne mets jamais `"à déterminer"`, `"inconnu"` ou `"N/A"` dans `client` ou `contrat`). La recherche tolère « Prénom Nom » et l'absence d'accents.
> - **Graphiques** : ne mets `generate_charts: true` que si l'utilisateur demande explicitement des graphiques/courbes.

---

## Les 3 outils MCP disponibles

| Outil | Rôle | Actions (`action` requis) | Paramètres |
| :--- | :--- | :--- | :--- |
| **`suivi_consulter`** | Lecture, analyses, bilans et synchro | {consult_actions} | {consult_params} |
| **`suivi_listes`** | **Paniers modèles types uniquement** (*ne liste JAMAIS les contrats clients*) | {listes_actions} | {listes_params} |
| **`suivi_operation`** | Opérations contrats & fiches conseil PDF | {op_actions} | {op_params} |

---

## Recettes JSON prêtes à l'emploi

1. **Lister les contrats PER** (ou Assurance-vie) :
   ```json
   {{"tool": "suivi_consulter", "arguments": {{"action": "clients", "enveloppe": "PER"}}}}
   ```
2. **Trouver tous les contrats détenant un fonds** (sans accents OK) :
   ```json
   {{"tool": "suivi_consulter", "arguments": {{"action": "contrats_par_fonds", "query": "sofidy convictions immobilieres"}}}}
   ```
3. **Synthèse ou composition d'un contrat** :
   ```json
   {{"tool": "suivi_consulter", "arguments": {{"action": "summary", "client": "MARTIN Sophie"}}}}
   ```
4. **Projection long terme** (ex. 10 ans, 300 €/mois) :
   ```json
   {{"tool": "suivi_consulter", "arguments": {{"action": "projection", "client": "MARTIN Sophie", "contrat": "270001234", "years": 10, "monthly": 300}}}}
   ```
5. **Bilan PPTX et/ou rapport PDF** :
   ```json
   {{"tool": "suivi_consulter", "arguments": {{"action": "export_bilan", "client": "BERNARD Anne", "format": "both"}}}}
   ```
6. **Versement complémentaire / ponctuel + Annexe Fiche Conseil Quantalys** *(NE PAS utiliser `versement_programme`)* :
   - Appeler d'abord `suivi_operation` avec `{{"action": "versement_context", "client": "..."}}`.
   - Puis :
   ```json
   {{"tool": "suivi_operation", "arguments": {{"action": "versement", "client": "BERNARD Anne", "montant": 4000, "frais": 2.4, "liste_type": "xpro_2026_versements_complementaires", "annexe_pdf": "auto", "save": false}}}}
   ```
7. **Versement programmé (mensuel/périodique) + Fiche Conseil VP PDF** :
   - Appeler d'abord `suivi_operation` avec `{{"action": "versement_programme_context", "client": "..."}}`.
   - Puis :
   ```json
   {{"tool": "suivi_operation", "arguments": {{"action": "versement_programme", "client": "BERNARD Anne", "montant": 250, "periodicite": "mensuelle", "liste_type": "xpro_2026_versements_programmes", "profil": "dynamique", "fiche_conseil_pdf": "auto", "save": false}}}}
   ```
8. **Arbitrage ponctuel + Fiche Conseil Arbitrage PDF** :
   - Appeler d'abord `suivi_operation` avec `{{"action": "arbitrage_context", "client": "..."}}`.
   - Puis :
   ```json
   {{"tool": "suivi_operation", "arguments": {{"action": "arbitrage", "client": "BERNARD Anne", "desinvest_all": true, "liste_type": "xpro_2026_versements_complementaires", "profil": "Equilibre", "fiche_conseil_pdf": "auto", "save": false}}}}
   ```

---

## Garde-fous opérationnels (obligatoires)

1. **Multi-contrats** : si `contract_lookup` renvoie `candidates`, réutilise le `contrat_num` correspondant si le client/enveloppe est sans ambiguïté, sinon demande à l'utilisateur de choisir.
2. **Listes types** : pour connaître l'`id` exact d'une liste, appelle `suivi_listes` avec `{{"action": "list"}}`. N'ajoute `equiponderer: true` que si l'utilisateur le demande explicitement.
3. **Confirmation humaine obligatoire** : ne passe **jamais** `save: true`, `create: true`, ni `delete` / `push-quantalys` sans accord explicite de l'utilisateur. Le serveur MCP bloque la 1ʳᵉ demande et renvoie un jeton unique **`CONF-XXXXXX`** (valable 10 min) à transmettre dans `confirmation_token` uniquement après validation.
4. **APICIL 2FA** : si la réponse indique `otp_required`, demande le code 2FA reçu par email/SMS à l'utilisateur puis relance avec `otp`.

> *Fichier généré automatiquement par `mcp_suivi_av_per.py --export-skill`. Ne pas éditer à la main : relancer la commande après toute mise à jour du serveur MCP.*
"""


def export_bionic_skill(output_path: Path | str | None = None) -> Path:
    """Écrit le fichier SKILL.md synchronisé avec le MCP compact."""
    target = Path(output_path).expanduser().resolve() if output_path else DEFAULT_BIONIC_SKILL_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_bionic_skill_markdown(), encoding="utf-8")
    return target


def build_mcp_client_config(demo_mode: bool = False, compact: bool = False) -> dict[str, Any]:
    """Génère le bloc JSON `mcpServers` prêt à coller dans LM Studio / OpenCode."""
    args = [str((APP_DIR / "mcp_suivi_av_per.py").resolve())]
    if compact:
        args.append("--compact")
    if demo_mode:
        args.append("--demo")
    return {
        "mcpServers": {
            SERVER_NAME: {
                "command": sys.executable,
                "args": args,
            }
        }
    }


def _action_fingerprint(tool_name: str, args: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"tool": tool_name, "arguments": args},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _prune_expired_tokens() -> None:
    now = time.monotonic()
    expired = [tok for tok, meta in _PENDING_TOKENS.items() if meta["expires_at"] <= now]
    for tok in expired:
        _PENDING_TOKENS.pop(tok, None)


def _write_jsonrpc(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _handle_tools_call(
    params: dict[str, Any],
    *,
    demo_mode: bool,
    anonymize: bool,
    compact: bool = False,
) -> dict[str, Any]:
    name = str(params.get("name") or "").strip()
    raw_args = dict(params.get("arguments") or {})
    token = str(raw_args.pop("confirmation_token", "") or "").strip()

    if name in COMPACT_TOOL_NAMES:
        try:
            name, raw_args = _resolve_compact_call(name, raw_args)
        except ValueError as exc:
            return {
                "content": [{"type": "text", "text": f"Erreur : {exc}"}],
                "isError": True,
            }
    elif compact or name not in TOOL_SPECS_BY_NAME:
        if compact:
            hint = f"Outils disponibles en mode compact : {', '.join(sorted(COMPACT_TOOL_NAMES))}."
        else:
            hint = f"Outil inconnu '{name}'."
        return {
            "content": [{"type": "text", "text": f"Erreur : {hint}"}],
            "isError": True,
        }

    _prune_expired_tokens()
    write_flag, write_reason = is_write_action(name, raw_args)
    allow_write = False

    if write_flag:
        fp = _action_fingerprint(name, raw_args)
        entry = _PENDING_TOKENS.get(token) if token else None
        if entry and entry["fingerprint"] == fp and entry["expires_at"] > time.monotonic():
            _PENDING_TOKENS.pop(token, None)
            allow_write = True
        else:
            new_token = f"CONF-{secrets.token_hex(3).upper()}"
            _PENDING_TOKENS[new_token] = {
                "fingerprint": fp,
                "expires_at": time.monotonic() + TOKEN_TTL_SECONDS,
            }
            cmd = build_cli_command(name, raw_args, demo_mode=demo_mode, anonymize=anonymize)
            preview = format_cli_preview(cmd)
            text = (
                f"CONFIRMATION HUMAINE REQUISE ({write_reason}).\n"
                f"Commande prévue : {preview}\n\n"
                f"Ne rappelle pas cet outil sans accord explicite de l'utilisateur. "
                f"Une fois confirmé, rappelle l'outil avec exactement les mêmes paramètres "
                f"et confirmation_token=\"{new_token}\" (valable 10 minutes, usage unique)."
            )
            return {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            }

    result = execute_tool(
        name,
        raw_args,
        demo_mode=demo_mode,
        anonymize=anonymize,
        allow_write=allow_write,
        conversation_id="mcp",
    )
    return {
        "content": [{"type": "text", "text": result["llm_summary"]}],
        "isError": result["status"] == "error",
    }


def handle_request(
    msg: dict[str, Any],
    *,
    demo_mode: bool = False,
    anonymize: bool = False,
    compact: bool = False,
) -> dict[str, Any] | None:
    """Traite une requête JSON-RPC 2.0 et renvoie la réponse (ou None pour une notification)."""
    method = str(msg.get("method") or "")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications JSON-RPC (sans id) : aucune réponse
    if msg_id is None:
        return None

    if method == "initialize":
        proto = str(params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION)
        instructions = COMPACT_MCP_INSTRUCTIONS if compact else MCP_ROUTING_INSTRUCTIONS
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": instructions,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        tools = get_compact_mcp_tool_schemas() if compact else get_mcp_tool_schemas(include_confirmation_token=True)
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": tools},
        }

    if method == "tools/call":
        res = _handle_tools_call(params, demo_mode=demo_mode, anonymize=anonymize, compact=compact)
        return {"jsonrpc": "2.0", "id": msg_id, "result": res}

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Méthode non prise en charge : {method}"},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serveur MCP stdio local pour Suivi AV/PER.")
    parser.add_argument("--demo", action="store_true", help="Exécute cli_suivi.py avec --demo.")
    parser.add_argument("--anonymize", action="store_true", help="Active la pseudonymisation CLI (--anonymize).")
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Expose 3 outils regroupés (suivi_consulter, suivi_listes, suivi_operation) pour LM Studio Bionic.",
    )
    parser.add_argument(
        "--export-skill",
        nargs="?",
        const=str(DEFAULT_BIONIC_SKILL_PATH),
        default=None,
        help="Génère le SKILL.md Bionic synchronisé avec le MCP compact puis quitte.",
    )
    args = parser.parse_args(argv)

    if args.export_skill is not None:
        out_path = export_bionic_skill(args.export_skill)
        print(str(out_path))
        return 0

    print(
        f"[{SERVER_NAME}] Démarré (demo={args.demo}, anonymize={args.anonymize}, compact={args.compact})",
        file=sys.stderr,
        flush=True,
    )

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"JSON invalide : {exc}"},
                }
            )
            continue

        if not isinstance(msg, dict):
            continue

        try:
            response = handle_request(
                msg,
                demo_mode=args.demo,
                anonymize=args.anonymize,
                compact=args.compact,
            )
        except Exception as exc:
            print(f"[{SERVER_NAME}] Erreur interne : {exc}", file=sys.stderr, flush=True)
            msg_id = msg.get("id")
            if msg_id is None:
                continue
            response = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }

        if response is not None:
            _write_jsonrpc(response)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
