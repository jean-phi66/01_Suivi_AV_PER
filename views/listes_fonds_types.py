from __future__ import annotations

import copy
import json

import pandas as pd
import streamlit as st
from streamlit import session_state as ss

from config import FONDS_CATALOGUE_FILE, FONDS_ELIGIBILITE_CONTRATS_FILE, LISTES_FONDS_TYPES_FILE
from data_loader import load_suivi_dataset
from fonds_modeles_utils import (
    ALL_OPERATION_KEYS,
    OPERATION_TYPES,
    collect_distinct_contracts_from_df,
    collect_model_lists_funds,
    format_eligibility_badge,
    load_funds_eligibility,
    load_model_lists,
    model_list_total_weight,
    normalize_weights_to_100,
    save_funds_eligibility,
    save_model_lists,
    slugify_list_id,
)
from proxeema_client import (
    check_quantalys_funds_contract_eligibility,
    load_proxeema_credentials,
    search_quantalys_funds,
)


def _load_catalogue_items() -> list[dict[str, str]]:
    if not FONDS_CATALOGUE_FILE.is_file():
        return []
    try:
        data = json.loads(FONDS_CATALOGUE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    items = []
    for item in data:
        if not isinstance(item, dict):
            continue
        nom = str(item.get("Nom", "")).strip()
        isin = str(item.get("Code ISIN", "")).strip().upper()
        if nom or isin:
            items.append({"Nom": nom, "Code ISIN": isin})
    return items


def _empty_working_list() -> dict:
    return {
        "id": "",
        "nom": "",
        "description": "",
        "operations": list(ALL_OPERATION_KEYS),
        "fonds": [],
    }


def _append_fund_to_working(nom: str, isin: str, typ: str = "OPC", poids: float = 0.0) -> tuple[bool, str]:
    nom_clean = str(nom or "").strip()
    isin_clean = str(isin or "").strip().upper()
    typ_clean = str(typ or "OPC").strip() or "OPC"
    if not nom_clean and not isin_clean:
        return False, "Veuillez saisir au moins un nom de fonds ou un code ISIN."

    working = ss["lft_working_list"]
    fonds = working.get("fonds") or []
    for existing in fonds:
        ex_isin = str(existing.get("Code ISIN") or "").strip().upper()
        ex_nom = str(existing.get("Nom") or "").strip().casefold()
        if (isin_clean and ex_isin == isin_clean) or (nom_clean and ex_nom == nom_clean.casefold()):
            return False, f"Ce fonds figure déjà dans la liste ({existing.get('Nom') or ex_isin})."

    fonds.append(
        {
            "Nom": nom_clean or isin_clean,
            "Code ISIN": isin_clean,
            "Type": typ_clean,
            "Poids (%)": round(max(float(poids or 0.0), 0.0), 2),
        }
    )
    working["fonds"] = fonds
    return True, f"Fonds ajouté : {nom_clean or isin_clean}"


def _df_to_fonds_records(df: pd.DataFrame) -> list[dict]:
    records: list[dict] = []
    for _, row in df.iterrows():
        nom = str(row.get("Nom") or "").strip()
        isin = str(row.get("Code ISIN") or "").strip().upper()
        if not nom and not isin:
            continue
        typ = str(row.get("Type") or "OPC").strip() or "OPC"
        raw_w = pd.to_numeric(row.get("Poids (%)"), errors="coerce")
        poids = 0.0 if pd.isna(raw_w) else round(min(max(float(raw_w), 0.0), 100.0), 2)
        records.append({"Nom": nom, "Code ISIN": isin, "Type": typ, "Poids (%)": poids})
    return records


st.title("📋 Listes de fonds types")
st.caption(
    "Définissez des allocations modèles (avec ou sans pondération) réutilisables en 1 clic dans "
    "les opérations d'Arbitrage, Versement complémentaire, Versement programmé et Dynamisation progressive."
)

flash_msg = ss.pop("lft_flash_msg", None)
if flash_msg:
    st.success(str(flash_msg))

all_lists = load_model_lists()

# Tableau récapitulatif des listes existantes
if all_lists:
    summary_rows = [
        {
            "Nom": item["nom"],
            "Opérations compatibles": ", ".join(OPERATION_TYPES.get(op, op) for op in item.get("operations", [])),
            "Nb fonds": len(item.get("fonds") or []),
            "Total poids (%)": f"{model_list_total_weight(item):.2f} %",
            "Description": item.get("description", ""),
        }
        for item in all_lists
    ]
    st.dataframe(pd.DataFrame(summary_rows), hide_index=True, use_container_width=True)
else:
    st.info("Aucune liste de fonds type enregistrée pour le moment. Créez votre première liste ci-dessous.")

st.divider()

# Barre de sélection & actions
list_by_id = {item["id"]: item for item in all_lists}
option_ids = [item["id"] for item in all_lists] + ["__new__"]

if "lft_selected_id" not in ss or ss["lft_selected_id"] not in option_ids:
    ss["lft_selected_id"] = all_lists[0]["id"] if all_lists else "__new__"

col_sel, col_new, col_dup, col_del = st.columns([2.4, 1, 1, 1])
with col_sel:
    chosen_id = st.selectbox(
        "Liste à modifier ou créer",
        options=option_ids,
        index=option_ids.index(ss["lft_selected_id"]),
        format_func=lambda lid: (
            "➕ Nouvelle liste..."
            if lid == "__new__"
            else f"{list_by_id[lid]['nom']} ({len(list_by_id[lid]['fonds'])} fonds)"
        ),
        key="lft_selector_box",
    )
    ss["lft_selected_id"] = chosen_id

with col_new:
    st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
    if st.button("➕ Nouvelle liste", use_container_width=True):
        ss["lft_selected_id"] = "__new__"
        ss["lft_loaded_id"] = "__force_reload__"
        st.rerun()

is_existing = ss["lft_selected_id"] != "__new__" and ss["lft_selected_id"] in list_by_id

with col_dup:
    st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
    if st.button("📄 Dupliquer", disabled=not is_existing, use_container_width=True):
        src = copy.deepcopy(list_by_id[ss["lft_selected_id"]])
        src["nom"] = f"{src['nom']} (copie)"
        src["id"] = slugify_list_id(src["nom"], set(list_by_id.keys()))
        updated = save_model_lists(all_lists + [src])
        ss["lft_selected_id"] = src["id"]
        ss["lft_loaded_id"] = "__force_reload__"
        ss["lft_flash_msg"] = f"Liste dupliquée : « {src['nom']} »."
        st.rerun()

with col_del:
    st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
    if st.button("🗑️ Supprimer", disabled=not is_existing, use_container_width=True):
        del_id = ss["lft_selected_id"]
        del_name = list_by_id[del_id]["nom"]
        remaining = [item for item in all_lists if item["id"] != del_id]
        save_model_lists(remaining)
        ss["lft_selected_id"] = remaining[0]["id"] if remaining else "__new__"
        ss["lft_loaded_id"] = "__force_reload__"
        ss["lft_flash_msg"] = f"Liste « {del_name} » supprimée."
        st.rerun()

if "lft_editor_ver" not in ss:
    ss["lft_editor_ver"] = 0

if ss.get("lft_loaded_id") != ss["lft_selected_id"] or "lft_working_list" not in ss:
    if is_existing:
        ss["lft_working_list"] = copy.deepcopy(list_by_id[ss["lft_selected_id"]])
    else:
        ss["lft_working_list"] = _empty_working_list()
    ss["lft_loaded_id"] = ss["lft_selected_id"]
    ss["lft_editor_ver"] += 1

working = ss["lft_working_list"]
ed_ver = ss["lft_editor_ver"]

# Édition des métadonnées de la liste
c_meta1, c_meta2 = st.columns([1.2, 1.8])
with c_meta1:
    working["nom"] = st.text_input(
        "Nom de la liste",
        value=str(working.get("nom") or ""),
        placeholder="Ex. Allocation Équilibrée 2026",
        key=f"lft_name_v{ed_ver}",
    )
with c_meta2:
    working["description"] = st.text_input(
        "Description (optionnelle)",
        value=str(working.get("description") or ""),
        placeholder="Ex. Cœur UC + fonds structuré pour profil équilibré",
        key=f"lft_desc_v{ed_ver}",
    )

working["operations"] = st.multiselect(
    "Opérations compatibles",
    options=ALL_OPERATION_KEYS,
    default=[op for op in (working.get("operations") or ALL_OPERATION_KEYS) if op in OPERATION_TYPES],
    format_func=lambda k: OPERATION_TYPES[k],
    key=f"lft_ops_v{ed_ver}",
)

# Ajout de fonds à la liste active (4 sources comme dans les pages d'opérations)
with st.expander("➕ Ajouter un fonds à cette liste", expanded=False):
    tab_cat, tab_port, tab_q, tab_man = st.tabs(
        ["Catalogue des fonds", "Supports du portefeuille global", "Recherche Quantalys en direct", "Saisie manuelle"]
    )

    with tab_cat:
        cat_items = _load_catalogue_items()
        if not cat_items:
            st.info("Le catalogue des fonds est vide.")
        else:
            cat_labels = [f"{it['Nom']} ({it['Code ISIN']})" for it in cat_items]
            sel_cat_idx = st.selectbox(
                "Support du catalogue",
                options=list(range(len(cat_items))),
                format_func=lambda i: cat_labels[i],
                key="lft_add_cat_sel",
            )
            if st.button("Ajouter depuis le catalogue", key="lft_add_cat_btn"):
                chosen_cat = cat_items[sel_cat_idx]
                typ_guess = (
                    "Support en euro"
                    if "suravenir" in chosen_cat["Nom"].lower() and chosen_cat["Code ISIN"].startswith("QUA")
                    else "OPC"
                )
                ok, msg = _append_fund_to_working(chosen_cat["Nom"], chosen_cat["Code ISIN"], typ=typ_guess)
                if ok:
                    ss["lft_editor_ver"] += 1
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_port:
        df_alloc = ss.get("df_allocations")
        if df_alloc is None or not hasattr(df_alloc, "empty") or df_alloc.empty:
            st.info("Aucune allocation de portefeuille chargée (chargez des données dans DONNEES → Données).")
        else:
            df_unique = (
                df_alloc[["Support", "Code ISIN", "Type"]]
                .dropna(subset=["Support"])
                .drop_duplicates(subset=["Code ISIN", "Support"])
                .sort_values(by="Support")
                .reset_index(drop=True)
            )
            if df_unique.empty:
                st.info("Aucun support disponible.")
            else:
                ptf_labels = [
                    f"{r['Support']} ({r['Code ISIN']}) — {r['Type']}"
                    for _, r in df_unique.iterrows()
                ]
                sel_ptf_idx = st.selectbox(
                    "Support présent dans vos contrats",
                    options=list(range(len(df_unique))),
                    format_func=lambda i: ptf_labels[i],
                    key="lft_add_ptf_sel",
                )
                if st.button("Ajouter ce support", key="lft_add_ptf_btn"):
                    r_sel = df_unique.iloc[sel_ptf_idx]
                    ok, msg = _append_fund_to_working(
                        str(r_sel["Support"]),
                        str(r_sel["Code ISIN"]),
                        typ=str(r_sel.get("Type") or "OPC"),
                    )
                    if ok:
                        ss["lft_editor_ver"] += 1
                        st.rerun()
                    else:
                        st.warning(msg)

    with tab_q:
        cq1, cq2 = st.columns([3, 1])
        q_query = cq1.text_input("Nom du fonds ou code ISIN", key="lft_qsearch_inp")
        if cq2.button("Rechercher", key="lft_qsearch_btn", use_container_width=True):
            creds_p = load_proxeema_credentials()
            if not creds_p or not creds_p.get("username") or not creds_p.get("password"):
                st.error("Identifiants Proxeema / Quantalys requis (enregistrez-les dans « Import données »).")
            elif not q_query.strip():
                st.warning("Saisissez un nom de fonds ou un code ISIN.")
            else:
                with st.spinner("Recherche sur Quantalys..."):
                    try:
                        ss["lft_qsearch_results"] = search_quantalys_funds(
                            creds_p["username"], creds_p["password"], q_query.strip(), limit=30
                        )
                    except Exception as exc:
                        st.error(f"Erreur recherche Quantalys : {exc}")
                        ss["lft_qsearch_results"] = []

        q_results = ss.get("lft_qsearch_results") or []
        if q_results:
            q_labels = [
                f"{r.get('nom')} ({r.get('isin')}) — {r.get('categorie', '')} [SRI {r.get('sri', '')}]"
                for r in q_results
            ]
            sel_q_idx = st.selectbox(
                "Résultats Quantalys",
                options=list(range(len(q_results))),
                format_func=lambda i: q_labels[i],
                key="lft_qres_sel",
            )
            if st.button("Ajouter le fonds Quantalys sélectionné", key="lft_qres_btn"):
                chosen_q = q_results[sel_q_idx]
                ok, msg = _append_fund_to_working(
                    str(chosen_q.get("nom") or ""),
                    str(chosen_q.get("isin") or ""),
                    typ=str(chosen_q.get("categorie") or "OPC"),
                )
                if ok:
                    ss["lft_editor_ver"] += 1
                    st.rerun()
                else:
                    st.warning(msg)

    with tab_man:
        cm1, cm2, cm3, cm4 = st.columns([2, 1.1, 1, 0.9])
        man_nom = cm1.text_input("Nom du support", key="lft_man_nom")
        man_isin = cm2.text_input("Code ISIN", key="lft_man_isin")
        man_typ = cm3.text_input("Type", value="OPC", key="lft_man_typ")
        man_poids = cm4.number_input("Poids (%)", min_value=0.0, max_value=100.0, value=0.0, step=1.0, key="lft_man_poids")
        if st.button("Ajouter manuellement", key="lft_man_btn"):
            ok, msg = _append_fund_to_working(man_nom, man_isin, typ=man_typ, poids=float(man_poids))
            if ok:
                ss["lft_editor_ver"] += 1
                st.rerun()
            else:
                st.warning(msg)

# Tableau des fonds de la liste
fonds_df = pd.DataFrame(
    working.get("fonds") or [],
    columns=["Nom", "Code ISIN", "Type", "Poids (%)"],
)
if not fonds_df.empty:
    fonds_df["Poids (%)"] = pd.to_numeric(fonds_df["Poids (%)"], errors="coerce").fillna(0.0)

edited_funds_df = st.data_editor(
    fonds_df,
    hide_index=True,
    num_rows="dynamic",
    use_container_width=True,
    column_config={
        "Nom": st.column_config.TextColumn("Nom", width="large"),
        "Code ISIN": st.column_config.TextColumn("Code ISIN", width="small"),
        "Type": st.column_config.TextColumn("Type", width="medium"),
        "Poids (%)": st.column_config.NumberColumn(
            "Poids (%)",
            min_value=0.0,
            max_value=100.0,
            step=1.0,
            format="%.2f %%",
        ),
    },
    key=f"lft_funds_editor_v{ed_ver}",
)
working["fonds"] = _df_to_fonds_records(edited_funds_df)

# Boutons rapides de pondération
cw1, cw2, cw3 = st.columns(3)
with cw1:
    if st.button("🟰 Équipondérer à 100 %", use_container_width=True, disabled=not working["fonds"]):
        n_items = len(working["fonds"])
        weights = normalize_weights_to_100([1.0] * n_items)
        for idx, w_val in enumerate(weights):
            working["fonds"][idx]["Poids (%)"] = w_val
        ss["lft_editor_ver"] += 1
        st.rerun()

with cw2:
    if st.button("⚖️ Normaliser à 100 %", use_container_width=True, disabled=not working["fonds"]):
        raw_weights = [float(f.get("Poids (%)", 0.0) or 0.0) for f in working["fonds"]]
        if sum(raw_weights) <= 0:
            st.warning("Saisissez au moins un poids positif avant de normaliser.")
        else:
            norm_weights = normalize_weights_to_100(raw_weights)
            for idx, w_val in enumerate(norm_weights):
                working["fonds"][idx]["Poids (%)"] = w_val
            ss["lft_editor_ver"] += 1
            st.rerun()

with cw3:
    if st.button("🧹 Poids à 0 %", use_container_width=True, disabled=not working["fonds"]):
        for f_item in working["fonds"]:
            f_item["Poids (%)"] = 0.0
        ss["lft_editor_ver"] += 1
        st.rerun()

# Validation temps réel de la somme des poids
total_weight = model_list_total_weight(working)
if abs(total_weight - 100.0) <= 0.05:
    st.success(f"Somme des poids : **{total_weight:.2f} %** (pondération cible prête à être appliquée à 100 %).")
elif total_weight == 0.0:
    st.info("Liste sans pondération prédéfinie — les fonds seront ajoutés sans imposer de poids.")
else:
    diff = round(100.0 - total_weight, 2)
    st.warning(f"Somme des poids : **{total_weight:.2f} %** (écart par rapport à 100 % : **{diff:+.2f} %**).")

# Sauvegarde
if st.button("💾 Enregistrer la liste", type="primary", use_container_width=True):
    clean_name = str(working.get("nom") or "").strip()
    if not clean_name:
        st.error("Veuillez renseigner un nom pour cette liste.")
    elif not working["fonds"]:
        st.error("Ajoutez au moins un fonds avant d'enregistrer la liste.")
    else:
        existing_ids = {item["id"] for item in all_lists if item["id"] != working.get("id")}
        target_id = working.get("id") or slugify_list_id(clean_name, existing_ids)
        working["id"] = target_id
        working["nom"] = clean_name
        if not working.get("operations"):
            working["operations"] = list(ALL_OPERATION_KEYS)

        new_payload = []
        replaced = False
        for item in all_lists:
            if item["id"] == target_id:
                new_payload.append(working)
                replaced = True
            else:
                new_payload.append(item)
        if not replaced:
            new_payload.append(working)

        saved_lists = save_model_lists(new_payload)
        saved_match = next((x for x in saved_lists if x["nom"] == clean_name and x["id"] == target_id), None)
        ss["lft_selected_id"] = saved_match["id"] if saved_match else target_id
        ss["lft_loaded_id"] = "__force_reload__"
        ss["lft_flash_msg"] = f"Liste « {clean_name} » enregistrée dans `{LISTES_FONDS_TYPES_FILE.name}`."
        st.rerun()

# ---------------------------------------------------------------------------
# Disponibilité des supports par contrat (Quantalys Optimiz-Portfolio)
# ---------------------------------------------------------------------------
st.divider()
st.subheader("🔍 Disponibilité des supports par contrat (Optimiz-Portfolio)")
st.caption(
    "Interroge Optimiz-Portfolio pour vérifier sur quels contrats chaque support des allocations types "
    "est disponible et ouvert à l'achat / l'arbitrage, puis sauvegarde cette matrice localement."
)

elig_flash = ss.pop("lft_elig_flash_msg", None)
if elig_flash:
    st.success(str(elig_flash))

df_contrats_elig = ss.get("df_contrats", pd.DataFrame())
if not isinstance(df_contrats_elig, pd.DataFrame) or df_contrats_elig.empty:
    try:
        df_contrats_elig = load_suivi_dataset(demo_mode=False, include_history=False).get("df_contrats", pd.DataFrame())
    except Exception:
        df_contrats_elig = pd.DataFrame()

distinct_contracts = collect_distinct_contracts_from_df(df_contrats_elig)
all_model_funds = collect_model_lists_funds(all_lists)
elig_data = load_funds_eligibility()

c_el1, c_el2 = st.columns([2.2, 1.2])
with c_el1:
    updated_at = elig_data.get("updated_at") or ""
    if updated_at:
        st.caption(
            f"Dernière vérification : **{updated_at.replace('T', ' ')}** • "
            f"Contrats suivis : **{len(elig_data.get('contrats') or {})}** • "
            f"Supports mémorisés : **{len(elig_data.get('fonds') or {})}** (`{FONDS_ELIGIBILITE_CONTRATS_FILE.name}`)"
        )
    else:
        st.info(
            "Aucune vérification enregistrée pour le moment. Cliquez sur le bouton ci-contre "
            "pour interroger Optimiz-Portfolio."
        )
    force_resolve = st.checkbox(
        "Re-résoudre les identifiants contrats sur Quantalys (plus lent, utile si un nouveau contrat apparaît)",
        value=False,
        key="lft_force_resolve_contracts",
    )

with c_el2:
    can_check_elig = bool(all_model_funds) and bool(distinct_contracts)
    if st.button(
        "🔄 Vérifier / mettre à jour les disponibilités (Optimiz-Portfolio)",
        type="primary",
        use_container_width=True,
        disabled=not can_check_elig,
        key="lft_btn_check_elig",
    ):
        creds_p = load_proxeema_credentials()
        if not creds_p or not creds_p.get("username") or not creds_p.get("password"):
            st.error("Identifiants Proxeema / Quantalys requis (enregistrez-les dans « Import données »).")
        else:
            with st.status("Vérification des disponibilités sur Quantalys Optimiz-Portfolio...", expanded=True) as status_box:
                def _on_elig_progress(step: int, total: int, msg: str) -> None:
                    status_box.write(f"Étape {step}/{total} — {msg}")

                try:
                    new_elig = check_quantalys_funds_contract_eligibility(
                        username=creds_p["username"],
                        password=creds_p["password"],
                        funds=all_model_funds,
                        contracts=distinct_contracts,
                        existing_data=elig_data,
                        force_resolve_contracts=force_resolve,
                        progress_callback=_on_elig_progress,
                    )
                    save_funds_eligibility(new_elig)
                    n_anom = len((new_elig.get("summary") or {}).get("anomalies") or [])
                    status_box.update(
                        label="Vérification Optimiz-Portfolio terminée !",
                        state="complete",
                        expanded=False,
                    )
                    ss["lft_elig_flash_msg"] = (
                        f"Disponibilités mises à jour pour {len(all_model_funds)} support(s) "
                        f"et {len(distinct_contracts)} contrat(s) ({n_anom} restriction(s) détectée(s))."
                    )
                    st.rerun()
                except Exception as exc:
                    status_box.update(
                        label="Échec de la vérification Optimiz-Portfolio",
                        state="error",
                        expanded=True,
                    )
                    st.error(f"Erreur : {exc}")

if not distinct_contracts:
    st.warning("Aucun contrat chargé en mémoire : ouvrez l'onglet Données pour charger les contrats.")

if all_lists:
    known_contracts = list((elig_data.get("contrats") or {}).keys())
    for dc in distinct_contracts:
        if dc["contrat_label"] not in known_contracts:
            known_contracts.append(dc["contrat_label"])

    matrix_rows: list[dict[str, str]] = []
    anomalies_lines: list[str] = []
    fonds_elig_map = elig_data.get("fonds") or {}

    for ml in all_lists:
        ml_name = ml["nom"]
        for f_entry in ml.get("fonds") or []:
            isin = str(f_entry.get("Code ISIN") or "").strip().upper()
            nom = str(f_entry.get("Nom") or isin).strip()
            row_dict: dict[str, str] = {
                "Liste": ml_name,
                "Support": nom,
                "Code ISIN": isin,
            }
            f_statuts = (fonds_elig_map.get(isin) or {}).get("statuts") or {}
            for c_lbl in known_contracts:
                st_val = f_statuts.get(c_lbl)
                row_dict[c_lbl] = format_eligibility_badge(st_val)
                if st_val in ("ferme", "indisponible"):
                    anomalies_lines.append(
                        f"**{nom}** (`{isin}`, liste *{ml_name}*) → {format_eligibility_badge(st_val)} sur **{c_lbl}**"
                    )
            matrix_rows.append(row_dict)

    if matrix_rows:
        st.dataframe(pd.DataFrame(matrix_rows), hide_index=True, use_container_width=True)
    if anomalies_lines:
        st.warning(
            "⚠️ **Supports fermés ou indisponibles détectés dans les allocations types :**\n\n- "
            + "\n- ".join(dict.fromkeys(anomalies_lines))
        )
