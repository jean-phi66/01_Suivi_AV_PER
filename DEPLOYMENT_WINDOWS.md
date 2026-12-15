# Déploiement et mises à jour Windows — Suivi AV-PER

Ce guide explique comment produire l'installeur Windows autonome (`Setup_Suivi_AV_PER_vX.Y.Z.exe`) depuis GitHub Actions, le distribuer aux collaborateurs et gérer les mises à jour sans jamais toucher aux données clients.

---

## 1. Architecture sur un poste Windows

L'installeur sépare strictement **le programme** et **les données** :

- **Programme (remplacé à chaque mise à jour)** : `%LOCALAPPDATA%\Suivi_AV_PER\`
  - `python\` : distribution Python 3.12 autonome + toutes les dépendances pré-installées.
  - `app\` : code source de l'application, polices `Calibri*.ttf`, modèles PDF et `defaults\` initiaux.
  - `data_dir.txt` : mémorise l'emplacement choisi pour les données.
  - Aucun droit administrateur requis.
- **Données persistantes (jamais écrasées)** : par défaut `Documents\Suivi_AV_PER_Donnees\` (modifiable lors de la 1re installation)
  - `00_Exports\` (`1_Selection_Actifs\`, `2_Situations_Detaillées\`, `3_Fonds\`, `04_Opérations\`, `05_Annexes_Fiche_Conseil\`, `old\`)
  - `defaults\` (`mandataire.json`, `fonds_catalogue.json`, `typage_fonds_portefeuille.json`, `contract_filters.json`)
  - `update_config.json` (chemin du dossier partagé des mises à jour)
- **Coffre chiffré des clés et identifiants** : `%USERPROFILE%\.01_suivi_av_per\` (clé Gemini, identifiants Proxeema / Suravenir / Apicil).

---

## 2. Générer l'installeur Windows depuis votre Mac

La compilation Windows s'effectue automatiquement dans le cloud via **GitHub Actions** (`windows-latest`), sans avoir besoin d'un PC Windows pour compiler.

### Méthode A — Build de test / manuel (sans créer de tag)
1. Poussez vos modifications sur GitHub (`git push`).
2. Sur GitHub, ouvrez l'onglet **Actions** → workflow **Build Windows Installer**.
3. Cliquez sur **Run workflow**, saisissez éventuellement des notes de version, puis validez.
4. Au bout de 3 à 5 minutes, téléchargez l'artefact contenant :
   - `Setup_Suivi_AV_PER_vX.Y.Z.exe`
   - `latest.json`

### Méthode B — Publier une nouvelle version officielle (recommandée)
1. Mettez à jour le numéro de version dans le fichier `VERSION` (ex. `1.1.0`).
2. Commitez et poussez sur GitHub, puis créez et poussez le tag correspondant :
   ```bash
   git tag v1.1.0
   git push origin v1.1.0
   ```
3. GitHub Actions construit automatiquement l'installeur, vérifie le bundle via les tests de fumée (`windows/smoke_test.py --strict`), et publie une **GitHub Release** privée contenant `Setup_Suivi_AV_PER_v1.1.0.exe` et `latest.json`.

---

## 3. Distribuer aux collaborateurs (OneDrive / SharePoint / dossier réseau)

Le dépôt GitHub étant privé, le plus simple pour les collaborateurs est de déposer les deux fichiers générés dans un dossier partagé du cabinet (OneDrive ou SharePoint synchronisé localement) :

- `Setup_Suivi_AV_PER_vX.Y.Z.exe`
- `latest.json`

> **Conseil :** Conservez uniquement le dernier `Setup_Suivi_AV_PER_vX.Y.Z.exe` et son `latest.json` dans ce dossier partagé.

---

## 4. Première installation sur le PC d'un collaborateur

1. Double-cliquez sur `Setup_Suivi_AV_PER_vX.Y.Z.exe`.
2. **Alerte Windows SmartScreen (normale la 1re fois)** : si Windows affiche *« Windows a protégé votre ordinateur »*, cliquez sur **Informations complémentaires** puis **Exécuter quand même**.
3. Suivez l'assistant :
   - Dossier du programme : laisser par défaut (`%LOCALAPPDATA%\Suivi_AV_PER`).
   - **Dossier des données clients** : laisser par défaut (`Documents\Suivi_AV_PER_Donnees`) ou pointer vers un dossier existant.
4. À la fin, l'application s'ouvre automatiquement dans une fenêtre dédiée (Edge ou Chrome en mode application). Des raccourcis sont créés sur le Bureau et dans le menu Démarrer (**Suivi AV-PER**, **Mode Démo**, **Ouvrir le dossier des données**).
5. Dans l'application, ouvrez **Paramètres → ⚙️ Application & Mises à jour** :
   - Renseignez l'**Identité du conseiller** (`Prénom`, `Nom`, `Raison sociale`) pour les rapports et fiches conseil.
   - Renseignez le **Chemin du dossier partagé des mises à jour** (ex. le dossier OneDrive/SharePoint synchronisé) puis cliquez sur **Enregistrer ce dossier**.
   - Cliquez sur **📂 Ouvrir le dossier des données** pour y déposer les exports CSV/PDF (`00_Exports\`), ou utilisez la page **Import Proxeema** intégrée.

---

## 5. Comment fonctionnent les mises à jour côté collaborateur

1. Lorsque vous publiez une nouvelle version et déposez `Setup_Suivi_AV_PER_vX.Y.Z.exe` + `latest.json` dans le dossier partagé du cabinet :
2. Le collaborateur va dans **Paramètres → ⚙️ Application & Mises à jour** et clique sur **🔄 Vérifier les mises à jour**.
3. Si une nouvelle version est détectée, il clique sur **⬇️ Installer la mise à jour** :
   - L'installeur ferme automatiquement l'application en cours,
   - remplace les fichiers du programme en mode silencieux (`/SILENT /RELAUNCH`),
   - conserve intactes toutes les données clients et préférences,
   - relance automatiquement la nouvelle version.

*(Une mise à jour manuelle en double-cliquant directement sur le nouvel `.exe` produit exactement le même résultat.)*
