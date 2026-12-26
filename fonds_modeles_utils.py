"""Utilitaires partagés pour les listes de fonds types (modèles d'allocation)."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
import unicodedata

import pandas as pd

from config import FONDS_ELIGIBILITE_CONTRATS_FILE, LISTES_FONDS_TYPES_FILE

OPERATION_TYPES: dict[str, str] = {
    "arbitrage": "Arbitrage",
    "versement_complementaire": "Versement complémentaire",
    "versement_programme": "Versement programmé",
    "dynamisation_progressive": "Dynamisation progressive",
}
ALL_OPERATION_KEYS: list[str] = list(OPERATION_TYPES.keys())


def _normalize_name(value: Any) -> str:
    txt = str(value or "").strip()
    txt = " ".join(txt.split())
    return txt.casefold()


def _normalize_isin(value: Any) -> str:
    return str(value or "").strip().upper()


def _normalize_contract_key(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or ""))
    ascii_txt = raw.encode("ascii", "ignore").decode("ascii")
    return " ".join(ascii_txt.strip().lower().split())


def load_funds_eligibility(path: Path = FONDS_ELIGIBILITE_CONTRATS_FILE) -> dict[str, Any]:
    """Charge la matrice persistante d'éligibilité des fonds par contrat."""
    target = Path(path)
    default_payload: dict[str, Any] = {
        "updated_at": "",
        "source": "Quantalys Optimiz-Portfolio",
        "contrats": {},
        "fonds": {},
    }
    if not target.is_file():
        return default_payload
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_payload
    if not isinstance(raw, dict):
        return default_payload
    contrats = raw.get("contrats") if isinstance(raw.get("contrats"), dict) else {}
    fonds_raw = raw.get("fonds") if isinstance(raw.get("fonds"), dict) else {}
    fonds_clean: dict[str, dict[str, Any]] = {}
    for k_isin, entry in fonds_raw.items():
        if not isinstance(entry, dict):
            continue
        isin_u = _normalize_isin(k_isin)
        if not isin_u:
            continue
        fonds_clean[isin_u] = {
            "nom": str(entry.get("nom") or isin_u).strip(),
            "statuts": dict(entry.get("statuts") or {}),
            "checked_at": str(entry.get("checked_at") or ""),
        }
    return {
        "updated_at": str(raw.get("updated_at") or ""),
        "source": str(raw.get("source") or "Quantalys Optimiz-Portfolio"),
        "contrats": {str(k): dict(v) for k, v in contrats.items() if isinstance(v, dict)},
        "fonds": fonds_clean,
    }


def save_funds_eligibility(
    data: dict[str, Any],
    path: Path = FONDS_ELIGIBILITE_CONTRATS_FILE,
) -> dict[str, Any]:
    """Sauvegarde la matrice d'éligibilité des fonds par contrat sur disque."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    clean_payload = {
        "updated_at": str(data.get("updated_at") or ""),
        "source": str(data.get("source") or "Quantalys Optimiz-Portfolio"),
        "contrats": data.get("contrats") if isinstance(data.get("contrats"), dict) else {},
        "fonds": data.get("fonds") if isinstance(data.get("fonds"), dict) else {},
    }
    target.write_text(
        json.dumps(clean_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return clean_payload


def collect_distinct_contracts_from_df(df_contrats: pd.DataFrame) -> list[dict[str, Any]]:
    """Extrait une entrée par contrat distinct (`Contrat`) avec un numéro exemple pour Quantalys."""
    if not isinstance(df_contrats, pd.DataFrame) or df_contrats.empty or "Contrat" not in df_contrats.columns:
        return []
    out: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    for _, row in df_contrats.iterrows():
        ctr = str(row.get("Contrat") or "").strip()
        if not ctr or ctr.lower() == "nan":
            continue
        ctr_norm = _normalize_contract_key(ctr)
        if ctr_norm in seen_labels:
            continue
        ref = ""
        if "Identifiant du contrat" in df_contrats.columns:
            cand = str(row.get("Identifiant du contrat") or "").strip()
            if cand and cand.lower() not in ("nan", "none"):
                ref = cand
        if not ref and "N° de contrat" in df_contrats.columns:
            cand = str(row.get("N° de contrat") or "").strip()
            if cand and cand.lower() not in ("nan", "none"):
                ref = cand
        if not ref:
            continue
        seen_labels.add(ctr_norm)
        out.append(
            {
                "contrat_label": ctr,
                "partenaire": str(row.get("Partenaire") or "").strip(),
                "enveloppe": str(row.get("Enveloppe") or "").strip(),
                "sample_contract_ref": ref,
            }
        )
    out.sort(key=lambda x: x["contrat_label"].lower())
    return out


def collect_model_lists_funds(lists: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """Retourne la liste dédupliquée `[{isin, nom}]` de tous les supports présents dans les listes types."""
    all_lists = lists if lists is not None else load_model_lists()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for ml in all_lists:
        for f in (ml.get("fonds") or []):
            isin = _normalize_isin(f.get("Code ISIN") or f.get("isin") or "")
            nom = str(f.get("Nom") or f.get("nom") or "").strip()
            if not isin or isin in seen:
                continue
            seen.add(isin)
            out.append({"isin": isin, "nom": nom or isin})
    return out


def get_fund_contract_status(
    isin: str,
    contrat_label: str = "",
    eligibility_data: dict[str, Any] | None = None,
    id_contrat: int | None = None,
) -> str | None:
    """
    Retourne `'ouvert'`, `'ferme'`, `'indisponible'` ou `None` (non vérifié)
    pour un code ISIN sur un contrat donné.
    """
    isin_u = _normalize_isin(isin)
    if not isin_u:
        return None
    elig = eligibility_data if isinstance(eligibility_data, dict) else load_funds_eligibility()
    fonds_map = elig.get("fonds") or {}
    f_entry = fonds_map.get(isin_u)
    if not isinstance(f_entry, dict):
        return None
    statuts = f_entry.get("statuts") or {}
    if not isinstance(statuts, dict) or not statuts:
        return None

    clean_lbl = str(contrat_label or "").strip()
    if clean_lbl and clean_lbl in statuts:
        return str(statuts[clean_lbl])

    norm_lbl = _normalize_contract_key(clean_lbl)
    if norm_lbl:
        for k, val in statuts.items():
            if _normalize_contract_key(k) == norm_lbl:
                return str(val)

    if id_contrat is not None and int(id_contrat or 0) > 0:
        contrats_meta = elig.get("contrats") or {}
        for k_ctr, meta in contrats_meta.items():
            try:
                if int((meta or {}).get("id_contrat") or 0) == int(id_contrat):
                    if k_ctr in statuts:
                        return str(statuts[k_ctr])
                    for k_st, val in statuts.items():
                        if _normalize_contract_key(k_st) == _normalize_contract_key(k_ctr):
                            return str(val)
            except (TypeError, ValueError):
                continue

    return None


def format_eligibility_badge(status: str | None) -> str:
    if status == "ouvert":
        return "✅ Ouvert"
    if status == "ferme":
        return "🔒 Fermé"
    if status == "indisponible":
        return "⛔ Indisponible"
    return "❓ Non vérifié"


def is_blocked_status_label(statut_cell: Any) -> bool:
    """Retourne True si la colonne Statut indique un support fermé ou indisponible."""
    norm = _normalize_contract_key(statut_cell)
    return "ferme" in norm or "indisponible" in norm


def enforce_eligibility_on_allocation_df(
    df: pd.DataFrame,
    contrat_label: str,
    pct_col: str,
    eligibility_data: dict[str, Any] | None = None,
    id_contrat: int | None = None,
) -> tuple[pd.DataFrame, list[dict[str, Any]], bool]:
    """
    Met à jour le `Statut` des supports fermés / indisponibles selon Quantalys
    et remet à `0.0 %` toute saisie sur une ligne bloquée.
    Retourne `(df_nettoye, blocked_rows_info, was_blocked_edit)`.
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return df, [], False

    out_df = df.copy()
    if "Statut" not in out_df.columns:
        out_df["Statut"] = ""
    if pct_col not in out_df.columns:
        out_df[pct_col] = 0.0
    out_df[pct_col] = pd.to_numeric(out_df[pct_col], errors="coerce").fillna(0.0)

    elig = eligibility_data if isinstance(eligibility_data, dict) else load_funds_eligibility()
    blocked_rows: list[dict[str, Any]] = []
    was_blocked_edit = False

    for idx, row in out_df.iterrows():
        isin = _normalize_isin(row.get("Code ISIN") or "")
        nom = str(row.get("Support") or isin).strip()
        cur_statut = str(row.get("Statut") or "").strip()
        live_closed = "ferme" in _normalize_contract_key(cur_statut)
        q_status = get_fund_contract_status(isin, contrat_label, eligibility_data=elig, id_contrat=id_contrat)

        new_statut = cur_statut
        blocked_reason = None
        if live_closed:
            blocked_reason = "ferme"
            new_statut = cur_statut if cur_statut else "🔒 Fermé"
        elif q_status == "ferme":
            blocked_reason = "ferme"
            new_statut = "🔒 Fermé"
        elif q_status == "indisponible":
            blocked_reason = "indisponible"
            new_statut = "⛔ Indisponible"
        elif is_blocked_status_label(cur_statut):
            # Ré-ouverture éventuelle après mise à jour Quantalys -> restaurer si q_status == "ouvert"
            if q_status == "ouvert":
                new_statut = "Ajouté" if "ajout" in _normalize_contract_key(cur_statut) else "Ouvert"
            else:
                blocked_reason = "indisponible" if "indisponible" in _normalize_contract_key(cur_statut) else "ferme"

        out_df.at[idx, "Statut"] = new_statut
        if blocked_reason is not None:
            cur_pct = float(out_df.at[idx, pct_col] or 0.0)
            had_pos = cur_pct > 0.0
            if had_pos:
                out_df.at[idx, pct_col] = 0.0
                was_blocked_edit = True
            blocked_rows.append(
                {
                    "Support": nom,
                    "Code ISIN": isin,
                    "reason": blocked_reason,
                    "statut_label": new_statut,
                    "had_positive_pct": had_pos,
                }
            )

    return out_df, blocked_rows, was_blocked_edit


def slugify_list_id(name: str, existing_ids: set[str] | None = None) -> str:
    """Construit un identifiant ASCII unique à partir du nom de la liste."""
    existing = existing_ids or set()
    normalized = unicodedata.normalize("NFKD", str(name or ""))
    ascii_txt = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_txt).strip("_") or "liste_fonds"
    candidate = slug
    idx = 2
    while candidate in existing:
        candidate = f"{slug}_{idx}"
        idx += 1
    return candidate


def normalize_weights_to_100(weights: list[float]) -> list[float]:
    """Normalise des poids positifs pour que leur somme arrondie à 2 décimales vaille 100,00."""
    cleaned = [max(float(w or 0.0), 0.0) for w in weights]
    total = sum(cleaned)
    if total <= 0:
        return [0.0 for _ in cleaned]

    scaled = [round(w / total * 100.0, 2) for w in cleaned]
    non_zero_indices = [i for i, val in enumerate(cleaned) if val > 0]
    if non_zero_indices:
        last_idx = non_zero_indices[-1]
        diff = round(100.0 - sum(scaled), 2)
        scaled[last_idx] = round(max(0.0, scaled[last_idx] + diff), 2)
    return scaled


def _sanitize_fund_entry(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    nom = str(entry.get("Nom") or entry.get("Support") or "").strip()
    isin = _normalize_isin(entry.get("Code ISIN") or entry.get("isin") or "")
    if not nom and not isin:
        return None
    typ = str(entry.get("Type") or "OPC").strip() or "OPC"
    try:
        poids = float(entry.get("Poids (%)") if entry.get("Poids (%)") is not None else entry.get("poids", 0.0))
    except (TypeError, ValueError):
        poids = 0.0
    if pd.isna(poids):
        poids = 0.0
    poids = round(min(max(poids, 0.0), 100.0), 2)
    return {
        "Nom": nom,
        "Code ISIN": isin,
        "Type": typ,
        "Poids (%)": poids,
    }


def _sanitize_model_list(item: Any, seen_ids: set[str]) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    nom = str(item.get("nom") or item.get("Nom") or "").strip()
    if not nom:
        return None
    description = str(item.get("description") or "").strip()

    raw_ops = item.get("operations")
    if isinstance(raw_ops, list):
        operations = [op for op in raw_ops if op in OPERATION_TYPES]
        # Conserver l'ordre canonique tout en dédoublonnant
        operations = [op for op in ALL_OPERATION_KEYS if op in operations]
    else:
        operations = []
    if not operations:
        operations = list(ALL_OPERATION_KEYS)

    raw_funds = item.get("fonds")
    fonds: list[dict[str, Any]] = []
    if isinstance(raw_funds, list):
        for f_entry in raw_funds:
            clean_f = _sanitize_fund_entry(f_entry)
            if clean_f is not None:
                fonds.append(clean_f)

    raw_id = str(item.get("id") or "").strip()
    if raw_id and raw_id not in seen_ids:
        list_id = raw_id
    else:
        list_id = slugify_list_id(nom, seen_ids)
    seen_ids.add(list_id)

    return {
        "id": list_id,
        "nom": nom,
        "description": description,
        "operations": operations,
        "fonds": fonds,
    }


def load_model_lists(path: Path = LISTES_FONDS_TYPES_FILE) -> list[dict[str, Any]]:
    """Charge et normalise les listes de fonds types depuis le fichier JSON persistant."""
    target = Path(path)
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []

    seen_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for item in raw:
        clean_item = _sanitize_model_list(item, seen_ids)
        if clean_item is not None:
            cleaned.append(clean_item)
    return cleaned


def save_model_lists(
    lists: list[dict[str, Any]],
    path: Path = LISTES_FONDS_TYPES_FILE,
) -> list[dict[str, Any]]:
    """Valide et enregistre les listes de fonds types au format JSON UTF-8."""
    seen_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for item in lists:
        clean_item = _sanitize_model_list(item, seen_ids)
        if clean_item is not None:
            cleaned.append(clean_item)

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cleaned


def filter_model_lists_for_operation(
    lists: list[dict[str, Any]],
    operation_key: str,
) -> list[dict[str, Any]]:
    """Retourne les listes compatibles avec le type d'opération demandé."""
    result: list[dict[str, Any]] = []
    for item in lists:
        ops = item.get("operations") or []
        if not ops or operation_key in ops:
            result.append(item)
    return result


def model_list_total_weight(item: dict[str, Any]) -> float:
    fonds = item.get("fonds") or []
    return round(sum(float(f.get("Poids (%)", 0.0) or 0.0) for f in fonds), 2)


def format_model_list_label(item: dict[str, Any]) -> str:
    nom = str(item.get("nom") or "Liste sans nom").strip()
    n_fonds = len(item.get("fonds") or [])
    total = model_list_total_weight(item)
    if total > 0:
        return f"{nom} ({n_fonds} fonds — {total:.2f} %)"
    return f"{nom} ({n_fonds} fonds — sans pondération)"


def apply_model_list_to_allocation_df(
    df: pd.DataFrame,
    model_list: dict[str, Any],
    pct_col: str,
    replace_weights: bool = True,
    exclude_isins: set[str] | None = None,
    exclude_names: set[str] | None = None,
    contrat_label: str = "",
    id_contrat: int | None = None,
    eligibility_data: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Applique une liste de fonds type à un DataFrame de répartition d'opération."""
    out_df = df.copy()
    if pct_col not in out_df.columns:
        out_df[pct_col] = 0.0
    out_df[pct_col] = pd.to_numeric(out_df[pct_col], errors="coerce").fillna(0.0).astype(float)

    if replace_weights:
        out_df[pct_col] = 0.0

    excl_isins = {_normalize_isin(x) for x in (exclude_isins or set()) if _normalize_isin(x)}
    excl_names = {_normalize_name(x) for x in (exclude_names or set()) if _normalize_name(x)}
    check_elig = bool(str(contrat_label or "").strip() or (id_contrat is not None and int(id_contrat or 0) > 0))
    elig = (eligibility_data if isinstance(eligibility_data, dict) else load_funds_eligibility()) if check_elig else None

    info: dict[str, Any] = {
        "updated_existing": 0,
        "added_new": 0,
        "skipped_closed": [],
        "blocked_unavailable": [],
        "skipped_excluded": [],
        "total_pct": 0.0,
    }

    for f_entry in model_list.get("fonds") or []:
        nom = str(f_entry.get("Nom") or "").strip()
        isin = _normalize_isin(f_entry.get("Code ISIN") or "")
        typ = str(f_entry.get("Type") or "OPC").strip() or "OPC"
        poids = round(float(f_entry.get("Poids (%)", 0.0) or 0.0), 2)
        if not nom and not isin:
            continue

        label = f"{nom} ({isin})" if isin else nom
        norm_nom = _normalize_name(nom)
        if (isin and isin in excl_isins) or (norm_nom and norm_nom in excl_names):
            info["skipped_excluded"].append(label)
            continue

        q_status = (
            get_fund_contract_status(isin, contrat_label, eligibility_data=elig, id_contrat=id_contrat)
            if check_elig
            else None
        )

        # Recherche dans le DataFrame existant par ISIN ou par nom normalisé
        matched_idx = None
        if isin and "Code ISIN" in out_df.columns:
            isin_series = out_df["Code ISIN"].fillna("").astype(str).str.strip().str.upper()
            hits = out_df.index[isin_series == isin].tolist()
            if hits:
                matched_idx = hits[0]

        if matched_idx is None and norm_nom and "Support" in out_df.columns:
            name_series = out_df["Support"].map(_normalize_name)
            hits = out_df.index[name_series == norm_nom].tolist()
            if hits:
                matched_idx = hits[0]

        if matched_idx is not None:
            statut_val = str(out_df.at[matched_idx, "Statut"]).strip() if "Statut" in out_df.columns else ""
            if "ferme" in _normalize_contract_key(statut_val) or q_status == "ferme":
                if "Statut" in out_df.columns:
                    out_df.at[matched_idx, "Statut"] = "🔒 Fermé"
                out_df.at[matched_idx, pct_col] = 0.0
                info["skipped_closed"].append(label)
                continue
            if q_status == "indisponible" or "indisponible" in _normalize_contract_key(statut_val):
                if "Statut" in out_df.columns:
                    out_df.at[matched_idx, "Statut"] = "⛔ Indisponible"
                out_df.at[matched_idx, pct_col] = 0.0
                info["blocked_unavailable"].append(label)
                continue

            if replace_weights:
                out_df.at[matched_idx, pct_col] = poids
            elif poids > 0:
                out_df.at[matched_idx, pct_col] = poids
            info["updated_existing"] += 1
        else:
            is_blocked = q_status in ("ferme", "indisponible")
            row_statut = "Ajouté"
            if q_status == "ferme":
                row_statut = "🔒 Fermé"
                info["skipped_closed"].append(label)
            elif q_status == "indisponible":
                row_statut = "⛔ Indisponible"
                info["blocked_unavailable"].append(label)
            else:
                info["added_new"] += 1

            new_row: dict[str, Any] = {}
            for col in out_df.columns:
                if col == "Support":
                    new_row[col] = nom or isin
                elif col == "Code ISIN":
                    new_row[col] = isin
                elif col == "Type":
                    new_row[col] = typ
                elif col in ("Encours actuel (€)", "Poids actuel (%)"):
                    new_row[col] = 0.0
                elif col == pct_col:
                    new_row[col] = 0.0 if is_blocked else (poids if replace_weights else 0.0)
                elif col == "Statut":
                    new_row[col] = row_statut
                else:
                    new_row[col] = 0.0
            out_df = pd.concat([out_df, pd.DataFrame([new_row], columns=out_df.columns)], ignore_index=True)

    out_df[pct_col] = pd.to_numeric(out_df[pct_col], errors="coerce").fillna(0.0).round(2)
    info["total_pct"] = round(float(out_df[pct_col].sum()), 2)
    return out_df.reset_index(drop=True), info


def render_model_list_picker(
    operation_key: str,
    widget_prefix: str,
    current_df: pd.DataFrame,
    pct_col: str,
    exclude_isins: set[str] | None = None,
    exclude_names: set[str] | None = None,
    contrat_label: str = "",
    id_contrat: int | None = None,
    eligibility_data: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Affiche le sélecteur de liste de fonds type et retourne `(df_maj, info)` lors du clic."""
    import streamlit as st

    flash = st.session_state.pop(f"{widget_prefix}_flash", None)
    if isinstance(flash, dict):
        if flash.get("success"):
            st.success(str(flash["success"]))
        for warn in flash.get("warnings") or []:
            st.warning(str(warn))

    all_lists = load_model_lists()
    compatible = filter_model_lists_for_operation(all_lists, operation_key)
    if not compatible:
        st.caption(
            "Aucune liste de fonds type configurée pour cette opération "
            "(créez-en dans PARAMETRES → Listes de fonds types)."
        )
        return None

    elig = eligibility_data if isinstance(eligibility_data, dict) else load_funds_eligibility()
    has_contract_filter = bool(str(contrat_label or "").strip() or (id_contrat is not None and int(id_contrat or 0) > 0))

    with st.container(border=True):
        c_sel, c_btn = st.columns([2.4, 1.1])
        with c_sel:
            sel_idx = st.selectbox(
                "📋 Liste de fonds type",
                options=list(range(len(compatible))),
                format_func=lambda i: format_model_list_label(compatible[i]),
                key=f"{widget_prefix}_sel",
            )
            chosen = compatible[sel_idx]
            desc = str(chosen.get("description") or "").strip()
            if desc:
                st.caption(desc)

            if has_contract_filter:
                pre_closed: list[str] = []
                pre_unavail: list[str] = []
                for f_entry in chosen.get("fonds") or []:
                    isin = _normalize_isin(f_entry.get("Code ISIN") or "")
                    nom = str(f_entry.get("Nom") or isin).strip()
                    st_val = get_fund_contract_status(
                        isin,
                        contrat_label,
                        eligibility_data=elig,
                        id_contrat=id_contrat,
                    )
                    lbl = f"{nom} ({isin})" if isin else nom
                    if st_val == "ferme":
                        pre_closed.append(lbl)
                    elif st_val == "indisponible":
                        pre_unavail.append(lbl)
                if pre_closed or pre_unavail:
                    parts_msg: list[str] = []
                    if pre_closed:
                        parts_msg.append(f"🔒 Fermé(s) : {', '.join(pre_closed)}")
                    if pre_unavail:
                        parts_msg.append(f"⛔ Indisponible(s) : {', '.join(pre_unavail)}")
                    st.warning(
                        f"⚠️ Sur le contrat **{contrat_label or id_contrat}**, certains supports de cette liste "
                        "ne sont pas ouverts à l'opération et seront bloqués à 0 % : " + " | ".join(parts_msg)
                    )

            has_weights = model_list_total_weight(chosen) > 0
            replace_weights = st.checkbox(
                "Appliquer les poids de la liste (remet les autres supports à 0 %)",
                value=has_weights,
                key=f"{widget_prefix}_replace_{chosen['id']}",
            )

        with c_btn:
            st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
            apply_clicked = st.button(
                "📋 Appliquer la liste",
                use_container_width=True,
                key=f"{widget_prefix}_apply",
            )

    if not apply_clicked:
        return None

    updated_df, info = apply_model_list_to_allocation_df(
        current_df,
        chosen,
        pct_col=pct_col,
        replace_weights=replace_weights,
        exclude_isins=exclude_isins,
        exclude_names=exclude_names,
        contrat_label=contrat_label,
        id_contrat=id_contrat,
        eligibility_data=elig,
    )

    warnings: list[str] = []
    if info["skipped_closed"]:
        warnings.append(
            "Support(s) fermé(s) bloqué(s) à 0 % : " + ", ".join(info["skipped_closed"])
        )
    if info["blocked_unavailable"]:
        warnings.append(
            "Support(s) indisponible(s) sur ce contrat bloqué(s) à 0 % : " + ", ".join(info["blocked_unavailable"])
        )
    if info["skipped_excluded"]:
        warnings.append(
            "Support(s) exclu(s) (source) : " + ", ".join(info["skipped_excluded"])
        )

    st.session_state[f"{widget_prefix}_flash"] = {
        "success": (
            f"Liste « {chosen['nom']} » appliquée : {info['updated_existing']} support(s) "
            f"existant(s), {info['added_new']} ajouté(s) — total = {info['total_pct']:.2f} %."
        ),
        "warnings": warnings,
    }
    return updated_df, info


def merge_model_list_funds_into_available(
    available_funds_df: pd.DataFrame,
    operation_key: str = "arbitrage",
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Ajoute les fonds des listes modèles compatibles dans le DataFrame des fonds disponibles."""
    compatible = filter_model_lists_for_operation(load_model_lists(), operation_key)
    extra_rows = [
        {"Nom": str(f.get("Nom") or "").strip(), "Code ISIN": _normalize_isin(f.get("Code ISIN") or "")}
        for ml in compatible
        for f in (ml.get("fonds") or [])
        if str(f.get("Nom") or "").strip() or _normalize_isin(f.get("Code ISIN") or "")
    ]
    if extra_rows:
        df_extra = pd.DataFrame(extra_rows, columns=["Nom", "Code ISIN"])
        combined = pd.concat([available_funds_df, df_extra], ignore_index=True).drop_duplicates()
    else:
        combined = available_funds_df.copy()
    return combined, compatible


def build_fiche_invest_selection(
    available_funds_df: pd.DataFrame,
    model_list: dict[str, Any],
) -> tuple[list[str], pd.DataFrame]:
    """Prépare les labels sélectionnés et le DataFrame `Invest %` pour les fiches conseil AV/PER."""
    chosen_labels: list[str] = []
    invest_rows: list[dict[str, Any]] = []

    isin_series = (
        available_funds_df["Code ISIN"].fillna("").astype(str).str.strip().str.upper()
        if "Code ISIN" in available_funds_df.columns
        else pd.Series([], dtype=str)
    )
    name_series = (
        available_funds_df["Nom"].map(_normalize_name)
        if "Nom" in available_funds_df.columns
        else pd.Series([], dtype=str)
    )

    for f_entry in model_list.get("fonds") or []:
        nom = str(f_entry.get("Nom") or "").strip()
        isin = _normalize_isin(f_entry.get("Code ISIN") or "")
        poids = round(float(f_entry.get("Poids (%)", 0.0) or 0.0), 2)
        if not nom and not isin:
            continue

        matched_row = None
        if isin and not isin_series.empty:
            hits = available_funds_df[isin_series == isin]
            if not hits.empty:
                matched_row = hits.iloc[0]
        if matched_row is None and nom and not name_series.empty:
            hits = available_funds_df[name_series == _normalize_name(nom)]
            if not hits.empty:
                matched_row = hits.iloc[0]

        if matched_row is None:
            continue

        lbl = str(matched_row["Label"])
        if lbl not in chosen_labels:
            chosen_labels.append(lbl)
        invest_rows.append(
            {
                "Support": str(matched_row["Nom"]).strip(),
                "Code ISIN": str(matched_row["Code ISIN"]).strip(),
                "Invest %": poids,
            }
        )

    return chosen_labels, pd.DataFrame(invest_rows, columns=["Support", "Code ISIN", "Invest %"])


def render_fiche_model_list_picker(
    available_funds_df: pd.DataFrame,
    compatible_lists: list[dict[str, Any]],
    widget_prefix: str,
) -> None:
    """Affiche le sélecteur de liste modèle pour les fiches conseil AV/PER."""
    import streamlit as st

    flash = st.session_state.pop(f"{widget_prefix}_flash", None)
    if isinstance(flash, str) and flash:
        st.success(flash)

    if not compatible_lists:
        return

    c_sel, c_btn = st.columns([2.4, 1.1])
    with c_sel:
        sel_idx = st.selectbox(
            "📋 Liste de fonds type",
            options=list(range(len(compatible_lists))),
            format_func=lambda i: format_model_list_label(compatible_lists[i]),
            key=f"{widget_prefix}_sel",
        )
    with c_btn:
        st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
        if st.button("📋 Appliquer la liste", use_container_width=True, key=f"{widget_prefix}_apply"):
            chosen_ml = compatible_lists[sel_idx]
            labels, invest_df = build_fiche_invest_selection(available_funds_df, chosen_ml)
            st.session_state["arbitrage_manual_funds"] = labels
            st.session_state["arbitrage_manual_invest_df"] = invest_df
            st.session_state.pop("arbitrage_manual_invest_table", None)
            st.session_state[f"{widget_prefix}_flash"] = (
                f"Liste « {chosen_ml['nom']} » appliquée ({len(labels)} support(s))."
            )
            st.rerun()
