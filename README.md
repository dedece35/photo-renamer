# Photo Renamer

Commande Python 3.14 ou plus récent pour macOS et Linux, sans dépendance externe. Elle préfixe les noms
de fichiers avec la date de création du CSV : `IMG_4382.MOV` devient
`2023-06-13_IMG_4382.MOV`. Le nom original, y compris son extension et sa casse,
est conservé après le préfixe.

## Utilisation

Afficher la description et les options de lancement : `python3 photo_renamer.py --help` (`-h`).

Par défaut, la commande fonctionne **en simulation** : aucun fichier n'est
modifié et chaque renommage est remplacé par un message
`DRY-RUN : le fichier 'NOM_AVANT' doit être renommé en 'NOM_APRES'` :

```sh
python3 photo_renamer.py --directory "/chemin/vers/les/photos"
```

Pour le mode réel, ajouter `--yolo`, puis répondre `o` ou `oui` après le bilan
préalable. Sans confirmation, aucun fichier n'est renommé :

```sh
python3 photo_renamer.py --directory "/chemin/vers/les/photos" --yolo
```
`--csv` (facultatif, `Photo Details.csv` par défaut) désigne un fichier
ordinaire **dans** le répertoire choisi, pas un
chemin. `--log-level` règle la verbosité :
`DEBUG`, `INFO` (par défaut), `WARN` ou `ERROR`.

Le CSV est en UTF-8, avec des virgules et une ligne d'en-tête. Les colonnes
`imgName`, `originalCreationDate` et `deleted` sont sélectionnées par défaut ;
utiliser `--name-column`, `--date-column` et `--deleted-column` pour les
remplacer. Un fichier marqué `deleted` à `yes` n'est jamais renommé : il est
listé à la fin du rapport, dans la section `Fichiers supprimés DONC non
renommés`, un fichier par ligne. Toute valeur autre que `yes` ou `no` bloque le lot. Les autres colonnes sont
ignorées pour le renommage ; la structure CSV et les guillemets restent
contrôlés dans toutes les colonnes. Les dates doivent suivre le format anglais
GMT de l'export :

```csv
imgName,originalCreationDate,deleted
IMG_4382.MOV,"Tuesday June 13,2023 6:36 PM GMT",no
IMG_9444.JPG,"Friday June 28,2024 12:07 PM GMT",yes
```

## Vérification préalable

Les mêmes contrôles sont effectués avant la simulation et le renommage réel :

1. Le CSV doit exister, être lisible et contenir exactement une fois chacune
   des trois colonnes attendues (`imgName`, `originalCreationDate` et
   `deleted` par défaut).
   La commande vérifie l'en-tête avant de traiter les lignes de données.
   Un CSV introuvable, illisible ou invalide bloque le traitement avant l'inventaire.
2. Le répertoire doit être accessible en écriture et autoriser la traversée.
3. Les noms sont comparés exactement dans les deux sens : tout fichier
   ordinaire absent du CSV, tout fichier candidat non accessible en écriture
   ou impossible à examiner **bloque le lot**. Le tableau des erreurs est alors affiché et aucun fichier n'est
   renommé, même en simulation.
4. Seuls les fichiers ordinaires sont candidats ; aucun sous-répertoire n'est
   parcouru et les liens ne font l'objet d'aucun traitement particulier. Une
   entrée CSV sans fichier ordinaire correspondant dans le répertoire (fichier
   absent, dossier, lien…), une entrée qui désigne le CSV lui-même ou une
   destination déjà existante est signalée en `ERROR` et listée dans le bilan
   final, sans bloquer les autres fichiers.

Le bilan préalable indique le nombre de fichiers ordinaires trouvés (CSV
inclus), le nombre d'entrées CSV et le nombre de fichiers prêts à être renommés.
Le bilan final distingue les renommages réussis des échecs à l'exécution et
regroupe par type les erreurs de contrôle et d'exécution, avec leur nombre et
les noms concernés, un nom par ligne. Ces deux bilans restent visibles à tous les niveaux.

Les contrôles utilisent une seule passe sur le répertoire, sans ouvrir les
fichiers à renommer. Pour les gros lots, `--log-level WARN` conserve les
anomalies sans afficher chaque renommage réussi.

Les fichiers originaux sont renommés dans le répertoire choisi, sans copie ni
répertoire temporaire. Aucune destination existante n'est écrasée : le
renommage passe uniquement par l'appel natif atomique et exclusif
(`renamex_np` sous macOS, `renameat2` sous Linux, glibc 2.28+). Aucun lien
n'est créé ; si le volume refuse cet appel, le fichier est signalé en erreur.
Le contrôle des droits ne garantit pas le succès du renommage, par exemple
si une règle de suppression ou le volume l'interdit. Les erreurs de
renommage individuelles ne bloquent pas les autres fichiers.
Ne pas modifier le répertoire pendant le traitement. Le code de sortie est
`0` sans anomalie, `1` en cas d'erreur de validation ou de traitement
(y compris une correspondance manquante), et `2` si l'analyseur rejette la
syntaxe de la commande.

## Tests unitaires

```sh
python3 -B -m unittest -v
```

Pour mesurer la couverture des lignes et des branches, y compris les tests
qui lancent la commande dans un sous-processus, utiliser `uv` :

```sh
uvx coverage run -m unittest -v
uvx coverage combine
uvx coverage report -m
```
