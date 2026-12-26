"""Sas RGPD local déterministe (pseudonymisation / dé-pseudonymisation) pour le mode hybride API Gemini.

Garanties RGPD :
- En mode démo (`demo_mode=True`), le coffre fonctionne exclusivement en mémoire (`persist=False`)
  et ne lit ni ne modifie jamais le vrai fichier `defaults/anonymize_vault.json`.
- Les codes ISIN (12 caractères), montants en € et pourcentages ne sont jamais altérés.
- Les vrais chemins locaux des artefacts PDF/PPTX générés par `cli_suivi.py --anonymize`
  sont retrouvés localement sans jamais transiter en clair vers le cloud.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from config import ANONYMIZE_VAULT_FILE
from privacy_utils import AnonymizerVault

# Numéro NIR / Sécurité sociale français (13 ou 15 chiffres, Corse 2A/2B tolérée)
_NIR_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"[12]\s?\d{2}\s?(?:0[1-9]|1[0-2]|[2-9]\d)\s?(?:\d{2}|2[AB])\s?\d{3}\s?\d{3}(?:\s?\d{2})?"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE,
)

_CLIENT_TOKEN_RE = re.compile(r"\bCLIENT_(\d+)\b", re.IGNORECASE)
_CONTRACT_TOKEN_RE = re.compile(r"\bCTR_(\d+)\b", re.IGNORECASE)
_MASK_TAG_RE = re.compile(r"\[[A-Z0-9_]*MASQU[A-Z0-9_]*\]")

# Suffixe en fin de flux pouvant être le début (ou le corps encore incomplet) de CLIENT_NNN ou CTR_NNN
_PARTIAL_TOKEN_SUFFIX_RE = re.compile(
    r"(?:^|(?<![A-Za-z0-9_]))"
    r"("
    r"CLIENT_\d*"
    r"|CLIENT"
    r"|CLIEN"
    r"|CLIE"
    r"|CLI"
    r"|CL"
    r"|CTR_\d*"
    r"|CTR"
    r"|CT"
    r"|C"
    r")$",
    re.IGNORECASE,
)


def _count_mask_tokens(text: str) -> tuple[int, int, int]:
    """Retourne `(nb_client_tokens, nb_ctr_tokens, nb_pattern_masks)` présents dans un texte."""
    if not text:
        return 0, 0, 0
    return (
        len(_CLIENT_TOKEN_RE.findall(text)),
        len(_CONTRACT_TOKEN_RE.findall(text)),
        len(_MASK_TAG_RE.findall(text)),
    )


class HybridPrivacyGateway:
    """Sas local réversible entre Streamlit (`cli_suivi.py`) et l'API Gemini."""

    def __init__(
        self,
        *,
        demo_mode: bool = False,
        vault_path: Path | None = None,
    ) -> None:
        self.demo_mode = bool(demo_mode)
        target_vault = Path(vault_path) if vault_path is not None else ANONYMIZE_VAULT_FILE
        self.vault = AnonymizerVault(target_vault, persist=not self.demo_mode)
        try:
            self.vault.sync_from_exports(demo=self.demo_mode)
        except Exception:
            # Permet de fonctionner même avant le premier export CSV local
            pass

    @property
    def clients_count(self) -> int:
        return self.vault.clients_count

    @property
    def contracts_count(self) -> int:
        return self.vault.contracts_count

    def pseudonymize_text(self, text: str) -> tuple[str, dict[str, int]]:
        """Pseudonymise un texte et retourne `(texte_masque, stats)`."""
        if not text:
            return "", {
                "clients_masked": 0,
                "contracts_masked": 0,
                "patterns_masked": 0,
                "total_replacements": 0,
            }
        raw = str(text)
        before_c, before_ctr, before_p = _count_mask_tokens(raw)

        masked = self.vault.anonymize_text(raw)
        masked = _NIR_RE.sub("[NIR_MASQUE]", masked)

        after_c, after_ctr, after_p = _count_mask_tokens(masked)
        clients_masked = max(0, after_c - before_c)
        contracts_masked = max(0, after_ctr - before_ctr)
        patterns_masked = max(0, after_p - before_p)
        return masked, {
            "clients_masked": clients_masked,
            "contracts_masked": contracts_masked,
            "patterns_masked": patterns_masked,
            "total_replacements": clients_masked + contracts_masked + patterns_masked,
        }

    def pseudonymize_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Retourne une copie des messages d'historique dont le contenu est pseudonymisé."""
        sanitized: list[dict[str, Any]] = []
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            copy_msg = dict(msg)
            content = copy_msg.get("content")
            if isinstance(content, str) and content:
                copy_msg["content"], _ = self.pseudonymize_text(content)
            sanitized.append(copy_msg)
        return sanitized

    def deanonymize_text(self, text: str) -> str:
        """Restaure localement `CLIENT_NNN` -> nom réel et `CTR_NNN` -> numéro de contrat réel."""
        if not text:
            return text
        out = str(text)
        if "CLIENT_" not in out.upper() and "CTR_" not in out.upper():
            return out

        rev_clients = self.vault._reverse_clients()
        rev_contracts = self.vault._reverse_contracts()

        def _repl_client(match: re.Match[str]) -> str:
            raw_code = match.group(0).upper()
            padded = f"CLIENT_{int(match.group(1)):03d}"
            if padded in rev_clients:
                return rev_clients[padded]
            if raw_code in rev_clients:
                return rev_clients[raw_code]
            return match.group(0)

        def _repl_contract(match: re.Match[str]) -> str:
            raw_code = match.group(0).upper()
            padded = f"CTR_{int(match.group(1)):03d}"
            if padded in rev_contracts:
                return rev_contracts[padded]
            if raw_code in rev_contracts:
                return rev_contracts[raw_code]
            return match.group(0)

        out = _CLIENT_TOKEN_RE.sub(_repl_client, out)
        out = _CONTRACT_TOKEN_RE.sub(_repl_contract, out)
        return out

    def _resolve_existing_dir(self, dir_path: Path) -> Path | None:
        """Retrouve un répertoire local réel même si un ou plusieurs segments sont pseudonymisés."""
        if dir_path.is_dir():
            return dir_path.resolve()

        direct_deanon = Path(self.deanonymize_text(str(dir_path))).expanduser()
        if direct_deanon.is_dir():
            return direct_deanon.resolve()

        # Remonter jusqu'au plus profond ancêtre existant puis redescendre en comparant la forme anonymisée
        missing_parts: list[str] = []
        cursor = dir_path
        while not cursor.is_dir():
            parent = cursor.parent
            if parent == cursor:
                return None
            missing_parts.append(cursor.name)
            cursor = parent

        current = cursor.resolve()
        for target_masked_name in reversed(missing_parts):
            direct_child = current / target_masked_name
            if direct_child.is_dir():
                current = direct_child
                continue
            deanon_child = current / self.deanonymize_text(target_masked_name)
            if deanon_child.is_dir():
                current = deanon_child
                continue
            matched: Path | None = None
            try:
                for entry in current.iterdir():
                    if entry.is_dir() and self.vault.anonymize_text(entry.name) == target_masked_name:
                        matched = entry
                        break
            except OSError:
                return None
            if matched is None:
                return None
            current = matched
        return current if current.is_dir() else None

    def resolve_local_artifact_path(self, path_str: str) -> Path | None:
        """Retrouve le vrai fichier local correspondant à un chemin éventuellement pseudonymisé."""
        raw = str(path_str or "").strip()
        if not raw:
            return None

        raw_p = Path(raw).expanduser()
        try:
            if raw_p.is_file():
                return raw_p.resolve()
        except OSError:
            return None

        # Tenter d'abord une dé-pseudonymisation directe du chemin complet
        try:
            deanon_p = Path(self.deanonymize_text(raw)).expanduser()
            if deanon_p.is_file():
                return deanon_p.resolve()
        except OSError:
            pass

        parent_dir = self._resolve_existing_dir(raw_p.parent)
        if parent_dir is None:
            return None

        target_name = raw_p.name
        target_suffix = raw_p.suffix.lower()
        target_raw_norm = str(raw_p)
        matches: list[Path] = []
        try:
            for candidate in parent_dir.iterdir():
                if not candidate.is_file():
                    continue
                if target_suffix and candidate.suffix.lower() != target_suffix:
                    continue
                if (
                    self.vault.anonymize_text(candidate.name) == target_name
                    or self.vault.anonymize_text(str(candidate.resolve())) == target_raw_norm
                ):
                    matches.append(candidate.resolve())
        except OSError:
            return None

        if not matches:
            return None
        matches.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
        return matches[0]


class DeanonymizeStreamFilter:
    """Filtre temps réel pour restaurer `CLIENT_NNN`/`CTR_NNN` sans casser les jetons coupés entre chunks SSE."""

    def __init__(self, gateway: HybridPrivacyGateway) -> None:
        self.gateway = gateway
        self._buf = ""

    def feed(self, chunk: str) -> str:
        """Ajoute un fragment SSE et retourne la partie prête à afficher en clair."""
        if not chunk:
            return ""
        self._buf += chunk
        match = _PARTIAL_TOKEN_SUFFIX_RE.search(self._buf)
        if match:
            hold_len = len(match.group(1))
            emit_part = self._buf[: len(self._buf) - hold_len]
            self._buf = self._buf[len(self._buf) - hold_len :]
        else:
            emit_part = self._buf
            self._buf = ""
        return self.gateway.deanonymize_text(emit_part) if emit_part else ""

    def flush(self) -> str:
        """Vide le tampon restant en fin de flux et le dé-pseudonymise."""
        if not self._buf:
            return ""
        rem = self._buf
        self._buf = ""
        return self.gateway.deanonymize_text(rem)
