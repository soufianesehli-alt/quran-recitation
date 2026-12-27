# Étape A : évaluation de l'existant (sans entraînement)

Date : 2026-12-27 · Plan : `docs/CTC_PLAN.md` · Chiffres bruts : `eval/results/stage_a_summary.json`
Scripts : `eval/scripts/` (préparation, mots, tajwīd, simulation temps réel). Toutes les mesures
ont été faites sur un serveur (CPU x86, 4 cœurs), **pas encore sur téléphone**.

## 1. Données utilisées

| Jeu | Licence | Ce qu'on a gardé | Sert à mesurer |
|---|---|---|---|
| RetaSy `quranic_audio_dataset` | CC BY 4.0 | 818 récitations d'apprenants non arabophones jugées **correctes** (371) ou **incorrectes** (447), 94 récitants, Hafs ; 786 associées à leur ayah dans notre base Tanzil | Détection d'erreurs au niveau des mots |
| `obadx/qdat_bench` | Apache 2.0 | 159 récitants lisant 5:109, longueurs de madd, ghunnah et qalqalah annotées | Plafond sur les règles de tajwīd |

**Limites des données :**
- Les étiquettes de RetaSy sont bruitées : l'accord entre annotateurs n'est que de 0,63, et
  « incorrect » couvre aussi des fautes de prononciation fines. Cela plafonne tous les scores
  ci-dessous.
- qdat_bench ne contient **qu'une seule ayah**.
- Aucune donnée Warsh n'a été évaluée : il n'existe pas de jeu d'évaluation Warsh public
  annoté.

## 2. Mots : qui doit remplacer Whisper ?

Score = séparation des récitations incorrectes et correctes (AUROC : 0,5 = hasard, 1 = parfait),
puis rappel et précision quand on règle le seuil pour ne signaler à tort que 5 % ou 10 % des
récitations correctes.

| Modèle (licence) | Mots mal transcrits sur les récitations **correctes** | AUROC (meilleur score) | À 5 % de faux signalements : précision / rappel | À 10 % : précision / rappel | Temps par récitation (CPU) |
|---|---|---|---|---|---|
| Whisper Quran base, moteur actuel (Apache 2.0) | 61 % | 0,668 | 0,73 / 0,10 | 0,67 / 0,16 | 1 464 ms* |
| Whisper **avec le texte attendu en indice** (mode de l'app) | 57 % | 0,625 | 0,60 / 0,06 | 0,62 / 0,14 | 1 568 ms* |
| ridloabelian align-v2, ONNX 26 Mo (Apache 2.0) | 89 % | 0,666 | 0,75 / 0,11 | 0,70 / 0,19 | 41 ms |
| **FastConformer CTC (mrmuminov), ONNX 174 Mo (CC BY 4.0)** | **31 %** | **0,688** | **0,80 / 0,16** | **0,79 / 0,30** | **74 ms** |

\* Whisper via PyTorch ; l'application utilise whisper.cpp, plus rapide, mais l'écart reste
grand.

**Constats :**
1. **Le FastConformer CTC est meilleur sur tous les critères**, et environ 20 fois plus rapide.
   Il transcrit deux fois mieux les voix d'apprenants que Whisper.
2. **L'indice « texte attendu » donné à Whisper dégrade la détection d'erreurs** (AUROC 0,668 →
   0,625). Il pousse le modèle à entendre le texte correct. C'est la confirmation mesurée du
   risque décrit dans le plan.
3. **Aucun modèle n'atteint 90 % de précision** sur RetaSy. Les étiquettes bruitées en sont en
   partie responsables ; il faut un jeu annoté par un muqriʾ pour trancher. En attendant, la
   règle reste : aucune erreur de mot ne bloque l'utilisateur.
4. ridloabelian est excellent sur un récitant professionnel (114:1 parfait), mais il s'effondre
   sur les apprenants. Il n'est pas retenu.

## 3. Tajwīd : jusqu'où vont les modèles phonétiques ? (qdat_bench, 5:109)

Part des 158 récitants où la longueur prédite est **exactement** celle annotée (entre parenthèses :
à une unité près).

| Règle | Muaalem v3.1 (MIT) | uabbas79 v4.7 (MIT) | Muaalem v3.2 (QML) |
|---|---|---|---|
| Madd ṭabīʿī (قالوا، لا، علّام) | 0,87–0,95 | **0,89–0,98** | 0,87–0,94 |
| Madd munfaṣil (لنا إنك), 2 à 6 temps | 0,77 (0,94) | **0,80** (0,96) | 0,77 (0,94) |
| Madd ʿāriḍ lis-sukūn (الغيوب) | 0,73 (0,77) | **0,78** (0,82) | 0,70 (0,75) |
| Ghunnah du nūn mushaddad (إنّك) | 0,87 (1,00) | 0,81 (0,96) | **0,89** (0,99) |
| Ghunnah de l'ikhfāʾ (أنت) | **0,70** (0,71) | 0,66 (0,68) | 0,68 (0,70) |
| Qalqalah (الغيوبْ) | **0,94** | 0,75 | 0,93 |
| Erreur moyenne sur les sons | 5,6 % | **4,6 %** | 6,0 % |
| Vitesse (fraction du temps réel, CPU 4 cœurs) | 0,25 | 0,18 | 0,16 |

**Constats :**
1. **Les longueurs « naturelles » sont très bien reconnues**, à plus de 90 %.
2. **Les longueurs variables le sont moyennement** : environ 77–80 % exactement pour le madd
   munfaṣil, mais 94–96 % à une unité près.
3. **La ghunnah de l'ikhfāʾ est la plus difficile** : environ 70 %.
4. **La qalqalah est bien détectée par Muaalem** (94 %).
5. **Aucune règle variable n'atteint 90 % d'exactitude.** Les règles de tajwīd resteront donc
   des **avertissements** (« مراجعة »), conformément à la spec.
6. Ces modèles font environ 600 M de paramètres (2,4 Go en fp32). Ils sont trop lourds pour
   tourner sur un téléphone d'entrée ou de milieu de gamme. Ils sont faits pour le serveur
   (V2) ou comme « professeurs » d'un petit modèle (étape C du plan).
7. **`TODO-VERIFY`** : la fiche de `uabbas79` mentionne un « test PER », peut-être mesuré sur ce
   même jeu. Ses chiffres pourraient donc être optimistes.

## 4. Temps réel (FastConformer, quasi-streaming)

Le modèle est relancé toutes les 0,5 s sur l'audio déjà entendu (120 récitations correctes, la
plus longue de 14,2 s) :

| Mesure | Résultat |
|---|---|
| Calcul d'une relance : médiane / 95e centile / max | 51 / 104 / 158 ms |
| Dernière relance identique au calcul complet | 100 % |
| Mots déjà affichés qui ne changent plus ensuite | **59 %** |

- **La vitesse convient largement sur ce serveur.** Sur téléphone, il faut compter un
  ralentissement de 3 à 6 fois (estimation, à mesurer).
- **L'affichage instable doit être corrigé.** Le modèle regarde tout l'audio, et un mot déjà
  affiché peut changer quand la suite arrive. Parades pour l'étape B :
  - ne colorer un mot qu'une fois qu'il a au moins ~1 s de retard sur le micro, ou qu'il est
    identique sur deux relances ;
  - ne relancer que les dernières secondes autour du mot courant.

## 5. Décisions proposées

1. **Remplacer Whisper par le FastConformer CTC (mrmuminov) pour le suivi des mots.**
   - Licence CC BY 4.0 : attribution obligatoire de NVIDIA (modèle de base) et de l'auteur.
   - ONNX int8 de 174 Mo : plus gros que Whisper base q8 (82 Mo). Un modèle plus petit sera
     nécessaire pour l'entrée de gamme (étape C).
   - Exécution : ONNX Runtime (MIT) directement, via notre pont C++. sherpa-onnx n'est pas
     nécessaire, car le modèle est déjà en ONNX avec un front-end mel simple.
   - SHA-256 du fichier évalué : `acfecea696b8ab2e99cf40cd7463bc3a4e323a4771dd7e54db372d076d51a97c`.
2. **Ne plus donner le texte attendu en indice au moteur.** On vérifie a posteriori, par
   alignement et score de vraisemblance (GOP), ce que le CTC permet nativement.
3. **Tajwīd en étape B** :
   - phonétiseur Hafs, puis comparaison son par son à chaque waqf, en avertissement seulement ;
   - les gros modèles phonétiques servent de référence côté serveur ;
   - le meilleur compromis mesuré est `uabbas79` (MIT) pour les madd, et Muaalem pour la
     qalqalah et la ghunnah.
4. **Avant tout cela : mesurer sur le S22 Ultra.** Il faut un APK de test avec le FastConformer
   (ONNX Runtime Android) et l'écran de vitesse, pour confirmer la latence réelle sur téléphone.

## 6. Ce qui n'a pas été fait

- **Aucune mesure sur téléphone.** Les outils Flutter et Android ne sont pas réinstallés sur
  cette nouvelle machine.
- **Pas de Warsh** : aucun jeu d'évaluation Warsh public annoté.
- **Pas de détection mot par mot** des erreurs sur RetaSy : les étiquettes portent sur la
  récitation entière.
- **Pas de muqriʾ** : tous les seuils restent à valider sur un jeu annoté par un spécialiste.
