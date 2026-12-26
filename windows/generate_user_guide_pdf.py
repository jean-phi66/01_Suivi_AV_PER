"""Génère le mode d'emploi PDF utilisateur `Mode_Emploi_Suivi_AV_PER.pdf`."""

from __future__ import annotations

from pathlib import Path
from fpdf import FPDF


APP_DIR = Path(__file__).resolve().parents[1]
OUTPUT_PDF = APP_DIR / "Mode_Emploi_Suivi_AV_PER.pdf"

# Palette alignée sur la charte graphique Suivi AV / PER
NAVY = (27, 54, 93)          # #1B365D
ACCENT_BLUE = (46, 117, 182) # #2E75B6
ICE_BG = (243, 246, 250)     # #F3F6FA
ZEBRA_BG = (248, 250, 252)   # #F8FAFC
BORDER = (209, 217, 230)     # #D1D9E6
DARK_TEXT = (31, 41, 55)     # #1F2937
MUTED_TEXT = (107, 114, 128) # #6B7280
WHITE = (255, 255, 255)

AMBER_BG = (254, 243, 199)   # #FEF3C7
AMBER_BORDER = (217, 119, 6) # #D97706
AMBER_TEXT = (146, 64, 14)   # #92400E

GREEN_BG = (236, 253, 245)   # #ECFDF5
GREEN_BORDER = (5, 150, 105) # #059669
GREEN_TEXT = (4, 120, 87)    # #047857

BLUE_BG = (239, 246, 255)    # #EFF6FF
BLUE_BORDER = (46, 117, 182) # #2E75B6
BLUE_TEXT = (27, 54, 93)     # #1B365D


def _read_version() -> str:
    vf = APP_DIR / "VERSION"
    if vf.is_file():
        txt = vf.read_text(encoding="utf-8").strip()
        if txt:
            return txt
    return "1.0.0"


class UserGuidePDF(FPDF):
    def __init__(self, version: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.version = version
        self.current_section = "Sommaire"
        self.set_margins(16, 18, 16)
        self.set_auto_page_break(auto=True, margin=18)
        self.alias_nb_pages()
        self._setup_fonts()

    def _setup_fonts(self) -> None:
        try:
            self.add_font("Calibri", "", str(APP_DIR / "Calibri.ttf"))
            self.add_font("Calibri", "B", str(APP_DIR / "Calibri Bold.ttf"))
            self.add_font("Calibri", "I", str(APP_DIR / "Calibri Italic.ttf"))
            try:
                self.add_font("Calibri", "BI", str(APP_DIR / "Calibri Bold Italic.ttf"))
            except Exception:
                pass
            self.font_family_name = "Calibri"
        except Exception:
            self.font_family_name = "helvetica"

    def header(self) -> None:
        if self.page_no() == 1:
            return
        f = self.font_family_name
        self.set_y(9)
        self.set_font(f, "B", 8.5)
        self.set_text_color(*NAVY)
        self.cell(95, 5, "Suivi AV / PER — Mode d'emploi utilisateur", align="L")
        self.set_font(f, "I", 8.5)
        self.set_text_color(*MUTED_TEXT)
        self.cell(0, 5, self.current_section, align="R", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*BORDER)
        self.set_line_width(0.3)
        self.line(self.l_margin, 15.2, self.w - self.r_margin, 15.2)
        self.set_y(18)

    def footer(self) -> None:
        f = self.font_family_name
        self.set_y(-13)
        self.set_draw_color(*BORDER)
        self.set_line_width(0.25)
        self.line(self.l_margin, self.get_y() - 1.5, self.w - self.r_margin, self.get_y() - 1.5)
        self.set_font(f, "", 8)
        self.set_text_color(*MUTED_TEXT)
        self.cell(100, 5, f"Avenir-Patrimoine  |  Guide utilisateur — Version {self.version}", align="L")
        self.cell(0, 5, f"Page {self.page_no()} / {{nb}}", align="R")

    @property
    def content_w(self) -> float:
        return self.w - self.l_margin - self.r_margin

    def remaining_h(self) -> float:
        return self.page_break_trigger - self.get_y()

    def ensure_space(self, needed_h: float) -> None:
        if self.remaining_h() < needed_h:
            self.add_page()

    def draw_cover_logo(self, x: float, y: float, size: float = 16.0) -> None:
        """Dessine un logo vectoriel sobre (barres croissantes)."""
        self.set_fill_color(*ACCENT_BLUE)
        self.rect(x, y, size, size, style="F")
        self.set_draw_color(*WHITE)
        self.set_line_width(0.35)
        self.rect(x, y, size, size, style="D")

        bar_w = size * 0.14
        gap = size * 0.08
        start_x = x + size * 0.16
        base_y = y + size * 0.84
        heights = [0.24, 0.38, 0.52, 0.68]
        for idx, frac in enumerate(heights):
            bh = size * frac
            bx = start_x + idx * (bar_w + gap)
            if idx == 3:
                self.set_fill_color(*WHITE)
            else:
                self.set_fill_color(191, 219, 254)
            self.rect(bx, base_y - bh, bar_w, bh, style="F")

    def section_banner(self, num: str, title: str, subtitle: str) -> None:
        self.current_section = f"Partie {num} — {title}"
        self.ensure_space(28)
        y = self.get_y()
        w = self.content_w
        h = 16.0

        self.set_fill_color(*ICE_BG)
        self.set_draw_color(*BORDER)
        self.set_line_width(0.3)
        self.rect(self.l_margin, y, w, h, style="FD")

        # Barre verticale Navy à gauche
        self.set_fill_color(*NAVY)
        self.rect(self.l_margin, y, 2.4, h, style="F")

        # Pastille numéro
        badge_x = self.l_margin + 5.5
        badge_y = y + 2.8
        self.set_fill_color(*ACCENT_BLUE)
        self.rect(badge_x, badge_y, 17.5, 5.0, style="F")
        self.set_xy(badge_x, badge_y + 0.2)
        self.set_font(self.font_family_name, "B", 8)
        self.set_text_color(*WHITE)
        self.cell(17.5, 4.5, f"PARTIE {num}", align="C")

        # Titre + sous-titre
        self.set_xy(badge_x + 20.5, y + 2.3)
        self.set_font(self.font_family_name, "B", 12.5)
        self.set_text_color(*NAVY)
        self.cell(w - 28, 5.8, title)

        self.set_xy(self.l_margin + 5.5, y + 9.4)
        self.set_font(self.font_family_name, "I", 9.2)
        self.set_text_color(*MUTED_TEXT)
        self.cell(w - 10, 4.8, subtitle)

        self.set_y(y + h + 4.0)

    def subheading(self, title: str) -> None:
        self.ensure_space(34)
        self.set_font(self.font_family_name, "B", 10.6)
        self.set_text_color(*NAVY)
        self.cell(0, 6.0, title, new_x="LMARGIN", new_y="NEXT")
        y = self.get_y()
        self.set_draw_color(*ACCENT_BLUE)
        self.set_line_width(0.4)
        self.line(self.l_margin, y, self.l_margin + 28, y)
        self.set_y(y + 2.4)

    def paragraph(self, text: str, size: float = 9.4, italic: bool = False) -> None:
        style = "I" if italic else ""
        self.set_font(self.font_family_name, style, size)
        self.set_text_color(*DARK_TEXT)
        self.multi_cell(self.content_w, 4.5, text, new_x="LMARGIN", new_y="NEXT")
        self.ln(1.2)

    def step_item(self, step_label: str, title: str, bullets: list[str]) -> None:
        f = self.font_family_name
        text_w = self.content_w - 10.5

        # Pré-calculer la hauteur nécessaire pour éviter les coupures moches
        self.set_font(f, "", 9.2)
        total_lines = 0
        for b in bullets:
            lines = self.multi_cell(text_w - 4, 4.3, b, dry_run=True, output="LINES")
            total_lines += max(1, len(lines))
        estimated_h = 7.5 + total_lines * 4.3 + len(bullets) * 0.9
        self.ensure_space(min(estimated_h, 52))

        y0 = self.get_y()
        # Badge numéroté
        self.set_fill_color(*NAVY)
        self.rect(self.l_margin, y0 + 0.4, 6.8, 5.0, style="F")
        self.set_xy(self.l_margin, y0 + 0.5)
        self.set_font(f, "B", 8.2)
        self.set_text_color(*WHITE)
        self.cell(6.8, 4.8, step_label, align="C")

        # Titre de l'étape
        self.set_xy(self.l_margin + 9.5, y0 + 0.2)
        self.set_font(f, "B", 9.8)
        self.set_text_color(*NAVY)
        self.multi_cell(text_w, 4.8, title, new_x="LMARGIN", new_y="NEXT")
        self.ln(0.5)

        # Puces
        self.set_font(f, "", 9.2)
        self.set_text_color(*DARK_TEXT)
        for bullet in bullets:
            if self.remaining_h() < 7:
                self.add_page()
            cur_y = self.get_y()
            self.set_xy(self.l_margin + 9.5, cur_y)
            self.set_font(f, "B", 9.2)
            self.set_text_color(*ACCENT_BLUE)
            self.cell(3.8, 4.3, "•")
            self.set_font(f, "", 9.2)
            self.set_text_color(*DARK_TEXT)
            self.multi_cell(text_w - 3.8, 4.3, bullet, new_x="LMARGIN", new_y="NEXT")
            self.ln(0.6)

        self.ln(1.4)

    def callout(self, kind: str, title: str, body: str) -> None:
        palettes = {
            "info": (BLUE_BG, BLUE_BORDER, BLUE_TEXT, "INFO"),
            "warning": (AMBER_BG, AMBER_BORDER, AMBER_TEXT, "ATTENTION"),
            "success": (GREEN_BG, GREEN_BORDER, GREEN_TEXT, "SÉCURITÉ"),
        }
        bg, border, title_color, tag = palettes.get(kind, palettes["info"])
        f = self.font_family_name
        w = self.content_w
        inner_w = w - 9.5

        self.set_font(f, "", 8.9)
        lines = self.multi_cell(inner_w, 4.2, body, dry_run=True, output="LINES")
        box_h = 9.2 + max(1, len(lines)) * 4.2 + 2.8
        self.ensure_space(box_h + 2)

        y0 = self.get_y()
        self.set_fill_color(*bg)
        self.set_draw_color(*border)
        self.set_line_width(0.3)
        self.rect(self.l_margin, y0, w, box_h, style="FD")

        # Bordure accentuée à gauche
        self.set_fill_color(*border)
        self.rect(self.l_margin, y0, 2.2, box_h, style="F")

        # Pastille + titre
        self.set_xy(self.l_margin + 5.2, y0 + 2.4)
        self.set_font(f, "B", 8.4)
        self.set_text_color(*title_color)
        self.cell(0, 4.3, f"[{tag}]  {title}", new_x="LMARGIN", new_y="NEXT")

        # Texte
        self.set_xy(self.l_margin + 5.2, y0 + 7.4)
        self.set_font(f, "", 8.9)
        self.set_text_color(*DARK_TEXT)
        self.multi_cell(inner_w, 4.2, body)

        self.set_y(y0 + box_h + 3.2)

    def styled_table(
        self,
        headers: list[str],
        rows: list[list[str]],
        col_widths: list[float],
    ) -> None:
        f = self.font_family_name
        pad_x = 2.4
        pad_y = 1.6
        line_h = 4.0

        def _draw_header() -> None:
            self.set_fill_color(*NAVY)
            self.set_draw_color(*NAVY)
            self.set_text_color(*WHITE)
            self.set_font(f, "B", 8.8)
            y_h = self.get_y()
            x_cur = self.l_margin
            header_h = 7.2
            for idx, head in enumerate(headers):
                cw = col_widths[idx]
                self.rect(x_cur, y_h, cw, header_h, style="FD")
                self.set_xy(x_cur + pad_x, y_h + 1.5)
                self.cell(cw - 2 * pad_x, 4.2, head, align="L")
                x_cur += cw
            self.set_y(y_h + header_h)

        self.ensure_space(22)
        _draw_header()

        for r_idx, row in enumerate(rows):
            self.set_font(f, "", 8.6)
            max_lines = 1
            for c_idx, val in enumerate(row):
                cw = col_widths[c_idx] - 2 * pad_x
                lines = self.multi_cell(cw, line_h, val, dry_run=True, output="LINES")
                max_lines = max(max_lines, len(lines))
            row_h = max_lines * line_h + 2 * pad_y

            if self.remaining_h() < row_h + 2:
                self.add_page()
                _draw_header()

            y_r = self.get_y()
            bg = ZEBRA_BG if r_idx % 2 == 1 else WHITE
            x_cur = self.l_margin
            for c_idx, val in enumerate(row):
                cw = col_widths[c_idx]
                self.set_fill_color(*bg)
                self.set_draw_color(*BORDER)
                self.set_line_width(0.25)
                self.rect(x_cur, y_r, cw, row_h, style="FD")

                self.set_xy(x_cur + pad_x, y_r + pad_y)
                if c_idx == 0:
                    self.set_font(f, "B", 8.6)
                    self.set_text_color(*NAVY)
                else:
                    self.set_font(f, "", 8.6)
                    self.set_text_color(*DARK_TEXT)
                self.multi_cell(cw - 2 * pad_x, line_h, val, align="L")
                x_cur += cw
            self.set_y(y_r + row_h)

        self.ln(3.2)


def build_pdf(output_path: Path) -> None:
    version = _read_version()
    pdf = UserGuidePDF(version=version)
    f = pdf.font_family_name

    # =========================================================================
    # PAGE 1 : COUVERTURE & SOMMAIRE
    # =========================================================================
    pdf.add_page()
    w = pdf.content_w

    # Bandeau titre Navy
    hero_y = 18.0
    hero_h = 50.0
    pdf.set_fill_color(*NAVY)
    pdf.rect(pdf.l_margin, hero_y, w, hero_h, style="F")
    pdf.draw_cover_logo(pdf.l_margin + 8, hero_y + 10, size=18)

    pdf.set_xy(pdf.l_margin + 32, hero_y + 9.5)
    pdf.set_font(f, "B", 9)
    pdf.set_text_color(147, 197, 253)
    pdf.cell(w - 38, 5, "GUIDE PRATIQUE UTILISATEUR  —  AVENIR-PATRIMOINE")

    pdf.set_xy(pdf.l_margin + 32, hero_y + 15.5)
    pdf.set_font(f, "B", 20)
    pdf.set_text_color(*WHITE)
    pdf.cell(w - 38, 9, "Application Suivi AV / PER")

    pdf.set_xy(pdf.l_margin + 32, hero_y + 25.5)
    pdf.set_font(f, "", 11)
    pdf.set_text_color(220, 230, 242)
    pdf.multi_cell(
        w - 38,
        5.2,
        "Installation sur PC Windows, imports Proxeema / Suravenir / APICIL, listes de fonds types, "
        "bilans PPTX/PDF A4 et préparation des opérations (versements & arbitrages).",
    )

    # Pastille version
    pdf.set_fill_color(*ACCENT_BLUE)
    pdf.rect(pdf.l_margin + 8, hero_y + 36.5, 36, 6.5, style="F")
    pdf.set_xy(pdf.l_margin + 8, hero_y + 37.3)
    pdf.set_font(f, "B", 8.8)
    pdf.set_text_color(*WHITE)
    pdf.cell(36, 5, f"Version {version}", align="C")

    pdf.set_y(hero_y + hero_h + 9)

    # Schéma visuel du flux en 3 étapes
    pdf.subheading("Vue d'ensemble du parcours opérationnel")
    box_y = pdf.get_y()
    gap = 6.0
    box_w = (w - 2 * gap) / 3.0
    box_h = 34.0
    cards = [
        (
            "1. Installer & Mettre à jour",
            "Installer Setup_Suivi_AV_PER.exe sur Windows, renseigner votre identité conseiller et vérifier les mises à jour (Google Drive pré-configuré).",
        ),
        (
            "2. Importer & Analyser",
            "Mémoriser vos accès Proxeema, Suravenir et APICIL, puis importer contrats, PDF, intérêts fonds € et générer vos bilans PPTX/PDF A4.",
        ),
        (
            "3. Opérations & Listes types",
            "Appliquer vos paniers modèles, générer Annexes / Fiches Conseil PDF et préparer versements ou arbitrages en attente extranet.",
        ),
    ]
    for idx, (ctitle, cdesc) in enumerate(cards):
        bx = pdf.l_margin + idx * (box_w + gap)
        pdf.set_fill_color(*ICE_BG)
        pdf.set_draw_color(*BORDER)
        pdf.set_line_width(0.3)
        pdf.rect(bx, box_y, box_w, box_h, style="FD")
        pdf.set_fill_color(*ACCENT_BLUE)
        pdf.rect(bx, box_y, box_w, 2.2, style="F")

        pdf.set_xy(bx + 3.5, box_y + 4.5)
        pdf.set_font(f, "B", 10)
        pdf.set_text_color(*NAVY)
        pdf.cell(box_w - 7, 5, ctitle)

        pdf.set_xy(bx + 3.5, box_y + 11.2)
        pdf.set_font(f, "", 8.8)
        pdf.set_text_color(*DARK_TEXT)
        pdf.multi_cell(box_w - 7, 4.3, cdesc)

        if idx < 2:
            ax = bx + box_w + 1.2
            ay = box_y + box_h / 2
            pdf.set_font(f, "B", 12)
            pdf.set_text_color(*ACCENT_BLUE)
            pdf.set_xy(ax, ay - 3)
            pdf.cell(gap - 2.4, 6, "->", align="C")

    pdf.set_y(box_y + box_h + 10)

    # Sommaire structuré
    pdf.subheading("Sommaire du mode d'emploi")
    toc_rows = [
        [
            "Partie 1",
            "Installer et configurer l'application sur PC Windows",
            "Prérequis, installation, SmartScreen, séparation des données, identité conseiller et mises à jour Google Drive.",
        ],
        [
            "Partie 2",
            "Récupérer les données des contrats (Proxeema, Suravenir & APICIL)",
            "Coffre chiffré des identifiants, exports Contrats / Situations, éditions PDF Oriadys, intérêts fonds € et opérations APICIL.",
        ],
        [
            "Partie 3",
            "Versement complémentaire : Annexe & Extranet Suravenir",
            "Synchronisation Optimiz-Portfolio, listes types, répartition 100 %, Annexe Fiche Conseil PDF et mise en attente Oriadys.",
        ],
        [
            "Partie 4",
            "Nouveautés v1.1.0 : VP, Arbitrages, Listes types & Bilans PDF",
            "Versements programmés, arbitrages ponctuels/progressifs (IPRO1), paniers modèles, éligibilité et bilans PDF A4 portrait.",
        ],
        [
            "Partie 5",
            "Checklist express et dépannage rapide",
            "Solutions aux blocages courants (SmartScreen, accès Proxeema, 2FA OTP APICIL, supports fermés, journaux).",
        ],
    ]
    pdf.styled_table(["Section", "Thème", "Contenu couvert"], toc_rows, [22, 68, w - 90])

    pdf.callout(
        "info",
        "Confidentialité et sécurité des données",
        "Toutes les données clients (exports CSV, relevés PDF, rapports générés) et vos identifiants "
        "(chiffrés dans votre coffre local) restent strictement stockés sur votre poste Windows. "
        "Aucune opération extranet n'est jamais envoyée ou signée automatiquement sans votre action finale sur Oriadys.",
    )

    # =========================================================================
    # PARTIE 1 : INSTALLATION SUR PC WINDOWS
    # =========================================================================
    pdf.current_section = "Partie 1 — Installer et configurer l'application sur PC Windows"
    pdf.add_page()
    pdf.section_banner(
        "1",
        "Installer et configurer l'application sur PC Windows",
        "Installation autonome sans Python ni droits administrateur, avec séparation stricte des données.",
    )

    pdf.subheading("1.1 Prérequis sur le poste Windows")
    pdf.paragraph(
        "L'installeur Windows embarque son propre moteur Python et toutes les bibliothèques nécessaires. "
        "Vérifiez simplement les trois points suivants avant de commencer :"
    )
    pdf.styled_table(
        ["Élément", "Recommandation"],
        [
            ["Système d'exploitation", "Windows 10 ou Windows 11 (64 bits)."],
            ["Droits Windows", "Aucun droit administrateur requis (installation dans le profil utilisateur)."],
            ["Navigateur Web", "Microsoft Edge (inclus dans Windows) ou Google Chrome pour l'affichage et l'export graphique."],
        ],
        [52, w - 52],
    )

    pdf.subheading("1.2 Étapes d'installation")
    pdf.step_item(
        "1",
        "Lancer l'installeur depuis le dossier Google Drive partagé",
        [
            "Ouvrez le dossier Google Drive partagé du cabinet (https://drive.google.com/drive/folders/1X2fzSREHIQdqcvFUPD7TW5p1ZgqR0nw4) et téléchargez Setup_Suivi_AV_PER_v1.1.0.exe.",
            "Double-cliquez sur l'installeur. Si l'écran bleu Windows SmartScreen apparaît (« Windows a protégé votre ordinateur »), cliquez sur Informations complémentaires puis sur Exécuter quand même.",
        ],
    )
    pdf.step_item(
        "2",
        "Valider les deux dossiers proposés par l'assistant",
        [
            "Dossier du programme (laisser par défaut) : %LOCALAPPDATA%\\Suivi_AV_PER — contient le moteur Python et le code de l'application.",
            "Dossier des données clients (page suivante de l'assistant) : par défaut Documents\\Suivi_AV_PER_Donnees — contient vos exports, catalogues, réglages et rapports.",
        ],
    )
    pdf.step_item(
        "3",
        "Ouvrir l'application via les raccourcis créés",
        [
            "Bureau Windows : double-cliquez sur Suivi AV-PER pour lancer l'application dans une fenêtre dédiée (sans console noire).",
            "Menu Démarrer -> Suivi AV-PER : donne également accès à Suivi AV-PER (Mode Démo) (données fictives), Ouvrir le dossier des données et Désinstaller Suivi AV-PER.",
        ],
    )

    pdf.callout(
        "warning",
        "Séparation Programme / Données : vos fichiers clients sont protégés",
        "Ne placez jamais vos fichiers clients dans %LOCALAPPDATA%\\Suivi_AV_PER : ce dossier est entièrement remplacé lors des mises à jour. "
        "Déposez toujours vos fichiers dans votre dossier de données (Documents\\Suivi_AV_PER_Donnees\\00_Exports\\). "
        "Vos identifiants et clés API chiffrés sont quant à eux conservés dans %USERPROFILE%\\.01_suivi_av_per\\.",
    )

    pdf.subheading("1.3 Premier paramétrage et gestion des mises à jour")
    pdf.step_item(
        "4",
        "Renseigner l'identité du conseiller et la source des mises à jour",
        [
            "Ouvrez PARAMETRES -> Application & Mises à jour, puis enregistrez votre Prénom, Nom et Cabinet (Section 2).",
            "Section 3 — Mises à jour : le dossier Google Drive (https://drive.google.com/drive/folders/1X2fzSREHIQdqcvFUPD7TW5p1ZgqR0nw4) est pré-configuré (un dossier local synchronisé reste compatible).",
            "Le bouton Ouvrir le dossier des données ouvre directement Documents\\Suivi_AV_PER_Donnees\\00_Exports.",
        ],
    )
    pdf.step_item(
        "5",
        "Mettre à jour l'application lors d'une nouvelle version",
        [
            "Dans PARAMETRES -> Application & Mises à jour, cliquez sur Vérifier les mises à jour.",
            "Si une version plus récente est détectée, cliquez sur Installer la mise à jour : l'application se ferme, s'installe en mode silencieux en conservant toutes vos données, puis redémarre automatiquement.",
        ],
    )

    # =========================================================================
    # PARTIE 2 : IMPORT PROXEEMA & SURAVENIR
    # =========================================================================
    pdf.current_section = "Partie 2 — Récupérer les informations des contrats (Proxeema, Suravenir & APICIL)"
    pdf.add_page()
    pdf.section_banner(
        "2",
        "Récupérer les informations des contrats (Proxeema, Suravenir & APICIL)",
        "Alimentation automatique des contrats, situations détaillées, éditions PDF, intérêts fonds € et opérations APICIL.",
    )

    pdf.paragraph(
        "Toutes les opérations d'import s'effectuent depuis le menu de gauche : DONNEES -> Import données."
    )

    pdf.subheading("2.1 Enregistrer vos identifiants dans le coffre local chiffré")
    pdf.step_item(
        "1",
        "Mémoriser d'abord vos identifiants Proxeema (Finzzle / Prodemial)",
        [
            "Tout en haut de la page Import données, dans l'encadré Identifiants Proxeema (Finzzle / Prodemial), saisissez votre adresse email et votre mot de passe.",
            "Cliquez sur Mémoriser les identifiants : un bandeau vert confirme que vos accès sont enregistrés dans le coffre chiffré local.",
        ],
    )
    pdf.step_item(
        "2",
        "Mémoriser ensuite vos identifiants Oriadys Suravenir et APICIL",
        [
            "Dans la section Extranet Oriadys Suravenir (oriadys.suravenir.fr), saisissez votre Identifiant et votre Mot de passe, puis cliquez sur Mémoriser les identifiants Suravenir.",
            "Dans la section APICIL, mémorisez également vos accès extranet si vous gérez des contrats APICIL : une validation ponctuelle par code de sécurité 2FA (OTP reçu par e-mail ou SMS) vous sera demandée lors de la synchronisation ou de la préparation d'une opération.",
        ],
    )

    pdf.callout(
        "warning",
        "Pourquoi les identifiants Proxeema sont indispensables même pour Suravenir",
        "Lors d'une récupération Suravenir, l'application commence par se connecter à Proxeema pour obtenir la liste exacte de vos numéros de contrats Suravenir, "
        "puis elle se connecte à Oriadys Suravenir. Si l'encadré Proxeema tout en haut de la page est vide, la connexion Suravenir s'arrêtera avec le message : "
        "« Identifiants Proxeema requis (en haut de la page) pour lister les contrats Suravenir avant la connexion à Oriadys ».",
    )

    pdf.subheading("2.2 Récupérer les contrats et situations détaillées depuis Proxeema")
    pdf.step_item(
        "3",
        "Lancer la récupération des exports CSV Proxeema",
        [
            "Laissez cochée l'option Archiver automatiquement les précédents exports dans 00_Exports/old/ (permet de conserver l'historique des valorisations).",
            "Cliquez sur le bouton bleu Récupérer les derniers exports (Contrats & Situations).",
            "L'application enregistre automatiquement les deux nouveaux fichiers CSV dans 00_Exports\\1_Selection_Actifs\\ et 00_Exports\\2_Situations_Detaillées\\.",
        ],
    )

    pdf.subheading("2.3 Récupérer les éditions PDF et caractéristiques Suravenir (Oriadys)")
    pdf.paragraph(
        "Deux boutons sont proposés dans la section Extranet Oriadys Suravenir selon votre besoin :"
    )
    pdf.styled_table(
        ["Bouton dans Import données", "Usage recommandé", "Données mises à jour"],
        [
            [
                "Récupérer les éditions de situation de tous les contrats Suravenir (PDF + intérêts fonds €)",
                "Import complet ou mise à jour périodique des mouvements et PDF.",
                "Télécharge les PDF dans 00_Exports\\04_Opérations\\ (avec mouvements pour le calcul du TRI si la case est cochée) + intérêts nets fonds € et frais UC.",
            ],
            [
                "Récupérer uniquement les intérêts fonds € & frais UC Suravenir (rapide)",
                "Actualisation rapide sans retélécharger les PDF de situation.",
                "Met à jour uniquement le cache des caractéristiques (intérêts fonds € et frais UC) dans 04_Opérations\\suravenir_contract_details.json.",
            ],
        ],
        [56, 48, w - 104],
    )

    pdf.step_item(
        "4",
        "Options recommandées et rechargement des données",
        [
            "Pour le calcul exact du TRI sur les contrats Suravenir, laissez cochée la case Inclure la liste des mouvements dans le PDF (requis pour le calcul de TRI).",
            "Laissez également cochée la case Archiver les anciennes éditions PDF des contrats mis à jour dans 00_Exports/old/04_Opérations/.",
            "Une fois vos imports terminés, cliquez sur DONNEES -> Données dans le menu de gauche afin de recharger immédiatement les nouvelles données dans l'ensemble de l'application.",
        ],
    )

    # =========================================================================
    # PARTIE 3 : VERSEMENT COMPLEMENTAIRE
    # =========================================================================
    pdf.current_section = "Partie 3 — Versement complémentaire : Annexe Fiche Conseil & Suravenir"
    pdf.add_page()
    pdf.section_banner(
        "3",
        "Versement complémentaire : Annexe Fiche Conseil & Suravenir",
        "Simulation locale, projection Optimiz-Portfolio (PDF Annexe) et préparation en attente sur Oriadys.",
    )

    pdf.paragraph(
        "Ouvrez le menu de gauche : OPERATIONS -> Versement complémentaire. Suivez les cinq étapes dans l'ordre :"
    )

    pdf.subheading("3.1 Sélection du contrat et synchronisation des supports")
    pdf.step_item(
        "1",
        "Choisir le client, le contrat et synchroniser l'allocation",
        [
            "Dans 1. Sélection du client et du contrat, sélectionnez le titulaire puis le contrat concerné. Vérifiez le bandeau récapitulatif (numéro Proxeema, partenaire, valorisation export).",
            "Cliquez sur Lire l'allocation depuis Optimiz-Portfolio (recommandé) : l'application remonte les supports exacts du contrat sur Quantalys, met à jour les encours et signale les éventuels supports en statut Fermé.",
        ],
    )

    pdf.subheading("3.2 Paramètres financiers et répartition à 100 %")
    pdf.step_item(
        "2",
        "Saisir les paramètres du versement complémentaire",
        [
            "Dans 2. Paramètres du versement complémentaire, renseignez : Versement brut (€), Taux de frais d'entrée (%), Titulaire (Annexe) et, si besoin, Co-titulaire (optionnel).",
            "Vérifiez les 5 indicateurs calculés instantanément : Encours actuel, Versement brut, Droits d'entrée, Versement net investi et Encours après opération.",
        ],
    )
    pdf.step_item(
        "3",
        "Ventiler le versement sur les supports (total obligatoire = 100,00 %)",
        [
            "Si vous souhaitez investir sur un nouveau fonds absent du contrat, ouvrez Ajouter un nouveau support à l'allocation du versement (4 onglets : Catalogue des fonds, Supports du portefeuille global, Recherche Quantalys en direct ou Saisie manuelle).",
            "Saisissez les pourcentages dans la colonne Versement (%) du tableau, utilisez les boutons rapides (Prorata du contrat, Équipondérer, Tout à 0 %, Réinitialiser supports), ou appliquez directement une liste de fonds type enregistrée (cf. Partie 4.3).",
            "Le bandeau passe au vert (« Répartition valide : total investi = 100,00 % ») dès que la somme vaut 100 % et qu'aucun support Fermé n'est sélectionné.",
            "Contrôlez l'impact dans l'encadré Aperçu Avant / Après versement (simulation locale) (tableau des poids et graphique comparatif).",
        ],
    )

    pdf.subheading("3.3 Générer l'Annexe à la fiche conseil (Optimiz-Portfolio)")
    pdf.step_item(
        "4",
        "Projeter sur Quantalys Optimiz-Portfolio et télécharger le PDF",
        [
            "Dans 4. Génération de l'Annexe à la fiche conseil (Optimiz-Portfolio), laissez cochée l'option Supprimer automatiquement la projection temporaire d'Optimiz-Portfolio après téléchargement du PDF afin de garder votre espace Quantalys propre.",
            "Cliquez sur Projeter sur Optimiz-Portfolio et générer l'Annexe à la fiche conseil.",
            "Une fois le traitement terminé, cliquez sur Télécharger l'Annexe à la fiche conseil (PDF) pour enregistrer le document sur votre poste (et/ou sur Enregistrer une copie dans 00_Exports pour l'archiver dans 00_Exports\\05_Annexes_Fiche_Conseil\\).",
        ],
    )

    pdf.add_page()
    pdf.subheading("3.4 Préparer l'opération sur l'extranet Suravenir (Oriadys)")
    pdf.paragraph(
        "La section 5. Préparation et sauvegarde pour plus tard sur l'extranet Suravenir (Oriadys) s'affiche automatiquement pour les contrats du partenaire Suravenir."
    )
    pdf.step_item(
        "5",
        "Charger les règles Suravenir et paramétrer l'opération",
        [
            "Cliquez sur Charger les paramètres Suravenir (IBAN, motifs, règles) : l'application récupère en direct le cadre fiscal, le minimum brut, la fourchette de frais autorisés, la date d'effet et la liste réelle des IBAN enregistrés.",
            "Sélectionnez Origine / motif du versement et l'IBAN de prélèvement.",
            "Si le contrat est un PER (PERIN), vérifiez les options affichées : Versement déductible fiscalement (PER) et Régime fiscal PER.",
            "Pièces jointes (optionnel) : dépliez Pièces jointes optionnelles à joindre sur Suravenir pour cocher l'ajout automatique de l'Annexe à la fiche conseil générée à l'étape 4 (pièce diverse) et/ou déposer un justificatif d'origine des fonds au format PDF.",
        ],
    )
    pdf.step_item(
        "6",
        "Contrôler puis sauvegarder en attente sur Oriadys",
        [
            "Optionnel (test à blanc) : cliquez sur Contrôler sur Suravenir (sans enregistrer) pour valider les montants, frais et supports sans créer d'opération.",
            "Enregistrement : cliquez sur Préparer et sauvegarder pour plus tard sur Suravenir.",
            "Téléchargez ensuite le PDF de contrôle via Télécharger le récapitulatif PDF Suravenir (Avenant VE) et utilisez le lien direct Oriadys Suravenir pour finaliser et envoyer l'opération quand vous êtes prêt.",
        ],
    )

    pdf.callout(
        "success",
        "Aucune transmission automatique au client",
        "Le bouton « Préparer et sauvegarder pour plus tard sur Suravenir » enregistre l'opération uniquement au statut Mise en attente (MISE_EN_ATTENTE) sur votre espace Oriadys. "
        "Aucun e-mail et aucun SMS de signature ne sont envoyés au client tant que vous ne validez pas manuellement l'envoi sur Oriadys Suravenir.",
    )

    # =========================================================================
    # PARTIE 4 : NOUVEAUTES V1.1.0
    # =========================================================================
    pdf.current_section = "Partie 4 — Nouveautés v1.1.0 : VP, Arbitrages, Listes types & Bilans PDF"
    pdf.add_page()
    pdf.section_banner(
        "4",
        "Nouveautés v1.1.0 : VP, Arbitrages, Listes types & Bilans PDF",
        "Parcours étendu Suravenir & APICIL, Fiches Conseil PDF intégrées, allocations modèles et rapports PDF A4 portrait.",
    )

    pdf.subheading("4.1 Versement programmé (Suravenir & APICIL)")
    pdf.paragraph(
        "Ouvrez OPERATIONS -> Versement programmé pour créer, modifier ou suspendre un versement périodique "
        "(mensuel, trimestriel, semestriel ou annuel) sur les contrats Suravenir et APICIL."
    )
    pdf.styled_table(
        ["Fonctionnalité", "Détail"],
        [
            ["Ventilation & listes types", "Répartition manuelle, au prorata du contrat ou depuis une liste de fonds type enregistrée."],
            ["Fiche Conseil VP PDF", "Génération locale immédiate de la Fiche Conseil Assurance-Vie Versements Programmés (aucune Annexe Quantalys requise sur un VP)."],
            ["Contrôle & mise en attente", "Vérification à blanc puis enregistrement en attente sur Suravenir (MISE_EN_ATTENTE) ou APICIL (brouillon à signer, sans envoi automatique au client)."],
        ],
        [48, w - 48],
    )

    pdf.subheading("4.2 Arbitrages ponctuels & dynamisation progressive (IPRO1)")
    pdf.paragraph(
        "Deux vues dédiées dans le menu OPERATIONS couvrent l'ensemble de vos arbitrages :"
    )
    pdf.styled_table(
        ["Menu", "Opérations disponibles"],
        [
            [
                "OPERATIONS -> Arbitrage",
                "Simulation désinvestissement / réinvestissement (libre ou via liste de fonds type), Annexe Quantalys Optimiz-Portfolio, "
                "Fiche Conseil Arbitrage PDF intégrée, puis contrôle et mise en attente sur Suravenir ou APICIL.",
            ],
            [
                "OPERATIONS -> Arbitrage progressif",
                "Paramétrage d'une dynamisation progressive Suravenir (IPRO1 : support source, montant par échéance, périodicité, allocation cible) "
                "et préparation du formulaire DocuSign IPRO1 sans envoi automatique.",
            ],
        ],
        [52, w - 52],
    )

    pdf.subheading("4.3 Listes de fonds types & vérification d'éligibilité")
    pdf.paragraph(
        "Centralisez vos paniers modèles réutilisables dans PARAMETRES -> Listes de fonds types et analysez-les via "
        "PARAMETRES -> Analyse listes types :"
    )
    pdf.styled_table(
        ["Action", "Bénéfice"],
        [
            ["Créer / modifier vos listes types", "Associez chaque panier aux opérations concernées (versement complémentaire, VP, arbitrage, dynamisation progressive) et répartissez en un clic."],
            ["Contrôle d'éligibilité Optimiz-Portfolio", "Vérifie la disponibilité et les fermetures de chaque support par contrat et signale tout fonds bloqué avant l'opération."],
        ],
        [58, w - 58],
    )

    pdf.subheading("4.4 Bilans PowerPoint & Rapports PDF A4 portrait")
    pdf.paragraph(
        "Depuis Reporting -> Bilans (PPTX / PDF), exportez au choix un bilan PowerPoint (.pptx), un rapport PDF A4 portrait (.pdf), "
        "ou les deux formats — pour un contrat unique ou en lot multi-contrats (archive .zip générée automatiquement)."
    )

    # =========================================================================
    # PARTIE 5 : CHECKLIST & DEPANNAGE
    # =========================================================================
    pdf.current_section = "Partie 5 — Checklist express & Dépannage rapide"
    pdf.add_page()
    pdf.section_banner(
        "5",
        "Checklist express & Dépannage rapide",
        "Points de contrôle avant chaque opération et résolution des messages les plus fréquents.",
    )

    pdf.subheading("5.1 Checklist express d'un versement complémentaire")
    pdf.styled_table(
        ["Ordre", "Action", "Menu / Bouton"],
        [
            ["1", "Mettre à jour les contrats si nécessaire", "DONNEES -> Import données -> Récupérer les derniers exports"],
            ["2", "Recharger les données dans l'application", "DONNEES -> Données"],
            ["3", "Sélectionner client/contrat et synchroniser", "OPERATIONS -> Versement complémentaire -> Lire l'allocation depuis Optimiz-Portfolio"],
            ["4", "Saisir montant, frais et ventiler à 100 %", "Tableau Versement (%) ou liste type (aucun support Fermé)"],
            ["5", "Générer l'Annexe à la fiche conseil", "Projeter sur Optimiz-Portfolio et générer l'Annexe à la fiche conseil"],
            ["6", "Charger IBAN/règles et mettre en attente Oriadys", "Charger les paramètres Suravenir -> Préparer et sauvegarder pour plus tard"],
        ],
        [15, 72, w - 87],
    )

    pdf.subheading("5.2 Dépannage rapide (FAQ)")
    faq_rows = [
        [
            "Alerte bleue Windows SmartScreen au lancement de Setup.exe",
            "Comportement normal pour un outil interne non signé commercialement. Cliquez sur Informations complémentaires -> Exécuter quand même.",
        ],
        [
            "Erreur « Identifiants Proxeema requis » lors de l'import Suravenir",
            "Renseignez et mémorisez d'abord l'encadré Identifiants Proxeema tout en haut de Import données avant de lancer la récupération Suravenir.",
        ],
        [
            "Un code de sécurité 2FA (OTP) APICIL est demandé",
            "Saisissez le code à usage unique reçu par e-mail ou SMS pour valider la session extranet APICIL. Il n'est jamais conservé en clair sur le poste.",
        ],
        [
            "Le bouton de génération de l'Annexe ou de sauvegarde Suravenir est grisé",
            "Vérifiez que le versement brut est > 0, que le total de Versement (%) vaut exactement 100,00 %, que le Titulaire est rempli et qu'aucun support Fermé n'a un pourcentage > 0.",
        ],
        [
            "Aucune mise à jour détectée dans Application & Mises à jour",
            "Vérifiez que le dossier Google Drive partagé est accessible (« Tous les utilisateurs disposant du lien — Lecteur ») ou que votre dossier local synchronisé contient Setup_Suivi_AV_PER_vX.Y.Z.exe et latest.json.",
        ],
        [
            "L'application ne démarre pas ou affiche une erreur technique",
            "Consultez les journaux locaux dans %LOCALAPPDATA%\\Suivi_AV_PER\\logs\\ (launcher.log et streamlit.log) ou relancez en Mode Démo depuis le menu Démarrer pour isoler les données.",
        ],
    ]
    pdf.styled_table(["Situation rencontrée", "Action corrective"], faq_rows, [64, w - 64])

    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(output_path))
    print(f"Generated {output_path} ({output_path.stat().st_size} bytes, {pdf.page_no()} pages)")


if __name__ == "__main__":
    build_pdf(OUTPUT_PDF)
