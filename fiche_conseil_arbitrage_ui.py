"""Composant réutilisable de génération des Fiches Conseil Arbitrage (Assurance-Vie & PER)
et d'extraction Gemini d'un tableau d'arbitrage PDF.
"""

from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
import re
import urllib.error
import urllib.request
import zlib

import PyPDF2
from pdfrw import PdfDict, PdfName, PdfObject, PdfReader, PdfString, PdfWriter

from config import MANDATAIRE_FILE


def _get_st():
    import streamlit as st
    return st, st.session_state

BASE_DIR = Path(__file__).resolve().parent
AV_TEMPLATE_PATH = BASE_DIR / "pdf" / "AV" / "Fiche Conseil Assurance Vie Arbitrage 03-25.pdf"
PER_TEMPLATE_PATH = BASE_DIR / "pdf" / "PER" / "Fiche Conseil Vierge Courtage PPv3.pdf"

AV_OBJECTIVE_FIELD_MAP = {
    "Optimiser sa fiscalite": "obj1",
    "Optimiser la rentabilite de ses placements": "obj2",
    "Aider ses enfants": "obj3",
    "Proteger le conjoint survivant": "obj4",
    "Proteger ses proches": "obj5",
    "Preparer sa retraite": "obj6",
    "Financer un achat immobilier": "obj7",
    "Preparer la transmission de son patrimoine": "obj8",
    "Preparer la transmission de son entreprise": "obj9",
    "Obtenir des revenus complementaires": "obj10",
    "Se constituer un patrimoine": "obj11",
    "Se constituer une epargne de precaution": "obj12",
    "Placer des liquidites a court terme": "obj13",
    "Se premunir contre les accidents de la vie": "obj15",
}

PER_OBJECTIVE_FIELD_MAP = {
    "Optimiser sa fiscalite": "cac_objectif_1[0]",
    "Optimiser la rentabilite de ses placements": "cac_objectif_2[0]",
    "Aider ses enfants": "cac_objectif_3[0]",
    "Proteger le conjoint survivant": "cac_objectif_4[0]",
    "Proteger ses proches": "cac_objectif_5[0]",
    "Preparer sa retraite": "cac_objectif_6[0]",
    "Financer un achat immobilier": "cac_objectif_7[0]",
    "Preparer la transmission de son patrimoine": "cac_objectif_8[0]",
    "Preparer la transmission de son entreprise": "cac_objectif_9[0]",
    "Obtenir des revenus complementaires": "cac_objectif_10[0]",
    "Se constituer un patrimoine": "cac_objectif_11[0]",
    "Se constituer une epargne de precaution": "cac_objectif_12[0]",
    "Placer des liquidites a court terme": "cac_objectif_13[0]",
    "Se premunir contre les accidents de la vie": "cac_objectif_14[0]",
}

PER_HORIZON_RETIREMENT_VALUE = "/5"
PROFILE_BALANCED_VALUE = "/3"


def is_per_envelope(enveloppe: str = "", contrat: str = "") -> bool:
    """Retourne True si l'enveloppe ou le libellé de contrat correspond à un PER."""
    env_up = str(enveloppe or "").upper()
    ctr_up = str(contrat or "").upper()
    return ("PER" in env_up and "ASSURANCE" not in env_up) or ("PER" in ctr_up and "AV" not in env_up and "ASSURANCE" not in env_up)


def is_av_envelope(enveloppe: str = "", contrat: str = "") -> bool:
    """Retourne True si l'enveloppe correspond à une Assurance-Vie."""
    env_up = str(enveloppe or "").upper()
    return "AV" in env_up or "ASSURANCE" in env_up or "CAPITALISATION" in env_up


def _normalize_label(value: str) -> str:
    return "".join(ch.lower() for ch in str(value or "") if ch.isalnum() or ch.isspace()).strip()


def _safe_key(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]+", "_", str(value or "default")).strip("_") or "default"


def _split_client_name(full_name: str) -> tuple[str, str]:
    if not full_name:
        return "", ""
    parts = str(full_name).split()
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _file_safe_name(value: str) -> str:
    cleaned = _normalize_label(value).replace(" ", "_")
    return cleaned or "investisseur"


def _load_mandataire_defaults() -> dict:
    if not MANDATAIRE_FILE.exists():
        return {}
    try:
        with MANDATAIRE_FILE.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def call_gemini_extract_arbitrage(pdf_bytes: bytes, api_key: str, model_name: str = "gemini-2.5-flash") -> dict:
    """Extrait les lignes de désinvestissement / investissement depuis un PDF via Gemini."""
    prompt = (
        "Extrais les donnees d'arbitrage de ce document. "
        "Commence par extraire chaque ligne du tableau avec les colonnes : "
        "'nom', 'isin', 'situation_actuelle', 'desinvestissement', 'investissement', 'situation_cible'. "
        "Les pourcentages doivent etre des nombres reels (utilise null si la cellule est vide ou '-'). "
        "Affiche uniquement un objet JSON avec une cle 'lignes' (liste d'objets). "
        "Ensuite, pour construire les listes d'arbitrage : "
        "- 'desinvestissements' = lignes avec desinvestissement non nul. "
        "- 'investissements' = lignes avec investissement non nul. "
        "Ne pas utiliser 'situation_actuelle' ni 'situation_cible' pour arbitrer."
    )

    body = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inline_data": {
                            "mime_type": "application/pdf",
                            "data": base64.b64encode(pdf_bytes).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "response_mime_type": "application/json",
        },
    }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + model_name
        + ":generateContent?key="
        + api_key
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Erreur Gemini: {exc.code} {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Erreur Gemini: {exc.reason}") from exc

    payload = json.loads(raw)
    candidates = payload.get("candidates", [])
    if not candidates:
        raise RuntimeError("Aucune reponse Gemini.")
    parts = candidates[0].get("content", {}).get("parts", [])
    if not parts:
        raise RuntimeError("Reponse Gemini invalide.")

    text = parts[0].get("text", "")
    if not text:
        raise RuntimeError("Reponse Gemini vide.")

    data = json.loads(text)
    if "desinvestissements" in data and "investissements" in data:
        return data

    lignes = data.get("lignes", [])
    desinvestissements = []
    investissements = []
    for row in lignes:
        name = row.get("nom")
        isin = row.get("isin")
        des = row.get("desinvestissement")
        inv = row.get("investissement")
        if des not in (None, 0, "", "-"):
            desinvestissements.append({"nom": name, "isin": isin, "pourcentage": float(des)})
        if inv not in (None, 0, "", "-"):
            investissements.append({"nom": name, "isin": isin, "pourcentage": float(inv)})

    return {"desinvestissements": desinvestissements, "investissements": investissements}


def list_gemini_models(api_key: str) -> list[str]:
    """Liste les identifiants de modèles Gemini disponibles pour la clé API."""
    url = "https://generativelanguage.googleapis.com/v1beta/models?key=" + api_key
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Erreur Gemini: {exc.code} {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Erreur Gemini: {exc.reason}") from exc

    payload = json.loads(raw)
    models = payload.get("models", [])
    names = [m.get("name", "") for m in models if m.get("name")]
    return [name.replace("models/", "") for name in names]


def rows_from_gemini_extraction(data: dict, key: str, percent_col: str) -> list[dict]:
    """Convertit un résultat d'extraction Gemini en lignes `[{Support, Code ISIN, <percent_col>}]`."""
    rows: list[dict] = []
    items = (data or {}).get(key, []) or []
    if items:
        key_name = "desinvestissement" if "Desinvest" in percent_col else "investissement"
        for item in items:
            pct = item.get("pourcentage")
            if pct is None:
                pct = item.get(key_name)
            if pct is None:
                continue
            rows.append(
                {
                    "Support": (item.get("nom") or "").strip(),
                    "Code ISIN": (item.get("isin") or "").strip().upper(),
                    percent_col: float(pct),
                }
            )
        return rows

    lignes = (data or {}).get("lignes", []) or []
    if lignes:
        key_name = "desinvestissement" if "Desinvest" in percent_col else "investissement"
        for row in lignes:
            pct = row.get(key_name)
            if pct in (None, 0, "", "-"):
                continue
            rows.append(
                {
                    "Support": (row.get("nom") or "").strip(),
                    "Code ISIN": (row.get("isin") or "").strip().upper(),
                    percent_col: float(pct),
                }
            )
    return rows


def _load_pdf_choice_options(template_path: Path, field_name: str) -> list[tuple[str, str]]:
    if not template_path.exists():
        return []
    with template_path.open("rb") as handle:
        reader = PyPDF2.PdfReader(handle)
        fields = reader.get_fields() or {}
        field = fields.get(field_name, {})
        options = field.get("/Opt") or []
    cleaned = []
    for opt in options:
        if isinstance(opt, (list, tuple)) and len(opt) == 2:
            value, label = opt
        else:
            value = opt
            label = opt
        cleaned.append((str(label).strip(), str(value).strip()))
    return cleaned


def _match_contract_option(contract_name: str, options: list[tuple[str, str]]) -> int:
    if not contract_name:
        return 0
    normalized_contract = _normalize_label(contract_name)
    for idx, (label, _value) in enumerate(options):
        if normalized_contract and normalized_contract in _normalize_label(label):
            return idx
    return 0


def _format_support_list(rows: list[dict], percent_key: str) -> str:
    parts = []
    for row in rows:
        support = row.get("Support", "")
        isin = row.get("Code ISIN", "")
        ratio = row.get(percent_key, 0)
        if support and ratio:
            isin_label = f" ({isin})" if isin else ""
            parts.append(f"{ratio} % du fonds {support}{isin_label}")
    return ", ".join(parts)


def _format_support_lines(rows: list[dict], percent_key: str) -> str:
    lines = []
    for row in rows:
        support = row.get("Support", "")
        isin = row.get("Code ISIN", "")
        ratio = row.get(percent_key, 0)
        if support and ratio:
            isin_label = f" ({isin})" if isin else ""
            lines.append(f"{support}{isin_label} - {ratio} %")
    return "\n".join(lines)


def _build_av_envelope_text(objectives: list[str]) -> str:
    base_text = (
        "L'assurance-vie est une enveloppe d'epargne flexible qui permet d'investir sur une large selection de supports "
        "financiers, de faire evoluer votre allocation selon vos objectifs et de beneficier d'une fiscalite avantageuse "
        "au fil du temps. Elle permet egalement de preparer la transmission de votre patrimoine dans un cadre souple et "
        "personnalise."
    )
    objective_texts = {
        "Optimiser la rentabilite de ses placements": (
            "Optimiser la rentabilite et valoriser votre epargne en adaptant votre allocation au profil de risque retenu."
        ),
        "Optimiser sa fiscalite": (
            "Optimiser la fiscalite de votre epargne en tirant parti du cadre fiscal de l'assurance-vie."
        ),
        "Proteger ses proches": (
            "Organiser la transmission de votre patrimoine et proteger vos proches grace aux beneficiaires designes."
        ),
        "Proteger le conjoint survivant": (
            "Renforcer la protection du conjoint survivant via la clause beneficiaire."
        ),
        "Preparer la transmission de son patrimoine": (
            "Preparer la transmission de votre patrimoine en beneficiant des specificites de l'assurance-vie."
        ),
        "Financer un achat immobilier": (
            "Se constituer un capital a terme pour financer un projet immobilier."
        ),
    }
    selected = [objective_texts[obj] for obj in objectives if obj in objective_texts]
    if selected:
        return base_text + "\n\n" + "\n\n".join(selected)
    return base_text


def _build_per_envelope_text(objectives: list[str]) -> str:
    base_text = (
        "Le PER permet d'acceder a une solution d'epargne complete pour preparer la retraite, "
        "completer ses revenus a terme, proteger ses proches tout en beneficiant d'une optimisation fiscale "
        "grace a la deductibilite des versements. Cette solution d'epargne souple permet une approche "
        "personnalisee, sur-mesure et evolutive tout au long de la vie pour constituer son capital et "
        "completer ses revenus a la retraite a son rythme en fonction de ses besoins et de sa capacite financiere. "
        "Au deces, l'epargne residuelle est transmise aux beneficiaires de son choix permettant d'assurer la protection "
        "de ses proches librement."
    )
    objective_texts = {
        "Preparer sa retraite": (
            "Preparer votre retraite en constituant un capital permettant d'obtenir des revenus complementaires a terme "
            "en fonction de vos besoins (sortie en capital total ou fractionne, ou rente). Dans ce cadre, vous beneficiez "
            "de la fiscalite specifique du PER suivant la nature des versements effectues a l'origine (deductibles ou non deductibles)."
        ),
        "Obtenir des revenus complementaires": (
            "Preparer votre retraite en constituant un capital permettant d'obtenir des revenus complementaires a terme "
            "en fonction de vos besoins (sortie en capital total ou fractionne, ou rente). Dans ce cadre, vous beneficiez "
            "de la fiscalite specifique du PER suivant la nature des versements effectues a l'origine (deductibles ou non deductibles)."
        ),
        "Optimiser la rentabilite de ses placements": (
            "Optimiser la rentabilite et valoriser votre epargne en beneficiant d'une enveloppe financiere permettant une allocation "
            "d'actifs sur-mesure et evolutive a long terme en fonction de votre profil de risque et de votre horizon de retraite."
        ),
        "Optimiser sa fiscalite": (
            "Optimiser sa fiscalite en beneficiant d'une deduction fiscale sur votre assiette imposable par les versements effectues "
            "dans la limite de vos plafonds de deduction."
        ),
        "Proteger ses proches": (
            "Optimiser la transmission de votre patrimoine en protegeant vos proches en transmettant un capital financier dans le cadre "
            "specifique du PER individuel qui beneficie d'un traitement hors-succession. Vous designez librement vos beneficiaires."
        ),
        "Proteger le conjoint survivant": (
            "Optimiser la transmission de votre patrimoine en protegeant vos proches en transmettant un capital financier dans le cadre "
            "specifique du PER individuel qui beneficie d'un traitement hors-succession. Vous designez librement vos beneficiaires."
        ),
        "Preparer la transmission de son patrimoine": (
            "Optimiser la transmission de votre patrimoine en protegeant vos proches en transmettant un capital financier dans le cadre "
            "specifique du PER individuel qui beneficie d'un traitement hors-succession. Vous designez librement vos beneficiaires."
        ),
        "Preparer la transmission de son entreprise": (
            "Optimiser la transmission de votre patrimoine en protegeant vos proches en transmettant un capital financier dans le cadre "
            "specifique du PER individuel qui beneficie d'un traitement hors-succession. Vous designez librement vos beneficiaires."
        ),
        "Financer un achat immobilier": (
            "Preparer l'acquisition de votre future residence principale en investissant sur une enveloppe PER permettant de se constituer "
            "un capital qui pourra etre investi sur les marches financiers afin de faire travailler votre argent."
        ),
    }
    selected = [objective_texts[obj] for obj in objectives if obj in objective_texts]
    if selected:
        return base_text + "\n\n" + "\n\n".join(selected)
    return base_text


def _build_per_contract_text(contract_label: str) -> str:
    contract_texts = {
        "PERtinence Retraite": (
            "Le PERtinence Retraite distribue par VIE PLUS offre l'ensemble des caracteristiques et standards qualitatifs d'un contrat haut de gamme "
            "(plus de 250 supports financiers, 19 fonds immobiliers ; des modes de gestion libre, pilotee et sous mandat) qui vous permet de beneficier "
            "d'un contrat complet et evolutif pour repondre a l'ensemble de vos besoins et objectifs patrimoniaux."
        ),
        "PER ERES by Swisslife": (
            "Le PER ERES by SwissLife distribue par ERES offre l'ensemble des caracteristiques et standards qualitatifs d'un contrat haut de gamme "
            "(plus de 110 supports financiers, 13 fonds immobiliers ; des modes de gestion libre et pilotee) qui vous permet de beneficier d'un contrat complet "
            "et evolutif pour repondre a l'ensemble de vos besoins et objectifs patrimoniaux. Votre contrat est assure par SwissLife, un des leaders europeens "
            "sur les solutions patrimoniales, permettant d'apporter le maximum de garantie a votre epargne."
        ),
        "PER ERES by Spirica": (
            "Le PER ERES by Spirica distribue par ERES offre l'ensemble des caracteristiques et standards qualitatifs d'un contrat haut de gamme "
            "(plus de 165 supports financiers, 21 fonds immobiliers ; des modes de gestion libre et pilotee) qui vous permet de beneficier d'un contrat complet "
            "et evolutif pour repondre a l'ensemble de vos besoins et objectifs patrimoniaux. Votre contrat est assure par Spirica, specialiste dans la conception "
            "et la gestion de solutions patrimoniales, et beneficia de la solidite du Groupe Credit Agricole."
        ),
        "Premavenir PER": (
            "Le Premavenir PER distribue par ODDO est un contrat dedie permettant d'acceder a la gestion exclusive Oddo BHF avec une poche en multigestion "
            "(33 supports financiers, 1 support immobilier SCI, et des modes de gestion libre et pilotee). Le contrat permet de beneficier d'un contrat complet "
            "pour repondre a l'ensemble de vos besoins et objectifs patrimoniaux. Votre contrat est assure par GENERATION VIE, issue de l'alliance d'Allianz et Oddo BHF."
        ),
        "Cristalliance EvoluPER": (
            "Le contrat EvoluPER distribue par APICIL offre l'ensemble des caracteristiques et standards qualitatifs d'un contrat haut de gamme "
            "(plus de 270 supports financiers, 33 fonds immobiliers ; des modes de gestion libre, pilotee et sous mandat) qui vous permet de beneficier d'un contrat complet "
            "et evolutif pour repondre a l'ensemble de vos besoins et objectifs patrimoniaux. Votre contrat est assure par Apicil Epargne."
        ),
    }
    for key, text in contract_texts.items():
        if _normalize_label(key) in _normalize_label(contract_label):
            return text
    return ""


def _build_per_allocation_text(
    profile_choice: str,
    desinvest_rows: list[dict],
    invest_rows: list[dict],
    arbitrage_mode: str = "Arbitrage libre",
) -> str:
    lines = ["Nous avons evoque votre souhait de mettre en place arbitrage."]
    desinvest_list = _format_support_list(desinvest_rows, "Desinvest %")
    invest_list = _format_support_list(invest_rows, "Invest %")

    if arbitrage_mode == "Arbitrage libre":
        if profile_choice:
            lines.append(
                "L'allocation de votre contrat apres arbitrage presente un profil de risque et de rendement pouvant aller jusqu'au profil "
                f"\"{profile_choice}\" qui est en adequation avec le profil de risque maximum accepte que vous avez selectionne pour ce contrat."
            )
        lines.append("Cette allocation se detaille comme suit pour l'allocation cible de mon contrat apres arbitrage :")
        lines.append("J'effectue un arbitrage au sein de la gestion libre de votre contrat qui consiste a :")
    elif arbitrage_mode == "Fin gestion pilotee":
        lines.append(
            "Actuellement en gestion pilotee, je vous propose d'arreter ce mode de gestion afin de passer en gestion libre "
            "avec l'allocation suivante :"
        )
    elif arbitrage_mode == "Dynamisation progressive":
        lines.append(
            "En complement du present arbitrage, je vous propose la mise en place d'une dynamisation progressive afin de lisser "
            "le point d'entree sur les marches. L'allocation cible respecte votre profil de risque."
        )
    elif arbitrage_mode == "Versements programmes":
        lines.append(
            "Nous avons evoque votre souhait de mettre en place ou modifier des versements programmes en coherence avec votre profil de risque."
        )

    if desinvest_list:
        lines.append(f"Desinvestir {desinvest_list}.")
    if invest_list:
        lines.append(f"Reinvestir {invest_list}.")
    return "\n".join(lines).strip()


def fill_fiche_av_pdf(
    fields: dict,
    button_values: dict | None = None,
    choice_indices: dict | None = None,
    template_path: Path = AV_TEMPLATE_PATH,
) -> bytes:
    """Remplit le PDF AcroForm Fiche Conseil Assurance-Vie Arbitrage et retourne ses octets."""
    def to_pdf_value(value):
        if isinstance(value, str) and value.startswith("/"):
            return PdfName(value[1:])
        return PdfString.encode(str(value))

    reader = PdfReader(str(template_path))
    if reader.Root.AcroForm:
        reader.Root.AcroForm.update(PdfDict(NeedAppearances=PdfObject("true")))
    reader.Root.OpenAction = PdfDict(
        S=PdfName.JavaScript,
        JS=PdfString.encode("this.calculateNow();"),
    )

    for page in reader.pages:
        if not page.Annots:
            continue
        for annot in page.Annots:
            parent = annot.get("/Parent")
            if parent and button_values:
                parent_name = PdfString.decode(parent.get("/T")) if parent.get("/T") else None
                if parent_name and parent_name in button_values:
                    pdf_value = to_pdf_value(button_values[parent_name])
                    parent.V = pdf_value
                    if annot.AP and annot.AP.get("/N") and pdf_value in annot.AP.get("/N"):
                        annot.AS = pdf_value
                    else:
                        annot.AS = PdfName("Off")

            field_name = PdfString.decode(annot.T) if annot.T else None
            target = annot
            if field_name is None and parent and parent.get("/T"):
                field_name = PdfString.decode(parent.get("/T"))
                target = parent
            if not field_name:
                continue
            if field_name not in fields and (not button_values or field_name not in button_values):
                continue
            value = fields.get(field_name)
            if value is None and button_values and field_name in button_values:
                value = button_values[field_name]
            if value is None:
                continue

            field_type = target.FT or target.get("/FT") or annot.FT or annot.get("/FT")
            pdf_value = to_pdf_value(value)
            target.V = pdf_value
            if parent and parent.get("/T") and PdfString.decode(parent.get("/T")) == field_name:
                parent.V = pdf_value
            if field_type == PdfName("Btn"):
                annot.AS = pdf_value
            elif field_type == PdfName("Ch"):
                if choice_indices and field_name in choice_indices:
                    target.I = [PdfObject(str(choice_indices[field_name]))]
            else:
                if annot.AP:
                    annot.AP = None

    output = BytesIO()
    PdfWriter().write(output, reader)
    return output.getvalue()


def _extract_per_calc_map(field_name: str, template_path: Path = PER_TEMPLATE_PATH) -> dict[str, str]:
    reader = PdfReader(str(template_path))
    target = None
    for page in reader.pages:
        if not page.Annots:
            continue
        for annot in page.Annots:
            if annot.T and PdfString.decode(annot.T) == field_name:
                target = annot
                break
        if target:
            break

    if not target:
        return {}
    aa = target.get("/AA")
    if not aa or not aa.get("/C"):
        return {}
    js = aa.get("/C").get("/JS")
    if not js or not hasattr(js, "stream"):
        return {}
    data = js.stream
    if isinstance(data, str):
        data = data.encode("latin-1")
    try:
        script = zlib.decompress(data).decode("latin-1")
    except Exception:
        return {}

    mapping = {}
    pattern = re.compile(r"numcontrat\s*==\s*(\d+)\)\s*\{event\.target\.value\s*=\s*\"([^\"]*)\";")
    for match in pattern.finditer(script):
        mapping[match.group(1)] = match.group(2)
    return mapping


def fill_fiche_per_pdf(
    fields: dict,
    horizon_value: str | None = PER_HORIZON_RETIREMENT_VALUE,
    profile_value: str | None = None,
    choice_indices: dict | None = None,
    template_path: Path = PER_TEMPLATE_PATH,
) -> bytes:
    """Remplit le PDF AcroForm Fiche Conseil PER et retourne ses octets."""
    def to_pdf_value(value):
        if isinstance(value, str) and value.startswith("/"):
            return PdfName(value[1:])
        return PdfString.encode(str(value))

    fields_copy = dict(fields)
    nomcontrat_value = fields_copy.get("nomcontrat")
    if "enveloppefiscale" not in fields_copy and nomcontrat_value is not None:
        envelope_map = _extract_per_calc_map("enveloppefiscale", template_path=template_path)
        auto_value = envelope_map.get(str(nomcontrat_value))
        if auto_value:
            fields_copy["enveloppefiscale"] = auto_value

    reader = PdfReader(str(template_path))
    if reader.Root.AcroForm:
        reader.Root.AcroForm.update(PdfDict(NeedAppearances=PdfObject("true")))
    reader.Root.OpenAction = PdfDict(
        S=PdfName.JavaScript,
        JS=PdfString.encode("this.calculateNow();"),
    )

    for page in reader.pages:
        if not page.Annots:
            continue
        for annot in page.Annots:
            parent = annot.get("/Parent")
            if parent and (horizon_value or profile_value):
                parent_name = PdfString.decode(parent.get("/T")) if parent.get("/T") else None
                if parent_name == "horizon" and horizon_value:
                    pdf_value = to_pdf_value(horizon_value)
                    parent.V = pdf_value
                    if annot.AP and annot.AP.get("/N") and pdf_value in annot.AP.get("/N"):
                        annot.AS = pdf_value
                    else:
                        annot.AS = PdfName("Off")
                if parent_name == "Profil" and profile_value:
                    pdf_value = to_pdf_value(profile_value)
                    parent.V = pdf_value
                    if annot.AP and annot.AP.get("/N") and pdf_value in annot.AP.get("/N"):
                        annot.AS = pdf_value
                    else:
                        annot.AS = PdfName("Off")

            if not annot.T:
                continue
            field_name = PdfString.decode(annot.T)
            if field_name not in fields_copy:
                continue
            value = fields_copy[field_name]
            if value is None:
                continue

            field_type = annot.FT or annot.get("/FT")
            pdf_value = to_pdf_value(value)
            annot.V = pdf_value
            if field_type == PdfName("Btn"):
                annot.AS = pdf_value
            elif field_type == PdfName("Ch"):
                if choice_indices and field_name in choice_indices:
                    annot.I = [PdfObject(str(choice_indices[field_name]))]
            else:
                if annot.AP:
                    annot.AP = None

    output = BytesIO()
    PdfWriter().write(output, reader)
    return output.getvalue()


def _render_av_fiche_form(
    safe_key: str,
    contract_key: str,
    contract_info: dict,
    desinvest_rows: list[dict],
    invest_rows: list[dict],
) -> None:
    st, ss = _get_st()
    kp = f"arb_fc_av_{safe_key}"
    titulaire = str(contract_info.get("Titulaire(s)") or "")
    default_nom, default_prenom = _split_client_name(titulaire)
    contrat_name = str(contract_info.get("Contrat") or contract_info.get("Partenaire") or "")
    partenaire = str(contract_info.get("Partenaire") or "")
    num_contrat_val = str(contract_info.get("N° de contrat") or "")

    contract_options = _load_pdf_choice_options(AV_TEMPLATE_PATH, "choixcontrat")
    contract_labels = [label for label, _value in contract_options] or [" "]
    default_contract_idx = _match_contract_option(contrat_name, contract_options)

    st.markdown("##### Informations contractuelles & mandataire")
    col1, col2 = st.columns(2)
    with col1:
        nom_client = st.text_input("Nom du client", value=default_nom, key=f"{kp}_nom_client")
        prenom_client = st.text_input("Prénom du client", value=default_prenom, key=f"{kp}_prenom_client")
    with col2:
        compagnie = st.text_input("Compagnie", value=partenaire, key=f"{kp}_compagnie")
        numcontrat = st.text_input("Numéro de contrat", value=num_contrat_val, key=f"{kp}_numcontrat")

    contrat_select_label = st.selectbox(
        "Contrat (menu déroulant PDF)",
        options=contract_labels,
        index=default_contract_idx if contract_labels else 0,
        key=f"{kp}_contrat_pdf",
    )

    mandataire_defaults = _load_mandataire_defaults()
    c_m1, c_m2, c_m3 = st.columns(3)
    with c_m1:
        nomcslt = st.text_input("Nom mandataire", value=str(mandataire_defaults.get("nom", "")), key=f"{kp}_nomcslt")
    with c_m2:
        prenomcslt = st.text_input("Prénom mandataire", value=str(mandataire_defaults.get("prenom", "")), key=f"{kp}_prenomcslt")
    with c_m3:
        raisonsociale = st.text_input("Raison sociale", value=str(mandataire_defaults.get("raison_sociale", "")), key=f"{kp}_rs")

    objectives = st.multiselect(
        "Motivations / Objectifs",
        list(AV_OBJECTIVE_FIELD_MAP.keys()),
        default=["Optimiser la rentabilite de ses placements", "Optimiser sa fiscalite"],
        key=f"{kp}_objectives",
    )

    with st.expander("Texte enveloppe financière", expanded=False):
        env_sig_key = f"{kp}_env_sig"
        env_text_key = f"{kp}_env_text"
        cur_env_sig = tuple(objectives)
        if ss.get(env_sig_key) != cur_env_sig or env_text_key not in ss:
            ss[env_text_key] = _build_av_envelope_text(objectives)
            ss[env_sig_key] = cur_env_sig
        st.text_area("Votre enveloppe financière", height=180, key=env_text_key)

    st.markdown("##### Profil, horizon & justification")
    c_p1, c_p2, c_p3 = st.columns(3)
    profile_choice = c_p1.selectbox(
        "Profil accepté",
        ["Securise", "Prudent", "Equilibre", "Dynamique"],
        index=2,
        key=f"{kp}_profil_acc",
    )
    profile_target = c_p2.selectbox(
        "Profil allocation cible",
        ["Securise", "Prudent", "Equilibre", "Dynamique"],
        index=2,
        key=f"{kp}_profil_cible",
    )
    horizon_labels = ["< 2 ans", "entre 2 et 5 ans", "entre 5 et 8 ans", "> 8 ans", "Retraite"]
    horizon_choice = c_p3.selectbox(
        "Horizon d'investissement",
        horizon_labels,
        index=2,
        key=f"{kp}_horizon",
    )

    nature_choices = st.multiselect(
        "Nature de l'arbitrage",
        ["Modification de la selection des supports", "Reequilibrage du portefeuille", "Autres"],
        default=["Modification de la selection des supports"],
        key=f"{kp}_nature",
    )
    autres_nature = st.text_input("Autres (préciser)", value="", key=f"{kp}_autres") if "Autres" in nature_choices else ""

    objectif_options = _load_pdf_choice_options(AV_TEMPLATE_PATH, "objectifarbitrage")
    objectif_labels = [label for label, _value in objectif_options]
    default_obj = "Changement support(s) / Optimisation de la sélection des supports"
    default_obj_idx = objectif_labels.index(default_obj) if default_obj in objectif_labels else 0

    c_o1, c_o2 = st.columns(2)
    objectif_label = c_o1.selectbox(
        "Objectif d'arbitrage",
        options=objectif_labels,
        index=default_obj_idx if objectif_labels else None,
        key=f"{kp}_obj_arb",
    )
    option_choices = _load_pdf_choice_options(AV_TEMPLATE_PATH, "options")
    option_labels = [label for label, _value in option_choices]
    option_label = c_o2.selectbox(
        "Option de gestion",
        options=option_labels,
        index=0 if option_labels else None,
        key=f"{kp}_option",
    )

    justif_arbitrage = st.text_area("Justification de l'arbitrage", height=110, key=f"{kp}_justif")

    desinvest_text = _format_support_lines(desinvest_rows, "Desinvest %")
    invest_text = _format_support_lines(invest_rows, "Invest %")
    allocation_text = "\n".join(part for part in [desinvest_text, invest_text] if part)

    col_left, col_right = st.columns(2)
    with col_left:
        st.text_area("Supports désinvestis (fiche conseil)", value=desinvest_text, height=120, disabled=True, key=f"{kp}_prev_des")
    with col_right:
        st.text_area("Supports investis (fiche conseil)", value=invest_text, height=120, disabled=True, key=f"{kp}_prev_inv")

    if not AV_TEMPLATE_PATH.exists():
        st.error("Le fichier PDF modèle est introuvable : pdf/AV/Fiche Conseil Assurance Vie Arbitrage 03-25.pdf")
        return

    contract_value = ""
    contract_index = None
    for idx, (label, value) in enumerate(contract_options):
        if label == contrat_select_label:
            contract_value = value
            contract_index = idx
            break

    choice_indices = {}
    if contract_index is not None:
        choice_indices["choixcontrat"] = contract_index
    if objectif_label in objectif_labels:
        choice_indices["objectifarbitrage"] = objectif_labels.index(objectif_label)
    if option_label in option_labels:
        choice_indices["options"] = option_labels.index(option_label)

    profil_map = {"Securise": "/Choix1", "Prudent": "/Choix2", "Equilibre": "/Choix3", "Dynamique": "/Choix4"}
    profilcible_map = {"Securise": "/1", "Prudent": "/2", "Equilibre": PROFILE_BALANCED_VALUE, "Dynamique": "/4"}
    profil_code_map = {"Securise": "1", "Prudent": "2", "Equilibre": "3", "Dynamique": "4"}
    horizon_map = {"< 2 ans": "/1", "entre 2 et 5 ans": "/2", "entre 5 et 8 ans": "/3", "> 8 ans": "/4", "Retraite": "/5"}

    objectif_value = dict(objectif_options).get(objectif_label, objectif_label)
    form_fields = {
        "Nomclient": nom_client,
        "Prenomclient": prenom_client,
        "Nomclient2": nom_client,
        "Prenomclient2": prenom_client,
        "Nomconsultant": nomcslt,
        "Prenomconsultant": prenomcslt,
        "Raisonsociale": raisonsociale,
        "compagnie": compagnie,
        "enveloppe": numcontrat,
        "Profilaccepte": profile_choice,
        "Profilallocode": profil_code_map.get(profile_target, "3"),
        "horizonretraite": horizon_choice,
        "objectifarbitrage": objectif_value or "",
        "justifmotifarbitrage": justif_arbitrage,
        "justifautre": autres_nature,
        "Justifoption": autres_nature,
        "RemarqueGestionlibre": allocation_text,
        "TexteGestionPilote": allocation_text,
        "TexteGestionProfile": allocation_text,
        "JustifVC": desinvest_text,
        "JustifVC2": invest_text,
        "Justifdyna": desinvest_text,
        "Justidyna2": invest_text,
        "Profilacceptecode": profil_code_map.get(profile_choice, "3"),
    }
    if contract_value:
        form_fields["choixcontrat"] = contract_value
    if option_label:
        form_fields["options"] = dict(option_choices).get(option_label, option_label)
    for objective in objectives:
        field_name = AV_OBJECTIVE_FIELD_MAP.get(objective)
        if field_name:
            form_fields[field_name] = "/Oui"

    if st.button("📝 Générer la Fiche Conseil Assurance-vie (PDF)", type="primary", use_container_width=True, key=f"{kp}_gen_btn"):
        button_values = {
            "profil": profil_map.get(profile_choice, "/Choix3"),
            "profilcible": profilcible_map.get(profile_target, PROFILE_BALANCED_VALUE),
            "horizon": horizon_map.get(horizon_choice, "/3"),
            "SelectionGestionlibre": "/1",
        }
        if "Modification de la selection des supports" in nature_choices:
            button_values["Selectop"] = "/2"
        if "Reequilibrage du portefeuille" in nature_choices:
            button_values["Selectop2"] = "/5"
        if "Autres" in nature_choices:
            button_values["Selectop3"] = "/6"

        pdf_bytes = fill_fiche_av_pdf(form_fields, button_values=button_values, choice_indices=choice_indices)
        investor_file_label = "_".join(part for part in [_file_safe_name(prenom_client), _file_safe_name(nom_client)] if part)
        ss["arb_fiche_pdf_result"] = {
            "contract_key": contract_key,
            "envelope": "AV",
            "pdf_bytes": pdf_bytes,
            "filename": f"Fiche_AV_{investor_file_label}_{numcontrat or 'contrat'}.pdf",
        }


def _render_per_fiche_form(
    safe_key: str,
    contract_key: str,
    contract_info: dict,
    desinvest_rows: list[dict],
    invest_rows: list[dict],
) -> None:
    st, ss = _get_st()
    kp = f"arb_fc_per_{safe_key}"
    titulaire = str(contract_info.get("Titulaire(s)") or "")
    contrat_name = str(contract_info.get("Contrat") or contract_info.get("Partenaire") or "")
    partenaire = str(contract_info.get("Partenaire") or "")
    num_contrat_val = str(contract_info.get("N° de contrat") or "")

    contract_options = _load_pdf_choice_options(PER_TEMPLATE_PATH, "nomcontrat")
    contract_labels = [label for label, _value in contract_options] or [" "]
    default_contract_idx = _match_contract_option(contrat_name, contract_options)

    st.markdown("##### Informations contractuelles & mandataire")
    col1, col2 = st.columns(2)
    with col1:
        invest1 = st.text_input("Investisseur principal", value=titulaire, key=f"{kp}_invest1")
        numcontrat = st.text_input("Numéro de contrat", value=num_contrat_val, key=f"{kp}_numcontrat")
    with col2:
        compagnie = st.text_input("Compagnie", value=partenaire, key=f"{kp}_compagnie")
        contrat_select_label = st.selectbox(
            "Contrat (menu déroulant PDF)",
            options=contract_labels,
            index=default_contract_idx if contract_labels else 0,
            key=f"{kp}_contrat_pdf",
        )

    mandataire_defaults = _load_mandataire_defaults()
    c_m1, c_m2, c_m3 = st.columns(3)
    with c_m1:
        nomcslt = st.text_input("Nom mandataire", value=str(mandataire_defaults.get("nom", "")), key=f"{kp}_nomcslt")
    with c_m2:
        prenomcslt = st.text_input("Prénom mandataire", value=str(mandataire_defaults.get("prenom", "")), key=f"{kp}_prenomcslt")
    with c_m3:
        raisonsociale = st.text_input("Raison sociale", value=str(mandataire_defaults.get("raison_sociale", "")), key=f"{kp}_rs")

    objectives = st.multiselect(
        "Motivations PER",
        list(PER_OBJECTIVE_FIELD_MAP.keys()),
        default=["Preparer sa retraite", "Optimiser sa fiscalite"],
        key=f"{kp}_objectives",
    )

    with st.expander("Textes enveloppe et contrat (PDF)", expanded=False):
        env_sig_key = f"{kp}_env_sig"
        env_text_key = f"{kp}_env_text"
        if ss.get(env_sig_key) != tuple(objectives) or env_text_key not in ss:
            ss[env_text_key] = _build_per_envelope_text(objectives)
            ss[env_sig_key] = tuple(objectives)
        envelope_text = st.text_area("Votre enveloppe financière", height=180, key=env_text_key)

        ctr_sig_key = f"{kp}_ctr_sig"
        ctr_text_key = f"{kp}_ctr_text"
        if ss.get(ctr_sig_key) != contrat_select_label or ctr_text_key not in ss:
            ss[ctr_text_key] = _build_per_contract_text(contrat_select_label)
            ss[ctr_sig_key] = contrat_select_label
        contract_text = st.text_area("Votre contrat", height=140, key=ctr_text_key)

    st.markdown("##### Rédaction de l'opération & profil de risque")
    c_p1, c_p2 = st.columns(2)
    profile_choice = c_p1.selectbox(
        "Profil de risque",
        ["Securise", "Prudent", "Equilibre", "Dynamique"],
        index=2,
        key=f"{kp}_profil",
    )
    arbitrage_mode = c_p2.selectbox(
        "Contexte rédactionnel",
        ["Arbitrage libre", "Fin gestion pilotee", "Dynamisation progressive", "Versements programmes"],
        index=0,
        key=f"{kp}_arb_mode",
    )

    alloc_sig = (
        safe_key,
        profile_choice,
        arbitrage_mode,
        tuple((r.get("Code ISIN", ""), r.get("Desinvest %", 0)) for r in desinvest_rows),
        tuple((r.get("Code ISIN", ""), r.get("Invest %", 0)) for r in invest_rows),
    )
    alloc_sig_key = f"{kp}_alloc_sig"
    alloc_text_key = f"{kp}_alloc_text"
    if ss.get(alloc_sig_key) != alloc_sig or alloc_text_key not in ss:
        ss[alloc_text_key] = _build_per_allocation_text(
            profile_choice, desinvest_rows, invest_rows, arbitrage_mode=arbitrage_mode
        )
        ss[alloc_sig_key] = alloc_sig

    allocation_text = st.text_area(
        "Votre allocation d'actifs et opération (éditable avant génération)",
        placeholder="Décrire l'allocation proposée (supports et pourcentages).",
        height=170,
        key=alloc_text_key,
    )

    if not PER_TEMPLATE_PATH.exists():
        st.error("Le fichier PDF modèle est introuvable : pdf/PER/Fiche Conseil Vierge Courtage PPv3.pdf")
        return

    contract_value = ""
    contract_index = None
    for idx, (label, value) in enumerate(contract_options):
        if label == contrat_select_label:
            contract_value = value
            contract_index = idx
            break

    form_fields = {
        "invest1": invest1,
        "numcontrat": numcontrat,
        "compagnie": compagnie,
        "nomcslt": nomcslt,
        "prenomcslt": prenomcslt,
        "raisonsociale": raisonsociale,
        "Text1": envelope_text,
        "Text2": contract_text,
        "Text3": allocation_text,
        "Text4": "",
    }
    for objective in objectives:
        field_name = PER_OBJECTIVE_FIELD_MAP.get(objective)
        if field_name:
            form_fields[field_name] = "/1"
    if contract_value:
        form_fields["nomcontrat"] = contract_value

    if st.button("📝 Générer la Fiche Conseil PER (PDF)", type="primary", use_container_width=True, key=f"{kp}_gen_btn"):
        profile_value = {
            "Securise": "/1",
            "Prudent": "/2",
            "Equilibre": PROFILE_BALANCED_VALUE,
            "Dynamique": "/4",
        }.get(profile_choice, PROFILE_BALANCED_VALUE)
        choice_indices = {"nomcontrat": contract_index} if contract_index is not None else None
        pdf_bytes = fill_fiche_per_pdf(
            form_fields,
            horizon_value=PER_HORIZON_RETIREMENT_VALUE,
            profile_value=profile_value,
            choice_indices=choice_indices,
        )
        investor_file_label = _file_safe_name(invest1)
        ss["arb_fiche_pdf_result"] = {
            "contract_key": contract_key,
            "envelope": "PER",
            "pdf_bytes": pdf_bytes,
            "filename": f"Fiche_PER_{investor_file_label}_{numcontrat or 'contrat'}.pdf",
        }


def generate_fiche_conseil_arbitrage_pdf(
    titulaire: str,
    contrat_num: str,
    enveloppe: str,
    contrat_label: str,
    partenaire: str,
    desinvest: list[dict],
    reinvest: list[dict],
    profil: str = "Equilibre",
    profil_cible: str | None = None,
    arbitrage_mode: str = "Arbitrage libre",
    objectifs: list[str] | None = None,
    horizon: str | None = None,
    justif_arbitrage: str = "",
) -> dict:
    """Génère en mode headless le PDF Fiche Conseil Arbitrage (PER ou AV)."""
    desinvest_rows = [
        {
            "Support": str(r.get("nom") or r.get("support") or r.get("isin") or "").strip(),
            "Code ISIN": str(r.get("isin") or "").strip().upper(),
            "Desinvest %": round(float(r.get("pourcentage") or 0.0), 2),
        }
        for r in (desinvest or [])
        if float(r.get("pourcentage") or 0.0) > 0
    ]
    invest_rows = [
        {
            "Support": str(r.get("nom") or r.get("support") or r.get("isin") or "").strip(),
            "Code ISIN": str(r.get("isin") or "").strip().upper(),
            "Invest %": round(float(r.get("pourcentage") or 0.0), 2),
        }
        for r in (reinvest or [])
        if float(r.get("pourcentage") or 0.0) > 0
    ]

    mandataire_defaults = _load_mandataire_defaults()
    nomcslt = str(mandataire_defaults.get("nom", ""))
    prenomcslt = str(mandataire_defaults.get("prenom", ""))
    raisonsociale = str(mandataire_defaults.get("raison_sociale", ""))

    if is_per_envelope(enveloppe, contrat_label):
        if not PER_TEMPLATE_PATH.exists():
            raise FileNotFoundError(
                f"Le fichier PDF modèle est introuvable : {PER_TEMPLATE_PATH}"
            )
        contract_options = _load_pdf_choice_options(PER_TEMPLATE_PATH, "nomcontrat")
        default_idx = _match_contract_option(contrat_label, contract_options) if contract_options else 0
        contract_label_sel, contract_value = (
            contract_options[default_idx] if contract_options else ("", "")
        )
        eff_objectives = (
            [o for o in objectifs if o in PER_OBJECTIVE_FIELD_MAP]
            if objectifs
            else ["Preparer sa retraite", "Optimiser sa fiscalite"]
        )
        if not eff_objectives:
            eff_objectives = ["Preparer sa retraite", "Optimiser sa fiscalite"]

        envelope_text = _build_per_envelope_text(eff_objectives)
        contract_text = _build_per_contract_text(contract_label_sel)
        allocation_text = _build_per_allocation_text(
            profil, desinvest_rows, invest_rows, arbitrage_mode=arbitrage_mode
        )
        if justif_arbitrage:
            allocation_text = f"{allocation_text}\n{justif_arbitrage}".strip()

        form_fields = {
            "invest1": titulaire,
            "numcontrat": contrat_num,
            "compagnie": partenaire,
            "nomcslt": nomcslt,
            "prenomcslt": prenomcslt,
            "raisonsociale": raisonsociale,
            "Text1": envelope_text,
            "Text2": contract_text,
            "Text3": allocation_text,
            "Text4": "",
        }
        for objective in eff_objectives:
            field_name = PER_OBJECTIVE_FIELD_MAP.get(objective)
            if field_name:
                form_fields[field_name] = "/1"
        if contract_value:
            form_fields["nomcontrat"] = contract_value

        profile_value = {
            "Securise": "/1",
            "Prudent": "/2",
            "Equilibre": PROFILE_BALANCED_VALUE,
            "Dynamique": "/4",
        }.get(profil, PROFILE_BALANCED_VALUE)
        choice_indices = {"nomcontrat": default_idx} if contract_options else None

        pdf_bytes = fill_fiche_per_pdf(
            form_fields,
            horizon_value=PER_HORIZON_RETIREMENT_VALUE,
            profile_value=profile_value,
            choice_indices=choice_indices,
        )
        pages = len(PyPDF2.PdfReader(BytesIO(pdf_bytes)).pages)
        investor_file_label = _file_safe_name(titulaire)
        return {
            "envelope": "PER",
            "filename": f"Fiche_PER_{investor_file_label}_{contrat_num or 'contrat'}.pdf",
            "pdf_bytes": pdf_bytes,
            "pages": pages,
            "profil": profil,
            "objectifs": eff_objectives,
            "arbitrage_mode": arbitrage_mode,
        }

    if not AV_TEMPLATE_PATH.exists():
        raise FileNotFoundError(
            f"Le fichier PDF modèle est introuvable : {AV_TEMPLATE_PATH}"
        )

    contract_options = _load_pdf_choice_options(AV_TEMPLATE_PATH, "choixcontrat")
    default_idx = _match_contract_option(contrat_label, contract_options) if contract_options else 0
    contract_value = contract_options[default_idx][1] if contract_options else ""

    nom_client, prenom_client = _split_client_name(titulaire)
    eff_profile_target = profil_cible or profil
    eff_horizon = horizon or "> 8 ans"
    eff_objectives = (
        [o for o in objectifs if o in AV_OBJECTIVE_FIELD_MAP]
        if objectifs
        else ["Se constituer un patrimoine", "Optimiser la rentabilite de ses placements"]
    )
    if not eff_objectives:
        eff_objectives = ["Se constituer un patrimoine", "Optimiser la rentabilite de ses placements"]

    objectif_options = _load_pdf_choice_options(AV_TEMPLATE_PATH, "objectifarbitrage")
    objectif_labels = [label for label, _value in objectif_options]
    default_obj = "Changement support(s) / Optimisation de la sélection des supports"
    objectif_idx = objectif_labels.index(default_obj) if default_obj in objectif_labels else (0 if objectif_labels else None)
    objectif_label = objectif_labels[objectif_idx] if objectif_idx is not None else ""
    objectif_value = dict(objectif_options).get(objectif_label, objectif_label)

    option_choices = _load_pdf_choice_options(AV_TEMPLATE_PATH, "options")
    option_labels = [label for label, _value in option_choices]
    option_idx = 0 if option_labels else None
    option_label = option_labels[0] if option_labels else ""

    desinvest_text = _format_support_lines(desinvest_rows, "Desinvest %")
    invest_text = _format_support_lines(invest_rows, "Invest %")
    allocation_text = "\n".join(part for part in [desinvest_text, invest_text] if part)

    choice_indices = {}
    if contract_options:
        choice_indices["choixcontrat"] = default_idx
    if objectif_idx is not None:
        choice_indices["objectifarbitrage"] = objectif_idx
    if option_idx is not None:
        choice_indices["options"] = option_idx

    profil_map = {"Securise": "/Choix1", "Prudent": "/Choix2", "Equilibre": "/Choix3", "Dynamique": "/Choix4"}
    profilcible_map = {"Securise": "/1", "Prudent": "/2", "Equilibre": PROFILE_BALANCED_VALUE, "Dynamique": "/4"}
    profil_code_map = {"Securise": "1", "Prudent": "2", "Equilibre": "3", "Dynamique": "4"}
    horizon_map = {"< 2 ans": "/1", "entre 2 et 5 ans": "/2", "entre 5 et 8 ans": "/3", "> 8 ans": "/4", "Retraite": "/5"}

    form_fields = {
        "Nomclient": nom_client,
        "Prenomclient": prenom_client,
        "Nomclient2": nom_client,
        "Prenomclient2": prenom_client,
        "Nomconsultant": nomcslt,
        "Prenomconsultant": prenomcslt,
        "Raisonsociale": raisonsociale,
        "compagnie": partenaire,
        "enveloppe": contrat_num,
        "Profilaccepte": profil,
        "Profilallocode": profil_code_map.get(eff_profile_target, "3"),
        "horizonretraite": eff_horizon,
        "objectifarbitrage": objectif_value or "",
        "justifmotifarbitrage": justif_arbitrage,
        "justifautre": "",
        "Justifoption": "",
        "RemarqueGestionlibre": allocation_text,
        "TexteGestionPilote": allocation_text,
        "TexteGestionProfile": allocation_text,
        "JustifVC": desinvest_text,
        "JustifVC2": invest_text,
        "Justifdyna": desinvest_text,
        "Justidyna2": invest_text,
        "Profilacceptecode": profil_code_map.get(profil, "3"),
    }
    if contract_value:
        form_fields["choixcontrat"] = contract_value
    if option_label:
        form_fields["options"] = dict(option_choices).get(option_label, option_label)
    for objective in eff_objectives:
        field_name = AV_OBJECTIVE_FIELD_MAP.get(objective)
        if field_name:
            form_fields[field_name] = "/Oui"

    button_values = {
        "profil": profil_map.get(profil, "/Choix3"),
        "profilcible": profilcible_map.get(eff_profile_target, PROFILE_BALANCED_VALUE),
        "horizon": horizon_map.get(eff_horizon, "/4"),
        "SelectionGestionlibre": "/1",
        "Selectop": "/2",
        "Selectop2": "/5",
    }

    pdf_bytes = fill_fiche_av_pdf(form_fields, button_values=button_values, choice_indices=choice_indices)
    pages = len(PyPDF2.PdfReader(BytesIO(pdf_bytes)).pages)
    investor_file_label = "_".join(
        part for part in [_file_safe_name(prenom_client), _file_safe_name(nom_client)] if part
    ) or "investisseur"
    return {
        "envelope": "AV",
        "filename": f"Fiche_AV_{investor_file_label}_{contrat_num or 'contrat'}.pdf",
        "pdf_bytes": pdf_bytes,
        "pages": pages,
        "profil": profil,
        "objectifs": eff_objectives,
        "arbitrage_mode": arbitrage_mode,
    }


def render_fiche_conseil_arbitrage_section(
    contract_key: str,
    contract_info,
    desinvest_payload: list[dict],
    reinvest_payload: list[dict],
) -> None:
    """
    Affiche le générateur unifié de Fiche Conseil Arbitrage PDF (détection auto AV / PER),
    alimenté directement par `desinvest_payload` et `reinvest_payload`.
    """
    st, ss = _get_st()
    info_dict = contract_info.to_dict() if hasattr(contract_info, "to_dict") else dict(contract_info or {})
    enveloppe = str(info_dict.get("Enveloppe") or "")
    contrat_label = str(info_dict.get("Contrat") or "")
    safe_key = _safe_key(contract_key)

    auto_mode = "PER" if is_per_envelope(enveloppe, contrat_label) else "AV"
    if not is_per_envelope(enveloppe, contrat_label) and not is_av_envelope(enveloppe, contrat_label):
        mode = st.radio(
            "Modèle de Fiche Conseil à générer",
            options=["AV", "PER"],
            format_func=lambda m: "Assurance-vie" if m == "AV" else "PER",
            horizontal=True,
            key=f"arb_fc_mode_{safe_key}",
        )
    else:
        mode = st.radio(
            f"Modèle de Fiche Conseil (détecté automatiquement : {'PER' if auto_mode == 'PER' else 'Assurance-vie'})",
            options=["AV", "PER"],
            index=1 if auto_mode == "PER" else 0,
            format_func=lambda m: "Assurance-vie" if m == "AV" else "PER",
            horizontal=True,
            key=f"arb_fc_mode_{safe_key}",
        )

    desinvest_rows = [
        {
            "Support": str(r.get("nom") or r.get("isin") or "").strip(),
            "Code ISIN": str(r.get("isin") or "").strip().upper(),
            "Desinvest %": round(float(r.get("pourcentage") or 0.0), 2),
        }
        for r in (desinvest_payload or [])
        if float(r.get("pourcentage") or 0.0) > 0
    ]
    invest_rows = [
        {
            "Support": str(r.get("nom") or r.get("isin") or "").strip(),
            "Code ISIN": str(r.get("isin") or "").strip().upper(),
            "Invest %": round(float(r.get("pourcentage") or 0.0), 2),
        }
        for r in (reinvest_payload or [])
        if float(r.get("pourcentage") or 0.0) > 0
    ]

    if not desinvest_rows and not invest_rows:
        st.info(
            "Définissez ci-dessus les supports à désinvestir et à réinvestir "
            "pour pré-remplir automatiquement la Fiche Conseil."
        )

    if mode == "AV":
        _render_av_fiche_form(safe_key, contract_key, info_dict, desinvest_rows, invest_rows)
    else:
        _render_per_fiche_form(safe_key, contract_key, info_dict, desinvest_rows, invest_rows)

    last_fiche = ss.get("arb_fiche_pdf_result")
    if isinstance(last_fiche, dict) and last_fiche.get("contract_key") == contract_key:
        st.success(f"Fiche Conseil {last_fiche.get('envelope')} prête : `{last_fiche.get('filename')}`")
        st.download_button(
            label=f"📄 Télécharger la Fiche Conseil {last_fiche.get('envelope')} (PDF)",
            data=last_fiche["pdf_bytes"],
            file_name=last_fiche["filename"],
            mime="application/pdf",
            type="primary",
            use_container_width=True,
            key=f"arb_fc_dl_{safe_key}",
        )
