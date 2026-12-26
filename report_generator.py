"""
Module pour la génération de rapports PDF
Contient la classe PDF personnalisée et les fonctions de génération de rapport
"""

from io import BytesIO
from pathlib import Path
import re
from typing import Any

import pandas as pd
import plotly.io as pio
from fpdf import FPDF

# Essayer d'importer FontFace, sinon utiliser une alternative
try:
    from fpdf.fonts import FontFace
except ImportError:
    # Créer une classe FontFace simple pour compatibilité
    class FontFace:
        def __init__(self, family=None, style=None, size_pt=None, emphasis=None, color=None):
            self.family = family
            self.style = style
            self.size_pt = size_pt
            self.emphasis = emphasis
            self.color = color


def safe_date_format(date_value, date_format='%d/%m/%Y', default="N/A"):
    """
    Formate une date de manière sécurisée en gérant les cas NaT et les valeurs invalides
    """
    try:
        if pd.isna(date_value):
            return default
        
        # Convertir en datetime si ce n'est pas déjà fait
        if not isinstance(date_value, pd.Timestamp):
            parsed_date = pd.to_datetime(date_value)
        else:
            parsed_date = date_value
            
        # Vérifier si la date est valide (pas NaT)
        if pd.isna(parsed_date):
            return default
            
        return parsed_date.strftime(date_format)
    except (ValueError, TypeError, AttributeError):
        return default


class PDF(FPDF):
    """Classe PDF personnalisée pour la génération de rapports de contrat"""
    
    def __init__(self, client, contrat, df_contrat_selected):
        super().__init__()
        self.client = client
        self.contrat = contrat
        self.df_contrat = df_contrat_selected
        
        # Gérer le cas où df_contrat_selected pourrait être vide ou manquer de colonnes
        if not self.df_contrat.empty:
            self.enveloppe = self.df_contrat['Enveloppe'].iloc[0] if 'Enveloppe' in self.df_contrat.columns else "N/A"
            self.partenaire = self.df_contrat['Partenaire'].iloc[0] if 'Partenaire' in self.df_contrat.columns else "N/A"
            self.valorisation = self.df_contrat['Valorisation'].iloc[0] if 'Valorisation' in self.df_contrat.columns else 0.0
            
            # Utiliser la fonction sécurisée pour formater les dates
            date_val_raw = self.df_contrat['Date de valorisation'].iloc[0] if 'Date de valorisation' in self.df_contrat.columns else None
            self.date_valorisation_report = safe_date_format(date_val_raw, '%d/%m/%Y', "N/A")
            
            date_ouv_raw = self.df_contrat['Ouverture'].iloc[0] if 'Ouverture' in self.df_contrat.columns else None
            self.date_ouverture = safe_date_format(date_ouv_raw, '%d/%m/%Y', "N/A")
        else:
            self.enveloppe = "N/A"
            self.partenaire = "N/A"
            self.valorisation = 0.0
            self.date_valorisation_report = "N/A"
            self.date_ouverture = "N/A"
        
        # Configuration des polices
        self._setup_fonts()

    def _setup_fonts(self):
        """Configuration des polices personnalisées"""
        try:
            # Enregistrer explicitement les styles de police pour la famille "Calibri"
            # uni=True est recommandé pour le support Unicode avec les polices TTF.
            base_dir = Path(__file__).resolve().parent
            self.add_font(family="Calibri", style="", fname=str(base_dir / "Calibri.ttf"), uni=True)
            self.add_font(family="Calibri", style="B", fname=str(base_dir / "Calibri Bold.ttf"), uni=True)
            self.add_font(family="Calibri", style="I", fname=str(base_dir / "Calibri Italic.ttf"), uni=True)
            self.font_family = "Calibri"
        except RuntimeError as e:
            # Fallback to helvetica if Calibri is not found
            self.font_family = "helvetica"
            print(f"Attention: Police Calibri non trouvée ou erreur de chargement ({e}). Utilisation de Helvetica.")

    def header(self):
        """En-tête personnalisé du rapport"""
        current_font_family = self.font_family if hasattr(self, 'font_family') else "helvetica"
        self.set_font(current_font_family, "B", 12)
        self.cell(0, 8, f"Rapport de Contrat : {self.client}", ln=True, align="L")
        self.set_font(current_font_family, "", 10)
        self.cell(0, 6, f"Contrat {self.enveloppe} - {self.partenaire} - N° {self.contrat} (Ouvert le {self.date_ouverture})", ln=True, align="L")
        self.cell(0, 6, f"Date de valorisation du rapport : {self.date_valorisation_report}", ln=True, align="L")
        self.ln(5) # Espace après l'en-tête

    def footer(self):
        """Pied de page personnalisé"""
        current_font_family = self.font_family if hasattr(self, 'font_family') else "helvetica"
        self.set_y(-15)
        self.set_font(current_font_family, "I", 8)
        self.cell(0, 10, f"Page {self.page_no()}/{{nb}}", align="C")

    def get_montant_versements_nets(self):
        """Récupère le montant total des versements nets"""
        if not self.df_contrat.empty and 'Montant total des versements nets' in self.df_contrat.columns:
            return self.df_contrat['Montant total des versements nets'].iloc[0]
        return 0.0


def calculate_kpis(pdf, df_contrat_sel, kpi_overrides=None):
    """Calcule les KPIs du contrat (TRA, performances, etc.)"""
    if kpi_overrides:
        return {
            'tra_str': kpi_overrides.get('tra_str', 'N/A'),
            'montant_versements_bruts_str': kpi_overrides.get('montant_versements_bruts_str', 'N/A'),
            'montant_versements_nets_kpi_str': kpi_overrides.get('montant_versements_nets_kpi_str', 'N/A'),
            'var_vs_brut_pct_str': kpi_overrides.get('var_vs_brut_pct_str', 'N/A'),
            'var_vs_net_pct_str': kpi_overrides.get('var_vs_net_pct_str', 'N/A'),
            'source_versements_label': kpi_overrides.get('source_versements_label', 'CSV contrats'),
            'frais_entree_str': kpi_overrides.get('frais_entree_str', 'N/A'),
            'taux_frais_str': kpi_overrides.get('taux_frais_str', 'N/A'),
            'tri_net_str': kpi_overrides.get('tri_net_str', 'N/A'),
            'tri_brut_str': kpi_overrides.get('tri_brut_str', 'N/A'),
        }

    # Calcul du TRA (approximation simple)
    tra_str = "N/A"
    if pdf.date_ouverture != "N/A" and pdf.date_valorisation_report != "N/A" and pdf.valorisation > 0:
        date_ouverture_dt = pd.to_datetime(pdf.date_ouverture, dayfirst=True, errors='coerce')
        date_valorisation_dt = pd.to_datetime(pdf.date_valorisation_report, dayfirst=True, errors='coerce')
        
        if pd.notna(date_ouverture_dt) and pd.notna(date_valorisation_dt):
            years = (date_valorisation_dt - date_ouverture_dt).days / 365.25
            if years > 0:
                montant_versements_nets_initial = pdf.get_montant_versements_nets()
                if montant_versements_nets_initial > 0:
                    tra = ((pdf.valorisation / montant_versements_nets_initial) ** (1 / years) - 1) * 100
                    tra_str = f"{tra:.2f}%".replace(".", ",")
                else:
                    tra_str = "N/A (V.N. nuls)"
            else:
                tra_str = "N/A (Durée <0)"
        else:
            tra_str = "N/A (Date invalide)"

    # Calcul des autres KPIs
    montant_versements_bruts = 0.0
    montant_versements_nets_kpi = 0.0

    if not df_contrat_sel.empty:
        if 'Montant total des versements bruts' in df_contrat_sel.columns:
            montant_versements_bruts = df_contrat_sel['Montant total des versements bruts'].iloc[0]
        if 'Montant total des versements nets' in df_contrat_sel.columns:
            montant_versements_nets_kpi = df_contrat_sel['Montant total des versements nets'].iloc[0]

    var_vs_brut_pct_str = "N/A"
    if montant_versements_bruts != 0:
        var_vs_brut_pct = ((pdf.valorisation - montant_versements_bruts) / montant_versements_bruts) * 100
        var_vs_brut_pct_str = f"{var_vs_brut_pct:.2f}%".replace(".", ",")

    var_vs_net_pct_str = "N/A"
    if montant_versements_nets_kpi != 0:
        var_vs_net_pct = ((pdf.valorisation - montant_versements_nets_kpi) / montant_versements_nets_kpi) * 100
        var_vs_net_pct_str = f"{var_vs_net_pct:.2f}%".replace(".", ",")

    montant_versements_bruts_str = f"{montant_versements_bruts:,.0f} €".replace(",", " ")
    montant_versements_nets_kpi_str = f"{montant_versements_nets_kpi:,.0f} €".replace(",", " ")

    return {
        'tra_str': tra_str,
        'montant_versements_bruts_str': montant_versements_bruts_str,
        'montant_versements_nets_kpi_str': montant_versements_nets_kpi_str,
        'var_vs_brut_pct_str': var_vs_brut_pct_str,
        'var_vs_net_pct_str': var_vs_net_pct_str,
        'source_versements_label': 'CSV contrats',
        'frais_entree_str': 'N/A',
        'taux_frais_str': 'N/A',
        'tri_net_str': 'N/A',
        'tri_brut_str': 'N/A',
    }


def add_kpis_section(pdf, kpis):
    """Ajoute la section des KPIs au rapport PDF"""
    current_font_family = pdf.font_family
    kpi_font_size = 10
    w_label_versement = 45 
    w_valeur_versement = 40 
    w_label_performance = 55

    # Ligne pour les KPIs Bruts
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_versement, 6, "Versements Bruts :", border=0, ln=0)
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(w_valeur_versement, 6, kpis['montant_versements_bruts_str'], border=0, ln=0, align="R")
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_performance, 6, " | Perf. / VB (%) :", border=0, ln=0, align="L")
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(0, 6, kpis['var_vs_brut_pct_str'], border=0, ln=True, align="R")
    
    # Ligne pour les KPIs Nets
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_versement, 6, "Versements Nets :", border=0, ln=0)
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(w_valeur_versement, 6, kpis['montant_versements_nets_kpi_str'], border=0, ln=0, align="R")
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_performance, 6, " | Perf. / VN (%) :", border=0, ln=0, align="L")
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(0, 6, kpis['var_vs_net_pct_str'], border=0, ln=True, align="R")

    # Affichage du TRA
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_versement, 6, "TRA (estimé) :", border=0, ln=0)
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(0, 6, kpis['tra_str'], border=0, ln=True, align="R")

    pdf.set_font(current_font_family, "", 8)
    pdf.cell(0, 5, f"Source des versements : {kpis['source_versements_label']}", border=0, ln=True)

    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_versement, 6, "Frais d'entrée :", border=0, ln=0)
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(w_valeur_versement, 6, kpis['frais_entree_str'], border=0, ln=0, align="R")
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_performance, 6, " | Taux frais :", border=0, ln=0, align="L")
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(0, 6, kpis['taux_frais_str'], border=0, ln=True, align="R")

    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_versement, 6, "TRI net :", border=0, ln=0)
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(w_valeur_versement, 6, kpis['tri_net_str'], border=0, ln=0, align="R")
    pdf.set_font(current_font_family, "B", kpi_font_size)
    pdf.cell(w_label_performance, 6, " | TRI brut :", border=0, ln=0, align="L")
    pdf.set_font(current_font_family, "", kpi_font_size)
    pdf.cell(0, 6, kpis['tri_brut_str'], border=0, ln=True, align="R")
    
    pdf.ln(5)


def add_section_title(pdf, title_text):
    """Ajoute un titre de section formaté"""
    pdf.set_font(pdf.font_family, "B", 12)
    pdf.set_fill_color(220, 220, 220)  # Gris clair pour le fond du titre
    pdf.cell(0, 8, title_text, ln=True, fill=True, align="L", border=0)
    pdf.ln(4)


def add_pie_charts_section(pdf, image_data_fig_typologie, image_data_fig_type_support):
    """Ajoute la section des graphiques en secteurs"""
    add_section_title(pdf, "Répartition de l'Allocation")
    pie_chart_y_start = pdf.get_y()
    pie_img_width = pdf.epw / 2 - 10  # Largeur pour chaque graphique en secteurs

    if image_data_fig_typologie:
        pdf.image(image_data_fig_typologie, x=10, y=pie_chart_y_start, w=pie_img_width, keep_aspect_ratio=True)
    
    if image_data_fig_type_support:
        pdf.image(image_data_fig_type_support, x=10 + pie_img_width + 5, y=pie_chart_y_start, w=pie_img_width, keep_aspect_ratio=True)
    
    # Estimer la hauteur des graphiques pour passer à la ligne correctement
    estimated_pie_height = pie_img_width * 0.75  # Supposons un ratio d'aspect typique
    pdf.set_y(pie_chart_y_start + estimated_pie_height + 5)
    pdf.ln(5)


def add_allocation_table(pdf, df_alloc_client_data):
    """Ajoute le tableau détaillé de l'allocation"""
    add_section_title(pdf, "Détail de l'Allocation")
    
    df_allocation_report = df_alloc_client_data[[
        'Support',
        'Type',
        'Encours en €',
        '+/- value (en €)',
        '+/- value (en %))']].sort_values(by='Encours en €', ascending=False).copy()

    # Formatage des colonnes numériques
    for col_name in ['Encours en €', '+/- value (en €)']:
        if col_name in df_allocation_report.columns:
            df_allocation_report[col_name] = pd.to_numeric(df_allocation_report[col_name], errors='coerce').fillna(0)
            df_allocation_report[col_name] = df_allocation_report[col_name].apply(lambda x: f"{x:,.0f}".replace(",", " "))
    
    if '+/- value (en %))' in df_allocation_report.columns:
        df_allocation_report['+/- value (en %))'] = pd.to_numeric(df_allocation_report['+/- value (en %))'], errors='coerce').fillna(0)
        df_allocation_report['+/- value (en %))'] = df_allocation_report['+/- value (en %))'].apply(lambda x: f"{x:.2f}%".replace(".", ","))
    
    df_allocation_report = df_allocation_report.astype(str)

    COLUMNS = [list(df_allocation_report)]
    ROWS = df_allocation_report.values.tolist()
    DATA = COLUMNS + ROWS

    pdf.set_font(pdf.font_family, "", 8)
    headings_style = FontFace(emphasis="BOLD", color=(255,255,255), fill_color=(80,80,80))
    
    table_width = pdf.epw - 15
    col_widths_ratio = (0.35, 0.25, 0.15, 0.15, 0.10)

    with pdf.table(
        borders_layout="HORIZONTAL_LINES",
        headings_style=headings_style,
        line_height=pdf.font_size * 1.8,
        text_align=("LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT"),
        width=table_width,
        col_widths=tuple(w * table_width for w in col_widths_ratio)
    ) as table:
        for data_row in DATA:
            row = table.row()
            for datum in data_row:
                row.cell(datum)


def convert_figure_to_image(fig, img_scale=1.5):
    """Convertit une figure Plotly en bytes d'image PNG"""
    if not fig:
        return None
    from pptx_report_generator import _ensure_kaleido_space_safe

    _ensure_kaleido_space_safe()
    return fig.to_image(format="png", scale=img_scale)


def generate_rapport_pdf(client_name, contrat_num, df_contrat_sel,
                         fig_typologie_plot, fig_supports_plot,
                         fig_waterfall_contract_plot, fig_waterfall_allocation_plot,
                         fig_distribution_SRI_plot, fig_SRI_contrat_plot,
                         fig_evol_plot, df_alloc_client_data,
                         fig_tri_plot=None, kpi_overrides=None):
    """
    Génère un rapport PDF complet pour un contrat donné
    
    Args:
        client_name: Nom du client
        contrat_num: Numéro du contrat
        df_contrat_sel: DataFrame avec les données du contrat sélectionné
        fig_*_plot: Figures Plotly pour les différents graphiques
        df_alloc_client_data: DataFrame avec les données d'allocation du client
        
    Returns:
        bytes: Données PDF en format bytes
    """
    img_scale = 1.5  # Échelle cohérente pour une meilleure qualité

    # Conversion des figures en images
    image_data_fig_typologie = convert_figure_to_image(fig_typologie_plot, img_scale)
    image_data_fig_type_support = convert_figure_to_image(fig_supports_plot, img_scale)
    image_data_fig_waterfall_contract = convert_figure_to_image(fig_waterfall_contract_plot, img_scale)
    image_data_fig_waterfall_allocation = convert_figure_to_image(fig_waterfall_allocation_plot, img_scale)
    image_data_fig_distribution_SRI = convert_figure_to_image(fig_distribution_SRI_plot, img_scale)
    image_data_fig_SRI_contrat = convert_figure_to_image(fig_SRI_contrat_plot, img_scale)
    image_data_fig_evol = convert_figure_to_image(fig_evol_plot, img_scale)
    image_data_fig_tri = convert_figure_to_image(fig_tri_plot, img_scale)

    # Création du PDF
    pdf = PDF(client=client_name, contrat=contrat_num, df_contrat_selected=df_contrat_sel)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # --- Page 1: Valorisation, Répartition Allocation, Détail Allocation ---
    pdf.set_font(pdf.font_family, "B", 13)
    pdf.cell(60, 8, "Valorisation Actuelle :", border=0, ln=0)
    pdf.set_font(pdf.font_family, "", 13)
    valorisation_text = f"{pdf.valorisation:,.0f} €".replace(",", " ")
    pdf.cell(0, 8, valorisation_text, border=0, ln=True)

    # Calcul et affichage des KPIs
    kpis = calculate_kpis(pdf, df_contrat_sel, kpi_overrides=kpi_overrides)
    add_kpis_section(pdf, kpis)

    # Graphiques en secteurs
    add_pie_charts_section(pdf, image_data_fig_typologie, image_data_fig_type_support)

    # Tableau détaillé de l'allocation
    add_allocation_table(pdf, df_alloc_client_data)

    # --- Page 2: Analyse de Performance du Contrat ---
    pdf.add_page()
    add_section_title(pdf, "Analyse de Performance du Contrat")
    img_center_x = pdf.w / 2 - (pdf.epw * 0.8) / 2  # Pour centrer les images
    
    if image_data_fig_waterfall_contract:
        pdf.image(image_data_fig_waterfall_contract, x=img_center_x, w=pdf.epw * 0.8, keep_aspect_ratio=True)
        pdf.ln(5)
    if image_data_fig_waterfall_allocation:
        pdf.image(image_data_fig_waterfall_allocation, x=img_center_x, w=pdf.epw * 0.8, keep_aspect_ratio=True)
        pdf.ln(5)

    # --- Page 3: Évolution de la Valorisation (si disponible) ---
    if image_data_fig_evol:
        pdf.add_page()
        add_section_title(pdf, "Évolution de la Valorisation du Contrat")
        pdf.image(image_data_fig_evol, x=pdf.w / 2 - (pdf.epw * 0.9) / 2, w=pdf.epw * 0.9, keep_aspect_ratio=True)
        pdf.ln(5)

    if image_data_fig_tri:
        pdf.add_page()
        add_section_title(pdf, "Évolution du TRI du Contrat")
        pdf.image(image_data_fig_tri, x=pdf.w / 2 - (pdf.epw * 0.9) / 2, w=pdf.epw * 0.9, keep_aspect_ratio=True)
        pdf.ln(5)

    # --- Page 4: Analyse du Risque (SRI) ---
    pdf.add_page()
    add_section_title(pdf, "Analyse du Risque (SRI)")
    
    if image_data_fig_distribution_SRI:
        pdf.image(image_data_fig_distribution_SRI, x=img_center_x, w=pdf.epw * 0.8, keep_aspect_ratio=True)
        pdf.ln(5)
    if image_data_fig_SRI_contrat:
        pdf.image(image_data_fig_SRI_contrat, x=pdf.w / 2 - (pdf.epw * 0.4) / 2, w=pdf.epw * 0.4, keep_aspect_ratio=True)
        pdf.ln(5)

    # Génération du PDF final
    pdf_data = pdf.output(dest='S')
    if isinstance(pdf_data, bytearray):
        return bytes(pdf_data)
    return pdf_data


def generate_exposition_filters_pdf(contrats_resume: pd.DataFrame,
                                    fonds_selectionnes: list,
                                    df_allocations: pd.DataFrame) -> bytes:
    """
    Génère un PDF tabulaire listant les résultats des filtres d'exposition.

        Colonnes :
            - Nom
            - Prénom
            - Type du contrat (utilise la colonne 'Prestation')
            - Fonds du filtre (une ligne par fond dans la cellule)
            - Encours des fonds sélectionnés
            - % du contrat représenté par ces fonds

    Args:
        contrats_resume: DataFrame agrégé avec au moins les colonnes
            ['Numéro contrat', 'Nom', 'Prénom', 'Prestation'].
        fonds_selectionnes: Liste des fonds sélectionnés par l'utilisateur.
        df_allocations: DataFrame des allocations contenant au moins
            ['Numéro contrat', 'Support'].

    Returns:
        bytes: Le contenu du PDF.
    """
    # Création simple d'un PDF
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Titre
    pdf.set_font("helvetica", "B", 14)
    pdf.cell(0, 9, "Export Exposition - Résultats des filtres", ln=True)
    pdf.set_font("helvetica", "", 10)
    if fonds_selectionnes:
        filtre_txt = ", ".join(fonds_selectionnes)
        pdf.multi_cell(0, 6, f"Fonds filtrés : {filtre_txt}")
    pdf.ln(3)

    # Préparer les données du tableau
    columns = [
        "Nom",
        "Prénom",
        "Type du contrat",
        "Fonds du filtre",
        "Encours fonds sélectionnés",
        "% du contrat",
        "",
        ""
    ]

    # Calcul des fonds par contrat (limités aux fonds sélectionnés)
    def fonds_du_contrat(contrat_num: str) -> str:
        df_fonds = df_allocations[(df_allocations['Numéro contrat'] == contrat_num) &
                                  (df_allocations['Support'].isin(fonds_selectionnes))]
        fonds_list = df_fonds['Support'].dropna().astype(str).tolist()
        # Une ligne par fond dans la cellule
        return "\n".join(sorted(fonds_list)) if fonds_list else ""

    def encours_fonds_selectionnes(contrat_num: str) -> float:
        df_fonds = df_allocations[(df_allocations['Numéro contrat'] == contrat_num) &
                                  (df_allocations['Support'].isin(fonds_selectionnes))]
        if 'Encours en €' in df_fonds.columns:
            return float(pd.to_numeric(df_fonds['Encours en €'], errors='coerce').fillna(0).sum())
        return 0.0

    # Construction des lignes
    rows = []
    required_cols = {'Numéro contrat', 'Nom', 'Prénom', 'Prestation', 'Encours en €'}
    if not set(required_cols).issubset(set(contrats_resume.columns)):
        # Si les colonnes ne sont pas toutes présentes, renvoyer un PDF minimal avec message
        pdf.set_text_color(200, 0, 0)
        pdf.multi_cell(0, 6, "Colonnes manquantes pour générer l'export. Veuillez vérifier les données.")
        pdf_data = pdf.output(dest='S')
        return bytes(pdf_data) if isinstance(pdf_data, bytearray) else pdf_data

    rows_data = []
    for _, row in contrats_resume.iterrows():
        nom = str(row.get('Nom', ''))
        prenom = str(row.get('Prénom', ''))
        type_contrat = str(row.get('Prestation', ''))
        contrat_num = row.get('Numéro contrat')
        fonds_cell = fonds_du_contrat(contrat_num)
        encours_sel = encours_fonds_selectionnes(contrat_num)
        encours_total_contrat = float(row.get('Encours en €', 0) or 0)
        pct = (encours_sel / encours_total_contrat * 100.0) if encours_total_contrat > 0 else 0.0
        rows_data.append({
            'Nom': nom,
            'Prénom': prenom,
            'Type du contrat': type_contrat,
            'Fonds du filtre': fonds_cell,
            'Encours': encours_sel,
            'Pct': pct
        })

    # Trier par % du contrat décroissant
    rows_data.sort(key=lambda r: r['Pct'], reverse=True)

    # Formater les lignes pour affichage
    rows = []
    for r in rows_data:
        encours_str = f"{r['Encours']:,.0f}".replace(',', ' ')
        pct_str = f"{r['Pct']:.1f}%".replace('.', ',')
        rows.append([
            r['Nom'], r['Prénom'], r['Type du contrat'], r['Fonds du filtre'], encours_str, pct_str, "", ""
        ])

    # Styles d'entêtes
    try:
        from fpdf.fonts import FontFace as _FontFace
        headings_style = _FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(80, 80, 80))
    except Exception:
        headings_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(80, 80, 80))

    # Paramètres de tableau
    table_width = pdf.epw
    # Ratios de colonnes (ajuster pour laisser de l'espace au champ multi-lignes)
    # Ajustement des largeurs pour intégrer 2 colonnes vides (OUI/NON)
    # Total = 1.00
    col_widths_ratio = (0.14, 0.14, 0.12, 0.28, 0.12, 0.08, 0.06, 0.06)

    # Construire le tableau
    pdf.set_font("helvetica", "", 9)
    with pdf.table(
        borders_layout="ALL",
        headings_style=headings_style,
        line_height=pdf.font_size * 1.9,
        text_align=("LEFT", "LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "CENTER", "CENTER"),
        width=table_width,
        col_widths=tuple(w * table_width for w in col_widths_ratio)
    ) as table:
        # Ligne d'entête
        header_row = table.row()
        for col in columns:
            header_row.cell(col)

        # Lignes de données
        for data_row in rows:
            row_obj = table.row()
            for datum in data_row:
                # Le moteur de table de fpdf2 supporte MultiCell et les \n
                row_obj.cell(str(datum))

    # Sortie
    pdf_data = pdf.output(dest='S')
    if isinstance(pdf_data, bytearray):
        return bytes(pdf_data)
    return pdf_data


# =============================================================================
# Rapport PDF A4 Portrait — Sections éditoriales alignées sur le PowerPoint
# =============================================================================

_NAVY = (0x1B, 0x36, 0x5D)
_ACCENT_BLUE = (0x2E, 0x75, 0xB6)
_LIGHT_BLUE_TEXT = (0xDC, 0xE6, 0xF2)
_DARK_TEXT = (0x1F, 0x29, 0x37)
_MUTED_TEXT = (0x6B, 0x72, 0x80)
_CARD_BG = (0xF3, 0xF6, 0xFA)
_CARD_BORDER = (0xD1, 0xD9, 0xE6)
_ZEBRA_BG = (0xF8, 0xFA, 0xFC)
_TOTAL_ROW_BG = (0xE6, 0xEE, 0xF8)
_WHITE = (0xFF, 0xFF, 0xFF)
_GREEN_ROW_BG = (0xF0, 0xF9, 0xF4)
_GREEN_CELL_BG = (0xDC, 0xF2, 0xE4)
_GREEN_TEXT = (0x13, 0x73, 0x33)
_RED_ROW_BG = (0xFD, 0xF4, 0xF4)
_RED_CELL_BG = (0xFD, 0xDE, 0xDC)
_RED_TEXT = (0xC5, 0x22, 0x1F)


def count_pdf_pages(pdf_bytes: bytes | None) -> int:
    """Retourne le nombre réel de pages contenues dans un flux PDF."""
    if not pdf_bytes:
        return 0
    return len(re.findall(rb"/Type\s*/Page\b(?!s)", pdf_bytes))


def _pdf_safe_text(text: str, use_unicode: bool) -> str:
    s = str(text or "")
    if use_unicode:
        return s
    replacements = {
        "€": "EUR",
        "•": "-",
        "—": "-",
        "–": "-",
        "’": "'",
        "‘": "'",
        "“": '"',
        "”": '"',
        "…": "...",
        "→": "->",
        "\u00a0": " ",
        "\u202f": " ",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    return s.encode("latin-1", errors="replace").decode("latin-1")


class BilanPDF(FPDF):
    """Moteur de rapport PDF A4 Portrait (210 × 297 mm) à sections fluides."""

    PAGE_W = 210.0
    PAGE_H = 297.0
    MARGIN_X = 14.0
    USABLE_W = 182.0
    CONTENT_TOP_Y = 20.0
    CONTENT_BOTTOM_Y = 278.0

    def __init__(
        self,
        *,
        client_name: str = "",
        contrat_num: str = "",
        enveloppe: str = "",
        partenaire: str = "",
        cabinet: str = "Avenir-Patrimoine",
        date_val_str: str = "N/A",
        date_ouv_str: str = "N/A",
        is_per: bool = False,
    ) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_margins(self.MARGIN_X, 0.0, self.MARGIN_X)
        self.set_auto_page_break(auto=False)
        self.alias_nb_pages()
        self.client_name = client_name
        self.contrat_num = contrat_num
        self.enveloppe = enveloppe
        self.partenaire = partenaire
        self.cabinet = cabinet
        self.date_val_str = date_val_str
        self.date_ouv_str = date_ouv_str
        self.is_per = is_per
        self.font_family_name = "helvetica"
        self.use_unicode_fonts = False
        self._setup_fonts()

    def _setup_fonts(self) -> None:
        base_dir = Path(__file__).resolve().parent
        try:
            self.add_font(family="Calibri", style="", fname=str(base_dir / "Calibri.ttf"))
            self.add_font(family="Calibri", style="B", fname=str(base_dir / "Calibri Bold.ttf"))
            self.add_font(family="Calibri", style="I", fname=str(base_dir / "Calibri Italic.ttf"))
            self.font_family_name = "Calibri"
            self.use_unicode_fonts = True
        except Exception:
            self.font_family_name = "helvetica"
            self.use_unicode_fonts = False

    def _txt(self, text: str) -> str:
        return _pdf_safe_text(text, self.use_unicode_fonts)

    def _truncate_text(self, text: str, max_w_mm: float) -> str:
        s = self._txt(" ".join(str(text or "").splitlines()).strip())
        if not s or self.get_string_width(s) <= max_w_mm:
            return s
        ell = "..."
        ell_w = self.get_string_width(ell)
        avail = max(1.0, max_w_mm - ell_w)
        out = s
        while len(out) > 1 and self.get_string_width(out) > avail:
            out = out[:-1]
        return out.rstrip() + ell

    def header(self) -> None:
        pass

    def footer(self) -> None:
        pass

    def draw_rounded_box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fill_rgb: tuple[int, int, int] = _CARD_BG,
        border_rgb: tuple[int, int, int] | None = _CARD_BORDER,
        line_w: float = 0.25,
        radius: float = 1.6,
    ) -> None:
        self.set_fill_color(*fill_rgb)
        if border_rgb is not None:
            self.set_draw_color(*border_rgb)
            self.set_line_width(line_w)
            style = "DF"
        else:
            style = "F"
        try:
            self.rect(x, y, w, h, style=style, round_corners=True, corner_radius=radius)
        except TypeError:
            self.rect(x, y, w, h, style=style)

    def _draw_running_footer(self) -> None:
        self.set_draw_color(*_CARD_BORDER)
        self.set_line_width(0.25)
        self.line(self.MARGIN_X, 282.5, self.PAGE_W - self.MARGIN_X, 282.5)
        self.set_text_color(*_MUTED_TEXT)
        self.set_font(self.font_family_name, "I", 7.6)
        left_txt = f"Bilan de contrat — {self.client_name} — {self.partenaire} N° {self.contrat_num}"
        self.set_xy(self.MARGIN_X, 284.0)
        self.cell(145.0, 5.5, self._truncate_text(left_txt, 143.0), border=0, align="L")
        self.set_xy(161.0, 284.0)
        self.cell(35.0, 5.5, self._txt(f"Page {self.page_no()} / {{nb}}"), border=0, align="R")

    def _draw_running_header(self) -> None:
        # Liseré supérieur marine
        self.set_fill_color(*_NAVY)
        self.rect(0, 0, self.PAGE_W, 2.2, style="F")
        self.set_fill_color(*_ACCENT_BLUE)
        self.rect(0, 2.2, self.PAGE_W, 0.7, style="F")

        self.set_text_color(*_NAVY)
        self.set_font(self.font_family_name, "B", 8.2)
        self.set_xy(self.MARGIN_X, 6.2)
        left_hdr = f"{self.cabinet} — Bilan de contrat : {self.client_name}"
        self.cell(112.0, 5.5, self._truncate_text(left_hdr, 110.0), border=0, align="L")

        self.set_text_color(*_MUTED_TEXT)
        self.set_font(self.font_family_name, "", 7.8)
        self.set_xy(126.0, 6.2)
        right_hdr = f"{self.enveloppe} • N° {self.contrat_num}"
        self.cell(70.0, 5.5, self._truncate_text(right_hdr, 68.0), border=0, align="R")

        self.set_draw_color(*_CARD_BORDER)
        self.set_line_width(0.25)
        self.line(self.MARGIN_X, 14.5, self.PAGE_W - self.MARGIN_X, 14.5)

    def start_report_first_page(self) -> None:
        """Page 1 : bandeau d'en-tête éditorial (fond marine) sans page de garde vide."""
        self.add_page()
        # Bandeau supérieur marine (y = 0..34 mm)
        self.set_fill_color(*_NAVY)
        self.rect(0, 0, self.PAGE_W, 33.0, style="F")
        self.set_fill_color(*_ACCENT_BLUE)
        self.rect(0, 33.0, self.PAGE_W, 1.3, style="F")

        # Colonne gauche
        self.set_text_color(*_LIGHT_BLUE_TEXT)
        self.set_font(self.font_family_name, "B", 7.8)
        self.set_xy(self.MARGIN_X, 6.0)
        self.cell(124.0, 4.5, self._truncate_text(f"{self.cabinet.upper()}  —  RAPPORT PATRIMONIAL", 122.0), border=0, align="L")

        self.set_text_color(*_WHITE)
        self.set_font(self.font_family_name, "B", 15.5)
        self.set_xy(self.MARGIN_X, 11.8)
        self.cell(126.0, 8.2, self._truncate_text(f"Bilan de contrat — {self.client_name}", 124.0), border=0, align="L")

        self.set_text_color(*_LIGHT_BLUE_TEXT)
        self.set_font(self.font_family_name, "", 8.8)
        self.set_xy(self.MARGIN_X, 21.8)
        contract_line = f"{self.enveloppe}  •  {self.partenaire}  •  N° {self.contrat_num}"
        self.cell(126.0, 5.5, self._truncate_text(contract_line, 124.0), border=0, align="L")

        # Colonne droite (dates + badge PER éventuel)
        self.set_text_color(*_LIGHT_BLUE_TEXT)
        self.set_font(self.font_family_name, "", 7.8)
        self.set_xy(142.0, 7.2)
        self.cell(54.0, 4.5, self._txt(f"Valorisation au {self.date_val_str}"), border=0, align="R")
        self.set_xy(142.0, 12.2)
        self.cell(54.0, 4.5, self._txt(f"Ouvert le {self.date_ouv_str}"), border=0, align="R")

        if self.is_per:
            self.draw_rounded_box(
                150.0, 20.0, 46.0, 7.2,
                fill_rgb=_GREEN_CELL_BG, border_rgb=_GREEN_TEXT, line_w=0.25, radius=1.4,
            )
            self.set_text_color(*_GREEN_TEXT)
            self.set_font(self.font_family_name, "B", 7.4)
            self.set_xy(150.0, 20.8)
            self.cell(46.0, 5.6, self._txt("PER — IR 30 % inclus"), border=0, align="C")

        self._draw_running_footer()
        self.set_xy(self.MARGIN_X, 40.0)

    def new_page(self) -> None:
        """Ouvre une page de suite avec en-tête fin et pied de page."""
        self.add_page()
        self._draw_running_header()
        self._draw_running_footer()
        self.set_xy(self.MARGIN_X, self.CONTENT_TOP_Y)

    def ensure_space(self, needed_h_mm: float) -> bool:
        """Saute de page si la hauteur demandée dépasse la zone utile. Retourne True si saut."""
        if self.get_y() + needed_h_mm > self.CONTENT_BOTTOM_Y:
            self.new_page()
            return True
        return False

    def draw_section_header(
        self,
        number: str,
        title: str,
        subtitle: str | None = None,
        keep_with_next_h: float = 18.0,
    ) -> None:
        """Titre de section numéroté avec barre accent marine et fond doux."""
        band_h = 12.2 if subtitle else 9.0
        # Évite tout titre orphelin en bas de page
        self.ensure_space(band_h + 3.2 + keep_with_next_h)
        y = self.get_y()
        self.draw_rounded_box(
            self.MARGIN_X, y, self.USABLE_W, band_h,
            fill_rgb=_CARD_BG, border_rgb=_CARD_BORDER, line_w=0.2, radius=1.0,
        )
        self.set_fill_color(*_NAVY)
        self.rect(self.MARGIN_X, y, 3.5, band_h, style="F")

        self.set_text_color(*_NAVY)
        self.set_font(self.font_family_name, "B", 11.0)
        self.set_xy(self.MARGIN_X + 6.0, y + (1.4 if subtitle else 1.8))
        full_title = f"{number} — {title}" if number else title
        self.cell(self.USABLE_W - 8.5, 5.4, self._truncate_text(full_title, self.USABLE_W - 9.0), border=0, align="L")

        if subtitle:
            self.set_text_color(*_MUTED_TEXT)
            self.set_font(self.font_family_name, "", 7.8)
            self.set_xy(self.MARGIN_X + 6.0, y + 7.0)
            self.cell(self.USABLE_W - 8.5, 4.0, self._truncate_text(subtitle, self.USABLE_W - 9.0), border=0, align="L")

        self.set_xy(self.MARGIN_X, y + band_h + 3.2)

    def draw_subsection_title(
        self,
        title: str,
        note: str | None = None,
        keep_with_next_h: float = 12.0,
    ) -> None:
        """Sous-titre éditorial souligné d'un filet fin."""
        needed = 12.5 if note else 8.0
        self.ensure_space(needed + keep_with_next_h)
        y = self.get_y()
        self.set_text_color(*_NAVY)
        self.set_font(self.font_family_name, "B", 9.5)
        self.set_xy(self.MARGIN_X, y)
        self.cell(self.USABLE_W, 5.0, self._truncate_text(title, self.USABLE_W - 1.0), border=0, align="L")
        y_line = y + 5.2
        self.set_draw_color(*_ACCENT_BLUE)
        self.set_line_width(0.35)
        self.line(self.MARGIN_X, y_line, self.MARGIN_X + 26.0, y_line)
        self.set_draw_color(*_CARD_BORDER)
        self.set_line_width(0.18)
        self.line(self.MARGIN_X + 26.0, y_line, self.MARGIN_X + self.USABLE_W, y_line)
        cur_y = y_line + 1.8
        if note:
            self.set_text_color(*_MUTED_TEXT)
            self.set_font(self.font_family_name, "I", 7.6)
            self.set_xy(self.MARGIN_X, cur_y)
            self.multi_cell(self.USABLE_W, 3.8, self._txt(note), border=0, align="L")
            cur_y = self.get_y() + 1.4
        self.set_xy(self.MARGIN_X, cur_y)

    def draw_kpi_grid(
        self,
        cards: list[tuple[str, str]],
        cols: int = 4,
        card_h: float = 15.0,
        gap_x: float = 3.0,
        gap_y: float = 2.8,
        value_size: float = 10.8,
    ) -> None:
        if not cards:
            return
        rows_count = (len(cards) + cols - 1) // cols
        total_h = rows_count * card_h + max(0, rows_count - 1) * gap_y
        self.ensure_space(total_h + 2.0)
        start_y = self.get_y()
        card_w = (self.USABLE_W - gap_x * (cols - 1)) / cols
        for idx, (label, value) in enumerate(cards):
            r = idx // cols
            c = idx % cols
            x = self.MARGIN_X + c * (card_w + gap_x)
            y = start_y + r * (card_h + gap_y)
            self.draw_rounded_box(x, y, card_w, card_h, fill_rgb=_CARD_BG, border_rgb=_CARD_BORDER, line_w=0.22, radius=1.5)
            self.set_fill_color(*_ACCENT_BLUE)
            self.rect(x, y, card_w, 0.9, style="F")
            self.set_text_color(*_MUTED_TEXT)
            self.set_font(self.font_family_name, "", 7.1)
            self.set_xy(x + 2.6, y + 2.0)
            self.cell(card_w - 5.2, 4.0, self._truncate_text(label, card_w - 5.2), border=0, align="L")
            self.set_text_color(*_NAVY)
            self.set_font(self.font_family_name, "B", value_size)
            self.set_xy(x + 2.6, y + 6.8)
            self.cell(card_w - 5.2, 6.2, self._truncate_text(value, card_w - 5.2), border=0, align="L")
        self.set_xy(self.MARGIN_X, start_y + total_h + 4.0)

    def draw_info_box(self, text: str, italic: bool = True) -> None:
        self.ensure_space(16.0)
        y = self.get_y()
        box_h = 12.0
        self.draw_rounded_box(self.MARGIN_X, y, self.USABLE_W, box_h, fill_rgb=_ZEBRA_BG, border_rgb=_CARD_BORDER, line_w=0.2, radius=1.2)
        self.set_text_color(*_MUTED_TEXT)
        self.set_font(self.font_family_name, "I" if italic else "", 8.2)
        self.set_xy(self.MARGIN_X + 4.0, y + 3.6)
        self.cell(self.USABLE_W - 8.0, 5.0, self._truncate_text(text, self.USABLE_W - 8.0), border=0, align="C")
        self.set_xy(self.MARGIN_X, y + box_h + 4.0)

    def draw_image_block(
        self,
        png_bytes: bytes | None,
        max_w_mm: float = 182.0,
        max_h_mm: float = 84.0,
        aspect_ratio: float = 1240 / 580,
        empty_message: str = "Données indisponibles.",
    ) -> None:
        """Insère une figure centrée en respectant le flux vertical."""
        if not png_bytes:
            self.draw_info_box(empty_message, italic=True)
            return

        if max_w_mm / max(max_h_mm, 0.1) > aspect_ratio:
            draw_h = max_h_mm
            draw_w = draw_h * aspect_ratio
        else:
            draw_w = max_w_mm
            draw_h = draw_w / max(aspect_ratio, 0.1)

        self.ensure_space(draw_h + 4.0)
        y = self.get_y()
        draw_x = self.MARGIN_X + (self.USABLE_W - draw_w) / 2.0
        self.image(BytesIO(png_bytes), x=draw_x, y=y, w=draw_w, h=draw_h)
        self.set_xy(self.MARGIN_X, y + draw_h + 4.0)

    def draw_dual_images_block(
        self,
        left_png: bytes | None,
        right_png: bytes | None,
        col_w_mm: float = 88.0,
        max_h_mm: float = 76.0,
        aspect_ratio: float = 680 / 580,
        left_empty: str = "Graphique indisponible.",
        right_empty: str = "Graphique indisponible.",
    ) -> None:
        """Affiche deux graphiques côte à côte sur la largeur utile."""
        self.ensure_space(max_h_mm + 4.0)
        y = self.get_y()
        gap = self.USABLE_W - 2.0 * col_w_mm
        positions = [
            (self.MARGIN_X, left_png, left_empty),
            (self.MARGIN_X + col_w_mm + gap, right_png, right_empty),
        ]
        max_drawn_h = 0.0
        for px, data, emp in positions:
            if not data:
                self.draw_rounded_box(px, y, col_w_mm, max_h_mm, fill_rgb=_ZEBRA_BG, border_rgb=_CARD_BORDER, line_w=0.2, radius=1.2)
                self.set_text_color(*_MUTED_TEXT)
                self.set_font(self.font_family_name, "I", 8.0)
                self.set_xy(px + 4.0, y + max_h_mm / 2.0 - 4.0)
                self.multi_cell(col_w_mm - 8.0, 4.5, self._txt(emp), border=0, align="C")
                max_drawn_h = max(max_drawn_h, max_h_mm)
                continue
            if col_w_mm / max(max_h_mm, 0.1) > aspect_ratio:
                dh = max_h_mm
                dw = dh * aspect_ratio
            else:
                dw = col_w_mm
                dh = dw / max(aspect_ratio, 0.1)
            dx = px + (col_w_mm - dw) / 2.0
            dy = y + (max_h_mm - dh) / 2.0
            self.image(BytesIO(data), x=dx, y=dy, w=dw, h=dh)
            max_drawn_h = max(max_drawn_h, max_h_mm)
        self.set_xy(self.MARGIN_X, y + max_drawn_h + 4.0)

    def draw_flowing_table(
        self,
        headers: list[str],
        col_widths_mm: list[float],
        col_aligns: list[str],
        rows: list[list[str]],
        total_row: list[str] | None = None,
        color_evolution: bool = False,
        row_h: float = 6.0,
        hdr_h: float = 6.8,
        font_size: float = 7.6,
        empty_message: str = "Aucune donnée disponible.",
    ) -> None:
        """Dessine un tableau multi-pages fluide avec répétition automatique des en-têtes."""
        if not rows:
            self.draw_info_box(empty_message, italic=True)
            return

        def _draw_header(at_y: float) -> float:
            cx = self.MARGIN_X
            self.set_fill_color(*_NAVY)
            self.set_draw_color(*_NAVY)
            self.set_line_width(0.2)
            self.set_text_color(*_WHITE)
            self.set_font(self.font_family_name, "B", max(font_size, 7.6))
            for col_i, h_txt in enumerate(headers):
                cw = col_widths_mm[col_i]
                self.set_xy(cx, at_y)
                self.cell(cw, hdr_h, self._truncate_text(h_txt, cw - 2.4), border=1, fill=True, align=col_aligns[col_i])
                cx += cw
            return at_y + hdr_h

        # Assure au moins l'en-tête + 2 lignes sur la page courante
        self.ensure_space(hdr_h + row_h * min(len(rows), 2) + 2.0)
        cur_y = _draw_header(self.get_y())

        self.set_draw_color(*_CARD_BORDER)
        self.set_line_width(0.15)
        for r_idx, row_vals in enumerate(rows):
            if cur_y + row_h > self.CONTENT_BOTTOM_Y:
                self.new_page()
                cur_y = _draw_header(self.get_y())
                self.set_draw_color(*_CARD_BORDER)
                self.set_line_width(0.15)

            row_bg = _WHITE if r_idx % 2 == 0 else _ZEBRA_BG
            evol_tone = None
            if color_evolution and len(row_vals) >= 5:
                ev_str = str(row_vals[-1] or "").strip()
                if ev_str.startswith("+") and "0,00" not in ev_str and "+0.00" not in ev_str:
                    row_bg = _GREEN_ROW_BG
                    evol_tone = "green"
                elif ev_str.startswith("-"):
                    row_bg = _RED_ROW_BG
                    evol_tone = "red"

            cx = self.MARGIN_X
            for c_idx, val in enumerate(row_vals):
                cw = col_widths_mm[c_idx]
                cell_bg = row_bg
                cell_fg = _DARK_TEXT
                cell_bold = False
                if color_evolution and c_idx == len(row_vals) - 1 and evol_tone == "green":
                    cell_bg = _GREEN_CELL_BG
                    cell_fg = _GREEN_TEXT
                    cell_bold = True
                elif color_evolution and c_idx == len(row_vals) - 1 and evol_tone == "red":
                    cell_bg = _RED_CELL_BG
                    cell_fg = _RED_TEXT
                    cell_bold = True

                self.set_fill_color(*cell_bg)
                self.set_text_color(*cell_fg)
                self.set_font(self.font_family_name, "B" if cell_bold else "", font_size)
                self.set_xy(cx, cur_y)
                self.cell(cw, row_h, self._truncate_text(str(val), cw - 2.2), border=1, fill=True, align=col_aligns[c_idx])
                cx += cw
            cur_y += row_h

        if total_row:
            tot_h = row_h + 0.8
            if cur_y + tot_h > self.CONTENT_BOTTOM_Y:
                self.new_page()
                cur_y = _draw_header(self.get_y())
            cx = self.MARGIN_X
            self.set_draw_color(*_ACCENT_BLUE)
            self.set_line_width(0.25)
            for c_idx, val in enumerate(total_row):
                cw = col_widths_mm[c_idx]
                cell_bg = _TOTAL_ROW_BG
                cell_fg = _NAVY
                if color_evolution and c_idx == len(total_row) - 1:
                    vs = str(val or "").strip()
                    if vs.startswith("+") and "0,00" not in vs and "+0.00" not in vs:
                        cell_bg = _GREEN_CELL_BG
                        cell_fg = _GREEN_TEXT
                    elif vs.startswith("-"):
                        cell_bg = _RED_CELL_BG
                        cell_fg = _RED_TEXT
                self.set_fill_color(*cell_bg)
                self.set_text_color(*cell_fg)
                self.set_font(self.font_family_name, "B", font_size)
                self.set_xy(cx, cur_y)
                self.cell(cw, tot_h, self._truncate_text(str(val), cw - 2.2), border=1, fill=True, align=col_aligns[c_idx])
                cx += cw
            cur_y += tot_h

        self.set_xy(self.MARGIN_X, cur_y + 4.0)

    def draw_closing_block(self, cgp_name: str, valorisation_str: str) -> None:
        """Bloc final : cabinet conseil, références du dossier et mentions réglementaires."""
        self.ensure_space(54.0)
        y = self.get_y() + 2.0
        self.set_draw_color(*_ACCENT_BLUE)
        self.set_line_width(0.4)
        self.line(self.MARGIN_X, y, self.MARGIN_X + self.USABLE_W, y)
        y += 4.5

        gap = 6.0
        card_w = (self.USABLE_W - gap) / 2.0
        card_h = 28.0

        # Carte gauche — Cabinet conseil
        lx = self.MARGIN_X
        self.draw_rounded_box(lx, y, card_w, card_h, fill_rgb=_CARD_BG, border_rgb=_CARD_BORDER, line_w=0.22, radius=1.6)
        self.set_fill_color(*_NAVY)
        self.rect(lx, y, card_w, 1.1, style="F")
        self.set_text_color(*_ACCENT_BLUE)
        self.set_font(self.font_family_name, "B", 7.2)
        self.set_xy(lx + 4.0, y + 3.2)
        self.cell(card_w - 8.0, 4.0, self._txt("VOTRE CABINET CONSEIL"), border=0, align="L")
        self.set_text_color(*_NAVY)
        self.set_font(self.font_family_name, "B", 11.0)
        self.set_xy(lx + 4.0, y + 8.0)
        self.cell(card_w - 8.0, 5.5, self._truncate_text(self.cabinet, card_w - 8.0), border=0, align="L")
        self.set_text_color(*_DARK_TEXT)
        self.set_font(self.font_family_name, "B", 8.8)
        self.set_xy(lx + 4.0, y + 14.5)
        self.cell(card_w - 8.0, 4.5, self._truncate_text(cgp_name, card_w - 8.0), border=0, align="L")
        self.set_text_color(*_MUTED_TEXT)
        self.set_font(self.font_family_name, "I", 7.8)
        self.set_xy(lx + 4.0, y + 19.5)
        self.cell(card_w - 8.0, 4.2, self._txt("Conseil en Gestion de Patrimoine"), border=0, align="L")

        # Carte droite — Références du dossier
        rx = self.MARGIN_X + card_w + gap
        self.draw_rounded_box(rx, y, card_w, card_h, fill_rgb=_CARD_BG, border_rgb=_CARD_BORDER, line_w=0.22, radius=1.6)
        self.set_fill_color(*_ACCENT_BLUE)
        self.rect(rx, y, card_w, 1.1, style="F")
        self.set_text_color(*_ACCENT_BLUE)
        self.set_font(self.font_family_name, "B", 7.2)
        self.set_xy(rx + 4.0, y + 3.2)
        self.cell(card_w - 8.0, 4.0, self._txt("RÉFÉRENCES DU DOSSIER"), border=0, align="L")
        self.set_text_color(*_NAVY)
        self.set_font(self.font_family_name, "B", 10.5)
        self.set_xy(rx + 4.0, y + 8.0)
        self.cell(card_w - 8.0, 5.2, self._truncate_text(self.client_name, card_w - 8.0), border=0, align="L")
        self.set_text_color(*_DARK_TEXT)
        self.set_font(self.font_family_name, "", 8.2)
        self.set_xy(rx + 4.0, y + 14.2)
        self.cell(card_w - 8.0, 4.4, self._truncate_text(f"{self.enveloppe} • {self.partenaire} • N° {self.contrat_num}", card_w - 8.0), border=0, align="L")
        self.set_text_color(*_MUTED_TEXT)
        self.set_font(self.font_family_name, "", 7.8)
        self.set_xy(rx + 4.0, y + 19.5)
        self.cell(card_w - 8.0, 4.2, self._truncate_text(f"Valorisation au {self.date_val_str} : {valorisation_str}  |  Ouvert le {self.date_ouv_str}", card_w - 8.0), border=0, align="L")

        # Mentions réglementaires
        my = y + card_h + 4.0
        self.draw_rounded_box(self.MARGIN_X, my, self.USABLE_W, 13.5, fill_rgb=_ZEBRA_BG, border_rgb=_CARD_BORDER, line_w=0.18, radius=1.2)
        self.set_text_color(*_MUTED_TEXT)
        self.set_font(self.font_family_name, "I", 7.1)
        self.set_xy(self.MARGIN_X + 3.5, my + 2.2)
        disclaimer = (
            "Avertissement & Mentions réglementaires : Ce rapport patrimonial est un document strictement confidentiel "
            "établi à l'attention exclusive du titulaire du contrat. Les performances passées ne préjugent pas des performances "
            "futures et ne sont pas constantes dans le temps. Les supports en unités de compte présentent un risque de perte en capital."
        )
        self.multi_cell(self.USABLE_W - 7.0, 3.6, self._txt(disclaimer), border=0, align="L")
        self.set_xy(self.MARGIN_X, my + 16.0)


def generate_contract_pdf_from_context(
    ctx: dict[str, Any],
    df_contrat_sel: pd.DataFrame,
) -> bytes:
    """Génère un rapport PDF A4 Portrait à sections reprenant 100 % des infos du PowerPoint."""
    from pptx_report_generator import (
        _compact_arbitrages_rows,
        _compact_versements_rows,
        _fmt_eur,
        _load_mandataire_info,
        convert_figure_to_png_bytes,
        prepare_operations_tables,
    )
    from reporting_helpers import extract_suravenir_adjustments, prepare_portfolio_lines_table

    client_name = str(ctx.get("client_name") or "").strip()
    contrat_num = str(ctx.get("contrat_num") or "").strip()
    is_per = bool(ctx.get("is_per"))
    tri_analysis = ctx.get("tri_analysis")
    suravenir_details = ctx.get("suravenir_details")
    surav_adj = extract_suravenir_adjustments(suravenir_details)
    kpis = ctx.get("kpis") or {}
    df_allocations_client = ctx.get("df_allocations_client")

    enveloppe = (
        str(df_contrat_sel["Enveloppe"].iloc[0])
        if df_contrat_sel is not None and not df_contrat_sel.empty and "Enveloppe" in df_contrat_sel.columns
        else "N/A"
    )
    partenaire = (
        str(df_contrat_sel["Partenaire"].iloc[0])
        if df_contrat_sel is not None and not df_contrat_sel.empty and "Partenaire" in df_contrat_sel.columns
        else "N/A"
    )
    valorisation = (
        float(df_contrat_sel["Valorisation"].iloc[0])
        if df_contrat_sel is not None and not df_contrat_sel.empty and "Valorisation" in df_contrat_sel.columns
        else 0.0
    )
    valorisation_eff = valorisation + float(surav_adj["net_adjustment"])
    date_val_raw = (
        df_contrat_sel["Date de valorisation"].iloc[0]
        if df_contrat_sel is not None and not df_contrat_sel.empty and "Date de valorisation" in df_contrat_sel.columns
        else None
    )
    date_ouv_raw = (
        df_contrat_sel["Ouverture"].iloc[0]
        if df_contrat_sel is not None and not df_contrat_sel.empty and "Ouverture" in df_contrat_sel.columns
        else None
    )
    date_val_str = safe_date_format(date_val_raw, "%d/%m/%Y", "N/A")
    date_ouv_str = safe_date_format(date_ouv_raw, "%d/%m/%Y", "N/A")
    valorisation_str = f"{valorisation_eff:,.0f} €".replace(",", " ")

    mandataire = _load_mandataire_info()
    cgp_name = f"{mandataire.get('prenom', 'Jean-Philippe')} {mandataire.get('nom', 'Navarro').upper()}".strip()
    cabinet = mandataire.get("raison_sociale", "Avenir-Patrimoine").strip()

    pdf = BilanPDF(
        client_name=client_name,
        contrat_num=contrat_num,
        enveloppe=enveloppe,
        partenaire=partenaire,
        cabinet=cabinet,
        date_val_str=date_val_str,
        date_ouv_str=date_ouv_str,
        is_per=is_per,
    )
    pdf.start_report_first_page()

    # ------------------------------------------------------------------
    # Synthèse du contrat — Grille de 8 KPIs (2 rangées de 4 cartes)
    # ------------------------------------------------------------------
    tri_or_tra = str(
        kpis.get("tri_net_str")
        if kpis.get("tri_net_str") not in (None, "", "N/A")
        else kpis.get("tra_str", "N/A")
    )
    frais_val = str(kpis.get("frais_entree_str", "N/A"))
    taux_frais = str(kpis.get("taux_frais_str", "N/A"))
    frais_display = f"{frais_val} ({taux_frais})" if frais_val not in ("", "N/A") and taux_frais not in ("", "N/A") else frais_val

    if surav_adj["has_suravenir_details"] and abs(float(surav_adj["interets_fonds_euros"])) >= 0.005:
        card_8 = ("Intérêts fonds €", str(kpis.get("interets_fonds_euros_str", "N/A")))
    elif is_per:
        card_8 = ("Avantage fiscal PER", "IR 30 % inclus")
    else:
        card_8 = ("Source des versements", str(kpis.get("source_versements_label", "CSV contrats")))

    kpi_cards = [
        ("Valorisation actuelle", valorisation_str),
        ("Versements bruts", str(kpis.get("montant_versements_bruts_str", "N/A"))),
        ("Versements nets", str(kpis.get("montant_versements_nets_kpi_str", "N/A"))),
        ("Perf. / Versements bruts", str(kpis.get("var_vs_brut_pct_str", "N/A"))),
        ("Perf. / Versements nets", str(kpis.get("var_vs_net_pct_str", "N/A"))),
        ("TRI net / TRA", tri_or_tra),
        ("Frais d'entrée", frais_display),
        card_8,
    ]
    pdf.draw_kpi_grid(kpi_cards, cols=4, card_h=13.5, gap_y=2.2, value_size=10.2)

    # ------------------------------------------------------------------
    # Section 1 — Composition du portefeuille (donuts côte à côte)
    # ------------------------------------------------------------------
    pdf.draw_section_header(
        "Section 1",
        "Composition du portefeuille",
        "Répartition par grande classe d'actifs simplifiée et par support",
        keep_with_next_h=72.0,
    )
    img_donut_typo = convert_figure_to_png_bytes(
        ctx.get("fig_typologie_simplifiee"), width_px=680, height_px=560, scale=2, legend_bottom=True
    )
    img_donut_supports = convert_figure_to_png_bytes(
        ctx.get("fig_supports"), width_px=680, height_px=560, scale=2, legend_bottom=True
    )
    pdf.draw_dual_images_block(
        img_donut_typo,
        img_donut_supports,
        col_w_mm=88.0,
        max_h_mm=68.0,
        aspect_ratio=680 / 560,
        left_empty="Graphique des classes d'actifs simplifiées indisponible.",
        right_empty="Graphique de répartition par support indisponible.",
    )

    # ------------------------------------------------------------------
    # Section 2 — Détail des lignes du portefeuille
    # ------------------------------------------------------------------
    pdf.draw_section_header(
        "Section 2",
        "Détail des lignes du portefeuille",
        "Valorisation, code ISIN et performance individuelle de chaque support",
        keep_with_next_h=34.0,
    )
    df_display, rows, total_row, meta = prepare_portfolio_lines_table(
        df_allocations_client, suravenir_details=suravenir_details
    )
    if df_display.empty or not rows:
        pdf.draw_info_box("Aucune ligne de portefeuille disponible pour ce contrat.")
    else:
        kpi_lines = [
            ("Nombre de supports", f"{meta.get('n_supports', len(rows))} fonds"),
            ("Classes d'actifs", f"{meta.get('n_types', 1)} typologies"),
            ("Encours total", f"{meta.get('total_encours', 0.0):,.0f} €".replace(",", " ")),
            ("Plus-value latente", f"{meta.get('total_pct', 0.0):+.2f} %"),
        ]
        pdf.draw_kpi_grid(kpi_lines, cols=4, card_h=12.0, value_size=9.8)
        pdf.draw_flowing_table(
            headers=["Type (simplifié)", "Nom du support", "Code ISIN", "Encours", "Évolution"],
            col_widths_mm=[34.0, 68.0, 28.0, 28.0, 24.0],
            col_aligns=["L", "L", "C", "R", "R"],
            rows=rows,
            total_row=total_row,
            color_evolution=True,
            row_h=5.0,
            hdr_h=6.0,
            font_size=7.3,
            empty_message="Aucune ligne de portefeuille disponible.",
        )
        if abs(float(meta.get("interets_fonds_euros", 0.0) or 0.0)) >= 0.005:
            int_val = float(meta["interets_fonds_euros"])
            int_str = f"{int_val:+,.2f} €".replace(",", " ").replace(".", ",")
            pdf.ensure_space(6.0)
            pdf.set_text_color(*_MUTED_TEXT)
            pdf.set_font(pdf.font_family_name, "I", 7.3)
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() - 1.5)
            pdf.multi_cell(
                pdf.USABLE_W, 3.8,
                pdf._txt(f"* La ligne Fonds euros intègre {int_str} d'intérêts nets courus Suravenir."),
                border=0, align="L",
            )
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() + 2.5)

    # ------------------------------------------------------------------
    # Section 3 — Évolution de la valorisation & Projections
    # ------------------------------------------------------------------
    pdf.draw_section_header(
        "Section 3",
        "Évolution de la valorisation & Projections",
        "Historique de la VL (versements/arbitrages) et trajectoires prévisionnelles",
        keep_with_next_h=96.0,
    )
    pdf.draw_subsection_title("3.1 Évolution de la VL du contrat", keep_with_next_h=88.0)
    img_evol = convert_figure_to_png_bytes(
        ctx.get("fig_evol"), width_px=1240, height_px=580, scale=2, legend_bottom=True
    )
    pdf.draw_image_block(
        img_evol, max_w_mm=182.0, max_h_mm=84.0, aspect_ratio=1240 / 580,
        empty_message="Historique de valorisation insuffisant pour tracer l'évolution temporelle de la VL.",
    )

    if ctx.get("fig_projection_2ans") is not None:
        pdf.draw_subsection_title("3.2 Plan de projection à court terme (Horizon 2 ans)", keep_with_next_h=88.0)
        img_p2 = convert_figure_to_png_bytes(
            ctx.get("fig_projection_2ans"), width_px=1240, height_px=580, scale=2, legend_bottom=True
        )
        pdf.draw_image_block(
            img_p2, max_w_mm=182.0, max_h_mm=84.0, aspect_ratio=1240 / 580,
            empty_message="Graphique de projection à 2 ans indisponible.",
        )

    if ctx.get("fig_projection_8ans") is not None:
        pdf.draw_subsection_title("3.3 Plan de projection à long terme (Horizon 8 ans)", keep_with_next_h=88.0)
        img_p8 = convert_figure_to_png_bytes(
            ctx.get("fig_projection_8ans"), width_px=1240, height_px=580, scale=2, legend_bottom=True
        )
        pdf.draw_image_block(
            img_p8, max_w_mm=182.0, max_h_mm=84.0, aspect_ratio=1240 / 580,
            empty_message="Graphique de projection à 8 ans indisponible.",
        )

    # ------------------------------------------------------------------
    # Section 4 — Analyse de la performance (Waterfalls)
    # ------------------------------------------------------------------
    pdf.draw_section_header(
        "Section 4",
        "Analyse de la performance (Waterfalls)",
        "Décomposition globale de la performance et contribution par support",
        keep_with_next_h=94.0,
    )
    wf_c_title = (
        "4.1 Performance globale du contrat (avec réduction d'IR à 30 %)"
        if is_per
        else "4.1 Performance globale du contrat"
    )
    pdf.draw_subsection_title(wf_c_title, keep_with_next_h=86.0)
    img_wf_c = convert_figure_to_png_bytes(
        ctx.get("fig_waterfall_contract"), width_px=1240, height_px=560, scale=2
    )
    pdf.draw_image_block(
        img_wf_c, max_w_mm=182.0, max_h_mm=82.0, aspect_ratio=1240 / 560,
        empty_message="Waterfall de performance du contrat indisponible.",
    )

    pdf.draw_subsection_title("4.2 Contribution par support (Waterfall allocation)", keep_with_next_h=86.0)
    img_wf_a = convert_figure_to_png_bytes(
        ctx.get("fig_waterfall_allocation"), width_px=1240, height_px=560, scale=2
    )
    pdf.draw_image_block(
        img_wf_a, max_w_mm=182.0, max_h_mm=82.0, aspect_ratio=1240 / 560,
        empty_message="Waterfall de l'allocation indisponible (aucun support UC détecté).",
    )

    # ------------------------------------------------------------------
    # Section 5 — Historique des opérations (Versements & Arbitrages)
    # ------------------------------------------------------------------
    pdf.draw_section_header(
        "Section 5",
        "Historique des opérations",
        "Détail des versements et des arbitrages extraits du relevé d'opérations",
        keep_with_next_h=34.0,
    )
    df_v, df_a, ops_meta = prepare_operations_tables(tri_analysis)
    if not ops_meta.get("has_tri"):
        pdf.draw_info_box(
            "Aucun relevé d'opérations PDF n'a été apparié à ce contrat (00_Exports/04_Opérations)."
        )
    else:
        v_sum = (
            f"{ops_meta['v_count']} opération(s) • Brut : {_fmt_eur(ops_meta['v_total_gross'], 0)} • "
            f"Net : {_fmt_eur(ops_meta['v_total_net'], 0)} • Frais : {_fmt_eur(ops_meta['v_total_fees'], 0)} "
            f"({ops_meta['v_avg_fee_rate']:.2f} %)".replace(".", ",")
        )
        pdf.draw_subsection_title("5.1 Détail des versements", note=v_sum, keep_with_next_h=24.0)
        v_rows, v_note = _compact_versements_rows(df_v, max_rows=24)
        v_tot = (
            [
                "Total",
                f"{ops_meta['v_count']} opération(s)",
                _fmt_eur(ops_meta["v_total_gross"]),
                _fmt_eur(ops_meta["v_total_net"]),
                _fmt_eur(ops_meta["v_total_fees"]),
            ]
            if v_rows
            else None
        )
        pdf.draw_flowing_table(
            headers=["Date", "Opération", "Brut", "Net", "Frais"],
            col_widths_mm=[24.0, 72.0, 30.0, 30.0, 26.0],
            col_aligns=["L", "L", "R", "R", "R"],
            rows=v_rows,
            total_row=v_tot,
            row_h=5.6,
            hdr_h=6.4,
            font_size=7.3,
            empty_message="Aucun versement enregistré sur le relevé d'opérations.",
        )
        notes_v = " ".join(p for p in [v_note, ops_meta.get("assumption_note")] if p)
        if notes_v:
            pdf.ensure_space(6.0)
            pdf.set_text_color(*_MUTED_TEXT)
            pdf.set_font(pdf.font_family_name, "I", 7.1)
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() - 1.5)
            pdf.multi_cell(pdf.USABLE_W, 3.6, pdf._txt(notes_v), border=0, align="L")
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() + 2.5)

        a_sum = f"{ops_meta['a_count']} opération(s) • Volume total arbitré : {_fmt_eur(ops_meta['a_total_amount'], 0)}"
        pdf.draw_subsection_title("5.2 Détail des arbitrages", note=a_sum, keep_with_next_h=24.0)
        a_rows, a_note = _compact_arbitrages_rows(df_a, max_rows=24)
        a_tot = (
            ["Total", f"{ops_meta['a_count']} arbitrage(s)", "—", _fmt_eur(ops_meta["a_total_amount"])]
            if a_rows
            else None
        )
        pdf.draw_flowing_table(
            headers=["Date", "Libellé", "Nature", "Montant"],
            col_widths_mm=[24.0, 74.0, 48.0, 36.0],
            col_aligns=["L", "L", "L", "R"],
            rows=a_rows,
            total_row=a_tot,
            row_h=5.6,
            hdr_h=6.4,
            font_size=7.3,
            empty_message="Aucun arbitrage enregistré sur le relevé d'opérations.",
        )
        if a_note:
            pdf.ensure_space(6.0)
            pdf.set_text_color(*_MUTED_TEXT)
            pdf.set_font(pdf.font_family_name, "I", 7.1)
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() - 1.5)
            pdf.multi_cell(pdf.USABLE_W, 3.6, pdf._txt(a_note), border=0, align="L")
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() + 2.5)

    # ------------------------------------------------------------------
    # Section 6 — Annexes : Évolution des supports en portefeuille (Base 100)
    # ------------------------------------------------------------------
    pdf.draw_section_header(
        "Section 6",
        "Annexes — Évolution des supports (Base 100)",
        "Performance historique des fonds en portefeuille, vue globale et par classe d'actifs",
        keep_with_next_h=96.0,
    )
    pdf.draw_subsection_title("6.1 Vue globale — Tous les fonds du contrat", keep_with_next_h=88.0)
    img_all_f = convert_figure_to_png_bytes(
        ctx.get("fig_all_funds"), width_px=1240, height_px=580, scale=2, legend_bottom=True
    )
    pdf.draw_image_block(
        img_all_f, max_w_mm=182.0, max_h_mm=84.0, aspect_ratio=1240 / 580,
        empty_message="Aucun historique de performance disponible pour les fonds de ce contrat.",
    )

    figs_cls = ctx.get("figures_by_class") or []
    if figs_cls:
        pdf.draw_subsection_title("6.2 Évolution par classe d'actifs (période sélectionnée)", keep_with_next_h=92.0)
        for asset_class, fig_cls in figs_cls:
            pdf.ensure_space(80.0 + 9.0)
            pdf.set_text_color(*_DARK_TEXT)
            pdf.set_font(pdf.font_family_name, "B", 8.5)
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y())
            pdf.cell(pdf.USABLE_W, 4.8, pdf._truncate_text(f"Classe : {asset_class}", pdf.USABLE_W), border=0, align="L")
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() + 5.2)
            img_cls = convert_figure_to_png_bytes(fig_cls, width_px=1240, height_px=560, scale=2, legend_bottom=True)
            pdf.draw_image_block(
                img_cls, max_w_mm=182.0, max_h_mm=80.0, aspect_ratio=1240 / 560,
                empty_message=f"Aucun historique disponible pour la classe {asset_class}.",
            )

    figs_cls_2a = ctx.get("figures_by_class_2ans") or []
    if figs_cls_2a:
        pdf.draw_subsection_title("6.3 Évolution par classe d'actifs (Horizon 2 ans)", keep_with_next_h=92.0)
        for asset_class, fig_cls_2a in figs_cls_2a:
            pdf.ensure_space(80.0 + 9.0)
            pdf.set_text_color(*_DARK_TEXT)
            pdf.set_font(pdf.font_family_name, "B", 8.5)
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y())
            pdf.cell(pdf.USABLE_W, 4.8, pdf._truncate_text(f"Classe : {asset_class} (2 ans)", pdf.USABLE_W), border=0, align="L")
            pdf.set_xy(pdf.MARGIN_X, pdf.get_y() + 5.2)
            img_cls_2a = convert_figure_to_png_bytes(fig_cls_2a, width_px=1240, height_px=560, scale=2, legend_bottom=True)
            pdf.draw_image_block(
                img_cls_2a, max_w_mm=182.0, max_h_mm=80.0, aspect_ratio=1240 / 560,
                empty_message=f"Aucun historique sur 2 ans disponible pour la classe {asset_class}.",
            )

    # ------------------------------------------------------------------
    # Bloc de clôture — Cabinet conseil, Références & Mentions
    # ------------------------------------------------------------------
    pdf.draw_closing_block(cgp_name=cgp_name, valorisation_str=valorisation_str)

    out_bytes = pdf.output()
    if isinstance(out_bytes, bytearray):
        return bytes(out_bytes)
    return bytes(out_bytes)


def generate_contract_bilan_pdf(
    client_name: str,
    contrat_num: str,
    df_contrats_all: pd.DataFrame,
    df_allocations_all: pd.DataFrame,
    df_contrat_selected: pd.DataFrame,
    df_allocations_client: pd.DataFrame,
    df_contrat_agg: pd.DataFrame | None = None,
    tri_analysis: dict | None = None,
    preferred_source: str = "Relevés d'opérations",
    date_debut=None,
    date_fin=None,
    show_versements: bool = True,
    show_arbitrages: bool = True,
    fonds_dir: str | None = None,
    auto_extract_tri: bool = True,
    df_perfs: pd.DataFrame | None = None,
    latest_funds_file: str | None = None,
    monthly_contribution: float | None = None,
    suravenir_details: dict[str, Any] | None = None,
) -> bytes:
    """Wrapper pratique : construit le contexte PowerPoint et rend le PDF aligné."""
    from pptx_report_generator import build_contract_pptx_context

    ctx = build_contract_pptx_context(
        client_name=client_name,
        contrat_num=contrat_num,
        df_contrats_all=df_contrats_all,
        df_allocations_all=df_allocations_all,
        df_contrat_selected=df_contrat_selected,
        df_allocations_client=df_allocations_client,
        df_contrat_agg=df_contrat_agg,
        tri_analysis=tri_analysis,
        preferred_source=preferred_source,
        date_debut=date_debut,
        date_fin=date_fin,
        show_versements=show_versements,
        show_arbitrages=show_arbitrages,
        fonds_dir=fonds_dir,
        auto_extract_tri=auto_extract_tri,
        df_perfs=df_perfs,
        latest_funds_file=latest_funds_file,
        monthly_contribution=monthly_contribution,
        suravenir_details=suravenir_details,
    )
    return generate_contract_pdf_from_context(ctx=ctx, df_contrat_sel=df_contrat_selected)
