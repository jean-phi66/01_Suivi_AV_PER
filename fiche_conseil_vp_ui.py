"""Composant réutilisable de génération automatique des Fiches Conseil
Versements Programmés (Assurance-Vie version 11/2026 & PER).
"""

from __future__ import annotations

import datetime as dt
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re

from pdfrw import PdfArray, PdfDict, PdfName, PdfObject, PdfReader, PdfString, PdfWriter

from config import REAL_DATA_ANNEXES_PATH, resolve_pdf_template_path


def _get_st():
    import streamlit as st
    return st, st.session_state
from fiche_conseil_arbitrage_ui import (
    PER_HORIZON_RETIREMENT_VALUE,
    PER_OBJECTIVE_FIELD_MAP,
    _build_per_contract_text,
    _build_per_envelope_text,
    _file_safe_name,
    _load_mandataire_defaults,
    _load_pdf_choice_options,
    _match_contract_option,
    _normalize_label,
    _safe_key,
    _split_client_name,
    fill_fiche_per_pdf,
    is_per_envelope,
)

AV_VP_TEMPLATE_REL = "AV/Fiche Conseil Assurance Vie Versements Programmes 11-26.pdf"
PER_VP_TEMPLATE_REL = "PER/Fiche Conseil Vierge Courtage PPv3.pdf"

ANNEXES_EXPORT_DIR = Path(REAL_DATA_ANNEXES_PATH)

# Mapping exact vérifié par coordonnées sur la version 11/2026 du PDF AV Versements programmés
# (différent de l'ordre du modèle Arbitrage !).
AV_VP_OBJECTIVE_FIELD_MAP: dict[str, str] = {
    "Obtenir des revenus complémentaires": "obj1",
    "Se constituer un patrimoine": "obj2",
    "Optimiser la rentabilité de ses placements": "obj3",
    "Préparer sa retraite": "obj4",
    "Préparer la transmission de son patrimoine": "obj5",
    "Optimiser sa fiscalité": "obj6",
    "Diversifier le patrimoine": "obj7",
    "Se prémunir contre les accidents de la vie": "obj8",
    "Aider ses enfants": "obj9",
    "Protéger le conjoint survivant": "obj10",
    "Préparer la transmission de son entreprise": "obj11",
    "Financer un achat immobilier": "obj12",
    "Protéger ses proches": "obj13",
    "Se constituer une épargne de précaution": "Check Box14",
    "Placer des liquidités à court terme": "obj15",
}

AV_VP_COMPAGNIE_BY_CODE: dict[str, str] = {
    "1": "Suravenir",
    "2": "Apicil Epargne",
    "3": "Generation Vie",
    "4": "Generation Vie",
    "5": "Apicil Life",
    "6": "Suravenir",
    "7": "Generation Vie",
    "8": "Oradea",
    "9": "Apicil Life",
    "32": "Oradea",
}

AV_VP_HORIZON_MAP: dict[str, str] = {
    "< 2 ans": "/1",
    "Entre 2 et 5 ans": "/2",
    "Entre 5 et 8 ans": "/3",
    "> 8 ans": "/4",
    "Retraite": "/5",
}

AV_VP_PROFILE_MAP: dict[str, str] = {
    "Sécurisé (SRI 1)": "/Choix1",
    "Prudent (SRI 2)": "/Choix2",
    "Équilibré (SRI 3)": "/Choix3",
    "Dynamique (SRI ≥ 4)": "/Choix4",
}

PERIODICITE_PDF_MAP: dict[str, str] = {
    "MENSUELLE": "Mensuel",
    "MENSUEL": "Mensuel",
    "TRIMESTRIELLE": "Trimestriel",
    "TRIMESTRIEL": "Trimestriel",
    "SEMESTRIELLE": "Semestriel",
    "SEMESTRIEL": "Semestriel",
    "ANNUELLE": "Annuel",
    "ANNUEL": "Annuel",
}

TEXTE_VP_MISE_EN_PLACE_1 = (
    "Votre effort d'épargne périodique est adapté à votre capacité financière avec la possibilité "
    "d'adapter votre rythme d'épargne en fonction de l'évolution de votre budget en modulant vos "
    "versements programmés et/ou en complétant par le biais de versements libres."
)
TEXTE_VP_MISE_EN_PLACE_2 = (
    "L'investissement régulier au travers de versements programmés permet par ailleurs de réduire "
    "le risque et la volatilité de votre contrat."
)


def _compute_fiche_sig(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _format_amount_fr(amount: float) -> str:
    return f"{float(amount or 0.0):.2f}".replace(".", ",")


def _format_repartition_lines(repartition_payload: list[dict]) -> str:
    lines: list[str] = []
    for item in (repartition_payload or []):
        nom = str(item.get("nom") or item.get("Support") or "").strip()
        isin = str(item.get("isin") or item.get("Code ISIN") or "").strip().upper()
        pct = item.get("pourcentage")
        if pct is None:
            pct = item.get("Versement (%)", 0.0)
        try:
            pct_f = float(pct or 0.0)
        except (TypeError, ValueError):
            pct_f = 0.0
        if (nom or isin) and pct_f > 0:
            isin_part = f" ({isin})" if isin else ""
            pct_str = f"{pct_f:.2f}".rstrip("0").rstrip(".").replace(".", ",")
            lines.append(f"{nom or isin}{isin_part} - {pct_str} %")
    return "\n".join(lines)


def _build_av_vp_objectives_text(objectives: list[str]) -> str:
    if not objectives:
        return "Constitution et valorisation progressive d'un capital dans le cadre de votre contrat d'assurance-vie."
    return "Répondre à vos objectifs patrimoniaux suivants : " + ", ".join(objectives) + "."


def _build_per_vp_allocation_text(
    profile_choice: str,
    periodicite_label: str,
    montant_brut: float,
    per_deductible: bool,
    repartition_payload: list[dict],
    is_modification: bool = False,
) -> str:
    action_txt = "modifier" if is_modification else "mettre en place"
    ded_txt = "déductibles" if per_deductible else "non déductibles"
    lines = [
        f"Nous avons évoqué votre souhait de {action_txt} des versements programmés "
        f"({periodicite_label.lower()}, {_format_amount_fr(montant_brut)} € bruts, versements {ded_txt})."
    ]
    if profile_choice:
        lines.append(
            f"L'allocation retenue respecte le profil de risque maximum accepté (« {profile_choice} »)."
        )
    detail = _format_repartition_lines(repartition_payload)
    if detail:
        lines.append("Détail de la répartition des versements programmés :")
        lines.append(detail)
    return "\n".join(lines).strip()


def _match_av_vp_contract(contrat_label: str, options: list[tuple[str, str]]) -> int:
    """Auto-sélectionne le contrat dans la liste déroulante du template PDF AV VP."""
    if not options:
        return 0
    idx = _match_contract_option(contrat_label, options)
    if idx > 0:
        return idx
    norm_ctr = _normalize_label(contrat_label)
    for i, (label, _val) in enumerate(options):
        norm_lbl = _normalize_label(label)
        if norm_lbl and ("avenir" in norm_ctr and "avenir" in norm_lbl):
            return i
        if norm_lbl and ("evoluvie" in norm_ctr and "evoluvie" in norm_lbl):
            return i
        if norm_lbl and ("opportunit" in norm_ctr and "opportunit" in norm_lbl):
            return i
    return 0


_PDFDOC_EXTRA_MAP = {
    "\u2022": 128,  # • bullet
    "\u2020": 129,  # † dagger
    "\u2021": 130,  # ‡ daggerdbl
    "\u2026": 131,  # … ellipsis
    "\u2014": 132,  # — emdash
    "\u2013": 133,  # – endash
    "\u0192": 134,  # ƒ florin
    "\u2044": 135,  # ⁄ fraction
    "\u2039": 136,  # ‹ guilsinglleft
    "\u203a": 137,  # › guilsinglright
    "\u2212": 138,  # − minus
    "\u2030": 139,  # ‰ perthousand
    "\u201e": 140,  # „ quotedblbase
    "\u201c": 141,  # “ quotedblleft
    "\u201d": 142,  # ” quotedblright
    "\u2018": 143,  # ‘ quoteleft
    "\u2019": 144,  # ’ quoteright
    "\u201a": 145,  # ‚ quotesinglbase
    "\u2122": 146,  # ™ trademark
    "\ufb01": 147,  # ﬁ fi
    "\ufb02": 148,  # ﬂ fl
    "\u0141": 149,  # Ł Lslash
    "\u0152": 150,  # Œ OE
    "\u0160": 151,  # Š Scaron
    "\u0178": 152,  # Ÿ Ydieresis
    "\u017d": 153,  # Ž Zcaron
    "\u0131": 154,  # ı dotlessi
    "\u0142": 155,  # ł lslash
    "\u0153": 156,  # œ oe
    "\u0161": 157,  # š scaron
    "\u017e": 158,  # ž zcaron
    "\u20ac": 160,  # € Euro
    "\u00a0": 32,   # NBSP -> espace
    "\u202f": 32,   # NNBSP -> espace
}


def _encode_pdfdoc_literal(text: str) -> str:
    """Encode une chaîne Unicode en littéral PDF 7-bit compatible PDFDocEncoding."""
    out: list[str] = []
    for ch in str(text or ""):
        if ch in _PDFDOC_EXTRA_MAP:
            code = _PDFDOC_EXTRA_MAP[ch]
        else:
            cp = ord(ch)
            if 32 <= cp <= 126 or 161 <= cp <= 255:
                code = cp
            elif ch == "\t":
                code = 32
            else:
                code = ord("?")
        if code in (40, 41, 92):  # (, ), \
            out.append("\\" + chr(code))
        elif 32 <= code <= 126:
            out.append(chr(code))
        else:
            out.append(f"\\{code:03o}")
    return "".join(out)


def _decode_pdf_str(val) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        try:
            return PdfString.decode(val)
        except Exception:
            return val.strip("()")
    return str(val)


def _resolve_choice_display_label(target, annot, raw_value: str, choice_index: int | None) -> str:
    """Retourne le libellé affiché d'un champ /Ch à partir de son tableau /Opt."""
    opt = target.get("/Opt") or annot.get("/Opt")
    if not opt:
        return str(raw_value or "")
    entries: list[tuple[str, str]] = []
    for item in opt:
        if isinstance(item, (list, tuple)):
            exp_val = _decode_pdf_str(item[0]) if len(item) >= 1 else ""
            disp_val = _decode_pdf_str(item[1]) if len(item) >= 2 else exp_val
            entries.append((exp_val, disp_val))
        else:
            s = _decode_pdf_str(item)
            entries.append((s, s))
    if choice_index is not None and 0 <= choice_index < len(entries):
        return entries[choice_index][1]
    raw_s = str(raw_value or "")
    for exp_val, disp_val in entries:
        if raw_s == exp_val or raw_s == disp_val:
            return disp_val
    return raw_s


def _wrap_paragraph_for_width(paragraph: str, max_chars: int) -> list[str]:
    if not paragraph:
        return [""]
    words = paragraph.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = ""
    for word in words:
        if len(word) > max_chars:
            if cur:
                lines.append(cur)
                cur = ""
            for i in range(0, len(word), max_chars):
                lines.append(word[i : i + max_chars])
            continue
        candidate = word if not cur else f"{cur} {word}"
        if len(candidate) <= max_chars:
            cur = candidate
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _format_pdf_color(color_arr, is_stroke: bool) -> str:
    if not color_arr:
        return ""
    try:
        vals = [float(x) for x in color_arr]
    except (TypeError, ValueError):
        return ""
    if len(vals) == 1:
        op = "G" if is_stroke else "g"
        return f"{vals[0]:.4g} {op}"
    if len(vals) == 3:
        op = "RG" if is_stroke else "rg"
        return f"{vals[0]:.4g} {vals[1]:.4g} {vals[2]:.4g} {op}"
    if len(vals) == 4:
        op = "K" if is_stroke else "k"
        return f"{vals[0]:.4g} {vals[1]:.4g} {vals[2]:.4g} {vals[3]:.4g} {op}"
    return ""


def _build_text_appearance_stream(annot, target, text: str, helv_font_ref) -> PdfDict | None:
    """Construit un flux /AP /N explicite avec /Helv pour un champ texte ou liste déroulante."""
    rect = annot.get("/Rect")
    if not rect or len(rect) < 4:
        return None
    try:
        x0, y0, x1, y1 = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    except (TypeError, ValueError):
        return None
    w = abs(x1 - x0)
    h = abs(y1 - y0)
    if w <= 1.0 or h <= 1.0:
        return None

    # Dessin fond / bordure identique à l'apparence d'origine du champ (/MK)
    bg_cmds: list[str] = ["q"]
    mk = annot.get("/MK") or target.get("/MK")
    if mk:
        bg_op = _format_pdf_color(mk.get("/BG"), is_stroke=False)
        if bg_op:
            bg_cmds.append(f"{bg_op}\n0 0 {w:.3f} {h:.3f} re\nf")
        bc_op = _format_pdf_color(mk.get("/BC"), is_stroke=True)
        if bc_op and w > 1.5 and h > 1.5:
            bg_cmds.append(f"{bc_op}\n0.5 0.5 {w - 1.0:.3f} {h - 1.0:.3f} re\ns")
    bg_cmds.append("Q")

    # Taille de police nominale depuis /DA
    raw_da = annot.get("/DA") or target.get("/DA")
    da_str = _decode_pdf_str(raw_da) if raw_da else ""
    m_fs = re.search(r"(\d+(?:\.\d+)?)\s+Tf", da_str)
    nom_fs = float(m_fs.group(1)) if m_fs else 6.5
    nom_fs = max(4.5, min(12.0, nom_fs))

    raw_ff = annot.get("/Ff")
    if raw_ff is None:
        raw_ff = target.get("/Ff")
    try:
        ff = int(raw_ff) if raw_ff is not None else 0
    except (TypeError, ValueError):
        ff = 0
    is_multiline = bool(ff & 0x1000) or (h > nom_fs * 2.4)

    clean_text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    text_cmds: list[str] = []
    if clean_text.strip():
        if is_multiline:
            fs = nom_fs
            avail_w = max(10.0, w - 6.0)
            avail_h = max(6.0, h - 5.0)
            paragraphs = clean_text.split("\n")
            wrapped_lines: list[str] = []
            while True:
                max_chars = max(12, int(avail_w / (fs * 0.53)))
                wrapped_lines = []
                for p in paragraphs:
                    wrapped_lines.extend(_wrap_paragraph_for_width(p, max_chars))
                leading = fs * 1.18
                if len(wrapped_lines) * leading <= avail_h or fs <= 4.5:
                    break
                fs = max(4.5, round(fs - 0.3, 2))
            leading = fs * 1.18
            y_start = max(2.0, h - 3.0 - fs * 0.9)
            text_cmds.append(f"/Tx BMC\nq\n2 2 {max(1.0, w - 4.0):.3f} {max(1.0, h - 4.0):.3f} re\nW\nn")
            text_cmds.append(f"BT\n/Helv {fs:.2f} Tf\n0 g")
            for idx, ln in enumerate(wrapped_lines):
                lit = _encode_pdfdoc_literal(ln)
                if idx == 0:
                    text_cmds.append(f"3.00 {y_start:.2f} Td\n({lit}) Tj")
                else:
                    text_cmds.append(f"0 {-leading:.2f} Td\n({lit}) Tj")
            text_cmds.append("ET\nQ\nEMC")
        else:
            one_line = " ".join(clean_text.splitlines()).strip()
            fs = nom_fs
            y_pos = max(1.5, (h - fs * 0.72) / 2.0)
            lit = _encode_pdfdoc_literal(one_line)
            text_cmds.append(f"/Tx BMC\nq\n1.5 1 {max(1.0, w - 3.0):.3f} {max(1.0, h - 2.0):.3f} re\nW\nn")
            text_cmds.append(f"BT\n/Helv {fs:.2f} Tf\n0 g\n2.50 {y_pos:.2f} Td\n({lit}) Tj\nET\nQ\nEMC")

    stream_str = "\n".join(bg_cmds + text_cmds) + "\n"
    return PdfDict(
        Type=PdfName.XObject,
        Subtype=PdfName.Form,
        FormType=1,
        BBox=PdfArray([0, 0, round(w, 3), round(h, 3)]),
        Matrix=PdfArray([1, 0, 0, 1, 0, 0]),
        Resources=PdfDict(
            ProcSet=PdfArray([PdfName.PDF, PdfName.Text]),
            Font=PdfDict(Helv=helv_font_ref),
        ),
        stream=stream_str,
    )


def fill_fiche_vp_av_pdf(
    fields: dict,
    button_values: dict | None = None,
    choice_indices: dict | None = None,
    hide_cache_cosous: bool = False,
    hide_cache_retraite: bool = False,
    template_path: Path | None = None,
) -> bytes:
    """Remplit le PDF AcroForm Fiche Conseil Assurance-Vie Versements Programmés (v11/2026)."""
    tpl_path = Path(template_path) if template_path is not None else resolve_pdf_template_path(AV_VP_TEMPLATE_REL)
    if not tpl_path.is_file():
        raise FileNotFoundError(f"Modèle PDF introuvable : {tpl_path}")

    def to_pdf_value(value):
        if isinstance(value, str) and value.startswith("/"):
            return PdfName(value[1:])
        return PdfString.encode(str(value))

    reader = PdfReader(str(tpl_path))
    helv_font_ref = None
    if reader.Root.AcroForm:
        # Utiliser nos flux d'apparence explicites (/AP /N en /Helv) évite les champs
        # vides ou décalés dans Aperçu macOS, Ghostscript, Chrome et Safari.
        reader.Root.AcroForm.update(PdfDict(NeedAppearances=PdfObject("false")))
        dr = reader.Root.AcroForm.get("/DR")
        dr_font = dr.get("/Font") if dr else None
        if dr_font:
            helv_font_ref = dr_font.get("/Helv")
    if helv_font_ref is None:
        helv_font_ref = PdfDict(
            Type=PdfName.Font,
            Subtype=PdfName.Type1,
            BaseFont=PdfName.Helvetica,
            Encoding=PdfName.WinAnsiEncoding,
        )

    btn_map = dict(button_values or {})
    ch_map = dict(choice_indices or {})

    for page in reader.pages:
        if not page.Annots:
            continue
        for annot in page.Annots:
            parent = annot.get("/Parent")
            raw_t = annot.get("/T") or (parent.get("/T") if parent else None)
            field_name = PdfString.decode(raw_t) if raw_t else None
            target = parent if (not annot.get("/T") and parent and parent.get("/T")) else annot

            # Masquage optionnel des caches gris (co-souscripteur / horizon retraite) sans dépendre de JS
            if field_name == "cachecosous" and hide_cache_cosous:
                annot.F = PdfObject("2")
            if field_name == "chacheHorizonretraite" and hide_cache_retraite:
                annot.F = PdfObject("2")

            if not field_name:
                continue

            # Groupes radio multi-widgets (Group4, CocheVP, CocheVP1, horizon, profil)
            if parent and field_name in btn_map and not annot.get("/T"):
                pdf_val = to_pdf_value(btn_map[field_name])
                parent.V = pdf_val
                ap_n = annot.AP.get("/N") if (annot.AP and isinstance(annot.AP.get("/N"), dict)) else None
                if ap_n and pdf_val in ap_n:
                    annot.AS = pdf_val
                elif field_name == "CocheVP" and ap_n:
                    # Le modèle superpose deux paires de widgets CocheVP (/0 & /2 = Oui, /1 & /3 = Non) :
                    # cocher aussi le widget jumeau superposé évite qu'un cercle vide masque la coche.
                    twin = PdfName("2") if pdf_val == PdfName("0") else (PdfName("3") if pdf_val == PdfName("1") else None)
                    if twin and twin in ap_n:
                        annot.AS = twin
                    else:
                        annot.AS = PdfName("Off")
                else:
                    annot.AS = PdfName("Off")
                continue

            if field_name not in fields and field_name not in btn_map:
                continue

            value = fields.get(field_name)
            if value is None and field_name in btn_map:
                value = btn_map[field_name]
            if value is None:
                continue

            field_type = target.get("/FT") or annot.get("/FT")
            pdf_val = to_pdf_value(value)

            if field_type == PdfName("Btn"):
                ap_n = annot.AP.get("/N") if (annot.AP and isinstance(annot.AP.get("/N"), dict)) else None
                if ap_n and pdf_val in ap_n:
                    annot.AS = pdf_val
                elif pdf_val == PdfName("Off"):
                    annot.AS = PdfName("Off")
                else:
                    # Certaines cases simples utilisent /Oui ou /1 : respecter l'état présent dans AP/N si unique
                    non_off = [k for k in (ap_n.keys() if ap_n else []) if k != PdfName("Off")]
                    annot.AS = non_off[0] if non_off else pdf_val
                target.V = annot.AS
            elif field_type == PdfName("Ch"):
                target.V = pdf_val
                annot.V = pdf_val
                if field_name in ch_map:
                    target.I = [PdfObject(str(ch_map[field_name]))]
                disp_lbl = _resolve_choice_display_label(target, annot, str(value), ch_map.get(field_name))
                ap_stream = _build_text_appearance_stream(annot, target, disp_lbl, helv_font_ref)
                if ap_stream is not None:
                    annot.AP = PdfDict(N=ap_stream)
            else:
                target.V = pdf_val
                annot.V = pdf_val
                ap_stream = _build_text_appearance_stream(annot, target, str(value), helv_font_ref)
                if ap_stream is not None:
                    annot.AP = PdfDict(N=ap_stream)

    output = BytesIO()
    PdfWriter().write(output, reader)
    return output.getvalue()


def _render_av_vp_form(
    contract_key: str,
    contract_info: dict,
    repartition_payload: list[dict],
    periodicite_code: str,
    montant_brut: float,
    has_active_vp: bool,
) -> str | None:
    st, ss = _get_st()
    tpl_path = resolve_pdf_template_path(AV_VP_TEMPLATE_REL)
    if not tpl_path.is_file():
        st.error(f"Le fichier PDF modèle est introuvable : `{tpl_path}`")
        return None

    kp = f"fc_vp_av_{_safe_key(contract_key)}"
    mandataire = _load_mandataire_defaults()
    full_client = str(contract_info.get("Titulaire(s)") or "").strip()
    def_nom_cli, def_prenom_cli = _split_client_name(full_client)
    num_contrat = str(contract_info.get("N° de contrat") or "").strip()
    contrat_label = str(contract_info.get("Contrat") or "").strip()
    partenaire_label = str(contract_info.get("Partenaire") or "").strip()

    options = _load_pdf_choice_options(tpl_path, "choixcontrat")
    if not options:
        options = [("Choix du contrat", "0")]
    matched_idx = _match_av_vp_contract(contrat_label, options)

    per_default_lbl = PERIODICITE_PDF_MAP.get(str(periodicite_code or "MENSUELLE").upper(), "Mensuel")
    per_options = ["Mensuel", "Trimestriel", "Semestriel", "Annuel"]
    per_default_idx = per_options.index(per_default_lbl) if per_default_lbl in per_options else 0

    st.caption(f"Modèle utilisé : `{tpl_path}`")

    with st.expander("👤 Consultant & Souscripteur(s)", expanded=False):
        cc1, cc2, cc3, cc4 = st.columns(4)
        nom_cons = cc1.text_input("Nom consultant", value=str(mandataire.get("nom") or ""), key=f"{kp}_cons_nom")
        pre_cons = cc2.text_input("Prénom consultant", value=str(mandataire.get("prenom") or ""), key=f"{kp}_cons_pre")
        rs_cons = cc3.text_input("Raison sociale", value=str(mandataire.get("raison_sociale") or ""), key=f"{kp}_cons_rs")
        date_sig = cc4.date_input("Date signature", value=dt.date.today(), format="DD/MM/YYYY", key=f"{kp}_date")

        cs1, cs2, cs3, cs4 = st.columns([1.2, 1.2, 1.2, 1.0])
        is_cosous = cs1.radio(
            "Type de souscription",
            options=["Souscription simple", "Co-souscription"],
            horizontal=True,
            key=f"{kp}_cosous_mode",
        ) == "Co-souscription"
        nom_cli = cs2.text_input("Nom souscripteur", value=def_nom_cli, key=f"{kp}_cli_nom")
        pre_cli = cs3.text_input("Prénom souscripteur", value=def_prenom_cli, key=f"{kp}_cli_pre")
        auto_sous = cs4.checkbox("Auto-souscription consultant", value=False, key=f"{kp}_auto_sous")

        nom_cli2 = ""
        pre_cli2 = ""
        if is_cosous:
            cc_2a, cc_2b = st.columns(2)
            nom_cli2 = cc_2a.text_input("Nom co-souscripteur", key=f"{kp}_cli2_nom")
            pre_cli2 = cc_2b.text_input("Prénom co-souscripteur", key=f"{kp}_cli2_pre")

    c_ct1, c_ct2, c_ct3 = st.columns([1.6, 1.2, 1.2])
    sel_ctr_idx = c_ct1.selectbox(
        "Contrat (liste du PDF)",
        options=list(range(len(options))),
        index=matched_idx,
        format_func=lambda i: options[i][0],
        key=f"{kp}_contrat_idx",
    )
    chosen_ctr_code = options[sel_ctr_idx][1]
    default_assureur = AV_VP_COMPAGNIE_BY_CODE.get(chosen_ctr_code, partenaire_label)
    num_ctr_in = c_ct2.text_input("Numéro de contrat", value=num_contrat, key=f"{kp}_num_ctr")
    assureur_in = c_ct3.text_input("Assureur", value=default_assureur, key=f"{kp}_assureur_{chosen_ctr_code}")

    # Nature de l'opération VP
    default_op_idx = 1 if has_active_vp else 0
    vp_op_type = st.radio(
        "Nature de l'opération de versements programmés",
        options=["Mise en place", "Modification"],
        index=default_op_idx,
        horizontal=True,
        key=f"{kp}_op_type",
    )

    mod_alloc = True
    mod_montant = True
    mod_perio = False
    if vp_op_type == "Modification":
        cm1, cm2, cm3 = st.columns(3)
        mod_alloc = cm1.checkbox("Modification de l'allocation", value=True, key=f"{kp}_mod_alloc")
        mod_montant = cm2.checkbox("Modification du montant", value=True, key=f"{kp}_mod_montant")
        mod_perio = cm3.checkbox("Modification de la périodicité", value=False, key=f"{kp}_mod_perio")

    vp_mtt = float(montant_brut or 0.0)
    vp_per_lbl = per_options[per_default_idx]
    st.caption(
        f"Montant et périodicité repris automatiquement depuis la section 2 : "
        f"**{_format_amount_fr(vp_mtt)} €** — **{vp_per_lbl}**."
    )

    ch1, ch2, ch3 = st.columns([1.2, 0.8, 1.4])
    horizon_lbl = ch1.selectbox(
        "Horizon de placement",
        options=list(AV_VP_HORIZON_MAP.keys()),
        index=3,
        key=f"{kp}_horizon",
    )
    horizon_retraite_ans = ""
    if horizon_lbl == "Retraite":
        horizon_retraite_ans = str(
            ch2.number_input("Horizon retraite (ans)", min_value=1, max_value=50, value=15, step=1, key=f"{kp}_hor_ret")
        )
    profile_lbl = ch3.selectbox(
        "Profil de risque maximum",
        options=list(AV_VP_PROFILE_MAP.keys()),
        index=2,
        key=f"{kp}_profil",
    )

    objectives = st.multiselect(
        "Objectifs du client (cocher au moins un)",
        options=list(AV_VP_OBJECTIVE_FIELD_MAP.keys()),
        default=["Se constituer un patrimoine", "Optimiser la rentabilité de ses placements"],
        key=f"{kp}_objs",
    )

    # Auto-synchronisation des objectifs (page 1) et de l'allocation (page 2)
    auto_obj_txt = _build_av_vp_objectives_text(objectives)
    obj_state_key = f"{kp}_obj_txt"
    obj_sig_key = f"{kp}_obj_sig"
    if obj_state_key not in ss or ss.get(obj_sig_key) != auto_obj_txt:
        ss[obj_state_key] = auto_obj_txt
        ss[obj_sig_key] = auto_obj_txt

    rem_obj_state_key = f"{kp}_rem_obj"
    if rem_obj_state_key not in ss:
        ss[rem_obj_state_key] = ""

    auto_alloc_txt = _format_repartition_lines(repartition_payload)
    alloc_state_key = f"{kp}_alloc_txt"
    alloc_sig_key = f"{kp}_alloc_sig"
    if alloc_state_key not in ss or ss.get(alloc_sig_key) != auto_alloc_txt:
        ss[alloc_state_key] = auto_alloc_txt
        ss[alloc_sig_key] = auto_alloc_txt

    c_al_lbl, c_al_btn = st.columns([3, 1.2], vertical_alignment="bottom")
    c_al_lbl.markdown("**Textes libres & justification de la Fiche Conseil (pages 1 et 2)**")
    if c_al_btn.button("↻ Reprendre répartition", use_container_width=True, key=f"{kp}_sync_alloc"):
        ss[alloc_state_key] = auto_alloc_txt
        ss[alloc_sig_key] = auto_alloc_txt
        st.rerun()

    # Regrouper les zones de texte et le bouton Générer dans un formulaire garantit
    # la prise en compte atomique des saisies même sans perte de focus préalable.
    with st.form(f"{kp}_text_form", border=False):
        obj_txt = st.text_area(
            "Texte sous « Vos Objectifs : » (page 1)",
            height=75,
            key=obj_state_key,
        )
        rem_obj_txt = st.text_area(
            "Précisions complémentaires justification des objectifs (page 2)",
            height=75,
            key=rem_obj_state_key,
        )
        alloc_txt = st.text_area(
            "Détail de l'allocation des versements programmés — Gestion libre (page 2)",
            height=110,
            key=alloc_state_key,
        )
        submitted = st.form_submit_button(
            "📝 Générer la Fiche Conseil Assurance-vie VP (PDF)",
            type="primary",
            use_container_width=True,
        )

    is_mise_en_place = vp_op_type == "Mise en place"
    per_idx = per_options.index(vp_per_lbl) if vp_per_lbl in per_options else 0

    fields_pdf: dict = {
        "Nomconsultant": nom_cons,
        "Prenomconsultant": pre_cons,
        "Raisonsociale": rs_cons,
        "Nomclient": nom_cli,
        "Prenomclient": pre_cli,
        "Nomclient2": nom_cli2 if is_cosous else "",
        "Prenomclient2": pre_cli2 if is_cosous else "",
        "choixcontrat": chosen_ctr_code,
        "enveloppe": num_ctr_in,
        "compagnie": assureur_in,
        "objectifTxt": obj_txt,
        "RemarqueGestionlibre1": rem_obj_txt,
        "RemarqueGestionlibre": alloc_txt,
        "TexteVP": TEXTE_VP_MISE_EN_PLACE_1 if is_mise_en_place else "",
        "TexteVP2": TEXTE_VP_MISE_EN_PLACE_2 if is_mise_en_place else "",
        "datesous": date_sig.strftime("%d/%m/%Y"),
        "horizonretraite": horizon_retraite_ans,
    }
    buttons_pdf: dict = {
        "Group4": "/Choix2" if is_cosous else "/Choix1",
        "horizon": AV_VP_HORIZON_MAP[horizon_lbl],
        "profil": AV_VP_PROFILE_MAP[profile_lbl],
        "CocheVP": "/0" if is_mise_en_place else "/1",
        "CocheVP1": "/2" if is_mise_en_place else "/1",
        "achatperso": "/1" if auto_sous else "/Off",
        "SelectionGestionlibre": "/1" if (is_mise_en_place or mod_alloc) else "/Off",
        "Case alloc": "/Oui" if (not is_mise_en_place and mod_alloc) else "/Off",
        "Case montant": "/Oui" if (not is_mise_en_place and mod_montant) else "/Off",
        "Case pério": "/Oui" if (not is_mise_en_place and mod_perio) else "/Off",
    }
    for obj_label, field_name in AV_VP_OBJECTIVE_FIELD_MAP.items():
        buttons_pdf[field_name] = "/Oui" if obj_label in objectives else "/Off"

    choices_pdf: dict = {"choixcontrat": sel_ctr_idx}
    if is_mise_en_place:
        fields_pdf["mttvp"] = _format_amount_fr(vp_mtt)
        fields_pdf["Dropdown4"] = vp_per_lbl
        choices_pdf["Dropdown4"] = per_idx
    else:
        if mod_montant:
            fields_pdf["mttvp2"] = _format_amount_fr(vp_mtt)
        if mod_perio:
            fields_pdf["Dropdownx"] = vp_per_lbl
            choices_pdf["Dropdownx"] = per_idx

    current_sig = _compute_fiche_sig(
        {
            "fields": fields_pdf,
            "buttons": buttons_pdf,
            "choices": choices_pdf,
            "is_cosous": is_cosous,
            "horizon": horizon_lbl,
        }
    )

    if submitted:
        try:
            pdf_bytes = fill_fiche_vp_av_pdf(
                fields=fields_pdf,
                button_values=buttons_pdf,
                choice_indices=choices_pdf,
                hide_cache_cosous=is_cosous,
                hide_cache_retraite=(horizon_lbl == "Retraite"),
                template_path=tpl_path,
            )
            safe_ctr = _file_safe_name(num_ctr_in or "contrat")
            filename = f"Fiche_Conseil_AV_VP_{safe_ctr}_{date_sig.strftime('%Y%m%d')}.pdf"
            ss["vp_fiche_last_result"] = {
                "contract_key": contract_key,
                "envelope": "Assurance-vie",
                "filename": filename,
                "pdf_bytes": pdf_bytes,
                "input_sig": current_sig,
                "rem_obj_included": bool(str(rem_obj_txt or "").strip()),
            }
        except Exception as exc:
            st.error(f"Échec de la génération du PDF : {exc}")

    return current_sig


def _render_per_vp_form(
    contract_key: str,
    contract_info: dict,
    repartition_payload: list[dict],
    periodicite_code: str,
    montant_brut: float,
    has_active_vp: bool,
    per_deductible: bool,
) -> str | None:
    st, ss = _get_st()
    tpl_path = resolve_pdf_template_path(PER_VP_TEMPLATE_REL)
    if not tpl_path.is_file():
        st.error(f"Le fichier PDF modèle est introuvable : `{tpl_path}`")
        return None

    kp = f"fc_vp_per_{_safe_key(contract_key)}"
    mandataire = _load_mandataire_defaults()
    full_client = str(contract_info.get("Titulaire(s)") or "").strip()
    def_nom_cli, def_prenom_cli = _split_client_name(full_client)
    num_contrat = str(contract_info.get("N° de contrat") or "").strip()
    contrat_label = str(contract_info.get("Contrat") or "").strip()
    per_label = PERIODICITE_PDF_MAP.get(str(periodicite_code or "MENSUELLE").upper(), "Mensuel")

    options = _load_pdf_choice_options(tpl_path, "nomcontrat")
    if not options:
        options = [("Choix du contrat", "0")]
    matched_idx = _match_contract_option(contrat_label, options)

    st.caption(f"Modèle utilisé : `{tpl_path}` (modèle PER polyvalent — section allocation renseignée pour les VP).")

    with st.expander("👤 Consultant & Souscripteur", expanded=False):
        cc1, cc2, cc3, cc4 = st.columns(4)
        nom_cons = cc1.text_input("Nom consultant", value=str(mandataire.get("nom") or ""), key=f"{kp}_cons_nom")
        pre_cons = cc2.text_input("Prénom consultant", value=str(mandataire.get("prenom") or ""), key=f"{kp}_cons_pre")
        rs_cons = cc3.text_input("Raison sociale", value=str(mandataire.get("raison_sociale") or ""), key=f"{kp}_cons_rs")
        date_sig = cc4.date_input("Date signature", value=dt.date.today(), format="DD/MM/YYYY", key=f"{kp}_date")

        cs1, cs2 = st.columns(2)
        nom_cli = cs1.text_input("Nom souscripteur", value=def_nom_cli, key=f"{kp}_cli_nom")
        pre_cli = cs2.text_input("Prénom souscripteur", value=def_prenom_cli, key=f"{kp}_cli_pre")

    c_ct1, c_ct2 = st.columns([1.6, 1.2])
    sel_ctr_idx = c_ct1.selectbox(
        "Contrat PER (liste du PDF)",
        options=list(range(len(options))),
        index=matched_idx,
        format_func=lambda i: options[i][0],
        key=f"{kp}_contrat_idx",
    )
    chosen_ctr_val = options[sel_ctr_idx][1]
    chosen_ctr_lbl = options[sel_ctr_idx][0]
    num_ctr_in = c_ct2.text_input("Numéro de contrat", value=num_contrat, key=f"{kp}_num_ctr")

    c_p1, c_p2 = st.columns(2)
    profile_lbl = c_p1.selectbox(
        "Profil de risque maximum",
        options=["Securise", "Prudent", "Equilibre", "Dynamique"],
        index=2,
        key=f"{kp}_profil",
    )
    profile_val_map = {"Securise": "/1", "Prudent": "/2", "Equilibre": "/3", "Dynamique": "/4"}
    objectives_norm = st.multiselect(
        "Objectifs du client",
        options=list(PER_OBJECTIVE_FIELD_MAP.keys()),
        default=["Preparer sa retraite", "Optimiser sa fiscalite"],
        key=f"{kp}_objs",
    )

    auto_alloc_per = _build_per_vp_allocation_text(
        profile_choice=profile_lbl,
        periodicite_label=per_label,
        montant_brut=float(montant_brut or 0.0),
        per_deductible=per_deductible,
        repartition_payload=repartition_payload,
        is_modification=has_active_vp,
    )
    alloc_state_key = f"{kp}_alloc_txt"
    alloc_sig_key = f"{kp}_alloc_sig"
    if alloc_state_key not in ss or ss.get(alloc_sig_key) != auto_alloc_per:
        ss[alloc_state_key] = auto_alloc_per
        ss[alloc_sig_key] = auto_alloc_per

    with st.form(f"{kp}_text_form", border=False):
        alloc_txt = st.text_area("Texte de l'allocation VP (PER)", height=120, key=alloc_state_key)
        submitted = st.form_submit_button(
            "📝 Générer la Fiche Conseil PER VP (PDF)",
            type="primary",
            use_container_width=True,
        )

    fields_pdf: dict = {
        "nomconsultant": nom_cons,
        "prenomconsultant": pre_cons,
        "raisonsociale": rs_cons,
        "nomclient": nom_cli,
        "prenomclient": pre_cli,
        "nomcontrat": chosen_ctr_val,
        "numcontrat": num_ctr_in,
        "TexteEnveloppe": _build_per_envelope_text(objectives_norm),
        "TexteContrat": _build_per_contract_text(chosen_ctr_lbl),
        "TexteAllocation": alloc_txt,
        "datesignature": date_sig.strftime("%d/%m/%Y"),
    }
    for obj_label, field_name in PER_OBJECTIVE_FIELD_MAP.items():
        fields_pdf[field_name] = "/Oui" if obj_label in objectives_norm else "/Off"

    current_sig = _compute_fiche_sig(
        {
            "fields": fields_pdf,
            "profile": profile_lbl,
            "sel_ctr_idx": sel_ctr_idx,
        }
    )

    if submitted:
        try:
            pdf_bytes = fill_fiche_per_pdf(
                fields=fields_pdf,
                horizon_value=PER_HORIZON_RETIREMENT_VALUE,
                profile_value=profile_val_map.get(profile_lbl, "/3"),
                choice_indices={"nomcontrat": sel_ctr_idx},
                template_path=tpl_path,
            )
            safe_ctr = _file_safe_name(num_ctr_in or "contrat")
            filename = f"Fiche_Conseil_PER_VP_{safe_ctr}_{date_sig.strftime('%Y%m%d')}.pdf"
            ss["vp_fiche_last_result"] = {
                "contract_key": contract_key,
                "envelope": "PER",
                "filename": filename,
                "pdf_bytes": pdf_bytes,
                "input_sig": current_sig,
                "rem_obj_included": False,
            }
        except Exception as exc:
            st.error(f"Échec de la génération du PDF PER : {exc}")

    return current_sig


def render_fiche_conseil_vp_section(
    contract_key: str,
    contract_info: dict,
    repartition_payload: list[dict],
    periodicite_code: str,
    montant_brut: float,
    has_active_vp: bool = False,
    per_deductible: bool = True,
) -> None:
    """Affiche le générateur unifié de Fiche Conseil Versements Programmés (AV / PER)."""
    st, ss = _get_st()
    enveloppe = str(contract_info.get("Enveloppe") or "").strip()
    contrat_lbl = str(contract_info.get("Contrat") or "").strip()
    auto_mode = "PER" if is_per_envelope(enveloppe, contrat_lbl) else "AV"

    mode_choice = st.radio(
        f"Modèle de Fiche Conseil VP (détecté : {'PER' if auto_mode == 'PER' else 'Assurance-vie'})",
        options=["Assurance-vie (v11/2026)", "PER"],
        index=1 if auto_mode == "PER" else 0,
        horizontal=True,
        key=f"fc_vp_mode_{_safe_key(contract_key)}",
    )

    if mode_choice.startswith("Assurance-vie"):
        current_sig = _render_av_vp_form(
            contract_key=contract_key,
            contract_info=contract_info,
            repartition_payload=repartition_payload,
            periodicite_code=periodicite_code,
            montant_brut=montant_brut,
            has_active_vp=has_active_vp,
        )
    else:
        current_sig = _render_per_vp_form(
            contract_key=contract_key,
            contract_info=contract_info,
            repartition_payload=repartition_payload,
            periodicite_code=periodicite_code,
            montant_brut=montant_brut,
            has_active_vp=has_active_vp,
            per_deductible=per_deductible,
        )

    last_fiche = ss.get("vp_fiche_last_result")
    if isinstance(last_fiche, dict) and last_fiche.get("contract_key") == contract_key:
        is_stale = bool(
            last_fiche.get("input_sig")
            and current_sig
            and last_fiche.get("input_sig") != current_sig
        )
        if is_stale:
            st.warning(
                "⚠️ Des champs ont été modifiés depuis la dernière génération : cliquez sur "
                "**Générer la Fiche Conseil** pour intégrer vos modifications avant de télécharger."
            )
        else:
            extra = " — précisions objectifs incluses" if last_fiche.get("rem_obj_included") else ""
            st.success(f"Fiche Conseil {last_fiche.get('envelope')} VP prête{extra} : `{last_fiche.get('filename')}`")
        c_dl1, c_dl2 = st.columns([1.4, 1])
        with c_dl1:
            st.download_button(
                label=f"📄 Télécharger la Fiche Conseil {last_fiche.get('envelope')} VP (PDF)",
                data=last_fiche["pdf_bytes"],
                file_name=last_fiche["filename"],
                mime="application/pdf",
                type="primary",
                disabled=is_stale,
                use_container_width=True,
                key=f"fc_vp_dl_{_safe_key(contract_key)}",
            )
        with c_dl2:
            if st.button(
                "💾 Enregistrer dans 00_Exports",
                disabled=is_stale,
                use_container_width=True,
                key=f"fc_vp_save_{_safe_key(contract_key)}",
            ):
                ANNEXES_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
                out_path = ANNEXES_EXPORT_DIR / last_fiche["filename"]
                out_path.write_bytes(last_fiche["pdf_bytes"])
                st.success(f"Copie enregistrée : `{out_path}`")


def _normalize_vp_profile_alias(profile: str) -> tuple[str, str]:
    """Mappe un alias libre vers (clé_AV, clé_PER)."""
    p = _normalize_label(profile or "equilibre")
    if "secur" in p or "sri 1" in p:
        return "Sécurisé (SRI 1)", "Securise"
    if "prud" in p or "sri 2" in p:
        return "Prudent (SRI 2)", "Prudent"
    if "dynam" in p or "sri 4" in p or "offens" in p:
        return "Dynamique (SRI ≥ 4)", "Dynamique"
    return "Équilibré (SRI 3)", "Equilibre"


def _normalize_vp_horizon_alias(horizon: str) -> str:
    """Mappe un alias libre vers une clé exacte de AV_VP_HORIZON_MAP."""
    h = _normalize_label(horizon or "> 8 ans")
    if "retrait" in h:
        return "Retraite"
    if "< 2" in str(horizon or "") or "moins de 2" in h or "court" in h:
        return "< 2 ans"
    if "2" in h and "5" in h:
        return "Entre 2 et 5 ans"
    if "5" in h and "8" in h:
        return "Entre 5 et 8 ans"
    return "> 8 ans"


def _resolve_vp_objectives(raw_objectives: list[str] | None, available_keys: list[str], defaults: list[str]) -> list[str]:
    if not raw_objectives:
        return [d for d in defaults if d in available_keys] or available_keys[:1]
    resolved: list[str] = []
    norm_map = {_normalize_label(k): k for k in available_keys}
    for raw in raw_objectives:
        for part in str(raw or "").split(","):
            token = part.strip()
            if not token:
                continue
            nt = _normalize_label(token)
            if nt in norm_map:
                matched = norm_map[nt]
            else:
                hits = [k for nk, k in norm_map.items() if nt in nk or nk in nt]
                matched = hits[0] if hits else None
            if matched and matched not in resolved:
                resolved.append(matched)
    return resolved or ([d for d in defaults if d in available_keys] or available_keys[:1])


def generate_fiche_conseil_vp_pdf(
    contract_info: dict,
    repartition_payload: list[dict],
    periodicite_code: str = "MENSUELLE",
    montant_brut: float = 0.0,
    operation_type: str = "mise_en_place",
    mod_alloc: bool = True,
    mod_montant: bool = True,
    mod_perio: bool = False,
    profile: str = "equilibre",
    horizon: str = "> 8 ans",
    objectives: list[str] | None = None,
    remarque_objectifs: str = "",
    allocation_text: str | None = None,
    cosouscripteur: str = "",
    per_deductible: bool = True,
    date_signature: dt.date | None = None,
    mode: str | None = None,
) -> dict:
    """Génère la Fiche Conseil VP PDF (Assurance-vie v11/2026 ou PER) sans état Streamlit."""
    enveloppe = str(contract_info.get("Enveloppe") or "").strip()
    contrat_label = str(contract_info.get("Contrat") or "").strip()
    partenaire_label = str(contract_info.get("Partenaire") or "").strip()
    full_client = str(contract_info.get("Titulaire(s)") or "").strip()
    num_contrat = str(contract_info.get("N° de contrat") or "").strip()

    if mode:
        eff_mode = "PER" if "per" in str(mode).strip().lower() else "AV"
    else:
        eff_mode = "PER" if is_per_envelope(enveloppe, contrat_label) else "AV"

    mandataire = _load_mandataire_defaults()
    def_nom_cli, def_prenom_cli = _split_client_name(full_client)
    date_sig = date_signature or dt.date.today()
    per_lbl = PERIODICITE_PDF_MAP.get(str(periodicite_code or "MENSUELLE").upper(), "Mensuel")
    per_options = ["Mensuel", "Trimestriel", "Semestriel", "Annuel"]
    per_idx = per_options.index(per_lbl) if per_lbl in per_options else 0
    is_mise_en_place = str(operation_type or "mise_en_place").strip().lower() != "modification"
    av_prof_key, per_prof_key = _normalize_vp_profile_alias(profile)

    if eff_mode == "AV":
        tpl_path = resolve_pdf_template_path(AV_VP_TEMPLATE_REL)
        if not tpl_path.is_file():
            raise FileNotFoundError(f"Modèle PDF introuvable : {tpl_path}")

        options = _load_pdf_choice_options(tpl_path, "choixcontrat") or [("Choix du contrat", "0")]
        sel_ctr_idx = _match_av_vp_contract(contrat_label, options)
        chosen_ctr_code = options[sel_ctr_idx][1]
        assureur = AV_VP_COMPAGNIE_BY_CODE.get(chosen_ctr_code, partenaire_label)

        is_cosous = bool(str(cosouscripteur or "").strip())
        nom_cli2, pre_cli2 = _split_client_name(cosouscripteur) if is_cosous else ("", "")

        horizon_key = _normalize_vp_horizon_alias(horizon)
        resolved_objs = _resolve_vp_objectives(
            objectives,
            list(AV_VP_OBJECTIVE_FIELD_MAP.keys()),
            ["Se constituer un patrimoine", "Optimiser la rentabilité de ses placements"],
        )
        obj_txt = _build_av_vp_objectives_text(resolved_objs)
        alloc_txt = allocation_text if allocation_text is not None else _format_repartition_lines(repartition_payload)

        fields_pdf: dict = {
            "Nomconsultant": str(mandataire.get("nom") or ""),
            "Prenomconsultant": str(mandataire.get("prenom") or ""),
            "Raisonsociale": str(mandataire.get("raison_sociale") or ""),
            "Nomclient": def_nom_cli,
            "Prenomclient": def_prenom_cli,
            "Nomclient2": nom_cli2 if is_cosous else "",
            "Prenomclient2": pre_cli2 if is_cosous else "",
            "choixcontrat": chosen_ctr_code,
            "enveloppe": num_contrat,
            "compagnie": assureur,
            "objectifTxt": obj_txt,
            "RemarqueGestionlibre1": str(remarque_objectifs or ""),
            "RemarqueGestionlibre": alloc_txt,
            "TexteVP": TEXTE_VP_MISE_EN_PLACE_1 if is_mise_en_place else "",
            "TexteVP2": TEXTE_VP_MISE_EN_PLACE_2 if is_mise_en_place else "",
            "datesous": date_sig.strftime("%d/%m/%Y"),
            "horizonretraite": "15" if horizon_key == "Retraite" else "",
        }
        buttons_pdf: dict = {
            "Group4": "/Choix2" if is_cosous else "/Choix1",
            "horizon": AV_VP_HORIZON_MAP[horizon_key],
            "profil": AV_VP_PROFILE_MAP[av_prof_key],
            "CocheVP": "/0" if is_mise_en_place else "/1",
            "CocheVP1": "/2" if is_mise_en_place else "/1",
            "achatperso": "/Off",
            "SelectionGestionlibre": "/1" if (is_mise_en_place or mod_alloc) else "/Off",
            "Case alloc": "/Oui" if (not is_mise_en_place and mod_alloc) else "/Off",
            "Case montant": "/Oui" if (not is_mise_en_place and mod_montant) else "/Off",
            "Case pério": "/Oui" if (not is_mise_en_place and mod_perio) else "/Off",
        }
        for obj_label, field_name in AV_VP_OBJECTIVE_FIELD_MAP.items():
            buttons_pdf[field_name] = "/Oui" if obj_label in resolved_objs else "/Off"

        choices_pdf: dict = {"choixcontrat": sel_ctr_idx}
        if is_mise_en_place:
            fields_pdf["mttvp"] = _format_amount_fr(montant_brut)
            fields_pdf["Dropdown4"] = per_lbl
            choices_pdf["Dropdown4"] = per_idx
        else:
            if mod_montant:
                fields_pdf["mttvp2"] = _format_amount_fr(montant_brut)
            if mod_perio:
                fields_pdf["Dropdownx"] = per_lbl
                choices_pdf["Dropdownx"] = per_idx

        pdf_bytes = fill_fiche_vp_av_pdf(
            fields=fields_pdf,
            button_values=buttons_pdf,
            choice_indices=choices_pdf,
            hide_cache_cosous=is_cosous,
            hide_cache_retraite=(horizon_key == "Retraite"),
            template_path=tpl_path,
        )
        safe_ctr = _file_safe_name(num_contrat or "contrat")
        filename = f"Fiche_Conseil_AV_VP_{safe_ctr}_{date_sig.strftime('%Y%m%d')}.pdf"
        return {
            "pdf_bytes": pdf_bytes,
            "filename": filename,
            "envelope": "Assurance-vie",
            "template": str(tpl_path),
        }

    # Mode PER
    tpl_path = resolve_pdf_template_path(PER_VP_TEMPLATE_REL)
    if not tpl_path.is_file():
        raise FileNotFoundError(f"Modèle PDF introuvable : {tpl_path}")

    options = _load_pdf_choice_options(tpl_path, "nomcontrat") or [("Choix du contrat", "0")]
    sel_ctr_idx = _match_contract_option(contrat_label, options)
    chosen_ctr_lbl, chosen_ctr_val = options[sel_ctr_idx]

    resolved_objs = _resolve_vp_objectives(
        objectives,
        list(PER_OBJECTIVE_FIELD_MAP.keys()),
        ["Preparer sa retraite", "Optimiser sa fiscalite"],
    )
    alloc_txt = (
        allocation_text
        if allocation_text is not None
        else _build_per_vp_allocation_text(
            per_prof_key,
            per_lbl,
            float(montant_brut or 0.0),
            bool(per_deductible),
            repartition_payload,
            is_modification=not is_mise_en_place,
        )
    )
    fields_pdf = {
        "nomconsultant": str(mandataire.get("nom") or ""),
        "prenomconsultant": str(mandataire.get("prenom") or ""),
        "raisonsociale": str(mandataire.get("raison_sociale") or ""),
        "nomclient": def_nom_cli,
        "prenomclient": def_prenom_cli,
        "nomcontrat": chosen_ctr_val,
        "numcontrat": num_contrat,
        "TexteEnveloppe": _build_per_envelope_text(resolved_objs),
        "TexteContrat": _build_per_contract_text(chosen_ctr_lbl),
        "TexteAllocation": alloc_txt,
        "datesignature": date_sig.strftime("%d/%m/%Y"),
    }
    for obj_label, field_name in PER_OBJECTIVE_FIELD_MAP.items():
        fields_pdf[field_name] = "/Oui" if obj_label in resolved_objs else "/Off"

    profile_val_map = {"Securise": "/1", "Prudent": "/2", "Equilibre": "/3", "Dynamique": "/4"}
    pdf_bytes = fill_fiche_per_pdf(
        fields=fields_pdf,
        horizon_value=PER_HORIZON_RETIREMENT_VALUE,
        profile_value=profile_val_map.get(per_prof_key, "/3"),
        choice_indices={"nomcontrat": sel_ctr_idx},
        template_path=tpl_path,
    )
    safe_ctr = _file_safe_name(num_contrat or "contrat")
    filename = f"Fiche_Conseil_PER_VP_{safe_ctr}_{date_sig.strftime('%Y%m%d')}.pdf"
    return {
        "pdf_bytes": pdf_bytes,
        "filename": filename,
        "envelope": "PER",
        "template": str(tpl_path),
    }
