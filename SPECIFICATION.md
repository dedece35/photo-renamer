# Spécification — Photo Renamer

## 1. Objet

Application en ligne de commande qui renomme en lot les fichiers d’un
répertoire en utilisant les dates de création indiquées dans un fichier CSV.
L’application doit permettre de prévisualiser le traitement sans modifier les
fichiers.

## 2. Spécification métier

### 2.1 Résultat attendu

Pour chaque fichier correspondant à une ligne du CSV, ajouter la date de
création convertie au début de son nom, suivie d’un caractère `_`.

**Exemple :**

```text
IMG_4382.MOV  →  2023-06-13_IMG_4382.MOV
```

Le nom original complet est conservé après le préfixe, notamment l’extension
et sa casse. Le contenu du fichier est inchangé.

### 2.2 Fichiers et répertoire concernés

- L’utilisateur fournit le répertoire à traiter et le nom du fichier CSV.
- Le nom fourni doit désigner un fichier ordinaire dans le répertoire, sans
  chemin ni préfixe de lecteur.
- Seuls les fichiers ordinaires directement présents dans ce répertoire sont
  considérés.
- Le CSV lui-même n’est jamais renommé ; une entrée du CSV qui le désigne
  déclenche une erreur.
- Toute autre entrée du répertoire qui n’est pas un fichier ordinaire
  (sous-répertoire, lien symbolique, etc.) n’est pas candidate au renommage.
  L’application n’a aucun traitement spécifique des liens symboliques ou
  physiques : si le CSV cite une telle entrée, elle est signalée comme
  « entrée du CSV sans fichier correspondant », sans bloquer le lot.
- Le rapprochement des noms avec le CSV est exact, sans normalisation ni
  changement de casse.

### 2.3 Fichier CSV

- Le CSV est encodé en UTF-8 ; un BOM UTF-8 est accepté.
- Le séparateur est la virgule et la première ligne contient les noms de
  colonnes.
- Seules les trois colonnes spécifiées fournissent des données au renommage.
  Les autres valeurs sont ignorées, mais la structure et les guillemets de
  l'enregistrement CSV entier sont contrôlés, y compris les champs multilignes.
- Par défaut, les colonnes requises sont :
  - `imgName` : nom actuel du fichier, extension comprise ;
  - `originalCreationDate` : date de création à utiliser comme préfixe ;
  - `deleted` : indique si le fichier est supprimé (`yes`) ou non (`no`).
- L’utilisateur peut fournir d’autres noms de colonnes au lancement
  (`--name-column`, `--date-column`, `--deleted-column`). Les trois
  noms doivent être distincts et apparaître exactement une fois chacun dans
  l’en-tête, avec la même casse.
- Un champ qui contient une virgule, comme la date de l’exemple, doit être
  entouré de guillemets doubles. Un guillemet littéral doit être doublé dans
  un champ entre guillemets. Un guillemet isolé dans un champ non délimité,
  même dans une colonne inutilisée, bloque le lot avant toute modification.
- Chaque ligne de données doit avoir le même nombre de champs que l’en-tête.
  Une ligne entièrement vide est ignorée.

### 2.3 bis Fichiers supprimés

- Un fichier dont la colonne `deleted` vaut `yes` est supprimé : il ne se
  trouve normalement pas dans le répertoire et **n’est jamais renommé**.
- La valeur est comparée sans tenir compte de la casse ni des espaces autour.
  Toute valeur autre que `yes` ou `no` invalide le CSV et bloque le lot.
- La date d’un fichier supprimé n’est pas utilisée et n’est donc pas
  contrôlée. Son nom doit en revanche être valide et unique dans le CSV.
- Un fichier supprimé n’est pas compté parmi les fichiers à renommer et ne
  génère aucune erreur, qu’il soit présent ou non dans le répertoire.
- Le rapport final contient une section `Fichiers supprimés DONC non renommés`
  qui indique leur nombre, puis leurs noms, un fichier par ligne.
- Les noms de fichiers doivent être non vides et ne peuvent être ni `.` ni
  `..`, ni contenir `/`, `\` ou un caractère nul.
- Les doublons dans la colonne du nom de fichier sont invalides.

### 2.4 Conversion de la date

La date du CSV suit le format anglais GMT de l’export, par exemple :

```text
Tuesday June 13,2023 6:36 PM GMT
```

Le jour de la semaine et le mois sont écrits en toutes lettres en anglais.
L’heure doit être valide au format 12 heures, avec `AM` ou `PM`, suivie de
`GMT`. Seuls le jour du mois, le mois et l’année servent à produire le préfixe
`YYYY-MM-DD` : il n’y a pas de conversion de fuseau ni de contrôle de cohérence
entre le jour de la semaine indiqué et la date civile. Un format invalide ou
une date civile impossible (par exemple le 31 juin) bloque le lot.

### 2.5 Modes de fonctionnement

- **Simulation (mode par défaut, sans option)** : effectue les mêmes vérifications préalables
  que l’exécution réelle et suit le même déroulement. L’appel de renommage est
  remplacé par un message `INFO` pour chaque fichier :
  `DRY-RUN : le fichier 'NOM_AVANT' doit être renommé en 'NOM_APRES'`.
  Aucun fichier n’est modifié et aucune confirmation n’est demandée.
- **Exécution réelle (`--yolo`)** : renomme les fichiers originaux directement dans le
  répertoire fourni après le bilan préalable et une confirmation explicite
  (`o` ou `oui`, sans distinction de casse). Une réponse vide ou différente
  annule le renommage. Si l’entrée est fermée ou interrompue au moment de la
  confirmation, la commande signale une erreur et quitte avec le code `1`.
  Si aucun fichier n’est admissible, la confirmation n’est pas demandée.
  Aucun répertoire temporaire, fichier de remplacement ni copie des données
  n’est créé.

### 2.6 Vérification préalable et traitement des erreurs

La vérification préalable est une étape distincte, achevée avant tout
renommage, en simulation comme en exécution réelle. Si elle détecte au moins une
erreur bloquante, la commande affiche le bilan préalable et le tableau des
erreurs, puis s’arrête avec le code `1` : aucun fichier n’est renommé, aucune
confirmation n’est demandée et aucun message `DRY-RUN` n’est produit.

| Vérification ou anomalie | Comportement |
|---|---|
| CSV absent, non lisible ou qui n’est pas un fichier ordinaire du répertoire | Bloquant : signaler une erreur et arrêter avant l’inventaire et toute modification. |
| Colonne obligatoire absente ou répétée dans l’en-tête | Bloquant : lister les colonnes manquantes ou signaler la première colonne requise en double, puis arrêter avant l’inventaire. |
| CSV mal formé, nom en doublon ou date invalide | Bloquant : signaler l’erreur et arrêter avant toute modification. |
| Droits d’écriture ou de traversée insuffisants sur le répertoire | Bloquant : signaler l’erreur et arrêter avant tout renommage. |
| Impossible de lire l’inventaire du répertoire en entier | Bloquant : ne lancer aucun renommage, même si des opérations étaient déjà préparées. |
| Impossible d’examiner un fichier ou de vérifier sa destination | Bloquant : signaler chaque fichier concerné ; aucun renommage n’est lancé. |
| Fichier candidat non accessible en écriture | Bloquant : signaler chaque fichier concerné ; aucun renommage n’est lancé. |
| Fichier ordinaire présent dans le répertoire, absent du CSV | Bloquant : signaler chaque fichier concerné ; aucun renommage n’est lancé. |
| Entrée du CSV sans fichier ordinaire correspondant dans le répertoire | Non bloquant : signaler chaque entrée au niveau `ERROR` ; elle est comptée dans les erreurs non bloquantes du bilan préalable et listée dans le tableau du bilan final. Les autres fichiers sont traités. |
| Entrée du CSV qui désigne le CSV lui-même | Non bloquant : signaler au niveau `ERROR`, ne pas renommer le CSV et poursuivre avec les autres. |
| Destination de renommage déjà existante | Non bloquant : ne jamais écraser cette destination ; signaler le fichier et poursuivre avec les autres. |
| Erreur individuelle lors d’un renommage | Non bloquant : signaler le fichier concerné et poursuivre avec les autres opérations prévues. |

Le bilan préalable (état des lieux) rappelle le résultat des contrôles du CSV
et du répertoire, le nombre de fichiers ordinaires trouvés dans le répertoire
(CSV inclus), le nombre de fichiers à renommer selon le CSV, le nombre de
fichiers marqués supprimés dans le CSV, le nombre de fichiers prêts, ainsi que le nombre d’erreurs bloquantes et non bloquantes.
Les contrôles ne garantissent pas
qu’un renommage réussira : le système de fichiers ou un changement concurrent
peut encore le refuser.

### 2.7 Sorties et codes de retour

- Les journaux de progression et de diagnostic sont écrits sur la sortie
  d’erreur standard. Les anomalies du tableau ci-dessus sont au niveau `ERROR`.
- Les niveaux disponibles sont `DEBUG`, `INFO`, `WARN` et `ERROR` ;
  `INFO` est le niveau par défaut.
- `--log-level` fixe le niveau minimal des journaux. `WARN` masque les
  renommages réussis fichier par fichier, mais conserve les erreurs. Les
  bilans et la demande de confirmation restent visibles à tous les niveaux.
- Le bilan final indique le nombre de fichiers renommés (ou à renommer en
  simulation) et le nombre de fichiers en erreur de renommage. S’il y a des
  erreurs, contrôles non bloquants compris, un tableau
  `Type d’erreur | Nombre | Fichiers` indique pour chaque type le nombre de
  fichiers impactés, puis leurs noms, à raison d’un nom par ligne :

  ```text
  Type d'erreur                                       | Nombre | Fichiers
  ----------------------------------------------------+--------+---------
  Fichier absent du CSV                               |      1 | 'extra.JPG'
  Fichier du CSV sans fichier ordinaire correspondant |      2 | 'absent1.JPG'
                                                      |        | 'absent2.JPG'
  ```

  Le même tableau est affiché lorsque la vérification préalable bloque le lot.
- Le rapport final se termine toujours par la section des fichiers supprimés :

  ```text
  Fichiers supprimés DONC non renommés : 2
    'IMG_7698.HEIC'
    'IMG_9444.JPG'
  ```
- Le code de retour est `0` si le traitement s’est terminé sans anomalie
  (ou si `--help` a été demandé), `1` en cas d’erreur de validation ou de
  traitement, et `2` si l’analyseur rejette la syntaxe de la commande
  (option inconnue, paramètre obligatoire absent, niveau de journalisation
  invalide, etc.). Un chemin fourni à `--csv` ou deux noms de colonnes
  identiques sont des erreurs de validation et renvoient `1`.
- Une erreur bloquante renvoie `1` sans aucun renommage. Un problème non
  bloquant renvoie aussi `1`, mais après le traitement des autres fichiers valides. Un refus explicite n’est pas une erreur en
  soi : il renvoie `0` si aucun contrôle préalable n’a signalé d’anomalie.

## 3. Spécification technique

### 3.1 Environnement

- Langage : Python 3.14 ou plus récent.
- Systèmes pris en charge : macOS et Linux. Sur tout autre système, ou si
  l’appel de renommage exclusif n’est pas disponible, la commande s’arrête avec
  le code `1` avant de lire le CSV.
- Interface : commande exécutable depuis un terminal.
- Dépendances d’exécution : bibliothèque standard Python uniquement.
- Les tests unitaires sont exécutés avec `unittest`.

### 3.2 Paramètres de lancement

`python3 photo_renamer.py --help` (ou `-h`) affiche la description de l’outil,
les options et leurs valeurs par défaut, puis quitte sans lancer de traitement.

```text
python3 photo_renamer.py \
  --directory "/chemin/vers/les/fichiers" \
  [--csv "Photo Details.csv"] \
  [--name-column imgName] \
  [--date-column originalCreationDate] \
  [--deleted-column deleted] \
  [--yolo] \
  [--log-level DEBUG|INFO|WARN|ERROR]
```

`--directory` est obligatoire. `--csv` est facultatif : par défaut, le CSV
recherché est `Photo Details.csv`. Il désigne un nom de fichier, pas un chemin. Les colonnes ont les valeurs par défaut indiquées à la section
2.3.

### 3.3 Séquence de traitement

1. Valider les paramètres, le nom du CSV et la disponibilité du renommage
   exclusif natif.
2. Vérifier que le CSV est un fichier ordinaire du répertoire. Ouvrir le CSV en lecture et
   vérifier l’en-tête avant de traiter les lignes de données.
3. Charger les noms et dates du CSV, vérifier la structure, les noms, les
   doublons et les dates, puis préparer les dates ISO.
4. Vérifier les droits d’écriture et de traversée du répertoire.
5. Parcourir le répertoire une seule fois et comparer, dans les deux sens, les
   fichiers ordinaires aux noms chargés depuis le CSV. Vérifier les droits des
   fichiers candidats et repérer les collisions de destination.
6. Afficher le bilan préalable. En cas d’erreur bloquante, afficher le tableau
   des erreurs et s’arrêter avec le code `1`.
7. En mode réel (`--yolo`), s’il existe des fichiers admissibles, attendre la confirmation.
8. En simulation, journaliser un message `DRY-RUN` par fichier à la place du
   renommage. En mode réel, revérifier l’identité des fichiers depuis
   l’inventaire, renommer les candidats et signaler les échecs individuels.
9. Afficher le bilan final et retourner le code de sortie correspondant.

Le traitement doit attendre la fin de la lecture et de la validation complète
du CSV et l’absence d’erreur bloquante avant de modifier un seul fichier.
Seules les erreurs non bloquantes laissent les autres renommages se poursuivre.

### 3.4 Sécurité des opérations de renommage

- Une destination existante ne doit jamais être remplacée.
- Avant chaque opération réelle, vérifier que le fichier est toujours
  ordinaire et correspond au fichier inventorié
  (périphérique, inode et horodatage de changement de métadonnées).
- Le renommage utilise uniquement un appel système natif, atomique et
  exclusif : `renamex_np` avec `RENAME_EXCL` sous macOS, `renameat2` avec
  `RENAME_NOREPLACE` sous Linux (glibc 2.28 ou plus récente).
- Aucun mécanisme de repli n’existe et aucune gestion spécifique des liens
  symboliques ou physiques : l’application ne crée ni lien ni copie. Si le système de fichiers refuse
  l’appel exclusif (par exemple `ENOTSUP` ou `EINVAL` sur certains volumes
  réseau), le fichier est signalé en erreur de renommage et reste inchangé.
- Le répertoire ne doit pas être modifié pendant le traitement. Un fichier
  créé entre le contrôle préalable et le renommage ne doit toutefois pas
  être écrasé : l’opération échoue et l’erreur est signalée.

### 3.5 Performance et ressources

- Le répertoire est parcouru en une passe, sans trier l’ensemble de son
  contenu.
- Les métadonnées fournies par `os.scandir` sont réutilisées lorsque possible.
- Les fichiers candidats ne sont pas ouverts ni lus : le traitement agit sur
  leurs noms et vérifie leurs permissions.
- Les noms et les dates du CSV, puis les opérations préparées, sont stockés
  en mémoire. Le pic mémoire augmente avec le nombre d’entrées du CSV.
- Pour les gros lots, le niveau `WARN` évite la journalisation de chaque
  renommage réussi.

### 3.6 Tests et critères d’acceptation

Les tests unitaires doivent couvrir les dates valides et invalides, les
colonnes manquantes ou dupliquées, les CSV mal formés, les droits d’accès, les
deux modes, la confirmation ou son absence, les correspondances absentes, les
collisions, les entrées qui ne sont pas des fichiers ordinaires, les sources
remplacées après l’inventaire, le blocage du lot par
les contrôles bloquants, le message `DRY-RUN`, le tableau d’erreurs, les appels
natifs macOS et Linux et les erreurs de renommage. Le bilan doit distinguer les
fichiers écartés au contrôle préalable des opérations qui ont échoué après
confirmation.

Critères d’acceptation :

- tous les tests unitaires passent ;
- en simulation, aucun nom ni contenu de fichier ne change ;
- en exécution réelle, les fichiers originaux sont renommés dans le même
  répertoire, et leurs extensions, contenus et identités de fichiers sont
  préservés ;
- les destinations existantes ne sont jamais écrasées ;
- aucun renommage ne commence avant la validation complète du CSV, des
  contrôles préalables sans erreur bloquante et la confirmation de
  l’utilisateur ;
- aucun lien ni aucune copie n’est créé ;
- atteindre 100 % de couverture des lignes et des branches de
  `photo_renamer.py` sous macOS avec `.coveragerc`, en agrégeant les mesures
  des tests exécutés dans le processus principal et dans les sous-processus CLI.

À titre de mesure de référence, un lot synthétique de 50 000 fichiers a été
traité sous macOS en **1,67 s en simulation** et **9,37 s en exécution réelle**,
au niveau `WARN`, vérification préalable comprise et hors attente de la
réponse utilisateur. Ces mesures sont indicatives : elles varient selon le
matériel et le système de fichiers.
