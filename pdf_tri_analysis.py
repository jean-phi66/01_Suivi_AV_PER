from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import math
import re
import shutil
import subprocess
from typing import Any

import pandas as pd
import PyPDF2

from config import REAL_DATA_OPERATIONS_PATH


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PDF_DIR = Path(REAL_DATA_OPERATIONS_PATH)
APICIL_OPERATIONS_FILENAME = "apicil_operations.json"

DATE_PATTERN = re.compile(r"Situation de votre contrat au\s*(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
NUMBER_PATTERN = r"([0-9\s]+,\d{2})"
CONTRACT_PATTERN = re.compile(r"N[°ºo]?\s+([A-Z0-9 ]+)\s+du\s+(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
SUBSCRIBER_PATTERN = re.compile(
    r"Situation de votre contrat au \d{2}/\d{2}/\d{4}\s*(Madame|Monsieur|Mademoiselle|Mme|M\.|Mlle)\s+([A-ZÀ-ÖØ-Ý'\- ]+)",
    re.IGNORECASE,
)
TOTAL_PATTERN = re.compile(r"TOTAL\s*" + NUMBER_PATTERN)
GROSS_PAYMENTS_PATTERN = re.compile(r"Cumul des versements bruts\s*" + NUMBER_PATTERN)
GROSS_REDEMPTIONS_PATTERN = re.compile(r"Cumul des rachats bruts\s*" + NUMBER_PATTERN)
MOVEMENTS_SECTION_PATTERN = re.compile(
    r"LISTE DES MOUVEMENTS EFFECTUES SUR VOTRE CONTRAT.*?DATE LIBELLE DU MOUVEMENT MONTANT NET \(EN €\)(.*)",
    re.S,
)
MOVEMENT_LINE_PATTERN = re.compile(r"^(\d{2}/\d{2}/\d{4})\s+(.+?)\s+(-?[0-9\s]+,\d{2})$")


@dataclass
class ParsedContract:
    file_path: Path
    contract_number: str
    contract_label: str
    subscriber_name: str
    contract_type: str
    opening_date: pd.Timestamp | None
    valuation_date: pd.Timestamp
    valuation_amount: float
    gross_payments_total: float
    gross_redemptions_total: float
    movements: pd.DataFrame
    net_contributions_total: float
    gross_rebuilt_ratio: float
    assumption_note: str


def parse_french_amount(raw_value: str | None) -> float:
    if not raw_value:
        return 0.0
    cleaned = str(raw_value).replace("\xa0", " ").replace(" ", "").replace(",", ".")
    return float(cleaned)


def _extract_text(pdf_path: Path) -> str:
    reader = PyPDF2.PdfReader(str(pdf_path))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    if DATE_PATTERN.search(text) and MOVEMENTS_SECTION_PATTERN.search(text):
        return text

    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        try:
            res = subprocess.run(
                [pdftotext_bin, "-layout", str(pdf_path), "-"],
                capture_output=True,
                text=True,
                check=True,
                timeout=20,
            )
            lines = [" ".join(line.split()) for line in res.stdout.splitlines()]
            layout_text = "\n".join(line for line in lines if line)
            if layout_text:
                return layout_text
        except Exception:
            pass

    try:
        import pypdf

        pypdf_reader = pypdf.PdfReader(str(pdf_path))
        layout_pages = []
        for page in pypdf_reader.pages:
            try:
                pg_txt = page.extract_text(extraction_mode="layout") or ""
            except TypeError:
                pg_txt = page.extract_text() or ""
            lines = [" ".join(line.split()) for line in pg_txt.splitlines()]
            layout_pages.append("\n".join(line for line in lines if line))
        fallback_text = "\n".join(p for p in layout_pages if p)
        if fallback_text:
            return fallback_text
    except Exception:
        pass

    return text


def _extract_match(pattern: re.Pattern[str], text: str, group: int = 1, default: str = "") -> str:
    match = pattern.search(text)
    if not match:
        return default
    return match.group(group).strip()


def _classify_operation_subtype(label: str, movement_type: str) -> str:
    upper = (label or "").upper()
    if movement_type == "contribution":
        if "SOUSCRIPTION" in upper or "ADHESION" in upper:
            return "Souscription / Adhésion"
        if "PROGRAM" in upper or "PROG" in upper:
            return "Versement programmé"
        return "Versement libre"
    if movement_type == "arbitrage":
        if "FUSION" in upper or "ABSORPTION" in upper:
            return "Fusion / Absorption"
        if "PROGRESSIF" in upper or "PROG" in upper:
            return "Arbitrage invest. progressif"
        return "Arbitrage libre"
    if movement_type == "redemption":
        return "Rachat"
    return "Autre"


def _merge_wrapped_movement_lines(raw_text: str) -> list[str]:
    """Reconstitue les lignes de mouvements coupées sur deux lignes dans les PDF Suravenir."""
    raw_lines = [" ".join(line.split()) for line in raw_text.splitlines()]
    merged: list[str] = []
    date_start_re = re.compile(r"^\d{2}/\d{2}/\d{4}\b")
    amount_end_re = re.compile(r"-?[0-9\s]+,\d{2}$")

    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        if not line:
            i += 1
            continue
        if date_start_re.match(line) and not amount_end_re.search(line) and i + 1 < len(raw_lines):
            nxt = raw_lines[i + 1]
            if nxt and not date_start_re.match(nxt) and amount_end_re.search(nxt):
                # Insérer un espace avant un montant négatif collé au libellé (ex: CONTRAT-2,80)
                nxt_fixed = re.sub(r"([A-Za-zÀ-ÖØ-öø-ÿ])(-?[0-9\s]+,\d{2})$", r"\1 \2", nxt)
                merged.append(f"{line} {nxt_fixed}")
                i += 2
                continue
        merged.append(line)
        i += 1
    return merged


def _parse_movements(text: str, valuation_date: pd.Timestamp) -> pd.DataFrame:
    section_match = MOVEMENTS_SECTION_PATTERN.search(text)
    if not section_match:
        return pd.DataFrame(columns=["date", "label", "amount_net", "movement_type", "operation_subtype", "include_in_irr"])

    rows: list[dict[str, object]] = []
    for line in _merge_wrapped_movement_lines(section_match.group(1)):
        if not line:
            continue
        match = MOVEMENT_LINE_PATTERN.match(line)
        if not match:
            continue

        movement_date = pd.to_datetime(match.group(1), dayfirst=True, errors="coerce")
        if pd.isna(movement_date) or movement_date > valuation_date:
            continue

        label = match.group(2).strip()
        amount_net = parse_french_amount(match.group(3))
        upper_label = label.upper()

        movement_type = "other"
        include_in_irr = False
        if "ARBITRAGE" in upper_label:
            movement_type = "arbitrage"
        elif "BONUS" in upper_label:
            # Ex: "BONUS VERSEMENT FDS EUR DU CONTR" = bonus de rendement du fonds euros,
            # assimile a une revalorisation (pas un apport du client).
            movement_type = "ignored_fee"
        elif "RACHAT" in upper_label:
            movement_type = "redemption"
            include_in_irr = True
        elif "VERSEMENT" in upper_label or "SOUSCRIPTION" in upper_label or "ADHESION" in upper_label:
            movement_type = "contribution"
            include_in_irr = True
        elif (
            ("PRELEV" in upper_label or "PRLV" in upper_label)
            and ("PROGRAM" in upper_label or "PROG" in upper_label)
            and amount_net > 0
        ):
            # Certains releves libellent les versements programmes comme des prelevements programmes.
            movement_type = "contribution"
            include_in_irr = True
        elif "FRAIS" in upper_label or "REVALORISATION" in upper_label or "PRELEV" in upper_label:
            movement_type = "ignored_fee"

        rows.append(
            {
                "date": movement_date.normalize(),
                "label": label,
                "amount_net": amount_net,
                "movement_type": movement_type,
                "operation_subtype": _classify_operation_subtype(label, movement_type),
                "include_in_irr": include_in_irr,
            }
        )

    if not rows:
        return pd.DataFrame(columns=["date", "label", "amount_net", "movement_type", "operation_subtype", "include_in_irr"])

    return pd.DataFrame(rows).sort_values(["date", "label"]).reset_index(drop=True)


def _detect_contract_type(contract_label: str, contract_number: str) -> str:
    label = (contract_label or "").upper()
    number = (contract_number or "").upper()

    if "RETRAITE" in label or " PER" in label or label.startswith("PER"):
        return "PER"
    if "AVENIR" in label or "ASSURANCE VIE" in label or "VIE" in label:
        return "AV"
    if number.startswith("B7"):
        return "PER"
    if number.startswith("9E"):
        return "AV"
    return "Inconnu"


def _extract_subscriber_name(text: str) -> str:
    match = SUBSCRIBER_PATTERN.search(text)
    if match:
        civilite = match.group(1).strip().title()
        nom = " ".join(match.group(2).split()).title()
        return f"{civilite} {nom}"

    # Fallback: civilite + nom dans les lignes d'en-tete (haut droite du releve)
    fallback = re.search(
        r"(Madame|Monsieur|Mademoiselle|Mme|M\.|Mlle)\s+([A-ZÀ-ÖØ-Ý'\- ]{2,})",
        text,
        re.IGNORECASE,
    )
    if fallback:
        civilite = fallback.group(1).strip().title()
        nom = " ".join(fallback.group(2).split()).title()
        return f"{civilite} {nom}"

    return "Souscripteur inconnu"


def _extract_contract_label(text: str, pdf_path: Path) -> str:
    prefix = text.split("N°", 1)[0]
    upper_prefix = prefix.upper()

    if "PERTINENCE RETRAITE" in upper_prefix:
        return "PERTINENCE RETRAITE"
    if "CRISTALLIANCE AVENIR" in upper_prefix:
        return "CRISTALLIANCE AVENIR"

    lines = [line.strip() for line in prefix.splitlines() if line.strip()]
    for line in lines:
        if "Réf::" in line or "Ref::" in line or "REF::" in line:
            candidate = line.split("::", 1)[-1].strip()
            if candidate:
                # Garder la partie finale souvent egale au nom du contrat.
                tokens = candidate.split()
                if len(tokens) >= 2:
                    return " ".join(tokens[-2:]).upper()
                return candidate.upper()

    return pdf_path.stem


def parse_contract_pdf(pdf_path: Path) -> ParsedContract:
    text = _extract_text(pdf_path)

    valuation_date_raw = _extract_match(DATE_PATTERN, text)
    if not valuation_date_raw:
        raise ValueError(f"Date de valorisation introuvable dans {pdf_path.name}")
    valuation_date = pd.to_datetime(valuation_date_raw, dayfirst=True)

    contract_match = CONTRACT_PATTERN.search(text)
    contract_number = contract_match.group(1).replace(" ", "") if contract_match else pdf_path.stem
    opening_date = pd.to_datetime(contract_match.group(2), dayfirst=True) if contract_match else None

    contract_label = _extract_contract_label(text, pdf_path)

    subscriber_name = _extract_subscriber_name(text)
    contract_type = _detect_contract_type(contract_label, contract_number)

    valuation_amount = parse_french_amount(_extract_match(TOTAL_PATTERN, text))
    gross_payments_total = parse_french_amount(_extract_match(GROSS_PAYMENTS_PATTERN, text))
    gross_redemptions_total = parse_french_amount(_extract_match(GROSS_REDEMPTIONS_PATTERN, text))

    movements = _parse_movements(text, valuation_date)
    net_contributions_total = movements.loc[movements["movement_type"] == "contribution", "amount_net"].sum()
    gross_rebuilt_ratio = gross_payments_total / net_contributions_total if net_contributions_total > 0 and gross_payments_total > 0 else 1.0
    assumption_note = ""

    if not movements.empty:
        movements = movements.copy()
        movements["amount_gross"] = movements["amount_net"]
        contribution_mask = movements["movement_type"] == "contribution"
        if contribution_mask.any() and gross_payments_total > 0 and net_contributions_total > 0:
            movements.loc[contribution_mask, "amount_gross"] = (
                movements.loc[contribution_mask, "amount_net"] * gross_rebuilt_ratio
            )
            if not math.isclose(gross_rebuilt_ratio, 1.0, rel_tol=1e-6, abs_tol=1e-6):
                assumption_note = (
                    "Les versements bruts sont reconstitues au prorata des versements nets car le releve ne detaille "
                    "pas les frais d'entree par operation."
                )
        redemption_mask = movements["movement_type"] == "redemption"
        if redemption_mask.any() and gross_redemptions_total > 0:
            net_redemptions_total = movements.loc[redemption_mask, "amount_net"].sum()
            if net_redemptions_total > 0:
                redemption_ratio = gross_redemptions_total / net_redemptions_total
                movements.loc[redemption_mask, "amount_gross"] = (
                    movements.loc[redemption_mask, "amount_net"] * redemption_ratio
                )
        movements["fees_amount"] = 0.0
        movements["fees_rate"] = 0.0
        if contribution_mask.any():
            movements.loc[contribution_mask, "fees_amount"] = (
                movements.loc[contribution_mask, "amount_gross"] - movements.loc[contribution_mask, "amount_net"]
            )
            valid_gross = contribution_mask & (movements["amount_gross"] > 0)
            movements.loc[valid_gross, "fees_rate"] = (
                movements.loc[valid_gross, "fees_amount"] / movements.loc[valid_gross, "amount_gross"]
            )
    else:
        movements["amount_gross"] = pd.Series(dtype=float)
        movements["fees_amount"] = pd.Series(dtype=float)
        movements["fees_rate"] = pd.Series(dtype=float)

    return ParsedContract(
        file_path=pdf_path,
        contract_number=contract_number,
        contract_label=contract_label,
        subscriber_name=subscriber_name,
        contract_type=contract_type,
        opening_date=opening_date,
        valuation_date=valuation_date.normalize(),
        valuation_amount=valuation_amount,
        gross_payments_total=gross_payments_total,
        gross_redemptions_total=gross_redemptions_total,
        movements=movements,
        net_contributions_total=net_contributions_total,
        gross_rebuilt_ratio=gross_rebuilt_ratio,
        assumption_note=assumption_note,
    )


def xirr(cashflows: list[tuple[pd.Timestamp, float]]) -> float | None:
    dated_cashflows = [(pd.Timestamp(flow_date), float(amount)) for flow_date, amount in cashflows if amount != 0]
    if len(dated_cashflows) < 2:
        return None

    amounts = [amount for _date, amount in dated_cashflows]
    if not any(amount < 0 for amount in amounts) or not any(amount > 0 for amount in amounts):
        return None

    base_date = min(flow_date for flow_date, _amount in dated_cashflows)

    def npv(rate: float) -> float:
        total = 0.0
        for flow_date, amount in dated_cashflows:
            years = (flow_date - base_date).days / 365.25
            total += amount / ((1.0 + rate) ** years)
        return total

    low = -0.9999
    high = 0.10
    npv_low = npv(low)
    npv_high = npv(high)

    for _ in range(60):
        if npv_low == 0:
            return low
        if npv_high == 0:
            return high
        if npv_low * npv_high < 0:
            break
        high = high * 2 + 0.10
        if high > 1_000:
            return None
        npv_high = npv(high)
    else:
        return None

    for _ in range(200):
        mid = (low + high) / 2
        npv_mid = npv(mid)
        if abs(npv_mid) < 1e-8:
            return mid
        if npv_low * npv_mid < 0:
            high = mid
            npv_high = npv_mid
        else:
            low = mid
            npv_low = npv_mid

    return (low + high) / 2


def build_cashflows(contract: ParsedContract, amount_column: str) -> list[tuple[pd.Timestamp, float]]:
    cashflows: list[tuple[pd.Timestamp, float]] = []
    if not contract.movements.empty:
        for row in contract.movements.itertuples(index=False):
            if row.movement_type == "contribution":
                cashflows.append((row.date, -float(getattr(row, amount_column))))
            elif row.movement_type == "redemption":
                cashflows.append((row.date, float(getattr(row, amount_column))))
    cashflows.append((contract.valuation_date, contract.valuation_amount))
    return cashflows


def build_cashflows_until(
    movements: pd.DataFrame,
    valuation_date: pd.Timestamp,
    valuation_amount: float,
    amount_column: str,
) -> list[tuple[pd.Timestamp, float]]:
    valuation_ts = pd.Timestamp(valuation_date).normalize()
    cashflows: list[tuple[pd.Timestamp, float]] = []

    if movements is not None and not movements.empty:
        filtered = movements.loc[movements["date"] <= valuation_ts]
        for row in filtered.itertuples(index=False):
            amount = float(getattr(row, amount_column, 0.0) or 0.0)
            if row.movement_type == "contribution":
                cashflows.append((pd.Timestamp(row.date).normalize(), -amount))
            elif row.movement_type == "redemption":
                cashflows.append((pd.Timestamp(row.date).normalize(), amount))

    cashflows.append((valuation_ts, float(valuation_amount)))
    return cashflows


def compute_tri_at_valuation(
    movements: pd.DataFrame,
    valuation_date: pd.Timestamp,
    valuation_amount: float,
    amount_column: str,
) -> float | None:
    return xirr(build_cashflows_until(movements, valuation_date, valuation_amount, amount_column))


def analyze_contract_pdf(pdf_path: Path) -> dict[str, object]:
    contract = parse_contract_pdf(pdf_path)
    tri_net = xirr(build_cashflows(contract, "amount_net"))
    tri_gross = xirr(build_cashflows(contract, "amount_gross"))

    arbitrages_count = 0
    versements_count = 0
    if not contract.movements.empty:
        arbitrages_count = int((contract.movements["movement_type"] == "arbitrage").sum())
        versements_count = int((contract.movements["movement_type"] == "contribution").sum())

    return {
        "file_name": contract.file_path.name,
        "file_path": str(contract.file_path),
        "contract_number": contract.contract_number,
        "contract_label": contract.contract_label,
        "subscriber_name": contract.subscriber_name,
        "contract_type": contract.contract_type,
        "opening_date": contract.opening_date,
        "valuation_date": contract.valuation_date,
        "valuation_amount": contract.valuation_amount,
        "gross_payments_total": contract.gross_payments_total,
        "net_payments_total": contract.net_contributions_total,
        "tri_net": tri_net,
        "tri_gross": tri_gross,
        "movements": contract.movements,
        "assumption_note": contract.assumption_note,
        "arbitrages_count": arbitrages_count,
        "versements_count": versements_count,
        "source": "suravenir_pdf",
    }


def _apicil_detect_contract_type(detail: dict[str, Any], list_item: dict[str, Any]) -> str:
    raw = " ".join(
        str(x or "")
        for x in (
            detail.get("typeProduit"),
            detail.get("cadreFiscal"),
            detail.get("nomContrat"),
            list_item.get("codeTypeProduit"),
            list_item.get("typeProduit"),
            list_item.get("produit"),
        )
    ).upper()
    if "PER" in raw or "RETRAITE" in raw:
        return "PER"
    if "AV" in raw.split() or "ASSURANCE" in raw or "VIE" in raw:
        return "AV"
    return "Inconnu"


def _apicil_extract_subscriber_name(detail: dict[str, Any], list_item: dict[str, Any]) -> str:
    sub = detail.get("souscripteur") if isinstance(detail.get("souscripteur"), dict) else {}
    civilite = str(sub.get("libelleCivilite") or sub.get("civilite") or "").strip().title()
    nom = str(sub.get("nom") or list_item.get("nom") or "").strip().title()
    prenom = str(sub.get("prenom") or list_item.get("prenom") or "").strip().title()
    full_name = " ".join(part for part in (civilite, nom, prenom) if part).strip()
    return full_name or "Souscripteur inconnu"


def parse_apicil_contract_record(
    record: dict[str, Any],
    source_path: Path,
) -> tuple[ParsedContract, dict[str, Any]]:
    """Convertit un contrat brut issu d'`apicil_operations.json` en `ParsedContract` + métriques APICIL."""
    detail = record.get("detail") if isinstance(record.get("detail"), dict) else {}
    list_item = record.get("list_item") if isinstance(record.get("list_item"), dict) else {}
    indicateurs = record.get("indicateurs") if isinstance(record.get("indicateurs"), dict) else {}
    mouvements = record.get("mouvements") if isinstance(record.get("mouvements"), list) else []

    contract_number = str(
        record.get("contratId") or detail.get("contratId") or list_item.get("contratId") or ""
    ).strip()
    if not contract_number:
        raise ValueError("Identifiant contrat APICIL manquant dans apicil_operations.json")

    contract_label = str(detail.get("nomContrat") or list_item.get("produit") or f"APICIL {contract_number}").strip()
    subscriber_name = _apicil_extract_subscriber_name(detail, list_item)
    contract_type = _apicil_detect_contract_type(detail, list_item)

    opening_raw = detail.get("dateEncaissement") or detail.get("dateEffet") or detail.get("dateCreation")
    opening_date = pd.to_datetime(opening_raw, errors="coerce") if opening_raw else None
    if opening_date is not None and pd.isna(opening_date):
        opening_date = None
    elif opening_date is not None:
        opening_date = opening_date.normalize()

    val_date_raw = detail.get("dateValorisationEncours") or record.get("fetched_at")
    valuation_date = pd.to_datetime(val_date_raw, errors="coerce")
    if pd.isna(valuation_date):
        valuation_date = pd.Timestamp.today()
    valuation_date = valuation_date.tz_localize(None).normalize() if valuation_date.tzinfo else valuation_date.normalize()

    valuation_amount_raw = detail.get("montantEncours")
    if valuation_amount_raw is None:
        valuation_amount_raw = list_item.get("encours")
    valuation_amount = round(float(valuation_amount_raw or 0.0), 2)

    rows: list[dict[str, Any]] = []
    for mv in mouvements:
        if not isinstance(mv, dict):
            continue
        raw_label = str(mv.get("typeOperation") or mv.get("typeMouvement") or "").strip()
        upper_label = raw_label.upper()
        if not raw_label or "ENCOURS ANNUEL" in upper_label:
            continue

        mv_date = pd.to_datetime(mv.get("dateOperation"), errors="coerce")
        if pd.isna(mv_date):
            continue
        mv_date = mv_date.normalize()
        if mv_date > valuation_date:
            continue

        raw_amount = float(mv.get("montantOperation") or 0.0)
        subs = mv.get("sousOperations") if isinstance(mv.get("sousOperations"), list) else []

        movement_type = "other"
        operation_subtype = "Autre"
        include_in_irr = False
        amount_gross = round(raw_amount, 2)
        amount_net = round(raw_amount, 2)
        fees_amount = 0.0
        fees_rate = 0.0

        if (
            "VERSEMENT" in upper_label
            or "SOUSCRIPTION" in upper_label
            or "ADHESION" in upper_label
            or "ADHÉSION" in upper_label
            or ("TRANSFERT" in upper_label and "SORTANT" not in upper_label and raw_amount > 0)
        ):
            movement_type = "contribution"
            include_in_irr = True
            amount_gross = round(abs(raw_amount), 2)

            fee_subs = [
                abs(float(so.get("montantOperation") or 0.0))
                for so in subs
                if isinstance(so, dict)
                and "FRAIS" in str(so.get("typeOperation") or so.get("typeMouvement") or "").upper()
            ]
            alloc_subs = [
                float(so.get("montantOperation") or 0.0)
                for so in subs
                if isinstance(so, dict)
                and "FRAIS" not in str(so.get("typeOperation") or so.get("typeMouvement") or "").upper()
                and float(so.get("montantOperation") or 0.0) > 0
            ]
            fees_amount = round(sum(fee_subs), 2)
            if alloc_subs:
                amount_net = round(sum(alloc_subs), 2)
            else:
                amount_net = round(max(amount_gross - fees_amount, 0.0), 2)
            if fees_amount == 0.0 and amount_gross > amount_net > 0:
                fees_amount = round(amount_gross - amount_net, 2)
            fees_rate = (fees_amount / amount_gross) if amount_gross > 0 else 0.0

            if "INITIAL" in upper_label or "SOUSCRIPTION" in upper_label or "ADHESION" in upper_label or "ADHÉSION" in upper_label:
                operation_subtype = "Souscription / Adhésion"
            elif "PROGRAM" in upper_label:
                operation_subtype = "Versement programmé"
            elif "TRANSFERT" in upper_label:
                operation_subtype = "Transfert entrant"
            else:
                operation_subtype = "Versement libre"

        elif "RACHAT" in upper_label or ("TRANSFERT" in upper_label and ("SORTANT" in upper_label or raw_amount < 0)):
            movement_type = "redemption"
            include_in_irr = True
            amount_gross = round(abs(raw_amount), 2)
            amount_net = amount_gross
            fees_amount = 0.0
            fees_rate = 0.0
            operation_subtype = "Transfert sortant" if "TRANSFERT" in upper_label else "Rachat"

        elif "ARBITRAGE" in upper_label or "OST" in upper_label or "FUSION" in upper_label or "SPLIT" in upper_label:
            movement_type = "arbitrage"
            include_in_irr = False
            amount_gross = round(abs(raw_amount), 2)
            amount_net = amount_gross
            fee_subs = [
                abs(float(so.get("montantOperation") or 0.0))
                for so in subs
                if isinstance(so, dict)
                and "FRAIS" in str(so.get("typeOperation") or so.get("typeMouvement") or "").upper()
            ]
            fees_amount = round(sum(fee_subs), 2)
            fees_rate = (fees_amount / amount_gross) if amount_gross > 0 else 0.0
            if "OST" in upper_label or "FUSION" in upper_label or "SPLIT" in upper_label:
                operation_subtype = "Fusion / Absorption"
            elif "PROGRESSIF" in upper_label or "PROG" in upper_label:
                operation_subtype = "Arbitrage invest. progressif"
            else:
                operation_subtype = "Arbitrage libre"

        elif (
            "FRAIS" in upper_label
            or "INTERET" in upper_label
            or "INTÉRÊT" in upper_label
            or "PRELEVEMENT" in upper_label
            or "PRÉLÈVEMENT" in upper_label
            or "COUPON" in upper_label
            or "PARTICIPATION" in upper_label
        ):
            movement_type = "ignored_fee"
            include_in_irr = False
            val = round(raw_amount, 2)
            amount_gross = val
            amount_net = val
            fees_amount = round(abs(val), 2) if "FRAIS" in upper_label else 0.0
            fees_rate = 0.0
            if "FRAIS" in upper_label and "GESTION" in upper_label and "UC" in upper_label:
                operation_subtype = "Frais de gestion UC"
            elif "FRAIS" in upper_label and "GESTION" in upper_label and "EURO" in upper_label:
                operation_subtype = "Frais de gestion Fonds €"
            elif "INTERET" in upper_label or "INTÉRÊT" in upper_label:
                operation_subtype = "Intérêts bruts Fonds €"
            elif "PRELEVEMENT" in upper_label or "PRÉLÈVEMENT" in upper_label:
                operation_subtype = "Prélèvements sociaux"
            elif "COUPON" in upper_label:
                operation_subtype = "Détachement de coupon"
            else:
                operation_subtype = "Autre"

        rows.append(
            {
                "date": mv_date,
                "label": raw_label,
                "amount_net": float(amount_net),
                "amount_gross": float(amount_gross),
                "fees_amount": float(fees_amount),
                "fees_rate": float(fees_rate),
                "movement_type": movement_type,
                "operation_subtype": operation_subtype,
                "include_in_irr": include_in_irr,
            }
        )

    columns = [
        "date",
        "label",
        "amount_net",
        "amount_gross",
        "fees_amount",
        "fees_rate",
        "movement_type",
        "operation_subtype",
        "include_in_irr",
    ]
    if rows:
        movements = pd.DataFrame(rows).sort_values(["date", "label"]).reset_index(drop=True)
    else:
        movements = pd.DataFrame(columns=columns)

    contrib_mask = movements["movement_type"] == "contribution"
    redemp_mask = movements["movement_type"] == "redemption"

    gross_payments_total = round(float(movements.loc[contrib_mask, "amount_gross"].sum()), 2) if not movements.empty else 0.0
    net_contributions_total = round(float(movements.loc[contrib_mask, "amount_net"].sum()), 2) if not movements.empty else 0.0
    gross_redemptions_total = round(float(movements.loc[redemp_mask, "amount_gross"].sum()), 2) if not movements.empty else 0.0

    if gross_payments_total == 0.0 and indicateurs:
        vi = float(indicateurs.get("versementInitial") or 0.0)
        vc = float(indicateurs.get("cumulVersementComplementaire") or 0.0)
        if vi + vc > 0:
            gross_payments_total = round(vi + vc, 2)

    gross_rebuilt_ratio = (
        gross_payments_total / net_contributions_total
        if net_contributions_total > 0 and gross_payments_total > 0
        else 1.0
    )

    frais_entree_total = round(float(movements.loc[contrib_mask, "fees_amount"].sum()), 2) if not movements.empty else 0.0
    frais_gestion_uc_total = (
        round(float(movements.loc[movements["operation_subtype"] == "Frais de gestion UC", "amount_net"].abs().sum()), 2)
        if not movements.empty
        else 0.0
    )
    frais_gestion_euro_total = (
        round(float(movements.loc[movements["operation_subtype"] == "Frais de gestion Fonds €", "amount_net"].abs().sum()), 2)
        if not movements.empty
        else 0.0
    )
    interets_fonds_euros_bruts = (
        round(float(movements.loc[movements["operation_subtype"] == "Intérêts bruts Fonds €", "amount_net"].sum()), 2)
        if not movements.empty
        else 0.0
    )
    prelevements_sociaux_total = (
        round(float(movements.loc[movements["operation_subtype"] == "Prélèvements sociaux", "amount_net"].abs().sum()), 2)
        if not movements.empty
        else 0.0
    )
    interets_fonds_euros_nets = round(
        interets_fonds_euros_bruts - frais_gestion_euro_total - prelevements_sociaux_total,
        2,
    )

    parsed = ParsedContract(
        file_path=source_path,
        contract_number=contract_number,
        contract_label=contract_label,
        subscriber_name=subscriber_name,
        contract_type=contract_type,
        opening_date=opening_date,
        valuation_date=valuation_date,
        valuation_amount=valuation_amount,
        gross_payments_total=gross_payments_total,
        gross_redemptions_total=gross_redemptions_total,
        movements=movements,
        net_contributions_total=net_contributions_total,
        gross_rebuilt_ratio=gross_rebuilt_ratio,
        assumption_note="",
    )

    extra_metrics = {
        "frais_entree_total": frais_entree_total,
        "frais_gestion_uc_total": frais_gestion_uc_total,
        "frais_gestion_euro_total": frais_gestion_euro_total,
        "interets_fonds_euros_bruts": interets_fonds_euros_bruts,
        "prelevements_sociaux_total": prelevements_sociaux_total,
        "interets_fonds_euros_nets": interets_fonds_euros_nets,
        "taux_frais_versement": detail.get("tauxFraisVersement"),
        "taux_frais_gestion_uc": detail.get("tauxFraisEncoursUniteCompte"),
        "taux_frais_gestion_euro": detail.get("tauxFraisEncoursFondsEuro"),
        "apicil_fetched_at": record.get("fetched_at"),
    }
    return parsed, extra_metrics


def analyze_apicil_operations_file(json_path: Path) -> list[dict[str, object]]:
    """Analyse tous les contrats présents dans `apicil_operations.json` au même format que les PDF Suravenir."""
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    records = payload.get("contracts") if isinstance(payload, dict) else []
    if not isinstance(records, list):
        return []

    analyses: list[dict[str, object]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        try:
            contract, extra_metrics = parse_apicil_contract_record(rec, json_path)
            tri_net = xirr(build_cashflows(contract, "amount_net"))
            tri_gross = xirr(build_cashflows(contract, "amount_gross"))
            arbitrages_count = (
                int((contract.movements["movement_type"] == "arbitrage").sum())
                if not contract.movements.empty
                else 0
            )
            versements_count = (
                int((contract.movements["movement_type"] == "contribution").sum())
                if not contract.movements.empty
                else 0
            )
            analyses.append(
                {
                    "file_name": f"{json_path.name}#{contract.contract_number}",
                    "file_path": str(json_path),
                    "contract_number": contract.contract_number,
                    "contract_label": contract.contract_label,
                    "subscriber_name": contract.subscriber_name,
                    "contract_type": contract.contract_type,
                    "opening_date": contract.opening_date,
                    "valuation_date": contract.valuation_date,
                    "valuation_amount": contract.valuation_amount,
                    "gross_payments_total": contract.gross_payments_total,
                    "net_payments_total": contract.net_contributions_total,
                    "tri_net": tri_net,
                    "tri_gross": tri_gross,
                    "movements": contract.movements,
                    "assumption_note": contract.assumption_note,
                    "arbitrages_count": arbitrages_count,
                    "versements_count": versements_count,
                    "source": "apicil_api",
                    **extra_metrics,
                }
            )
        except Exception as exc:
            analyses.append(
                {
                    "file_name": json_path.name,
                    "file_path": str(json_path),
                    "contract_number": str(rec.get("contratId") or ""),
                    "source": "apicil_api",
                    "error": str(exc),
                }
            )
    return analyses


def analyze_directory(pdf_dir: Path = DEFAULT_PDF_DIR) -> list[dict[str, object]]:
    if not pdf_dir.exists():
        return []

    analyses: list[dict[str, object]] = []
    for pdf_path in sorted(pdf_dir.glob("*.pdf")):
        try:
            analyses.append(analyze_contract_pdf(pdf_path))
        except Exception as exc:
            analyses.append(
                {
                    "file_name": pdf_path.name,
                    "file_path": str(pdf_path),
                    "error": str(exc),
                }
            )

    apicil_path = pdf_dir / APICIL_OPERATIONS_FILENAME
    if apicil_path.exists():
        try:
            analyses.extend(analyze_apicil_operations_file(apicil_path))
        except Exception as exc:
            analyses.append(
                {
                    "file_name": apicil_path.name,
                    "file_path": str(apicil_path),
                    "source": "apicil_api",
                    "error": str(exc),
                }
            )
    return analyses
