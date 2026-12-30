"""Page dédiée CLIENT : Analyse IA & Proposition d'arbitrage (Gemini anonymisé — RGPD)."""

from __future__ import annotations

import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from config import DEMO_MODE
from contract_ai_advisor import render_ai_contract_advisor_panel

st.title("✨ Analyse IA & Proposition d'arbitrage")

df_contrat_selected = ss.get("df_contrat_selected", pd.DataFrame())
df_allocations_client = ss.get("df_allocations_client", pd.DataFrame())

if df_contrat_selected is None or df_contrat_selected.empty:
    st.info("Aucun contrat sélectionné. Choisissez d'abord un client et un contrat.")
    if st.button("🗄️ Aller à Sélection contrat", type="primary"):
        st.switch_page("views/client.py")
    st.stop()

row = df_contrat_selected.iloc[0]
client_name = str(row.get("Titulaire(s)") or "").strip()
contrat_num = str(row.get("N° de contrat") or "").strip()
enveloppe = str(row.get("Enveloppe") or "").strip()
partenaire = str(row.get("Partenaire") or "").strip()
contrat_nom = str(row.get("Contrat") or "").strip()

summary_parts = [p for p in (client_name, enveloppe, partenaire, contrat_nom, contrat_num) if p]
st.caption(" — ".join(summary_parts))

render_ai_contract_advisor_panel(
    client_name=client_name,
    contrat_num=contrat_num,
    contrat_nom=contrat_nom,
    contract_key=f"client_ai::{contrat_num}",
    demo_mode=bool(DEMO_MODE),
    in_arbitrage_view=False,
    df_alloc_contract=df_allocations_client,
    as_expander=False,
)
