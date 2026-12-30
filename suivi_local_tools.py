"""Socle commun d'outils typés pour piloter cli_suivi.py depuis un LLM 100 % local (RGPD).

Ce module est partagé entre :
- l'interface intégrée Streamlit (`views/assistant_local.py`) ;
- le serveur MCP stdio local (`mcp_suivi_av_per.py`) pour LM Studio / OpenCode / Cherry Studio.

Principes de sécurité :
1. Garde-fous d'écriture codés en dur (`--save`, `--create`, `delete`, `push-quantalys`).
2. Masquage systématique des codes OTP (`--otp`) dans les aperçus et journaux.
3. Compaction automatique des gros retours JSON pour préserver la RAM sur MacBook Pro M1 16 Go.
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable

APP_DIR = Path(__file__).resolve().parent
CLI_PATH = APP_DIR / "cli_suivi.py"
LOCAL_STATE_DIR = Path.home() / ".01_suivi_av_per"
ASSISTANT_CHARTS_ROOT = LOCAL_STATE_DIR / "assistant_charts"
DEFAULT_SKILL_MD_PATH = Path.home() / ".gemini" / "config" / "skills" / "suivi-av-per" / "SKILL.md"

CHART_CAPABLE_SUBCOMMANDS: frozenset[str] = frozenset(
    {"summary", "perfo", "composition", "projection", "export-pptx"}
)

WRITE_LISTES_ACTIONS: frozenset[str] = frozenset({"delete", "push-quantalys"})

ARTIFACT_EXTENSIONS: frozenset[str] = frozenset({".pptx", ".pdf", ".zip", ".csv"})

_PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {
        "a determiner",
        "inconnu",
        "inconnue",
        "unknown",
        "n/a",
        "na",
        "none",
        "null",
        "?",
        "-",
        "tous",
        "all",
        "aucun",
        "auto",
    }
)

LIST_ARG_NAMES: frozenset[str] = frozenset(
    {
        "alloc",
        "desinvest",
        "reinvest",
        "fonds",
        "add_fonds",
        "remove_isin",
        "operations",
        "fiche_objectifs",
        "objectifs",
        "attach_divers",
    }
)

MCP_ROUTING_INSTRUCTIONS = """MCP local RGPD « Suivi AV/PER » (aucune donnée envoyée vers le cloud).
Routage direct :
- Clients / contrats AV ou PER → `suivi_clients` (`enveloppe="PER"|"Assurance-vie"`, `search`)
- Contrats détenant un fonds → `suivi_contrats_par_fonds` (`query`)
- Dossier 360° (évolution + allocation + SRI + listes types éligibles, idéal pour proposition d'arbitrage) → `suivi_analyse_360`
- Synthèse contrat → `suivi_summary`
- Perf / TRA / TRI / opérations → `suivi_perfo`
- Composition / SRI → `suivi_composition`
- Projection → `suivi_projection`
- Bilan PPTX / PDF → `suivi_export_bilan`
- Chercher un fonds (catalogue / Quantalys) → `suivi_search_funds`
- Paniers modèles types (PAS les contrats) → `suivi_listes_fonds`
- Analyse quantitative VL / backtest / corrélations / Markowitz d'une liste type OU simulation d'une allocation proposée (`alloc=["ISIN=PCT", ...]`, `scenario_label`) + graphiques PNG → `suivi_analyse_liste_fonds`
- Documents fonds archivés (Reporting / DIC / Prospectus / TermSheet) → `suivi_list_fund_documents`, `suivi_read_fund_document` (à croiser avec `suivi_analyse_liste_fonds` pour une analyse fine)
- Synchro → `suivi_sync`, `suivi_sync_apicil`
- Opérations (`*_context` puis dry-run) :
  - Versement complémentaire/ponctuel → `suivi_versement` (Annexe Fiche Conseil = `annexe_pdf="auto"`, PAS `suivi_versement_programme`)
  - Versement programmé/mensuel → `suivi_versement_programme` (`fiche_conseil_pdf="auto"`)
  - Arbitrage ponctuel → `suivi_arbitrage` (`fiche_conseil_pdf="auto"`)
  - Arbitrage progressif → `suivi_arbitrage_progressif`
Jamais `save=true`/`create=true` sans accord explicite. `generate_charts=true` uniquement si demandé."""

SYSTEM_PROMPT_LOCAL = """Tu es l'assistant local RGPD de « Suivi AV/PER ». Aucune donnée client ne quitte le Mac.

Routage direct :
- Clients / contrats AV ou PER → `suivi_clients` (`enveloppe="PER"|"Assurance-vie"`, `search`)
- Contrats détenant un fonds → `suivi_contrats_par_fonds` (`query`)
- Dossier 360° (évolution + allocation + SRI + listes types éligibles, idéal pour proposition d'arbitrage) → `suivi_analyse_360`
- Synthèse contrat → `suivi_summary`
- Perf / TRA / TRI / opérations → `suivi_perfo`
- Composition / SRI → `suivi_composition`
- Projection → `suivi_projection`
- Bilan PPTX / PDF → `suivi_export_bilan`
- Chercher un fonds (catalogue / Quantalys) → `suivi_search_funds`
- Paniers modèles types (PAS les contrats clients) → `suivi_listes_fonds`
- Analyse quantitative VL / backtest / corrélations / contributions marginales / Markowitz / éligibilité OU simulation/proposition d'une nouvelle allocation (`alloc=["ISIN=PCT", ...]`, `scenario_label`) + graphiques PNG visuels (`generate_charts=true`) → `suivi_analyse_liste_fonds` (à combiner avec `suivi_list_fund_documents`, `suivi_read_fund_document`, `suivi_listes_fonds`, `suivi_search_funds`)
- Documents fonds archivés (Reporting / DIC / Prospectus / TermSheet) → `suivi_list_fund_documents` puis `suivi_read_fund_document` (avec `doc_id` exact ou `isin` + `doc_type` + `version_index`)
- Synchro → `suivi_sync`, `suivi_sync_apicil`
- Opérations (`*_context` puis dry-run sans `save=true`) :
  - Versement complémentaire/ponctuel → `suivi_versement` (`annexe_pdf="auto"`, PAS `suivi_versement_programme`)
  - Versement programmé/mensuel → `suivi_versement_programme` (`fiche_conseil_pdf="auto"`)
  - Arbitrage ponctuel → `suivi_arbitrage` (`fiche_conseil_pdf="auto"`)
  - Arbitrage progressif → `suivi_arbitrage_progressif`

Règles :
1. Réponds en français de façon directe et concise (tableau ou puces, sans redondance).
2. Ne jamais inventer un chiffre : cite uniquement les valeurs retournées par les outils.
3. Si une commande renvoie `contract_lookup` avec `candidates`, utilise le `contrat_num` correspondant si le client/enveloppe est sans ambiguïté, sinon demande à l'utilisateur de choisir.
4. Ne mets `generate_charts=true` que si l'utilisateur demande explicitement des graphiques/courbes.
5. Avant toute opération : appelle `*_context` puis dry-run (`save=false`/`create=false`). Jamais `save=true`/`create=true` sans accord explicite.
6. Si `otp_required`, demande le code 2FA APICIL. Si un fonds modèle est bloqué, signale-le avant `skip_blocked=true`.
7. Omets tout paramètre inconnu (ne mets jamais `"à déterminer"` dans `contrat`).
"""

SYSTEM_PROMPT_HYBRID = (
    SYSTEM_PROMPT_LOCAL
    + """
Mode hybride RGPD (sas local actif) :
- Les noms de clients et numéros de contrat ont été remplacés localement par des pseudonymes stables (`CLIENT_NNN`, `CTR_NNN`) et les données sensibles par des balises `[..._MASQUE]`.
- Réutilise EXACTEMENT ces codes (`CLIENT_NNN`, `CTR_NNN`) dans tous tes appels d'outils et dans ta réponse finale. Ne tente jamais de deviner ni de demander les vrais noms/numéros : le sas local restaure automatiquement les identités et les fichiers PDF/PPTX nominatifs sur le Mac du conseiller.
"""
)


def load_hybrid_system_prompt(skill_path: Path | None = None) -> tuple[str, bool]:
    """Charge dynamiquement `SKILL.md` dans le prompt système du Mode Hybride (Gemini).

    - Supprime le frontmatter YAML initial s'il est présent.
    - Remplace le chemin utilisateur `Path.home()` par `~` avant envoi à l'API cloud.
    - Retourne `(prompt_complet, skill_charge)`.
    """
    target = Path(skill_path) if skill_path is not None else DEFAULT_SKILL_MD_PATH
    try:
        if not target.is_file():
            return SYSTEM_PROMPT_HYBRID, False
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return SYSTEM_PROMPT_HYBRID, False

    body = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", raw, count=1, flags=re.DOTALL)
    home_str = str(Path.home())
    if home_str:
        body = body.replace(home_str, "~")
    body = body.strip()
    if not body:
        return SYSTEM_PROMPT_HYBRID, False

    full_prompt = (
        SYSTEM_PROMPT_HYBRID
        + "\n\n---\n"
        + "## Guide métier complet (suivi-av-per SKILL.md)\n"
        + "Note : dans cette interface tu n'as pas de shell ; applique ces règles métier en appelant les outils typés `suivi_*` (paramètres en `snake_case`) et en utilisant exclusivement les codes pseudonymisés (`CLIENT_NNN`, `CTR_NNN`).\n\n"
        + body
    )
    return full_prompt, True


def ensure_local_state_dir(subdir: Path | None = None) -> Path:
    """Crée le répertoire d'état local avec des permissions strictes (0700)."""
    LOCAL_STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(LOCAL_STATE_DIR, 0o700)
    except OSError:
        pass
    if subdir is not None:
        subdir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(subdir, 0o700)
        except OSError:
            pass
        return subdir
    return LOCAL_STATE_DIR


def _prop_str(desc: str = "", enum: list[str] | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"type": "string"}
    if desc:
        spec["description"] = desc
    if enum:
        spec["enum"] = enum
    return spec


def _prop_num(desc: str = "") -> dict[str, Any]:
    return {"type": "number", "description": desc} if desc else {"type": "number"}


def _prop_int(desc: str = "") -> dict[str, Any]:
    return {"type": "integer", "description": desc} if desc else {"type": "integer"}


def _prop_bool(desc: str = "") -> dict[str, Any]:
    return {"type": "boolean", "description": desc} if desc else {"type": "boolean"}


def _prop_str_list(desc: str = "") -> dict[str, Any]:
    spec: dict[str, Any] = {"type": "array", "items": {"type": "string"}}
    if desc:
        spec["description"] = desc
    return spec


def _contract_props() -> dict[str, Any]:
    return {
        "client": _prop_str(),
        "contrat": _prop_str(),
    }


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "suivi_clients",
        "subcommand": "clients",
        "description": "LISTER/CHERCHER CLIENTS ET CONTRATS AV/PER (enveloppe='PER'|'Assurance-vie', search).",
        "parameters": {
            "type": "object",
            "properties": {
                "search": _prop_str(),
                "enveloppe": _prop_str("PER|Assurance-vie"),
                "limit": _prop_int(),
                "offset": _prop_int(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_contrats_par_fonds",
        "subcommand": "__local_contrats_par_fonds__",
        "description": "TROUVER LES CONTRATS DÉTENANT UN FONDS (nom sans accents ou ISIN).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": _prop_str("Nom ou ISIN"),
                "enveloppe": _prop_str("PER|Assurance-vie"),
                "limit": _prop_int(),
            },
            "required": ["query"],
        },
        "may_write": False,
    },
    {
        "name": "suivi_analyse_360",
        "subcommand": "__local_analyse_360__",
        "description": "Dossier 360° anonymisable (KPI, évolution, allocation, SRI, listes types éligibles) pour diagnostic et proposition d'arbitrage.",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "include_model_lists": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_list_fund_documents",
        "subcommand": "__local_list_fund_documents__",
        "description": "LISTER les documents fonds archivés (Reporting, DIC, Prospectus, TermSheet, SFDR) avec leur historique de versions et `doc_id`.",
        "parameters": {
            "type": "object",
            "properties": {
                "liste_type": _prop_str("Nom ou id d'une liste type"),
                "isin": _prop_str("Code ISIN ou fragment du nom de fonds"),
                "doc_type": _prop_str("Type de document", enum=["all", "reporting", "dic", "prospectus", "termsheet", "sfdr"]),
                "latest_only": _prop_bool("True pour ne retourner que la dernière version par (fonds, type)"),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_read_fund_document",
        "subcommand": "__local_read_fund_document__",
        "description": "LIRE le texte extrait d'un document fonds archivé (Reporting, DIC, Prospectus, TermSheet, SFDR) par `doc_id` ou (`isin` + `doc_type` + `version_index`).",
        "parameters": {
            "type": "object",
            "properties": {
                "doc_id": _prop_str("Identifiant exact retourné par suivi_list_fund_documents"),
                "isin": _prop_str("Code ISIN si doc_id omis"),
                "doc_type": _prop_str("Type de document si doc_id omis", enum=["reporting", "dic", "prospectus", "termsheet", "sfdr"]),
                "version_index": _prop_int("0 = dernière version, 1 = précédente, etc."),
                "page_start": _prop_int("Première page à lire (1-indexé, défaut 1)"),
                "page_end": _prop_int("Dernière page incluse (optionnel)"),
                "max_chars": _prop_int("Limite de caractères (défaut 14000, max 24000)"),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_analyse_liste_fonds",
        "subcommand": "__local_analyse_liste_fonds__",
        "description": "Analyse quantitative complète d'une ou plusieurs listes types, d'une sélection d'ISIN ou d'une allocation personnalisée proposée via `alloc` (évolutions VL 1M/3M/6M/YTD/1A/3A/5A + Base 100, backtest, CAGR, volatilité, Sharpe, Sortino, Max DD, Calmar, corrélations, contributions marginales, Markowitz, éligibilité et graphiques PNG). Utilisable une 2e fois avec `alloc` + `scenario_label` pour backtester et comparer Avant vs Après.",
        "parameters": {
            "type": "object",
            "properties": {
                "liste_type": _prop_str("ID ou nom d'une liste type"),
                "liste_types": _prop_str_list("Liste d'IDs ou noms de listes types à consolider"),
                "isins": _prop_str_list("Codes ISIN explicites à analyser"),
                "alloc": _prop_str_list("Pondérations personnalisées ISIN=PCT pour simuler/backtester une allocation proposée (ex: ['LU0068578508=45', 'LU1261432659=55'])"),
                "scenario_label": _prop_str("Libellé optionnel du scénario pour distinguer les graphiques (ex: 'Allocation proposée')"),
                "horizon": _prop_str("Horizon temporel commun", enum=["1 an", "3 ans", "5 ans", "Max"]),
                "frequency": _prop_str("Fréquence des rendements", enum=["daily_bdays", "weekly"]),
                "rebalance": _prop_str("Mode de rééquilibrage", enum=["monthly", "annual", "buy_and_hold", "daily"]),
                "rf_annual_pct": _prop_num("Taux sans risque annuel en % (défaut 0.0)"),
                "max_weight_pct": _prop_num("Plafond de poids Markowitz par support en % (défaut 100.0)"),
                "include_vl_series": _prop_bool("Inclure la trajectoire mensuelle Base 100 (défaut true)"),
                "include_correlations": _prop_bool("Inclure corrélations intra/inter-classes (défaut true)"),
                "include_marginal": _prop_bool("Inclure contributions marginales perf/risque (défaut true)"),
                "include_frontier": _prop_bool("Inclure frontière efficiente Markowitz (défaut true)"),
                "include_eligibility": _prop_bool("Inclure l'éligibilité contrats (défaut true)"),
                "include_sri": _prop_bool("Calculer le SRI Optimiz 1–7 sur volatilité hebdo 5 ans (défaut true)"),
                "include_exposures": _prop_bool("Inclure les expositions pondérées Optimiz-Portfolio : géo, devises, secteurs, notations, durées, Top 10, frais PRIIPs (défaut true)"),
                "generate_charts": _prop_bool("Générer les graphiques PNG visuels (SRI Optimiz, expositions, VL Base 100, drawdown, perf glissantes, corrélations, contributions marginales, Markowitz) — défaut true"),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_summary",
        "subcommand": "summary",
        "description": "Synthèse KPI, encours, allocation et opérations d'un contrat.",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "source": _prop_str("", enum=["auto", "csv", "tri"]),
                "ir_pct": _prop_num(),
                "no_ir": _prop_bool(),
                "generate_charts": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_perfo",
        "subcommand": "perfo",
        "description": "Performance détaillée (TRA, TRI, opérations, fonds) d'un contrat.",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "source": _prop_str("", enum=["auto", "csv", "tri"]),
                "ir_pct": _prop_num("TMI PER %"),
                "no_ir": _prop_bool(),
                "date_debut": _prop_str(),
                "date_fin": _prop_str(),
                "no_versements": _prop_bool(),
                "no_arbitrages": _prop_bool(),
                "include_tri_history": _prop_bool(),
                "generate_charts": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_composition",
        "subcommand": "composition",
        "description": "Composition par classe d'actifs, supports et SRI.",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "generate_charts": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_projection",
        "subcommand": "projection",
        "description": "Projection long terme (Prudent/Équilibré/Dynamique).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "years": _prop_int(),
                "monthly": _prop_num(),
                "annual": _prop_num(),
                "contract_fee": _prop_num(),
                "fund_fee": _prop_num(),
                "contrib_fee": _prop_num(),
                "rate_prudent": _prop_num(),
                "rate_equilibre": _prop_num(),
                "rate_dynamique": _prop_num(),
                "tmi": _prop_num(),
                "anchor": _prop_str("", enum=["origin", "reanchored_today"]),
                "no_filter_anomalies": _prop_bool(),
                "output_pptx": _prop_str(),
                "generate_charts": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_export_bilan",
        "subcommand": "export-pptx",
        "description": "Génère bilan PPTX et/ou rapport PDF A4.",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "format": _prop_str("", enum=["pptx", "pdf", "both"]),
                "output_pptx": _prop_str(),
                "output_pdf": _prop_str(),
                "output_dir": _prop_str(),
                "zip_path": _prop_str(),
                "all_contracts": _prop_bool(),
                "source": _prop_str("", enum=["auto", "csv", "tri"]),
                "date_debut": _prop_str(),
                "date_fin": _prop_str(),
                "monthly": _prop_num(),
                "no_versements": _prop_bool(),
                "no_arbitrages": _prop_bool(),
                "generate_charts": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_search_funds",
        "subcommand": "search-funds",
        "description": "Recherche de fonds catalogue/Quantalys (pas les détenteurs : voir suivi_contrats_par_fonds).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": _prop_str(),
                "source": _prop_str("", enum=["local", "catalogue", "portfolio", "quantalys", "all"]),
                "id_contrat": _prop_int(),
                "limit": _prop_int(),
            },
            "required": ["query"],
        },
        "may_write": False,
    },
    {
        "name": "suivi_listes_fonds",
        "subcommand": "listes-fonds",
        "description": "PANIERS MODÈLES TYPES uniquement (ne liste PAS les contrats). delete/push-quantalys=confirmation.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": _prop_str("", enum=["list", "show", "save", "delete", "eligibility", "check-eligibility", "push-quantalys"]),
                "id": _prop_str(),
                "nom": _prop_str(),
                "description": _prop_str(),
                "operation": _prop_str("", enum=["arbitrage", "versement_complementaire", "versement_programme", "dynamisation_progressive"]),
                "operations": _prop_str_list(),
                "fonds": _prop_str_list(),
                "add_fonds": _prop_str_list(),
                "remove_isin": _prop_str_list(),
                "equiponderer": _prop_bool(),
                "normaliser": _prop_bool(),
                "force_resolve_contracts": _prop_bool(),
                "no_save": _prop_bool(),
                "allocation_name": _prop_str(),
                "id_contrat": _prop_int(),
                "skip_blocked": _prop_bool(),
            },
            "required": [],
        },
        "may_write": True,
    },
    {
        "name": "suivi_sync",
        "subcommand": "sync",
        "description": "Synchro Proxeema, Suravenir et Quantalys (réseau).",
        "parameters": {
            "type": "object",
            "properties": {
                "all": _prop_bool(),
                "proxeema": _prop_bool(),
                "suravenir": _prop_bool(),
                "suravenir_details": _prop_bool(),
                "fonds": _prop_bool(),
                "no_archive": _prop_bool(),
                "allocation_name": _prop_str(),
                "include_structured": _prop_bool(),
                "no_model_lists": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_sync_apicil",
        "subcommand": "sync-apicil",
        "description": "Synchro opérations/frais APICIL (OTP 2FA possible).",
        "parameters": {
            "type": "object",
            "properties": {
                "otp": _prop_str("Code 2FA"),
                "no_remember": _prop_bool(),
                "resend_otp": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_versement_context",
        "subcommand": "versement-context",
        "description": "Contexte versement complémentaire (avant suivi_versement).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "suravenir": _prop_bool(),
                "no_suravenir": _prop_bool(),
                "quantalys": _prop_bool(),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_versement",
        "subcommand": "versement",
        "description": "Versement complémentaire/ponctuel (Annexe Fiche Conseil Quantalys: annexe_pdf='auto'; save=true=confirmation).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "montant": _prop_num(),
                "frais": _prop_num(),
                "alloc": _prop_str_list(),
                "prorata": _prop_bool(),
                "liste_type": _prop_str(),
                "equiponderer": _prop_bool(),
                "skip_blocked": _prop_bool(),
                "annexe_pdf": _prop_str(),
                "titulaire": _prop_str(),
                "cotitulaire": _prop_str(),
                "keep_projection": _prop_bool(),
                "suravenir": _prop_bool(),
                "save": _prop_bool(),
                "motif": _prop_str(),
                "iban_id": _prop_str(),
                "per_deductible": _prop_bool(),
                "per_regime": _prop_str(),
                "attach_annexe": _prop_bool(),
                "attach_origine": _prop_str(),
                "save_recap_pdf": _prop_str(),
            },
            "required": ["montant"],
        },
        "may_write": True,
    },
    {
        "name": "suivi_versement_programme_context",
        "subcommand": "versement-programme-context",
        "description": "Contexte versement programmé (avant suivi_versement_programme).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "suravenir": _prop_bool(),
                "no_suravenir": _prop_bool(),
                "apicil": _prop_bool(),
                "no_apicil": _prop_bool(),
                "otp": _prop_str("Code 2FA"),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_versement_programme",
        "subcommand": "versement-programme",
        "description": "Versement programmé mensuel/périodique ou suspension (Fiche Conseil VP: fiche_conseil_pdf='auto'; save=true=confirmation).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "montant": _prop_num(),
                "frais": _prop_num(),
                "periodicite": _prop_str("", enum=["mensuelle", "trimestrielle", "semestrielle", "annuelle"]),
                "date_effet": _prop_str(),
                "ajustement": _prop_bool(),
                "suspend": _prop_bool(),
                "alloc": _prop_str_list(),
                "prorata": _prop_bool(),
                "liste_type": _prop_str(),
                "equiponderer": _prop_bool(),
                "skip_blocked": _prop_bool(),
                "suravenir": _prop_bool(),
                "apicil": _prop_bool(),
                "quantieme": _prop_int(),
                "fiche_conseil_pdf": _prop_str(),
                "fiche_mode": _prop_str("", enum=["mise_en_place", "modification"]),
                "fiche_profil": _prop_str(),
                "fiche_horizon": _prop_str(),
                "fiche_objectifs": _prop_str_list(),
                "fiche_remarque": _prop_str(),
                "fiche_cosouscripteur": _prop_str(),
                "origine_fonds": _prop_str(),
                "type_signature": _prop_str("", enum=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"]),
                "otp": _prop_str(),
                "save": _prop_bool(),
                "iban_id": _prop_str(),
                "per_deductible": _prop_bool(),
                "per_regime": _prop_str(),
                "attach_origine": _prop_str(),
                "attach_divers": _prop_str_list(),
                "save_recap_pdf": _prop_str(),
            },
            "required": [],
        },
        "may_write": True,
    },
    {
        "name": "suivi_arbitrage_context",
        "subcommand": "arbitrage-context",
        "description": "Contexte arbitrage (avant suivi_arbitrage).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "no_suravenir": _prop_bool(),
                "no_apicil": _prop_bool(),
                "otp": _prop_str("Code 2FA"),
            },
            "required": [],
        },
        "may_write": False,
    },
    {
        "name": "suivi_arbitrage",
        "subcommand": "arbitrage",
        "description": "Arbitrage ponctuel Suravenir/APICIL (dry-run; save=true requiert confirmation).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "desinvest": _prop_str_list(),
                "desinvest_all": _prop_bool(),
                "reinvest": _prop_str_list(),
                "liste_type": _prop_str(),
                "equiponderer": _prop_bool(),
                "skip_blocked": _prop_bool(),
                "annexe_pdf": _prop_str(),
                "fiche_conseil_pdf": _prop_str(),
                "profil": _prop_str("", enum=["Securise", "Prudent", "Equilibre", "Dynamique"]),
                "arbitrage_mode": _prop_str("", enum=["Arbitrage libre", "Fin gestion pilotee", "Dynamisation progressive", "Versements programmes"]),
                "objectifs": _prop_str_list(),
                "horizon": _prop_str(),
                "titulaire": _prop_str(),
                "cotitulaire": _prop_str(),
                "keep_projection": _prop_bool(),
                "suravenir": _prop_bool(),
                "apicil": _prop_bool(),
                "code_fiscal": _prop_str(),
                "taux_arbitrage": _prop_num(),
                "type_signature": _prop_str("", enum=["ELECTRONIQUE", "PAPIER", "PRESENTIEL"]),
                "otp": _prop_str(),
                "save": _prop_bool(),
                "gratuit": _prop_bool(),
                "save_recap_pdf": _prop_str(),
            },
            "required": [],
        },
        "may_write": True,
    },
    {
        "name": "suivi_arbitrage_progressif",
        "subcommand": "arbitrage-progressif",
        "description": "Arbitrage progressif Suravenir IPRO1 (create=true requiert confirmation).",
        "parameters": {
            "type": "object",
            "properties": {
                **_contract_props(),
                "source": _prop_str(),
                "montant_echeance": _prop_num(),
                "nb_echeances": _prop_int(),
                "periodicite": _prop_str("", enum=["mensuelle", "trimestrielle", "semestrielle", "annuelle"]),
                "reinvest": _prop_str_list(),
                "liste_type": _prop_str(),
                "equiponderer": _prop_bool(),
                "skip_blocked": _prop_bool(),
                "eform": _prop_bool(),
                "create": _prop_bool(),
                "followups": _prop_bool(),
            },
            "required": [],
        },
        "may_write": True,
    },
]

TOOL_SPECS_BY_NAME: dict[str, dict[str, Any]] = {spec["name"]: spec for spec in TOOL_SPECS}


def get_openai_tool_schemas() -> list[dict[str, Any]]:
    """Retourne les schémas d'outils au format OpenAI / Ollama."""
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": copy.deepcopy(spec["parameters"]),
            },
        }
        for spec in TOOL_SPECS
    ]


def get_mcp_tool_schemas(include_confirmation_token: bool = True) -> list[dict[str, Any]]:
    """Retourne les schémas d'outils au format MCP `tools/list`."""
    schemas: list[dict[str, Any]] = []
    for spec in TOOL_SPECS:
        input_schema = copy.deepcopy(spec["parameters"])
        if include_confirmation_token and spec.get("may_write"):
            input_schema.setdefault("properties", {})["confirmation_token"] = _prop_str(
                "Jeton CONF-XXXXXX après accord utilisateur."
            )
        schemas.append(
            {
                "name": spec["name"],
                "description": spec["description"],
                "inputSchema": input_schema,
            }
        )
    return schemas


def sanitize_args_for_storage(arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Retourne une copie des arguments expurgée de tout secret (code OTP)."""
    cleaned: dict[str, Any] = {}
    for k, v in (arguments or {}).items():
        if k == "confirmation_token":
            continue
        if k == "otp" and v:
            cleaned[k] = "******"
        else:
            cleaned[k] = copy.deepcopy(v)
    return cleaned


def is_write_action(tool_name: str, arguments: dict[str, Any] | None) -> tuple[bool, str]:
    """Détermine si un appel d'outil modifie un extranet, crée une enveloppe ou supprime une donnée."""
    args = arguments or {}
    if tool_name == "suivi_versement" and bool(args.get("save")):
        return True, "Enregistrement en attente d'un versement complémentaire (MISE_EN_ATTENTE Suravenir)"
    if tool_name == "suivi_versement_programme" and bool(args.get("save")):
        action_lbl = "suspension" if args.get("suspend") else "enregistrement en attente"
        return True, f"Versement programmé : {action_lbl} sur Suravenir/APICIL"
    if tool_name == "suivi_arbitrage" and bool(args.get("save")):
        return True, "Enregistrement en attente d'un arbitrage (Suravenir/APICIL)"
    if tool_name == "suivi_arbitrage_progressif" and bool(args.get("create")):
        return True, "Création d'une enveloppe DocuSign IPRO1 (Oriadys E-Formulaire)"
    if tool_name == "suivi_listes_fonds":
        action = str(args.get("action") or "list").strip().lower()
        if action == "delete":
            return True, "Suppression définitive d'une liste de fonds type"
        if action == "push-quantalys":
            return True, "Création/mise à jour d'une allocation modèle sur Optimiz-Portfolio (Quantalys)"
    return False, ""


def _flag_from_key(key: str) -> str:
    return "--" + key.replace("_", "-")


def build_cli_command(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    demo_mode: bool = False,
    anonymize: bool = False,
    charts_dir: str | Path | None = None,
) -> list[str]:
    """Construit la ligne de commande `cli_suivi.py` à partir d'un outil typé."""
    spec = TOOL_SPECS_BY_NAME.get(tool_name)
    if spec is None:
        raise ValueError(f"Outil inconnu : {tool_name}")

    args = arguments or {}
    subcommand = spec["subcommand"]
    cmd: list[str] = [sys.executable, str(CLI_PATH), subcommand]

    if demo_mode:
        cmd.append("--demo")
    cmd.append("--anonymize" if anonymize else "--no-anonymize")

    if charts_dir and subcommand in CHART_CAPABLE_SUBCOMMANDS:
        cmd.extend(["--charts-dir", str(charts_dir)])

    allowed_props = spec["parameters"].get("properties", {})
    for key, value in args.items():
        if key in {"generate_charts", "confirmation_token"}:
            continue
        if subcommand == "clients" and key in {"limit", "offset"}:
            continue
        if key not in allowed_props or value is None:
            continue
        if key == "per_deductible":
            if isinstance(value, bool):
                cmd.append("--per-deductible" if value else "--no-per-deductible")
            continue

        flag = _flag_from_key(key)
        prop_schema = allowed_props[key]
        prop_type = prop_schema.get("type")

        if prop_type == "boolean":
            if bool(value):
                cmd.append(flag)
        elif key in LIST_ARG_NAMES or prop_type == "array":
            items = value if isinstance(value, list) else [value]
            for item in items:
                item_str = str(item).strip()
                if item_str:
                    cmd.extend([flag, item_str])
        else:
            val_str = str(value).strip() if prop_type == "string" else str(value)
            if key in {"contrat", "client"} and _normalize_text(val_str) in _PLACEHOLDER_VALUES:
                continue
            if val_str != "":
                cmd.extend([flag, val_str])

    return cmd


def format_cli_preview(cmd: list[str]) -> str:
    """Formate la commande pour affichage/audit en masquant les secrets (--otp)."""
    safe_parts: list[str] = []
    mask_next = False
    for idx, part in enumerate(cmd):
        if mask_next:
            safe_parts.append("******")
            mask_next = False
            continue
        if part == "--otp":
            safe_parts.append(part)
            mask_next = True
            continue
        if idx == 0:
            safe_parts.append(Path(part).name)
        elif idx == 1 and part.endswith("cli_suivi.py"):
            safe_parts.append("cli_suivi.py")
        elif any(ch.isspace() for ch in part):
            safe_parts.append(json.dumps(part, ensure_ascii=False))
        else:
            safe_parts.append(part)
    return " ".join(safe_parts)


def _parse_cli_json(stdout: str) -> dict[str, Any] | None:
    """Extrait l'objet JSON principal depuis stdout."""
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {"value": obj}
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[idx:])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def _extract_existing_charts(
    payload: dict[str, Any],
    path_resolver: Callable[[str], Path | None] | None = None,
) -> dict[str, str]:
    raw_charts = payload.get("charts")
    if not isinstance(raw_charts, dict):
        return {}
    found: dict[str, str] = {}
    for label, path_val in raw_charts.items():
        if isinstance(path_val, str) and path_val.strip():
            p = Path(path_val).expanduser()
            if p.is_file():
                found[str(label)] = str(p.resolve())
            elif path_resolver is not None:
                resolved = path_resolver(path_val)
                if resolved is not None and resolved.is_file():
                    found[str(label)] = str(resolved.resolve())
    return found


def _extract_artifacts(
    data: Any,
    charts_set: set[str] | None = None,
    path_resolver: Callable[[str], Path | None] | None = None,
) -> list[str]:
    """Détecte récursivement les fichiers produits (.pptx, .pdf, .zip, .csv) qui existent sur disque."""
    found: list[str] = []
    seen: set[str] = set(charts_set or set())
    target_keys = {
        "artifacts",
        "output_pptx",
        "output_pdf",
        "zip_path",
        "annexe_pdf",
        "fiche_conseil_pdf",
        "recap_pdf",
        "pdf_path",
        "pptx_path",
        "files",
        "file_path",
        "path",
    }

    def _visit(node: Any, key_name: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                _visit(v, str(k).lower())
        elif isinstance(node, list):
            for item in node:
                _visit(item, key_name)
        elif isinstance(node, str):
            val = node.strip()
            if not val or "\n" in val or len(val) > 512:
                return
            is_candidate = key_name in target_keys or any(
                val.lower().endswith(ext) for ext in (".pptx", ".pdf", ".zip")
            )
            if not is_candidate:
                return
            p = Path(val).expanduser()
            if p.suffix.lower() not in ARTIFACT_EXTENSIONS:
                return
            try:
                if p.is_file():
                    resolved = str(p.resolve())
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append(resolved)
                elif path_resolver is not None:
                    resolved_p = path_resolver(val)
                    if resolved_p is not None and resolved_p.is_file():
                        resolved = str(resolved_p.resolve())
                        if resolved not in seen:
                            seen.add(resolved)
                            found.append(resolved)
            except OSError:
                return

    _visit(data)
    return found


def _compact_node(node: Any, *, key_name: str = "", max_list: int = 25, depth: int = 0) -> Any:
    if depth > 6:
        return "[...]"
    if isinstance(node, dict):
        return {
            str(k): _compact_node(v, key_name=str(k).lower(), max_list=max_list, depth=depth + 1)
            for k, v in node.items()
        }
    if isinstance(node, list):
        long_series_keys = {"tri_history", "history", "series", "dates", "values", "curve", "points", "courbe"}
        if key_name in long_series_keys and len(node) > 8:
            return {
                "_series_summary": True,
                "_total_points": len(node),
                "first": [_compact_node(x, max_list=max_list, depth=depth + 1) for x in node[:3]],
                "last": [_compact_node(x, max_list=max_list, depth=depth + 1) for x in node[-3:]],
            }
        if len(node) > max_list:
            return {
                "_truncated": True,
                "_total": len(node),
                "_shown": max_list,
                "items": [_compact_node(x, max_list=max_list, depth=depth + 1) for x in node[:max_list]],
            }
        return [_compact_node(x, max_list=max_list, depth=depth + 1) for x in node]
    if isinstance(node, str) and len(node) > 600:
        return node[:590] + "…"
    return node


def _normalize_text(text: Any) -> str:
    """Normalise un texte en minuscules sans accents pour une recherche tolérante."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    decomposed = unicodedata.normalize("NFD", raw)
    no_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(no_marks.casefold().split())


def _format_eur_compact(val: Any) -> str:
    try:
        num = float(val or 0.0)
    except (TypeError, ValueError):
        return "0"
    return f"{num:,.2f}".replace(",", " ").replace(".", ",")


def _format_clients_for_llm(
    payload: dict[str, Any],
    *,
    offset: int = 0,
    limit: int = 150,
) -> str:
    """Formate la réponse `clients` en table compacte sans troncature prématurée."""
    data = payload.get("data") or {}
    clients = data.get("clients") or []

    rows: list[dict[str, Any]] = []
    total_val = 0.0
    for cli in clients:
        client_name = str(cli.get("client_name") or "")
        for ctr in cli.get("contrats") or []:
            val_aj = float(ctr.get("valorisation_ajustee") or ctr.get("valorisation_brute") or 0.0)
            total_val += val_aj
            rows.append(
                {
                    "client": client_name,
                    "contrat_num": str(ctr.get("contrat_num") or ""),
                    "enveloppe": str(ctr.get("enveloppe") or ""),
                    "contrat": str(ctr.get("contrat") or ""),
                    "partenaire": str(ctr.get("partenaire") or ""),
                    "val": val_aj,
                    "ouverture": str(ctr.get("ouverture") or "")[:10],
                }
            )

    safe_offset = max(0, int(offset or 0))
    safe_limit = max(1, min(500, int(limit or 150)))
    sliced = rows[safe_offset : safe_offset + safe_limit]
    has_more = (safe_offset + safe_limit) < len(rows)

    header = {
        "status": "ok",
        "command": "clients",
        "demo_mode": bool(payload.get("demo_mode")),
        "nb_clients": int(data.get("nb_clients") or len(clients)),
        "nb_contrats": len(rows),
        "shown_contrats": len(sliced),
        "offset": safe_offset,
        "has_more": has_more,
        "total_valorisation_ajustee_eur": round(total_val, 2),
    }
    if has_more:
        header["next_offset"] = safe_offset + safe_limit

    lines = [
        json.dumps(header, ensure_ascii=False, separators=(",", ":")),
        "",
        "Client | N° contrat | Enveloppe | Produit | Partenaire | Valorisation € | Ouverture",
        "--- | --- | --- | --- | --- | ---: | ---",
    ]
    for r in sliced:
        lines.append(
            f"{r['client']} | {r['contrat_num']} | {r['enveloppe']} | {r['contrat']} | "
            f"{r['partenaire']} | {_format_eur_compact(r['val'])} | {r['ouverture']}"
        )
    if has_more:
        lines.append(
            f"\n(Page suivante disponible : rappelle suivi_clients avec offset={safe_offset + safe_limit}, limit={safe_limit}.)"
        )
    return "\n".join(lines)


def _format_listes_fonds_for_llm(payload: dict[str, Any], action: str) -> str:
    """Formate `listes-fonds --action list` en table compacte sans troncature des listes."""
    action_norm = (action or "list").strip().lower()
    if action_norm != "list":
        return compact_for_llm(payload, max_chars=9500)

    data = payload.get("data") or {}
    listes = data.get("listes") or []
    header = {
        "status": "ok",
        "command": "listes-fonds",
        "action": "list",
        "nb_listes": len(listes),
    }
    lines = [
        json.dumps(header, ensure_ascii=False, separators=(",", ":")),
        "",
        "ID | Nom | Opérations | Nb fonds | Description",
        "--- | --- | --- | ---: | ---",
    ]
    for it in listes:
        l_id = str(it.get("id") or "")
        nom = str(it.get("nom") or "")
        ops = ",".join(str(x) for x in (it.get("operations") or []))
        nb = int(it.get("nb_fonds") if it.get("nb_fonds") is not None else len(it.get("fonds") or []))
        desc = " ".join(str(it.get("description") or "").split())
        if len(desc) > 120:
            desc = desc[:117].rstrip() + "…"
        lines.append(f"{l_id} | {nom} | {ops} | {nb} | {desc}")
    lines.append(
        '\n(Appelle suivi_listes_fonds(action="show", id="...") pour le détail des supports d\'une liste.)'
    )
    return "\n".join(lines)


def _execute_contrats_par_fonds(
    args: dict[str, Any],
    *,
    demo_mode: bool,
    anonymize: bool,
) -> dict[str, Any]:
    """Recherche localement tous les contrats détenant un fonds donné (nom sans accents ou ISIN)."""
    t0 = time.monotonic()
    query = str(args.get("query") or "").strip()
    enveloppe = str(args.get("enveloppe") or "").strip()
    limit = max(1, min(500, int(args.get("limit") or 150)))
    cli_preview = f"local:contrats_par_fonds query={json.dumps(query, ensure_ascii=False)}"
    if enveloppe:
        cli_preview += f" enveloppe={json.dumps(enveloppe, ensure_ascii=False)}"
    if demo_mode:
        cli_preview += " --demo"

    q_norm = _normalize_text(query)
    if not q_norm:
        err = {
            "status": "error",
            "command": "contrats_par_fonds",
            "error_type": "invalid_argument",
            "message": "Le paramètre 'query' est requis (nom du fonds ou code ISIN).",
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_contrats_par_fonds",
            "cli_preview": cli_preview,
            "message": err["message"],
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False, separators=(",", ":")),
            "duration_s": round(time.monotonic() - t0, 2),
        }

    try:
        import pandas as pd

        from config import ANONYMIZE_VAULT_FILE
        from data_loader import load_suivi_dataset, normalize_contract_number, to_numeric_amount

        dataset = load_suivi_dataset(demo_mode=demo_mode, include_history=False)
        df_contrats = dataset.get("df_contrats")
        df_alloc = dataset.get("df_allocations")

        if df_alloc is None or df_alloc.empty:
            matches: list[dict[str, Any]] = []
            supports_trouves: list[str] = []
        else:
            # Index des contrats par numéro normalisé
            ctr_index: dict[str, dict[str, str]] = {}
            if df_contrats is not None and not df_contrats.empty:
                norm_ctr_nums = normalize_contract_number(df_contrats["N° de contrat"])
                for idx, row in df_contrats.iterrows():
                    raw_num = str(row.get("N° de contrat") or "").strip()
                    norm_num = str(norm_ctr_nums.loc[idx]).strip()
                    meta = {
                        "contrat_num": raw_num or norm_num,
                        "client_name": str(row.get("Titulaire(s)") or "").strip(),
                        "enveloppe": str(row.get("Enveloppe") or "N/A").strip(),
                        "contrat": str(row.get("Contrat") or "N/A").strip(),
                        "partenaire": str(row.get("Partenaire") or "N/A").strip(),
                    }
                    if norm_num:
                        ctr_index[norm_num] = meta
                    if raw_num:
                        ctr_index[raw_num] = meta

            tokens = q_norm.split()
            env_norm = _normalize_text(enveloppe)

            work = df_alloc.copy()
            encours_col = (
                to_numeric_amount(work["Encours en €"]).fillna(0.0)
                if "Encours en €" in work.columns
                else pd.Series([0.0] * len(work), index=work.index)
            )
            work["_encours_num"] = encours_col
            work["_ctr_norm"] = (
                normalize_contract_number(work["Numéro contrat"])
                if "Numéro contrat" in work.columns
                else ""
            )

            matches = []
            supports_seen: set[str] = set()
            for _, row in work.iterrows():
                encours_val = float(row.get("_encours_num") or 0.0)
                if encours_val <= 0:
                    continue
                support_name = str(row.get("Support") or "").strip()
                isin = str(row.get("Code ISIN") or "").strip().upper()
                haystack = _normalize_text(f"{support_name} {isin}")
                if not all(tok in haystack for tok in tokens):
                    continue

                ctr_norm = str(row.get("_ctr_norm") or "").strip()
                raw_ctr = str(row.get("Numéro contrat") or "").strip()
                meta = ctr_index.get(ctr_norm) or ctr_index.get(raw_ctr) or {}

                row_env = meta.get("enveloppe") or "N/A"
                if env_norm and env_norm not in _normalize_text(row_env):
                    continue

                client_name = meta.get("client_name") or str(row.get("Titulaire(s)") or "").strip()
                if not client_name:
                    nom = str(row.get("Nom") or "").strip()
                    prenom = str(row.get("Prénom") or "").strip()
                    client_name = f"{nom} {prenom}".strip()

                label_support = f"{support_name} ({isin})" if isin else support_name
                if label_support:
                    supports_seen.add(label_support)

                matches.append(
                    {
                        "client_name": client_name,
                        "contrat_num": meta.get("contrat_num") or raw_ctr or ctr_norm,
                        "enveloppe": row_env,
                        "contrat": meta.get("contrat") or "N/A",
                        "partenaire": meta.get("partenaire") or "N/A",
                        "support": support_name,
                        "isin": isin,
                        "encours": round(encours_val, 2),
                    }
                )

            matches.sort(key=lambda r: (-r["encours"], r["client_name"]))
            supports_trouves = sorted(supports_seen)

        unique_contracts = {(m["client_name"], m["contrat_num"]) for m in matches}
        unique_clients = {m["client_name"] for m in matches if m["client_name"]}
        total_encours = round(sum(m["encours"] for m in matches), 2)

        payload: dict[str, Any] = {
            "status": "ok",
            "command": "contrats_par_fonds",
            "demo_mode": bool(demo_mode),
            "data": {
                "query": query,
                "enveloppe": enveloppe or None,
                "nb_lignes": len(matches),
                "nb_contrats": len(unique_contracts),
                "nb_clients": len(unique_clients),
                "encours_total_fonds": total_encours,
                "supports_trouves": supports_trouves,
                "detenteurs": matches,
            },
            "charts": {},
        }

        if anonymize:
            from privacy_utils import AnonymizerVault

            vault = AnonymizerVault(ANONYMIZE_VAULT_FILE, persist=not bool(demo_mode))
            if df_contrats is not None and not df_contrats.empty:
                vault.sync_from_dataframe(df_contrats)
            payload = vault.anonymize_payload(payload)
            payload["anonymized"] = True
        else:
            payload["anonymized"] = False

        detenteurs = (payload.get("data") or {}).get("detenteurs") or []
        shown = detenteurs[:limit]
        has_more = len(detenteurs) > limit
        header = {
            "status": "ok",
            "command": "contrats_par_fonds",
            "query": query,
            "nb_contrats": len(unique_contracts),
            "nb_clients": len(unique_clients),
            "nb_lignes": len(detenteurs),
            "shown": len(shown),
            "has_more": has_more,
            "encours_total_fonds_eur": total_encours,
            "supports_trouves": (payload.get("data") or {}).get("supports_trouves") or [],
        }
        lines = [
            json.dumps(header, ensure_ascii=False, separators=(",", ":")),
        ]
        if shown:
            lines.extend(
                [
                    "",
                    "Client | N° contrat | Enveloppe | Produit | Support | ISIN | Encours €",
                    "--- | --- | --- | --- | --- | --- | ---: ",
                ]
            )
            for m in shown:
                lines.append(
                    f"{m['client_name']} | {m['contrat_num']} | {m['enveloppe']} | {m['contrat']} | "
                    f"{m['support']} | {m['isin']} | {_format_eur_compact(m['encours'])}"
                )
        else:
            lines.append("Aucun contrat ne détient actuellement de position positive sur ce fonds.")

        return {
            "status": "ok",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_contrats_par_fonds",
            "cli_preview": cli_preview,
            "message": "",
            "charts": {},
            "artifacts": [],
            "raw_result": payload,
            "llm_summary": "\n".join(lines),
            "duration_s": round(time.monotonic() - t0, 2),
        }
    except Exception as exc:
        err = {
            "status": "error",
            "command": "contrats_par_fonds",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_contrats_par_fonds",
            "cli_preview": cli_preview,
            "message": str(exc),
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False, separators=(",", ":")),
            "duration_s": round(time.monotonic() - t0, 2),
        }


def compact_for_llm(payload: dict[str, Any], max_chars: int = 9500) -> str:
    """Compacte une réponse JSON de cli_suivi.py pour tenir confortablement dans le contexte d'un 8B/9B."""
    for max_list in (25, 15, 8, 5):
        compacted = _compact_node(payload, max_list=max_list)
        text = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= max_chars:
            return text

    # Fallback agressif en conservant le squelette essentiel
    minimal = {
        "status": payload.get("status"),
        "command": payload.get("command"),
        "error_type": payload.get("error_type"),
        "message": payload.get("message"),
        "candidates": payload.get("candidates"),
        "charts": list((payload.get("charts") or {}).keys()) if isinstance(payload.get("charts"), dict) else [],
        "artifacts": payload.get("artifacts", []),
        "data_excerpt": json.dumps(
            _compact_node(payload.get("data"), max_list=5),
            ensure_ascii=False,
            separators=(",", ":"),
        )[: max_chars - 600],
        "_truncated": True,
    }
    text = json.dumps(minimal, ensure_ascii=False, separators=(",", ":"))
    if len(text) > max_chars:
        return text[: max_chars - 20] + "\n... [tronqué]\n}"
    return text


def _execute_analyse_360(
    args: dict[str, Any],
    *,
    demo_mode: bool,
    anonymize: bool,
) -> dict[str, Any]:
    """Assemble localement un dossier 360° (évolution, allocation, SRI, listes types éligibles)."""
    t0 = time.monotonic()
    client = str(args.get("client") or "").strip() or None
    contrat = str(args.get("contrat") or "").strip() or None
    include_lists = bool(args.get("include_model_lists", True))
    cli_preview = "local:analyse_360"
    if client:
        cli_preview += f" client={json.dumps(client, ensure_ascii=False)}"
    if contrat:
        cli_preview += f" contrat={json.dumps(contrat, ensure_ascii=False)}"
    if demo_mode:
        cli_preview += " --demo"
    if anonymize:
        cli_preview += " --anonymize"

    try:
        from contract_ai_advisor import build_contract_360_dossier

        res = build_contract_360_dossier(
            client=client,
            contrat=contrat,
            demo_mode=demo_mode,
            anonymize=anonymize,
            include_model_lists=include_lists,
        )
        payload: dict[str, Any] = {
            "status": "ok",
            "command": "analyse_360",
            "demo_mode": bool(demo_mode),
            "anonymized": bool(res.get("anonymized")),
            "data": res.get("dossier") or {},
            "charts": {},
        }
        return {
            "status": "ok",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_analyse_360",
            "cli_preview": cli_preview,
            "message": "",
            "charts": {},
            "artifacts": [],
            "raw_result": payload,
            "llm_summary": compact_for_llm(payload, max_chars=9500),
            "duration_s": round(time.monotonic() - t0, 2),
        }
    except Exception as exc:
        err = {
            "status": "error",
            "command": "analyse_360",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_analyse_360",
            "cli_preview": cli_preview,
            "message": str(exc),
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False, separators=(",", ":")),
            "duration_s": round(time.monotonic() - t0, 2),
        }


def _execute_list_fund_documents(args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    liste_type = str(args.get("liste_type") or "").strip() or None
    isin = str(args.get("isin") or "").strip() or None
    doc_type = str(args.get("doc_type") or "").strip() or None
    latest_only = bool(args.get("latest_only", False))
    cli_preview = f"local:list_fund_documents liste={liste_type or 'all'} isin={isin or 'all'} type={doc_type or 'all'}"

    try:
        from fonds_documents_utils import DOC_TYPES, load_documents_index, query_archived_documents

        idx_meta = load_documents_index()
        docs = query_archived_documents(
            liste_type=liste_type,
            isin=isin,
            doc_type=doc_type,
            latest_only=latest_only,
        )
        rows = [
            {
                "doc_id": d.get("doc_id"),
                "isin": d.get("isin"),
                "fund_name": d.get("fund_name"),
                "doc_type": d.get("doc_type"),
                "doc_type_label": DOC_TYPES.get(str(d.get("doc_type") or ""), str(d.get("doc_type") or "")),
                "doc_date": d.get("doc_date"),
                "downloaded_at": d.get("downloaded_at"),
                "source": d.get("source"),
                "pages": d.get("pages"),
                "text_chars": d.get("text_chars"),
                "listes": d.get("listes") or [],
            }
            for d in docs
            if d.get("exists_on_disk", True)
        ]
        payload = {
            "status": "ok",
            "command": "list_fund_documents",
            "last_sync_at": idx_meta.get("last_sync_at"),
            "count": len(rows),
            "documents": rows,
        }
        return {
            "status": "ok",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_list_fund_documents",
            "cli_preview": cli_preview,
            "message": "",
            "charts": {},
            "artifacts": [],
            "raw_result": payload,
            "llm_summary": compact_for_llm(payload, max_chars=9500),
            "duration_s": round(time.monotonic() - t0, 2),
        }
    except Exception as exc:
        err = {
            "status": "error",
            "command": "list_fund_documents",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_list_fund_documents",
            "cli_preview": cli_preview,
            "message": str(exc),
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False, separators=(",", ":")),
            "duration_s": round(time.monotonic() - t0, 2),
        }


def _execute_read_fund_document(args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    doc_id = str(args.get("doc_id") or "").strip() or None
    isin = str(args.get("isin") or "").strip() or None
    doc_type = str(args.get("doc_type") or "reporting").strip().lower() or "reporting"
    version_index = int(args.get("version_index") or 0)
    page_start = int(args.get("page_start") or 1)
    page_end_raw = args.get("page_end")
    page_end = int(page_end_raw) if page_end_raw is not None and str(page_end_raw).strip() != "" else None
    max_chars = min(max(1000, int(args.get("max_chars") or 14000)), 24000)
    cli_preview = f"local:read_fund_document doc_id={doc_id or '-'} isin={isin or '-'} type={doc_type} v={version_index} p={page_start}-{page_end or 'end'}"

    try:
        from fonds_documents_utils import read_archived_document_text

        doc_data = read_archived_document_text(
            doc_id=doc_id,
            isin=isin,
            doc_type=doc_type,
            version_index=version_index,
            page_start=page_start,
            page_end=page_end,
            max_chars=max_chars,
        )
        payload = {
            "status": "ok",
            "command": "read_fund_document",
            "data": doc_data,
        }
        return {
            "status": "ok",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_read_fund_document",
            "cli_preview": cli_preview,
            "message": "",
            "charts": {},
            "artifacts": [],
            "raw_result": payload,
            "llm_summary": json.dumps(payload, ensure_ascii=False)[: min(max_chars + 1500, 26000)],
            "duration_s": round(time.monotonic() - t0, 2),
        }
    except Exception as exc:
        err = {
            "status": "error",
            "command": "read_fund_document",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_read_fund_document",
            "cli_preview": cli_preview,
            "message": str(exc),
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False, separators=(",", ":")),
            "duration_s": round(time.monotonic() - t0, 2),
        }


def _format_quant_dossier_for_llm(payload: dict[str, Any], max_chars: int = 20000) -> str:
    """Compacte progressivement un dossier quantitatif en garantissant un JSON toujours valide."""
    import copy as _copy

    def _dumps(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    text = _dumps(payload)
    if len(text) <= max_chars:
        return text

    p = _copy.deepcopy(payload)
    d = p.get("data")
    if not isinstance(d, dict):
        return compact_for_llm(payload, max_chars=max_chars)

    # Étape 1 : alléger les redondances sans perdre de métrique clé (conserver optimiz_sri & expositions clés)
    exp = d.get("exposures")
    if isinstance(exp, dict):
        exp.pop("per_fund_summary", None)
        if isinstance(exp.get("top_holdings"), list):
            exp["top_holdings"] = exp["top_holdings"][:8]
        dims = exp.get("dimensions")
        if isinstance(dims, dict):
            compact_dims = {}
            for dk, dv in dims.items():
                if not isinstance(dv, dict):
                    continue
                wc = dv.get("weights_covered_pct") or {}
                top_wc = dict(list(wc.items())[:8])
                compact_dims[dk] = {"cov_pct": dv.get("covered_weight_pct"), "top": top_wc}
            exp["dimensions"] = compact_dims
    docs_inv = d.get("docs_inventory")
    if isinstance(docs_inv, dict):
        d["docs_inventory"] = {
            isin: {
                dt: f"{info.get('doc_date')} ({info.get('versions')}v)"
                for dt, info in (v.get("latest_by_type") or {}).items()
            }
            for isin, v in docs_inv.items()
            if isinstance(v, dict) and v.get("latest_by_type")
        }
    for f in d.get("per_fund_vl") or []:
        if isinstance(f, dict):
            f.pop("listes", None)
            vl_s = f.get("vl_monthly_base100")
            if isinstance(vl_s, dict) and len(vl_s) > 12:
                f["vl_monthly_base100"] = dict(list(vl_s.items())[-12:])
    text = _dumps(p)
    if len(text) <= max_chars:
        return text

    # Étape 2 : raccourcir les séries mensuelles individuelles et la matrice d'éligibilité verbeuse
    for f in d.get("per_fund_vl") or []:
        if isinstance(f, dict):
            vl_s = f.get("vl_monthly_base100")
            if isinstance(vl_s, dict) and len(vl_s) > 6:
                f["vl_monthly_base100"] = dict(list(vl_s.items())[-6:])
    bt = d.get("backtest")
    if isinstance(bt, dict):
        p_vl = bt.get("portfolio_monthly_base100")
        if isinstance(p_vl, dict) and len(p_vl) > 12:
            bt["portfolio_monthly_base100"] = dict(list(p_vl.items())[-12:])
        if isinstance(bt.get("aligned_funds_metrics"), list) and len(bt["aligned_funds_metrics"]) > 10:
            bt["aligned_funds_metrics"] = bt["aligned_funds_metrics"][:10]
    corr = d.get("correlations")
    if isinstance(corr, dict):
        if isinstance(corr.get("top_correlated_pairs"), list):
            corr["top_correlated_pairs"] = corr["top_correlated_pairs"][:6]
        if isinstance(corr.get("lowest_correlated_pairs"), list):
            corr["lowest_correlated_pairs"] = corr["lowest_correlated_pairs"][:4]
    elig = d.get("eligibility_by_isin")
    if isinstance(elig, dict):
        d["eligibility_by_isin"] = {
            isin: {
                "nb_ouverts": len(v.get("ouverts") or []),
                "fermes": v.get("fermes") or [],
                "indisponibles": v.get("indisponibles") or [],
            }
            for isin, v in elig.items()
            if isinstance(v, dict)
        }
    text = _dumps(p)
    if len(text) <= max_chars:
        return text

    # Étape 3 : supprimer les séries mensuelles individuelles (les perf 1M/3M/6M/YTD/1A/3A/5A restent intactes)
    for f in d.get("per_fund_vl") or []:
        if isinstance(f, dict):
            f.pop("vl_monthly_base100", None)
    if isinstance(bt, dict):
        cal = bt.get("calendar_returns")
        if isinstance(cal, dict) and "Portefeuille" in cal:
            bt["calendar_returns"] = {"Portefeuille": cal["Portefeuille"]}
    fr = d.get("efficient_frontier")
    if isinstance(fr, dict):
        for k in ("same_vol_efficient_portfolio", "max_return_portfolio"):
            if isinstance(fr.get(k), dict):
                fr[k].pop("weights", None)
    d["_compacted"] = True
    text = _dumps(p)
    if len(text) <= max_chars:
        return text

    # Étape 4 : dernier filet toujours 100 % JSON valide
    if isinstance(bt, dict):
        bt.pop("aligned_funds_metrics", None)
        bt.pop("portfolio_monthly_base100", None)
    if isinstance(corr, dict):
        corr.pop("intergroup_corr", None)
        corr.pop("intragroup_summary", None)
    return _dumps(p)


def _execute_analyse_liste_fonds(
    args: dict[str, Any],
    *,
    conversation_id: str = "default",
) -> dict[str, Any]:
    t0 = time.monotonic()
    raw_listes: list[str] = []
    if args.get("liste_type"):
        raw_listes.append(str(args["liste_type"]).strip())
    if args.get("liste_types"):
        lt = args["liste_types"]
        if isinstance(lt, list):
            raw_listes.extend(str(x).strip() for x in lt if str(x).strip())
        else:
            raw_listes.append(str(lt).strip())
    raw_listes = [x for x in raw_listes if x]

    raw_isins = args.get("isins")
    isins_arg: list[str] | str | None = None
    if isinstance(raw_isins, list):
        isins_arg = [str(x).strip() for x in raw_isins if str(x).strip()]
    elif isinstance(raw_isins, str) and raw_isins.strip():
        isins_arg = raw_isins.strip()

    raw_alloc = args.get("alloc")
    alloc_arg: list[str] | str | None = None
    if isinstance(raw_alloc, list):
        alloc_arg = [str(x).strip() for x in raw_alloc if str(x).strip()]
    elif isinstance(raw_alloc, str) and raw_alloc.strip():
        alloc_arg = raw_alloc.strip()
    scenario_label = str(args.get("scenario_label") or "").strip()

    horizon = str(args.get("horizon") or "3 ans").strip()
    frequency = str(args.get("frequency") or "daily_bdays").strip()
    rebalance = str(args.get("rebalance") or "monthly").strip()
    rf_annual = float(args.get("rf_annual_pct") or 0.0) / 100.0
    max_weight_raw = args.get("max_weight_pct")
    max_weight = min(max(float(max_weight_raw if max_weight_raw is not None else 100.0) / 100.0, 0.10), 1.0)

    include_vl_series = True if args.get("include_vl_series") is None else bool(args.get("include_vl_series"))
    include_correlations = True if args.get("include_correlations") is None else bool(args.get("include_correlations"))
    include_marginal = True if args.get("include_marginal") is None else bool(args.get("include_marginal"))
    include_frontier = True if args.get("include_frontier") is None else bool(args.get("include_frontier"))
    include_eligibility = True if args.get("include_eligibility") is None else bool(args.get("include_eligibility"))
    include_sri = True if args.get("include_sri") is None else bool(args.get("include_sri"))
    include_exposures = True if args.get("include_exposures") is None else bool(args.get("include_exposures"))
    generate_charts = True if args.get("generate_charts") is None else bool(args.get("generate_charts"))

    cli_preview = (
        f"local:analyse_liste_fonds listes={','.join(raw_listes) or '-'} "
        f"isins={len(isins_arg) if isinstance(isins_arg, list) else (1 if isins_arg else 0)} "
        f"alloc={len(alloc_arg) if isinstance(alloc_arg, list) else (1 if alloc_arg else 0)} "
        f"horizon={horizon} rebal={rebalance}"
    )
    if scenario_label:
        cli_preview += f" label={json.dumps(scenario_label, ensure_ascii=False)}"
    if generate_charts:
        cli_preview += " --charts"

    try:
        from analyse_liste_fonds_utils import build_quant_analysis_dossier_for_llm

        res = build_quant_analysis_dossier_for_llm(
            liste_types=raw_listes or None,
            isins=isins_arg,
            alloc=alloc_arg,
            scenario_label=scenario_label,
            horizon=horizon,
            frequency=frequency,
            rebalance=rebalance,
            rf_annual=rf_annual,
            max_weight=max_weight,
            include_vl_series=include_vl_series,
            include_correlations=include_correlations,
            include_marginal=include_marginal,
            include_frontier=include_frontier,
            include_eligibility=include_eligibility,
            include_docs_inventory=True,
            include_sri=include_sri,
            include_exposures=include_exposures,
            return_raw_objects=generate_charts,
        )
        charts: dict[str, str] = {}
        if generate_charts:
            from analyse_liste_fonds_charts import export_analysis_charts_png

            dossier, raw_bundle = res
            safe_conv = re.sub(r"[^a-zA-Z0-9_-]", "_", str(conversation_id or "default"))[:48]
            charts_dir = ensure_local_state_dir(
                ASSISTANT_CHARTS_ROOT / safe_conv / f"analyse_liste_{uuid.uuid4().hex[:8]}"
            )
            charts = export_analysis_charts_png(dossier, raw_bundle, charts_dir)
            if charts:
                dossier["charts_generated"] = list(charts.keys())
        else:
            dossier = res

        payload = {
            "status": "ok",
            "command": "analyse_liste_fonds",
            "data": dossier,
        }
        return {
            "status": "ok",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_analyse_liste_fonds",
            "cli_preview": cli_preview,
            "message": "",
            "charts": charts,
            "artifacts": [],
            "raw_result": payload,
            "llm_summary": _format_quant_dossier_for_llm(payload, max_chars=20000),
            "duration_s": round(time.monotonic() - t0, 2),
        }
    except Exception as exc:
        err = {
            "status": "error",
            "command": "analyse_liste_fonds",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": "suivi_analyse_liste_fonds",
            "cli_preview": cli_preview,
            "message": str(exc),
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False, separators=(",", ":")),
            "duration_s": round(time.monotonic() - t0, 2),
        }


def execute_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    demo_mode: bool = False,
    anonymize: bool = False,
    allow_write: bool = False,
    conversation_id: str = "default",
    timeout: int = 180,
    artifact_resolver: Callable[[str], Path | None] | None = None,
) -> dict[str, Any]:
    """Exécute un outil `suivi_*` via `cli_suivi.py` avec garde-fous d'écriture et extraction des artefacts."""
    args = dict(arguments or {})
    args.pop("confirmation_token", None)

    if tool_name not in TOOL_SPECS_BY_NAME:
        err = {
            "status": "error",
            "tool_name": tool_name,
            "error_type": "unknown_tool",
            "message": f"Outil inconnu : {tool_name}",
        }
        return {
            **err,
            "requires_confirmation": False,
            "otp_required": False,
            "cli_preview": "",
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False),
            "duration_s": 0.0,
        }

    spec = TOOL_SPECS_BY_NAME[tool_name]
    subcommand = spec["subcommand"]

    if subcommand == "__local_contrats_par_fonds__":
        return _execute_contrats_par_fonds(args, demo_mode=demo_mode, anonymize=anonymize)
    if subcommand == "__local_analyse_360__":
        return _execute_analyse_360(args, demo_mode=demo_mode, anonymize=anonymize)
    if subcommand == "__local_list_fund_documents__":
        return _execute_list_fund_documents(args)
    if subcommand == "__local_read_fund_document__":
        return _execute_read_fund_document(args)
    if subcommand == "__local_analyse_liste_fonds__":
        return _execute_analyse_liste_fonds(args, conversation_id=conversation_id)

    # Graphiques générés uniquement sur demande explicite (évite latence Plotly/Kaleido sur M1 16 Go)
    generate_charts = bool(args.get("generate_charts", False))
    charts_dir: Path | None = None
    if generate_charts and subcommand in CHART_CAPABLE_SUBCOMMANDS:
        safe_conv = re.sub(r"[^a-zA-Z0-9_-]", "_", str(conversation_id or "default"))[:48]
        charts_dir = ensure_local_state_dir(
            ASSISTANT_CHARTS_ROOT / safe_conv / f"{subcommand}_{uuid.uuid4().hex[:8]}"
        )

    cmd = build_cli_command(
        tool_name,
        args,
        demo_mode=demo_mode,
        anonymize=anonymize,
        charts_dir=charts_dir,
    )
    cli_preview = format_cli_preview(cmd)

    # Verrou d'écriture codé en dur : aucune exécution réelle sans allow_write=True
    write_flag, write_reason = is_write_action(tool_name, args)
    if write_flag and not allow_write:
        confirm_payload = {
            "status": "confirmation_required",
            "command": subcommand,
            "tool_name": tool_name,
            "reason": write_reason,
            "cli_preview": cli_preview,
            "message": (
                f"Confirmation humaine requise avant exécution ({write_reason}). "
                "Présente le récapitulatif exact à l'utilisateur et attends son clic/validation."
            ),
        }
        return {
            "status": "confirmation_required",
            "requires_confirmation": True,
            "otp_required": False,
            "tool_name": tool_name,
            "arguments": sanitize_args_for_storage(args),
            "raw_arguments_for_confirm": args,
            "reason": write_reason,
            "cli_preview": cli_preview,
            "message": confirm_payload["message"],
            "charts": {},
            "artifacts": [],
            "raw_result": confirm_payload,
            "llm_summary": json.dumps(confirm_payload, ensure_ascii=False, indent=2),
            "duration_s": 0.0,
        }

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired:
        duration_s = round(time.monotonic() - t0, 2)
        err = {
            "status": "error",
            "command": subcommand,
            "error_type": "timeout",
            "message": f"Délai d'exécution dépassé ({timeout}s).",
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": tool_name,
            "cli_preview": cli_preview,
            "message": err["message"],
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False),
            "duration_s": duration_s,
        }

    duration_s = round(time.monotonic() - t0, 2)
    payload = _parse_cli_json(proc.stdout)
    if payload is None:
        stderr_snippet = (proc.stderr or proc.stdout or "").strip()[-800:]
        err = {
            "status": "error",
            "command": subcommand,
            "error_type": "invalid_json_output",
            "returncode": proc.returncode,
            "message": stderr_snippet or "La commande CLI n'a retourné aucun JSON exploitable.",
        }
        return {
            "status": "error",
            "requires_confirmation": False,
            "otp_required": False,
            "tool_name": tool_name,
            "cli_preview": cli_preview,
            "message": err["message"],
            "charts": {},
            "artifacts": [],
            "raw_result": err,
            "llm_summary": json.dumps(err, ensure_ascii=False),
            "duration_s": duration_s,
        }

    charts = _extract_existing_charts(payload, path_resolver=artifact_resolver)
    artifacts = _extract_artifacts(
        payload.get("data", {}),
        charts_set=set(charts.values()),
        path_resolver=artifact_resolver,
    )
    # Sécurité RGPD : en mode anonymisé, ne jamais injecter les vrais chemins locaux dans `payload`
    # afin qu'ils ne puissent pas fuiter dans `llm_summary` vers un LLM cloud.
    if artifacts and not anonymize:
        payload = {**payload, "artifacts": artifacts}

    status = str(payload.get("status") or ("ok" if proc.returncode == 0 else "error"))
    otp_required = bool(
        payload.get("error_type") == "apicil_otp_required" or status == "otp_required"
    )
    if subcommand == "clients" and status == "ok":
        llm_summary = _format_clients_for_llm(
            payload,
            offset=int(args.get("offset") or 0),
            limit=int(args.get("limit") or 150),
        )
    elif subcommand == "listes-fonds" and status == "ok":
        llm_summary = _format_listes_fonds_for_llm(
            payload,
            action=str(args.get("action") or "list"),
        )
    else:
        llm_summary = compact_for_llm(payload, max_chars=9500)

    return {
        "status": status,
        "requires_confirmation": False,
        "otp_required": otp_required,
        "tool_name": tool_name,
        "cli_preview": cli_preview,
        "message": str(payload.get("message") or ""),
        "charts": charts,
        "artifacts": artifacts,
        "raw_result": payload,
        "llm_summary": llm_summary,
        "duration_s": duration_s,
    }
