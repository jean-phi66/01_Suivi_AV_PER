import importlib
import os
import sys

import streamlit as st
from streamlit import session_state as ss
import pandas as pd
from config import DEMO_MODE

st.set_page_config(layout="wide")


def _reload_module_if_modified(module_name: str, force: bool = False) -> bool:
    """Recharge un module déjà présent dans `sys.modules` si son fichier a changé sur disque."""
    mod = sys.modules.get(module_name)
    mod_file = getattr(mod, "__file__", None) if mod is not None else None
    if mod is None or not mod_file or not os.path.exists(mod_file):
        return False
    current_mtime = os.path.getmtime(mod_file)
    loaded_mtime = getattr(mod, "_st_loaded_mtime", None)
    if force or loaded_mtime is None or current_mtime > loaded_mtime:
        reloaded = importlib.reload(mod)
        reloaded._st_loaded_mtime = os.path.getmtime(mod_file)
        return True
    return False

# Initialise les DataFrames partages pour eviter les KeyError sur les vues chargees avant l'import.
for key in [
    "df_contrats",
    "df_allocations",
    "df_contrats_upd",
    "df_contrat_selected",
    "df_allocations_client",
    "df_portfolio",
]:
    if key not in ss:
        ss[key] = pd.DataFrame()

# Afficher le badge du mode demo si activé
if DEMO_MODE:
    st.warning("🎯 Mode de démonstration activé - Données fictives uniquement")

assistant_local_page = st.Page(
    page = 'views/assistant_local.py',
    title = 'Assistant IA (RGPD)',
    icon='🤖',
)

data_ingestion_page = st.Page(
    page = 'views/data_ingestion.py',
    title = 'Données',
    icon='💾',
    default=True
)

extranet_proxeema_page = st.Page(
    page = 'views/extranet_proxeema.py',
    title = 'Import données',
    icon='🔄'
)

client_page = st.Page(
    page = 'views/client.py',
    title = 'Sélection contrat',
    icon='🗄️'
    )

perfo_page = st.Page(
    page = 'views/perfo.py',
    title = "Performance",
    icon = '📈'
)

pptx_report_page = st.Page(
    page = 'views/pptx_report.py',
    title = "Bilans (PPTX / PDF)",
    icon = '📊'
)

composition_page = st.Page(
    page = 'views/composition.py',
    title = "Composition",
    icon = '🩻'
)

projection_page = st.Page(
    page = 'views/projection.py',
    title = "Projection / Plan",
    icon = '📈'
)

analyse_ia_client_page = st.Page(
    page = 'views/analyse_ia_client.py',
    title = "Analyse IA & Arbitrage",
    icon = '✨'
)

arbitrage_page = st.Page(
    page='views/arbitrage.py',
    title="Arbitrage",
    icon='🔀',
)
arbitrage_progressif_page = st.Page(
    page='views/arbitrage_progressif.py',
    title="Arbitrage progressif",
    icon='⏳',
)
vc_page = st.Page(
    page='views/versement_complementaire.py',
    title="Versement complémentaire",
    icon='💶',
)
vp_page = st.Page(
    page='views/versement_programme.py',
    title="Versement programmé",
    icon='🔁',
)
sous_gestion_page = st.Page(
    page = 'views/sous_gestion.py',
    title = "Analyse portefeuille",
    icon = '🏛️'
)
exposition_page = st.Page(
    page = 'views/exposition.py',
    title = "Exposition",
    icon = '🔎'
)
prod_struct_page = st.Page(
    page = 'views/prod_struct.py',
    title = "Produits structurés",
    icon = '🧮'
)

fonds_portefeuille_page = st.Page(
    page = 'views/fonds_portefeuille.py',
    title = "Fonds du portefeuille",
    icon = '📊'
)

performance_fonds_page = st.Page(
    page = 'views/performance_fonds.py',
    title = "Perfomance des fonds",
    icon = '📈'
)

tri_portefeuille_page = st.Page(
    page = 'views/tri_portefeuille.py',
    title = "TRI portefeuille",
    icon = '📉'
)

catalogue_fonds_page = st.Page(
    page = 'views/fonds_catalogue.py',
    title = "Catalogue des fonds",
    icon = '🗂️'
)

listes_fonds_types_page = st.Page(
    page = 'views/listes_fonds_types.py',
    title = "Listes de fonds types",
    icon = '📋'
)

analyse_liste_fonds_page = st.Page(
    page = 'views/analyse_liste_fonds.py',
    title = "Analyse listes types",
    icon = '🧪'
)

documents_fonds_page = st.Page(
    page = 'views/documents_fonds.py',
    title = "Documents fonds (DIC / Reporting)",
    icon = '📥'
)

analyse_ia_fonds_page = st.Page(
    page = 'views/analyse_ia_fonds.py',
    title = "Analyse IA des fonds (agy)",
    icon = '🧠'
)

typage_fonds_page = st.Page(
    page = 'views/typage_fonds_portefeuille.py',
    title = "Typage des fonds du portefeuille",
    icon = '🏷️'
)

app_settings_page = st.Page(
    page = 'views/app_settings.py',
    title = "Application & Mises à jour",
    icon = '⚙️'
)

test_page = st.Page(
    page = 'views/time_serie.py',
    title = 'TEST',
    icon='🤓'
)

nav_items = {
    "ASSISTANT IA (LOCAL / HYBRIDE)": [assistant_local_page],
    "DONNEES": [data_ingestion_page, extranet_proxeema_page],
    "CLIENT": [client_page, composition_page, perfo_page, projection_page, analyse_ia_client_page],
    "OPERATIONS": [
        vc_page,
        vp_page,
        arbitrage_page,
        arbitrage_progressif_page,
    ],
    "Reporting": [pptx_report_page],
    "PORTEFEUILLE SOUS GESTION": [
        sous_gestion_page,
        exposition_page,
        prod_struct_page,
        fonds_portefeuille_page,
        performance_fonds_page,
        tri_portefeuille_page,
    ],    
    "ALLOCATION & FONDS": [
        listes_fonds_types_page,
        analyse_liste_fonds_page,
        documents_fonds_page,
        analyse_ia_fonds_page,
    ],
    "PARAMETRES": [
        catalogue_fonds_page,
        typage_fonds_page,
        app_settings_page,
    ],
}

_config_reloaded = _reload_module_if_modified("config")
_reload_module_if_modified("operations_ui")
_reload_module_if_modified("report_generator")
_proxeema_reloaded = _reload_module_if_modified("proxeema_client", force=_config_reloaded)
_reload_module_if_modified("suravenir_arbitrage_ui", force=_proxeema_reloaded)
_reload_module_if_modified("apicil_arbitrage_ui", force=_proxeema_reloaded)
_reload_module_if_modified("fiche_conseil_arbitrage_ui")
_reload_module_if_modified("fiche_conseil_vp_ui")
_reload_module_if_modified("docusign_autofill")
_analyse_reloaded = _reload_module_if_modified("analyse_liste_fonds_utils", force=_config_reloaded or _proxeema_reloaded)
_charts_reloaded = _reload_module_if_modified("analyse_liste_fonds_charts", force=_analyse_reloaded)
_docs_reloaded = _reload_module_if_modified("fonds_documents_utils", force=_config_reloaded)
_privacy_reloaded = _reload_module_if_modified("privacy_utils", force=_config_reloaded)
_gateway_reloaded = _reload_module_if_modified("hybrid_privacy_gateway", force=_privacy_reloaded)
_advisor_reloaded = _reload_module_if_modified("contract_ai_advisor", force=_gateway_reloaded)
_tools_reloaded = _reload_module_if_modified("suivi_local_tools", force=_privacy_reloaded or _advisor_reloaded or _docs_reloaded or _analyse_reloaded or _charts_reloaded)
_reload_module_if_modified("local_llm_client", force=_tools_reloaded or _gateway_reloaded)
_reload_module_if_modified("mcp_suivi_av_per", force=_tools_reloaded)

pg = st.navigation(nav_items)
pg.run()