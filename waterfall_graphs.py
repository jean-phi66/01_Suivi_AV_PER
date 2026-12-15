def generate_contrats_waterfall(
    df_contrats_upd,
    contrat,
    add_reduction_IR,
    IR_num,
    interets_fonds_euros=0.0,
    frais_gestion_uc=0.0,
):
    import pandas as pd

    # Waterfall Contract overall
    df_contrats_waterfall = df_contrats_upd[
        [
            'Titulaire(s)',
            'N° de contrat',
            'Enveloppe',
            'Montant total des versements bruts',
            'Frais',
            'Montant total des versements nets',
            'Performance embarquée',
            'Performance allocation',
            'Valorisation',
        ]
    ].copy()

    interets_eur = float(interets_fonds_euros or 0.0)
    frais_uc = abs(float(frais_gestion_uc or 0.0))

    df_contrats_waterfall['Sanity_check'] = (
        df_contrats_waterfall['Montant total des versements bruts']
        + df_contrats_waterfall['Frais']
        + df_contrats_waterfall['Performance embarquée']
        + df_contrats_waterfall['Performance allocation']
    )

    df_client_waterfall = df_contrats_waterfall[df_contrats_waterfall['N° de contrat'] == contrat].copy()
    df_client_waterfall.drop(['N° de contrat', 'Enveloppe', 'Sanity_check'], axis=1, inplace=True)

    if add_reduction_IR:
        df_client_waterfall.insert(
            1,
            'Avantage fiscal',
            IR_num * df_client_waterfall['Montant total des versements bruts'],
        )
        df_client_waterfall.insert(
            1,
            'Effort Epargne',
            df_client_waterfall['Montant total des versements bruts'] - df_client_waterfall['Avantage fiscal'],
        )
        measure = ["relative", "relative", "total", "relative", "total", "relative", "relative", "total"]
    else:
        measure = ["relative", "relative", "total", "relative", "relative", "total"]

    if not df_client_waterfall.empty:
        if abs(interets_eur) >= 0.005:
            val_idx = df_client_waterfall.columns.get_loc('Valorisation')
            df_client_waterfall.insert(val_idx, 'Intérêts fonds €', interets_eur)
            measure.insert(-1, "relative")
            df_client_waterfall['Valorisation'] = (
                pd.to_numeric(df_client_waterfall['Valorisation'], errors='coerce').fillna(0.0) + interets_eur
            )
        if abs(frais_uc) >= 0.005:
            val_idx = df_client_waterfall.columns.get_loc('Valorisation')
            df_client_waterfall.insert(val_idx, 'Frais gestion UC', -frais_uc)
            measure.insert(-1, "relative")
            df_client_waterfall['Valorisation'] = (
                pd.to_numeric(df_client_waterfall['Valorisation'], errors='coerce').fillna(0.0) - frais_uc
            )

    df_client_waterfall = pd.melt(df_client_waterfall, id_vars=['Titulaire(s)'])

    df_client_waterfall['variable'] = df_client_waterfall['variable'].str.replace(
        'Montant total des versements bruts',
        'Versements bruts',
    )
    df_client_waterfall['variable'] = df_client_waterfall['variable'].str.replace(
        'Montant total des versements nets',
        'Versements nets',
    )
    return [df_client_waterfall, measure]


# Waterfall allocation
def generate_allocations_waterfall(df_allocations, contrat, suravenir_details=None):
    import pandas as pd

    df_allocations_waterfall = df_allocations[df_allocations['Numéro contrat'] == contrat].copy()
    if df_allocations_waterfall.empty:
        df_allocations_waterfall['measure'] = pd.Series(dtype=str)
        return df_allocations_waterfall

    if '+/- value (en €)' in df_allocations_waterfall.columns:
        s_pv = (
            df_allocations_waterfall['+/- value (en €)']
            .astype(str)
            .str.replace('\u202f', '', regex=False)
            .str.replace('\xa0', '', regex=False)
            .str.replace(' ', '', regex=False)
            .str.replace(',', '.', regex=False)
        )
        df_allocations_waterfall['+/- value (en €)'] = pd.to_numeric(s_pv, errors='coerce').fillna(0.0)
    else:
        df_allocations_waterfall['+/- value (en €)'] = 0.0

    type_s = df_allocations_waterfall.get('Type', pd.Series('', index=df_allocations_waterfall.index)).fillna('').astype(str).str.lower()
    isin_s = df_allocations_waterfall.get('Code ISIN', pd.Series('', index=df_allocations_waterfall.index)).fillna('').astype(str).str.upper()
    is_euro = type_s.str.contains('euro', na=False) | isin_s.str.startswith('VIE', na=False)

    interets_eur = 0.0
    euro_supports = []
    if isinstance(suravenir_details, dict):
        interets_eur = float(suravenir_details.get("net_interest_amount") or 0.0)
        euro_supports = suravenir_details.get("euro_supports") or []

    if abs(interets_eur) >= 0.005:
        if is_euro.any():
            euro_map = {
                str(s.get("isin_code") or "").strip().upper(): float(s.get("net_interests") or 0.0)
                for s in euro_supports
                if str(s.get("isin_code") or "").strip()
            }
            euro_indices = df_allocations_waterfall.index[is_euro]
            matched_flags = [
                str(df_allocations_waterfall.at[idx, 'Code ISIN']).strip().upper() in euro_map
                for idx in euro_indices
            ] if 'Code ISIN' in df_allocations_waterfall.columns else []

            if euro_map and matched_flags and all(matched_flags):
                for idx in euro_indices:
                    isin_val = str(df_allocations_waterfall.at[idx, 'Code ISIN']).strip().upper()
                    df_allocations_waterfall.at[idx, '+/- value (en €)'] = euro_map[isin_val]
            else:
                enc_col = 'Encours en €' if 'Encours en €' in df_allocations_waterfall.columns else None
                if enc_col:
                    enc_euro = pd.to_numeric(df_allocations_waterfall.loc[euro_indices, enc_col], errors='coerce').fillna(0.0)
                    tot_enc = float(enc_euro.sum())
                else:
                    enc_euro = pd.Series(0.0, index=euro_indices)
                    tot_enc = 0.0
                if tot_enc > 0:
                    for idx in euro_indices:
                        df_allocations_waterfall.at[idx, '+/- value (en €)'] = round(interets_eur * (float(enc_euro.at[idx]) / tot_enc), 2)
                else:
                    per_row = round(interets_eur / len(euro_indices), 2)
                    for idx in euro_indices:
                        df_allocations_waterfall.at[idx, '+/- value (en €)'] = per_row
        else:
            new_row = {col: None for col in df_allocations_waterfall.columns}
            new_row['Support'] = 'Fonds en Euros'
            if 'Type' in df_allocations_waterfall.columns:
                new_row['Type'] = 'Fonds en Euros'
            new_row['+/- value (en €)'] = interets_eur
            df_allocations_waterfall = pd.concat(
                [df_allocations_waterfall, pd.DataFrame([new_row])],
                ignore_index=True,
            )
    else:
        df_allocations_waterfall = df_allocations_waterfall[~is_euro].copy()

    df_allocations_waterfall['measure'] = 'relative'
    df_allocations_waterfall.loc['Total'] = df_allocations_waterfall.sum(numeric_only=True, axis=0)
    df_allocations_waterfall.at['Total', "Support"] = "Total"
    df_allocations_waterfall.at['Total', "measure"] = "total"
    return df_allocations_waterfall

