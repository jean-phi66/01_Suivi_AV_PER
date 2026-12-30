"""Pseudonymisation locale réversible pour la CLI Suivi AV/PER (RGPD / confidentialité CGP)."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

import pandas as pd

from config import ANONYMIZE_VAULT_FILE, PRIVACY_CONFIG_FILE
from data_loader import normalize_contract_number

_DEFAULT_PRIVACY_CONFIG: dict[str, Any] = {
    "anonymize_cli_by_default": False,
}

_STOPWORD_TOKENS: frozenset[str] = frozenset(
    {
        "suravenir",
        "apicil",
        "carmignac",
        "tikehau",
        "eurazeo",
        "keren",
        "clartan",
        "nextstage",
        "blackrock",
        "fidelity",
        "comgest",
        "amundi",
        "lazard",
        "sunny",
        "arkea",
        "arkéa",
        "silver",
        "viagenerations",
        "viagénérations",
        "elevation",
        "miriad",
        "apeo",
        "apax",
        "exceltis",
        "rendement",
        "credit",
        "crédit",
        "avenir",
        "retraite",
        "patrimoine",
        "epargne",
        "épargne",
        "contrat",
        "contrats",
        "assurance",
        "monde",
        "europe",
        "france",
        "global",
        "value",
        "equity",
        "court",
        "terme",
        "gestion",
        "cristalliance",
        "pertinence",
        "evoluper",
        "evoluvie",
        "proxeema",
        "quantalys",
        "optimiz",
        "portfolio",
        "bilan",
        "annexe",
        "fiche",
        "conseil",
        "versement",
        "versements",
        "arbitrage",
        "arbitrages",
        "rapport",
        "rapports",
        "document",
        "documents",
        "dossier",
        "dossiers",
        "suivi",
        "prospects",
        "clients",
        "client",
        "outils",
        "simulateurs",
        "exports",
        "defaults",
        "scratch",
        "brain",
        "euros",
        "euro",
        "fonds",
        "obligataire",
        "obligations",
        "actions",
        "action",
        "immobilier",
        "structuré",
        "structure",
        "structurés",
        "structures",
        "private",
        "capital",
        "risque",
        "monétaire",
        "monetaire",
        "allocation",
        "flexible",
        "opportunites",
        "opportunités",
        "target",
        "high",
        "yield",
        "smallcap",
        "small",
        "croissance",
        "international",
        "fund",
        "world",
        "european",
        "strategic",
        "sectors",
        "decrement",
        "points",
        "index",
        "dynamic",
        "income",
        "positive",
        "impact",
        "rempart",
        "sofidy",
        "convictions",
        "immobilieres",
        "immobilières",
        "capimmo",
        "swisslife",
        "dynapierre",
        "sycomore",
        "mandarine",
        "unique",
        "echiquier",
        "arty",
        "schelcher",
        "short",
        "term",
        "opcimmo",
        "janvier",
        "fevrier",
        "février",
        "mars",
        "avril",
        "juin",
        "juillet",
        "aout",
        "août",
        "septembre",
        "octobre",
        "novembre",
        "decembre",
        "décembre",
    }
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_IBAN_RE = re.compile(
    r"\b(?:FR\d{2}(?:[\s-]?[A-Z0-9*X]{2,4}){3,8}|[A-Z]{2}\d{2}(?:[\s-]?[A-Z0-9]{4}){2,7}(?:[\s-]?[A-Z0-9]{1,4})?)\b"
)
_PHONE_RE = re.compile(r"(?<![A-Za-z0-9])(?:\+33[\s.-]?[1-9]|0[1-9])(?:[\s.-]?\d{2}){4}(?![A-Za-z0-9])")
_URL_PERSON_ID_RE = re.compile(r"(rp_personId(?:=|%3D))(?:[^&\"'\s%]|%(?!26))+", re.IGNORECASE)
_URL_CONTRACT_REF_RE = re.compile(r"(rp_contractReference(?:=|%3D))(?:[^&\"'\s%]|%(?!26))+", re.IGNORECASE)
_LONG_PERSON_ID_RE = re.compile(r"(?<![A-Za-z0-9])0{5,}\d{4,}(?![A-Za-z0-9])")

_CLIENT_TOKEN_RE = re.compile(r"^CLIENT_(\d+)$", re.IGNORECASE)
_CONTRACT_TOKEN_RE = re.compile(r"\bCTR_(\d+)\b", re.IGNORECASE)

_SENSITIVE_KEY_EMAIL = frozenset({"email", "mail", "email_titulaire", "email_titulaire(s)"})
_SENSITIVE_KEY_CONTACT = frozenset({"contact"})
_SENSITIVE_KEY_IBAN = frozenset({"iban", "iban_masked", "numerobban"})
_SENSITIVE_KEY_RUM = frozenset({"rum", "identifiantreferenceuniquemandat"})
_SENSITIVE_KEY_PHONE = frozenset(
    {
        "telephone",
        "telephonefixe",
        "telephoneportable",
        "telephoneprofessionnel",
        "mobile",
        "fax",
        "tel",
    }
)
_SENSITIVE_KEY_ADDRESS = frozenset({"lignesadresse", "adresse"})
_SENSITIVE_KEY_PERSON_ID = frozenset({"external_person_id", "identifiantpersonneexterne"})
_SENSITIVE_KEY_CALLBACK_URL = frozenset({"urlretoursignatureelectronique"})
_CLIENT_NAME_KEYS = frozenset({"client_name", "titulaire", "titulaire(s)", "cotitulaire"})
_CONTRACT_REF_KEYS = frozenset({"contrat_num", "full_contract_ref", "contract_reference", "numerocontrat"})


def _nfc(value: Any) -> str:
    return unicodedata.normalize("NFC", str(value or "").strip())


def _nfd(value: Any) -> str:
    return unicodedata.normalize("NFD", str(value or "").strip())


def _ascii_compact(value: str) -> str:
    """Supprime accents et caractères non alphanumériques (aligné sur _file_safe_name)."""
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    ascii_txt = normalized.encode("ascii", "ignore").decode("ascii").lower()
    return "".join(ch for ch in ascii_txt if ch.isalnum())


def _normalize_whitespace(value: str) -> str:
    return " ".join(value.split())


def load_privacy_config(path: Path = PRIVACY_CONFIG_FILE) -> dict[str, Any]:
    """Charge la configuration de confidentialité CLI."""
    target = Path(path)
    cfg = dict(_DEFAULT_PRIVACY_CONFIG)
    if not target.is_file():
        return cfg
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return cfg
    if isinstance(raw, dict):
        cfg.update(raw)
    cfg["anonymize_cli_by_default"] = bool(cfg.get("anonymize_cli_by_default", False))
    return cfg


def save_privacy_config(cfg: dict[str, Any], path: Path = PRIVACY_CONFIG_FILE) -> dict[str, Any]:
    """Enregistre la configuration de confidentialité CLI."""
    clean = dict(_DEFAULT_PRIVACY_CONFIG)
    clean.update(cfg or {})
    clean["anonymize_cli_by_default"] = bool(clean.get("anonymize_cli_by_default", False))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return clean


def is_anonymize_enabled(
    cli_flag: bool | None = None,
    config_path: Path = PRIVACY_CONFIG_FILE,
) -> bool:
    """Détermine si la pseudonymisation CLI est active (flag CLI > env > config)."""
    if cli_flag is not None:
        return bool(cli_flag)

    env_val = os.getenv("SUIVI_ANONYMIZE", "").strip().lower()
    if env_val in ("1", "true", "yes", "on"):
        return True
    if env_val in ("0", "false", "no", "off"):
        return False

    return bool(load_privacy_config(config_path).get("anonymize_cli_by_default", False))


class AnonymizerVault:
    """Coffre local réversible associant noms/contrats réels et pseudonymes stables."""

    def __init__(self, vault_path: Path = ANONYMIZE_VAULT_FILE, persist: bool = True) -> None:
        self.vault_path = Path(vault_path)
        self.persist = bool(persist)
        self.version = 1
        self.next_client_num = 1
        self.next_contract_num = 1
        self.clients: dict[str, str] = {}
        self.contracts: dict[str, str] = {}
        self.emails: set[str] = set()
        self.extra_names: set[str] = set()
        self._compiled_text_rules: list[tuple[re.Pattern[str], str]] = []
        self._rules_dirty = True

        if self.persist:
            self._load()

    def _load(self) -> None:
        if not self.vault_path.is_file():
            return
        try:
            raw = json.loads(self.vault_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return

        self.version = int(raw.get("version", 1) or 1)
        self.next_client_num = max(1, int(raw.get("next_client_num", 1) or 1))
        self.next_contract_num = max(1, int(raw.get("next_contract_num", 1) or 1))

        raw_clients = raw.get("clients")
        if isinstance(raw_clients, dict):
            self.clients = {
                _normalize_whitespace(_nfc(k)): str(v).strip().upper()
                for k, v in raw_clients.items()
                if str(k).strip() and str(v).strip()
            }
        raw_contracts = raw.get("contracts")
        if isinstance(raw_contracts, dict):
            self.contracts = {
                _nfc(k): str(v).strip().upper()
                for k, v in raw_contracts.items()
                if str(k).strip() and str(v).strip()
            }

        # S'assurer que les compteurs ne collisionnent jamais avec les entrées existantes
        for code in self.clients.values():
            m = _CLIENT_TOKEN_RE.match(code)
            if m:
                self.next_client_num = max(self.next_client_num, int(m.group(1)) + 1)
        for code in self.contracts.values():
            m = _CONTRACT_TOKEN_RE.search(code)
            if m:
                self.next_contract_num = max(self.next_contract_num, int(m.group(1)) + 1)
        self._rules_dirty = True

    def _save(self) -> None:
        if not self.persist:
            return
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.version,
            "next_client_num": self.next_client_num,
            "next_contract_num": self.next_contract_num,
            "clients": dict(sorted(self.clients.items(), key=lambda kv: kv[1])),
            "contracts": dict(sorted(self.contracts.items(), key=lambda kv: (kv[1], kv[0]))),
        }
        self.vault_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(self.vault_path, 0o600)
        except OSError:
            pass

    @property
    def clients_count(self) -> int:
        return len(set(self.clients.values()))

    @property
    def contracts_count(self) -> int:
        return len(set(self.contracts.values()))

    def _get_or_create_client_code(self, real_name: str) -> tuple[str, bool]:
        key = _normalize_whitespace(_nfc(real_name))
        if not key:
            return "", False
        if key in self.clients:
            return self.clients[key], False
        # Recherche insensible à la casse pour éviter les doublons
        key_cf = key.casefold()
        for existing_k, code in self.clients.items():
            if existing_k.casefold() == key_cf:
                return code, False
        code = f"CLIENT_{self.next_client_num:03d}"
        self.next_client_num += 1
        self.clients[key] = code
        self._rules_dirty = True
        return code, True

    def _get_or_create_contract_code(self, raw_num: str, norm_num: str = "") -> tuple[str, bool]:
        r_key = _nfc(raw_num)
        n_key = _nfc(norm_num) if norm_num else ""
        candidates = [k for k in (r_key, n_key) if k]
        if not candidates:
            return "", False

        existing_code = None
        for k in candidates:
            if k in self.contracts:
                existing_code = self.contracts[k]
                break
        changed = False
        if existing_code is None:
            existing_code = f"CTR_{self.next_contract_num:03d}"
            self.next_contract_num += 1
            changed = True
        for k in candidates:
            if k not in self.contracts:
                self.contracts[k] = existing_code
                changed = True
        if changed:
            self._rules_dirty = True
        return existing_code, changed

    def sync_from_dataframe(self, df_contrats: pd.DataFrame) -> dict[str, int]:
        """Synchronise le coffre depuis un DataFrame contrats (ordre déterministe)."""
        if df_contrats is None or df_contrats.empty:
            return {"added_clients": 0, "added_contracts": 0}

        added_clients = 0
        added_contracts = 0
        dirty = False

        # 1. Clients (tri alphabétique stable)
        if "Titulaire(s)" in df_contrats.columns:
            unique_clients = sorted(
                {
                    _normalize_whitespace(_nfc(v))
                    for v in df_contrats["Titulaire(s)"].dropna().tolist()
                    if _nfc(v)
                },
                key=lambda s: s.casefold(),
            )
            for name in unique_clients:
                _, created = self._get_or_create_client_code(name)
                if created:
                    added_clients += 1
                    dirty = True

        # 2. Contrats (brut + normalisé + Identifiant du contrat mappés vers le même CTR_NNN)
        if "N° de contrat" in df_contrats.columns:
            has_id_col = "Identifiant du contrat" in df_contrats.columns
            row_items: list[tuple[str, str]] = []
            for _, row in df_contrats.iterrows():
                rv = _nfc(row.get("N° de contrat", ""))
                idv = _nfc(row.get("Identifiant du contrat", "")) if has_id_col else ""
                if rv:
                    row_items.append((rv, idv))
            row_items.sort(key=lambda t: t[0])
            for raw_val, id_val in row_items:
                try:
                    norm_val = _nfc(normalize_contract_number(pd.Series([raw_val])).iloc[0])
                except Exception:
                    norm_val = raw_val
                code, created = self._get_or_create_contract_code(
                    raw_val, norm_val if len(norm_val) >= 6 else ""
                )
                if created:
                    added_contracts += 1
                    dirty = True
                if id_val and len(id_val) >= 6 and id_val not in self.contracts:
                    self.contracts[id_val] = code
                    self._rules_dirty = True
                    dirty = True

        # 3. Emails (en mémoire uniquement, jamais stockés en clair dans le coffre)
        for email_col in ("Email titulaire(s)", "Email"):
            if email_col in df_contrats.columns:
                for val in df_contrats[email_col].dropna().tolist():
                    for match in _EMAIL_RE.findall(str(val)):
                        self.emails.add(match.strip())

        if dirty:
            self._save()
        return {"added_clients": added_clients, "added_contracts": added_contracts}

    def sync_from_exports(self, demo: bool = False) -> dict[str, int]:
        """Charge le dernier export Proxeema (ou démo) et met à jour le coffre."""
        from data_loader import load_suivi_dataset

        dataset = load_suivi_dataset(demo_mode=demo, include_history=False)
        df_c = dataset.get("df_contrats_raw")
        if df_c is None or df_c.empty:
            df_c = dataset.get("df_contrats", pd.DataFrame())
        return self.sync_from_dataframe(df_c)

    def _reverse_clients(self) -> dict[str, str]:
        rev: dict[str, str] = {}
        for real, code in self.clients.items():
            rev.setdefault(code.upper(), real)
        return rev

    def _reverse_contracts(self) -> dict[str, str]:
        """Retourne CTR_NNN -> meilleur numéro de contrat (préfère le numéro purement numérique/le plus long)."""
        grouped: dict[str, list[str]] = {}
        for real, code in self.contracts.items():
            grouped.setdefault(code.upper(), []).append(real)
        rev: dict[str, str] = {}
        for code, vals in grouped.items():
            # Préférer un numéro normalisé purement numérique, sinon le plus long
            numeric_vals = [v for v in vals if v.isdigit()]
            if numeric_vals:
                rev[code] = max(numeric_vals, key=len)
            else:
                rev[code] = max(vals, key=len)
        return rev

    def resolve_client_input(self, value: str | None) -> str | None:
        """Résout un code CLIENT_NNN vers le nom réel ; laisse tout autre texte intact."""
        if not value:
            return value
        stripped = str(value).strip()
        m = _CLIENT_TOKEN_RE.match(stripped)
        if not m:
            return value
        code = f"CLIENT_{int(m.group(1)):03d}"
        rev = self._reverse_clients()
        if code not in rev:
            # Tolérer un padding différent si présent tel quel
            alt = stripped.upper()
            if alt in rev:
                return rev[alt]
            raise ValueError(f"Code client anonyme inconnu : '{stripped}'. Lancez `cli_suivi.py clients`.")
        return rev[code]

    def resolve_contract_input(self, value: str | None) -> str | None:
        """Résout un code CTR_NNN (y compris '9E CTR_001') vers le vrai numéro de contrat."""
        if not value:
            return value
        text = str(value).strip()
        if not _CONTRACT_TOKEN_RE.search(text):
            return value
        rev = self._reverse_contracts()

        def _repl(match: re.Match[str]) -> str:
            raw_code = match.group(0).upper()
            padded = f"CTR_{int(match.group(1)):03d}"
            if padded in rev:
                return rev[padded]
            if raw_code in rev:
                return rev[raw_code]
            raise ValueError(f"Code contrat anonyme inconnu : '{match.group(0)}'. Lancez `cli_suivi.py clients`.")

        return _CONTRACT_TOKEN_RE.sub(_repl, text)

    def resolve_search_input(self, value: str | None) -> str | None:
        """Résout CLIENT_NNN ou CTR_NNN dans un filtre --search."""
        if not value:
            return value
        stripped = str(value).strip()
        if _CLIENT_TOKEN_RE.match(stripped):
            return self.resolve_client_input(stripped)
        if _CONTRACT_TOKEN_RE.search(stripped):
            return self.resolve_contract_input(stripped)
        return value

    def _build_text_rules(self) -> list[tuple[re.Pattern[str], str]]:
        """Compile les règles regex de remplacement triées par longueur décroissante."""
        if not self._rules_dirty:
            return self._compiled_text_rules

        entries: list[tuple[str, str, bool]] = []  # (pattern_literal, replacement, is_numeric)
        seen_literals: set[str] = set()

        def _add_literal(lit: str, repl: str, is_numeric: bool = False) -> None:
            for form in (_nfc(lit), _nfd(lit)):
                f_clean = form.strip()
                if not f_clean:
                    continue
                k = f"{int(is_numeric)}::{f_clean.casefold()}"
                if k in seen_literals:
                    continue
                seen_literals.add(k)
                entries.append((f_clean, repl, is_numeric))

        # 1. Numéros de contrats (>= 6 caractères ou numériques >= 5)
        for raw_num, code in self.contracts.items():
            clean_num = raw_num.strip()
            if len(clean_num) >= 6 or (clean_num.isdigit() and len(clean_num) >= 5):
                _add_literal(clean_num, code, is_numeric=True)

        # 2. Noms complets clients (ordre direct, inversé, séparateurs _, -, espace)
        token_owner: dict[str, str | None] = {}
        for real_name, code in self.clients.items():
            norm_full = _normalize_whitespace(_nfc(real_name))
            _add_literal(norm_full, code)
            parts = [p for p in re.split(r"[\s]+", norm_full) if p]
            if len(parts) >= 2:
                reversed_full = " ".join(reversed(parts))
                _add_literal(reversed_full, code)
                _add_literal("_".join(parts), code)
                _add_literal("_".join(reversed(parts)), code)
                _add_literal("-".join(parts), code)
                _add_literal("-".join(reversed(parts)), code)
                # Gérer le cas NOM Prénom1 Prénom2 -> Prénom1 Prénom2 NOM
                rot = " ".join(parts[1:] + [parts[0]])
                _add_literal(rot, code)
                _add_literal(rot.replace(" ", "_"), code)
                # Variantes ASCII sans ponctuation interne (alignées sur _file_safe_name)
                compact_parts = [_ascii_compact(p) for p in parts if _ascii_compact(p)]
                if len(compact_parts) >= 2:
                    rev_compact = list(reversed(compact_parts))
                    rot_compact = compact_parts[1:] + [compact_parts[0]]
                    for seq in (compact_parts, rev_compact, rot_compact):
                        _add_literal("_".join(seq), code)
                        _add_literal(" ".join(seq), code)
                        _add_literal("-".join(seq), code)

            def _register_token(tok: str) -> None:
                t_clean = tok.strip()
                if len(t_clean) < 4:
                    return
                t_cf = t_clean.casefold()
                if t_cf in _STOPWORD_TOKENS:
                    return
                if t_cf in token_owner and token_owner[t_cf] != code:
                    token_owner[t_cf] = "[NOM_MASQUE]"
                else:
                    token_owner[t_cf] = code

            # Mots entiers compactés sans tirets/accents (ex: DUPONT-MOREAU -> dupontmoreau)
            for word in parts:
                _register_token(_ascii_compact(word))
            # Noms composés / fragments individuels (ex: nom de famille ou prénom >= 4 car.)
            for part in re.split(r"[\s\-_/'&,]+", norm_full):
                _register_token(part)
                _register_token(_ascii_compact(part))

        # 3. Emails connus en mémoire
        for em in self.emails:
            _add_literal(em, "[EMAIL_MASQUE]")

        # 4. Jetons nominatifs individuels (>= 4 car., hors stopwords)
        for p_cf, repl in token_owner.items():
            if repl:
                _add_literal(p_cf, repl)

        # Trier par longueur décroissante pour matcher les noms complets avant les fragments
        entries.sort(key=lambda item: len(item[0]), reverse=True)

        compiled: list[tuple[re.Pattern[str], str]] = []
        for lit, repl, is_numeric in entries:
            escaped = re.escape(lit)
            if is_numeric:
                pattern = re.compile(rf"(?<!\d){escaped}(?!\d)", re.IGNORECASE)
            else:
                pattern = re.compile(
                    rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ0-9]){escaped}(?![A-Za-zÀ-ÖØ-öø-ÿ0-9])",
                    re.IGNORECASE,
                )
            compiled.append((pattern, repl))

        self._compiled_text_rules = compiled
        self._rules_dirty = False
        return compiled

    def anonymize_text(self, text: str) -> str:
        """Pseudonymise une chaîne de caractères arbitraire."""
        if not text:
            return text
        out = str(text)
        # Normaliser les séquences NFD connues en plus de la passe regex
        out = _EMAIL_RE.sub("[EMAIL_MASQUE]", out)
        out = _IBAN_RE.sub(_replace_iban_match, out)
        out = _PHONE_RE.sub("[TEL_MASQUE]", out)
        out = _URL_PERSON_ID_RE.sub(r"\1[ID_PERSONNE_MASQUE]", out)
        out = _URL_CONTRACT_REF_RE.sub(r"\1[CTR_MASQUE]", out)
        out = _LONG_PERSON_ID_RE.sub("[ID_PERSONNE_MASQUE]", out)

        for pattern, repl in self._build_text_rules():
            out = pattern.sub(repl, out)
        return out

    def anonymize_payload(self, obj: Any, _key: str | None = None) -> Any:
        """Parcourt récursivement une structure JSON et masque toutes les données personnelles."""
        key_low = (_key or "").strip().lower()

        if obj is None or isinstance(obj, (bool, int, float)):
            return obj

        if isinstance(obj, list):
            if key_low in _SENSITIVE_KEY_ADDRESS:
                return ["[ADRESSE_MASQUEE]"] if obj else []
            return [self.anonymize_payload(item, _key=key_low) for item in obj]

        if isinstance(obj, dict):
            return {str(k): self.anonymize_payload(v, _key=str(k)) for k, v in obj.items()}

        if isinstance(obj, str):
            val = obj
            if not val.strip():
                return val
            if key_low in _SENSITIVE_KEY_EMAIL:
                return "[EMAIL_MASQUE]"
            if key_low in _SENSITIVE_KEY_CONTACT:
                return "[CONTACT_MASQUE]"
            if key_low in _SENSITIVE_KEY_IBAN:
                return "[IBAN_MASQUE]"
            if key_low in _SENSITIVE_KEY_RUM:
                return "[RUM_MASQUE]"
            if key_low in _SENSITIVE_KEY_PHONE:
                return "[TEL_MASQUE]"
            if key_low in _SENSITIVE_KEY_ADDRESS:
                return "[ADRESSE_MASQUEE]"
            if key_low in _SENSITIVE_KEY_PERSON_ID:
                return "[ID_PERSONNE_MASQUE]"
            if key_low in _SENSITIVE_KEY_CALLBACK_URL:
                return "[URL_CALLBACK_MASQUEE]"
            if key_low in _CLIENT_NAME_KEYS:
                norm_v = _normalize_whitespace(_nfc(val))
                if norm_v in self.clients:
                    return self.clients[norm_v]
                norm_cf = norm_v.casefold()
                for real_k, code in self.clients.items():
                    if real_k.casefold() == norm_cf:
                        return code
                return self.anonymize_text(val)
            if key_low in _CONTRACT_REF_KEYS:
                norm_v = _nfc(val)
                if norm_v in self.contracts:
                    return self.contracts[norm_v]
                scrubbed = self.anonymize_text(val)
                return re.sub(r"\b\d{6,}\b", "[CTR_MASQUE]", scrubbed)
            return self.anonymize_text(val)

        return obj

    def lookup(self, query: str) -> list[dict[str, Any]]:
        """Recherche une correspondance réelle <-> pseudonyme (usage terminal local uniquement)."""
        q = _normalize_whitespace(_nfc(query))
        if not q:
            return []
        q_cf = q.casefold()
        q_up = q.upper()

        results: list[dict[str, Any]] = []
        seen_clients: set[str] = set()
        for real_name, code in sorted(self.clients.items(), key=lambda kv: kv[1]):
            if q_cf in real_name.casefold() or q_up == code.upper() or q_cf in code.casefold():
                if code not in seen_clients:
                    results.append({"type": "client", "code": code, "reel": real_name})
                    seen_clients.add(code)

        grouped_ctr: dict[str, list[str]] = {}
        for real_num, code in self.contracts.items():
            grouped_ctr.setdefault(code.upper(), []).append(real_num)

        for code, nums in sorted(grouped_ctr.items()):
            best_num = max(nums, key=lambda x: (x.isdigit(), len(x)))
            if q_up == code or q_cf in code.casefold() or any(q_cf in n.casefold() for n in nums):
                results.append({"type": "contrat", "code": code, "reel": best_num, "variantes": sorted(nums)})

        return results

    def export_mapping_csv(self, output_path: Path, df_contrats: pd.DataFrame) -> dict[str, Any]:
        """Exporte localement la table de correspondance CSV UTF-8 BOM (usage conseiller)."""
        self.sync_from_dataframe(df_contrats)
        target = Path(output_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)

        rows: list[dict[str, str]] = []
        if df_contrats is not None and not df_contrats.empty:
            for _, row in df_contrats.iterrows():
                real_name = _normalize_whitespace(_nfc(row.get("Titulaire(s)", "")))
                raw_num = _nfc(row.get("N° de contrat", ""))
                code_client = self.clients.get(real_name, "")
                code_ctr = self.contracts.get(raw_num, "")
                rows.append(
                    {
                        "Code Client": code_client,
                        "Titulaire": real_name,
                        "Code Contrat": code_ctr,
                        "N° de contrat": raw_num,
                        "Enveloppe": str(row.get("Enveloppe", "")),
                        "Contrat": str(row.get("Contrat", "")),
                        "Partenaire": str(row.get("Partenaire", "")),
                    }
                )
            rows.sort(key=lambda r: (r["Code Client"], r["Code Contrat"]))

        fieldnames = [
            "Code Client",
            "Titulaire",
            "Code Contrat",
            "N° de contrat",
            "Enveloppe",
            "Contrat",
            "Partenaire",
        ]
        with target.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames, delimiter=";")
            writer.writeheader()
            writer.writerows(rows)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass

        return {
            "output_path": str(target),
            "rows_exported": len(rows),
            "clients_count": self.clients_count,
            "contracts_count": self.contracts_count,
        }


def _replace_iban_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    compact = re.sub(r"[\s-]", "", raw)
    # Filtrer les faux positifs courts (ex: codes ISIN de 12 caractères)
    if len(compact) < 14:
        return raw
    return "[IBAN_MASQUE]"


class AnonymizingStream(io.TextIOBase):
    """Flux wrapper qui anonymise chaque ligne avant écriture (ex: sys.stderr)."""

    def __init__(self, wrapped: Any, vault: AnonymizerVault) -> None:
        self._wrapped = wrapped
        self._vault = vault

    def write(self, s: str) -> int:
        if not s:
            return 0
        scrubbed = self._vault.anonymize_text(s)
        self._wrapped.write(scrubbed)
        return len(s)

    def flush(self) -> None:
        if hasattr(self._wrapped, "flush"):
            self._wrapped.flush()

    def isatty(self) -> bool:
        return bool(getattr(self._wrapped, "isatty", lambda: False)())
