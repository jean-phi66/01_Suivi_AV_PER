---
name: suivi-av-per-mcp
description: >-
  Pilote localement Suivi AV/PER en conformité RGPD exclusivement via les 3 outils du
  serveur MCP suivi-av-per-local (--compact : suivi_consulter, suivi_listes, suivi_operation).
  À utiliser pour lister clients/contrats AV et PER, trouver les détenteurs d'un fonds,
  produire synthèses, perf/TRI, compositions, projections, bilans PPTX/PDF, gérer les
  listes de fonds types et préparer opérations ou fiches conseil PDF sans jamais lancer bash.
---

# Suivi AV/PER — Guide MCP compact (`suivi-av-per-local` v1.1.0)

> **Règles absolues**
> - Pilote **exclusivement** le serveur MCP **`suivi-av-per-local`** (mode `--compact`, **3 outils**). **N'exécute jamais** `cli_suivi.py` en bash/terminal.
> - **N'appelle jamais** `list_mcp_tools` plus d'une seule fois : les 3 outils et leurs actions exactes sont déjà ci-dessous.
> - **Règle d'or RGPD & chiffres** : réponds en français concis, n'invente jamais de valeur (valorisation, plus-value, TRA, TRI, allocation, projection) et cite uniquement les données retournées par le MCP.
> - **Paramètres inconnus** : omets-les (ne mets jamais `"à déterminer"`, `"inconnu"` ou `"N/A"` dans `client` ou `contrat`). La recherche tolère « Prénom Nom » et l'absence d'accents.
> - **Graphiques** : ne mets `generate_charts: true` que si l'utilisateur demande explicitement des graphiques/courbes.

---

## Les 3 outils MCP disponibles

| Outil | Rôle | Actions (`action` requis) | Paramètres |
| :--- | :--- | :--- | :--- |
| **`suivi_consulter`** | Lecture, analyses, bilans et synchro | `clients`, `contrats_par_fonds`, `analyse_360`, `summary`, `perfo`, `composition`, `projection`, `export_bilan`, `search_funds`, `sync`, `sync_apicil` | `action`, `client`, `contrat`, `search`, `enveloppe`, `query`, `years`, `monthly`, `format`, `generate_charts`, `options` |
| **`suivi_listes`** | **Paniers modèles types uniquement** (*ne liste JAMAIS les contrats clients*) | `list`, `show`, `save`, `delete`, `eligibility`, `check-eligibility`, `push-quantalys` | `action`, `id`, `nom`, `operation`, `fonds`, `equiponderer`, `confirmation_token`, `options` |
| **`suivi_operation`** | Opérations contrats & fiches conseil PDF | `versement_context`, `versement`, `versement_programme_context`, `versement_programme`, `arbitrage_context`, `arbitrage`, `arbitrage_progressif` | `action`, `client`, `contrat`, `montant`, `frais`, `periodicite`, `date_effet`, `suspend`, `prorata`, `desinvest_all`, `desinvest`, `reinvest`, `alloc`, `liste_type`, `equiponderer`, `skip_blocked`, `profil`, `annexe_pdf`, `fiche_conseil_pdf`, `gratuit`, `taux_arbitrage`, `per_deductible`, `suravenir`, `apicil`, `save`, `create`, `otp`, `confirmation_token`, `options` |

---

## Recettes JSON prêtes à l'emploi

1. **Lister les contrats PER** (ou Assurance-vie) :
   ```json
   {"tool": "suivi_consulter", "arguments": {"action": "clients", "enveloppe": "PER"}}
   ```
2. **Trouver tous les contrats détenant un fonds** (sans accents OK) :
   ```json
   {"tool": "suivi_consulter", "arguments": {"action": "contrats_par_fonds", "query": "sofidy convictions immobilieres"}}
   ```
3. **Synthèse ou composition d'un contrat** :
   ```json
   {"tool": "suivi_consulter", "arguments": {"action": "summary", "client": "MARTIN Sophie"}}
   ```
4. **Projection long terme** (ex. 10 ans, 300 €/mois) :
   ```json
   {"tool": "suivi_consulter", "arguments": {"action": "projection", "client": "MARTIN Sophie", "contrat": "270001234", "years": 10, "monthly": 300}}
   ```
5. **Bilan PPTX et/ou rapport PDF** :
   ```json
   {"tool": "suivi_consulter", "arguments": {"action": "export_bilan", "client": "BERNARD Anne", "format": "both"}}
   ```
6. **Versement complémentaire / ponctuel + Annexe Fiche Conseil Quantalys** *(NE PAS utiliser `versement_programme`)* :
   - Appeler d'abord `suivi_operation` avec `{"action": "versement_context", "client": "..."}`.
   - Puis :
   ```json
   {"tool": "suivi_operation", "arguments": {"action": "versement", "client": "BERNARD Anne", "montant": 4000, "frais": 2.4, "liste_type": "xpro_2026_versements_complementaires", "annexe_pdf": "auto", "save": false}}
   ```
7. **Versement programmé (mensuel/périodique) + Fiche Conseil VP PDF** :
   - Appeler d'abord `suivi_operation` avec `{"action": "versement_programme_context", "client": "..."}`.
   - Puis :
   ```json
   {"tool": "suivi_operation", "arguments": {"action": "versement_programme", "client": "BERNARD Anne", "montant": 250, "periodicite": "mensuelle", "liste_type": "xpro_2026_versements_programmes", "profil": "dynamique", "fiche_conseil_pdf": "auto", "save": false}}
   ```
8. **Arbitrage ponctuel + Fiche Conseil Arbitrage PDF** :
   - Appeler d'abord `suivi_operation` avec `{"action": "arbitrage_context", "client": "..."}`.
   - Puis :
   ```json
   {"tool": "suivi_operation", "arguments": {"action": "arbitrage", "client": "BERNARD Anne", "desinvest_all": true, "liste_type": "xpro_2026_versements_complementaires", "profil": "Equilibre", "fiche_conseil_pdf": "auto", "save": false}}
   ```

---

## Garde-fous opérationnels (obligatoires)

1. **Multi-contrats** : si `contract_lookup` renvoie `candidates`, réutilise le `contrat_num` correspondant si le client/enveloppe est sans ambiguïté, sinon demande à l'utilisateur de choisir.
2. **Listes types** : pour connaître l'`id` exact d'une liste, appelle `suivi_listes` avec `{"action": "list"}`. N'ajoute `equiponderer: true` que si l'utilisateur le demande explicitement.
3. **Confirmation humaine obligatoire** : ne passe **jamais** `save: true`, `create: true`, ni `delete` / `push-quantalys` sans accord explicite de l'utilisateur. Le serveur MCP bloque la 1ʳᵉ demande et renvoie un jeton unique **`CONF-XXXXXX`** (valable 10 min) à transmettre dans `confirmation_token` uniquement après validation.
4. **APICIL 2FA** : si la réponse indique `otp_required`, demande le code 2FA reçu par email/SMS à l'utilisateur puis relance avec `otp`.

> *Fichier généré automatiquement par `mcp_suivi_av_per.py --export-skill`. Ne pas éditer à la main : relancer la commande après toute mise à jour du serveur MCP.*
