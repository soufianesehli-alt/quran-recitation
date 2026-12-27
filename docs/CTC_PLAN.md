# Plan : moteur phonétique (CTC) pour le tajwīd en temps réel, Hafs et Warsh

Date : 2026-12-27 · Statut : **proposition, à valider par le porteur du projet**
Complète `docs/SPEC.md` §5 (pipeline) et §9 (entraînement). Toutes les licences ci-dessous ont
été lues sur les fiches Hugging Face, pub.dev ou les fichiers LICENSE des dépôts le 2026-12-27.
Rien n'a encore été téléchargé, entraîné ou mesuré.

---

## 1. Pourquoi changer de moteur

Le moteur actuel (Whisper, phase 3) reconnaît des **mots**. Pour le tajwīd, il faut des
**sons** (phonèmes) avec leur **durée**. Whisper a quatre limites de fond :

1. **Pas de temps réel natif.** Il traite des fenêtres de 30 s ; on ne peut que le relancer
   en boucle.
2. **Pas de minutage fiable** par son, donc pas de mesure de madd ni de ghunnah.
3. **Il « complète » le texte attendu.** Son décodeur peut écrire le bon mot alors que le
   récitant s'est trompé. C'est exactement l'inverse de ce qu'on veut.
4. **Il ne sait pas dire *comment* un mot a été prononcé** : il écrit la forme correcte.

Un modèle **CTC** (connectionist temporal classification) n'a pas de décodeur qui « devine » la
suite. Il écrit à chaque instant (toutes les 40–80 ms) le son entendu. On compare ensuite cette
suite à la suite attendue, produite par un phonétiseur propre à chaque riwaya. Cela donne
directement :

- le suivi mot à mot en continu (streaming) ;
- les mots sautés, remplacés ou ajoutés ;
- la durée de chaque voyelle (madd) et de chaque nasale (ghunnah), en nombre de trames ;
- les différences de son (par exemple une voyelle courte prononcée longue).

Plusieurs projets publics le font déjà pour le Coran (§2), ce qui réduit fortement le risque.

---

## 2. Ce qui existe déjà (vérifié)

### 2.1 Modèles phonétiques et ASR coraniques

| Modèle | Riwaya | Type | Licence | Intérêt / limite |
|---|---|---|---|---|
| `obadx/muaalem-model-v3_2` | Hafs | CTC phonèmes « Quran Phonetic Script » (sons + sifat), base w2v-BERT 2.0 (~600 M param.) | **QML 1.1** = Apache 2.0 + conditions (§5) | Le plus abouti pour Hafs. Article : *Automatic Pronunciation Error Detection and Correction of the Holy Quran's Learners Using Deep Learning* (arXiv 2509.00094). Trop lourd pour tourner en direct sur un téléphone moyen. |
| `obadx/muaalem-model-v3_1` | Hafs | Version précédente, même famille | **MIT** | Alternative sans conditions supplémentaires. |
| `uabbas79/quran-phoneme-w2v-bert` (v4.7) | Hafs | CTC 43 phonèmes (mêmes symboles que Muaalem), trames de 40 ms, 606 M param. | **MIT** | Signale les mots prononcés différemment de toute lecture légale. Lourd aussi. |
| `mohammed/fastconformer-quran-ar` | Hafs | FastConformer hybride (NVIDIA NeMo), **streaming** possible, sortie mots vocalisés | **CC BY 4.0** | Bon candidat pour le suivi mot à mot en direct sur téléphone. Entraîné sur EveryAyah (licence des enregistrements non documentée, §2.2). |
| `Haitam03/warsh-ctc-v2` | **Warsh** | CTC 72 phonèmes, validation sur des récitants jamais entendus | **CC BY-NC 4.0** (non commercial) | Seul CTC phonétique Warsh trouvé. Ne note pas la durée des madd (le dit lui-même). Utilisable seulement si l'application reste non commerciale. |
| `Hisnlabs/tajweed-v2` | Hafs + Warsh | Whisper-base affiné, remarques de tajwīd par mot, ONNX int8 23 Mo | Apache 2.0 | Montre que c'est faisable en production. Base Whisper, donc mêmes limites que le moteur actuel. |
| `benhadjermed/tahkik-basic-warsh` | Warsh | Whisper-base affiné | Apache 2.0 | WER de test 25,8 % : insuffisant tel quel. |
| `Quran-Lab/mfa-quran-hafs` | Hafs | Aligneur forcé (Montreal Forced Aligner), 67 sons | Apache 2.0 | Outil hors ligne pour **mesurer** les durées (madd, ghunnah) et annoter le jeu de test. Pas pour le téléphone. |

### 2.2 Données

| Jeu de données | Riwaya | Contenu | Licence | Remarque |
|---|---|---|---|---|
| `obadx/muaalem-annotated-v3` | Hafs | ~300 000 segments (≈ 850 h selon l'article), coupés aux waqf, avec métadonnées de wujuh (longueur du munfasil, ghunnah lam/ra, sakt…) | MIT (annotations) | Base idéale pour Hafs. `TODO-VERIFY` : provenance et droits des enregistrements eux-mêmes. |
| `tarteel-ai/everyayah` | Hafs (surtout) | Multi-récitants, ayah par ayah | CC BY 4.0 pour le jeu, **licence des enregistrements non documentée** | À utiliser seulement pour l'entraînement, jamais embarqué (déjà la règle de la spec §1). |
| `tarteel-ai/tlog` | Hafs | Enregistrements d'utilisateurs Tarteel | CC BY 4.0 (accès sur acceptation) | Voix d'apprenants, utile contre le biais « récitant professionnel ». |
| `fawazahmed0/quran-audio` | Multi | Audio coranique | CC0 1.0 | Libre de droits selon la fiche. |
| `Haitam03/warsh-v3` (`warsh-segments-v3`) | **Warsh** | Récitations Warsh coupées aux waqf | CC BY-NC 4.0 ; audio de mp3quran.net (« vérifier leurs conditions ») | Source Warsh principale trouvée, avec deux réserves de licence. |
| `benhadjermed/warsh_quran_aligned` | **Warsh** | 13 024 ayahs alignées (~22 Go) | **non indiquée** | Inutilisable tant que la licence n'est pas connue. |
| `obadx/qdat_bench` | Hafs | < 1 000 enregistrements annotés par règle de tajwīd | Apache 2.0 | **Jeu d'évaluation** prêt à l'emploi pour mesurer la précision par règle. |
| `RetaSy/quranic_audio_dataset` | Hafs | ~7 000 récitations de non-arabophones, 1 166 annotées (6 catégories) | CC BY 4.0 | Évaluation sur de vrais apprenants. |

### 2.3 Outils

| Outil | Rôle | Licence |
|---|---|---|
| `quranic-phonemizer` (QUD-Technologies) | Texte coranique → phonèmes **pour Hafs et Warsh**, avec waqf/ibtidāʾ, taqlīl de Warsh, imāla… | MIT |
| `quran-transcript` (obadx) | Phonétiseur Hafs utilisé par Muaalem | `TODO-VERIFY` (le fichier LICENSE commence par le bloc de copyright Tanzil) |
| `sherpa-onnx` (k2-fsa), paquet Flutter `sherpa_onnx` 2.0.4 | Reconnaissance vocale **en streaming**, hors ligne, Android/iOS, via ONNX Runtime | Apache 2.0 |
| `warsh-data` (hBouanane) | Construction d'un corpus Warsh à partir de mp3quran.net | non vérifiée |

`quranic-phonemizer` est une pièce clé : il produit déjà des suites de sons **différentes pour
Hafs et Warsh** sur la même ayah, ce que la spec §6 exige. Il devra quand même être relu par le
muqriʾ, règle par règle, avant de servir de référence.

---

## 3. Architecture cible

```
Micro → anneau mémoire → VAD
          │
          ├─► [Téléphone, en continu] CTC streaming « mots » (petit, int8, sherpa-onnx)
          │        → suivi du mot courant, mots sautés/remplacés      (latence visée < 1 s)
          │
          └─► [Téléphone, à chaque waqf] CTC « phonèmes » (petit, distillé, int8)
                   + phonétiseur de la riwaya (quranic-phonemizer, relu par le muqriʾ)
                   → alignement son par son, durées en trames
                   → madd (en ḥarakāt, rapportés au tempo du récitant), ghunnah, qalqalah,
                     voyelles courtes/longues                         (latence visée < 2 s)

[V2, serveur, interrupteur désactivé par défaut]
          gros modèle phonétique (type Muaalem, ~600 M) pour makharij et sifat fins
```

Le modèle de mots et le modèle de phonèmes peuvent finir par être **un seul modèle à deux
têtes de sortie** (encodeur partagé), ce qui réduit la taille et la batterie. On commence avec
deux modèles séparés pour avancer plus vite.

Ce qui ne change pas : l'interface `RecitationEngine`, l'aligneur, la politique de sévérité
(« مراجعة » au moindre doute), la porte des 90 % de précision avant qu'une règle puisse
bloquer, la confidentialité (aucun audio stocké).

---

## 4. Étapes proposées

Chaque étape finit par une **mesure** et une **décision** avant de passer à la suivante.

### Étape A : évaluer l'existant, sans entraînement (2–3 semaines)
- Exporter `mohammed/fastconformer-quran-ar` en ONNX et le faire tourner en streaming avec
  sherpa-onnx sur le S22 Ultra et l'émulateur.
- Monter le banc d'essai `eval/` : `qdat_bench` et `RetaSy` (vraies erreurs d'apprenants),
  séparation par récitant (spec §8).
- Mesurer, face au Whisper actuel : latence du suivi, taux d'erreur, **précision de la
  détection d'erreurs de mots**.
- Faire tourner Muaalem et `uabbas79` sur le serveur pour connaître le plafond atteignable par
  règle de tajwīd.
- **Décision :** remplacer Whisper par le FastConformer pour le suivi des mots ?

### Étape B : phonétique Hafs à chaque waqf (3–6 semaines)
- Intégrer `quranic-phonemizer` (suite de sons attendue, avec les wujuh choisis dans les
  réglages) et faire relire ses règles par le muqriʾ (`docs/RULES_REVIEW.md`).
- Aligner la sortie CTC sur la suite attendue, en extraire durées et écarts.
- Madd : durée mesurée ÷ ḥaraka du récitant (médiane de ses voyelles courtes dans le
  segment). Contrôle avec l'aligneur MFA Hafs sur le jeu de test.
- Toutes les règles restent en **avertissement** tant que leur précision n'est pas mesurée
  à ≥ 90 %.
- **Décision :** quelles règles atteignent 90 % et peuvent bloquer ?

### Étape C : modèle phonétique léger pour tous les téléphones (6–10 semaines)
- Distillation : le gros modèle (Muaalem ou `uabbas79`) sert de « professeur », un petit
  modèle (30–120 M paramètres) apprend à l'imiter sur les données Hafs.
- Quantification int8, export ONNX, intégration sherpa-onnx, tests sur les trois gammes
  de téléphones (`tools/benchmark_device.md`).
- **Décision :** la précision du petit modèle reste-t-elle au niveau requis ?

### Étape D : Warsh (6–10 semaines, en partie en parallèle de C)
- Constituer un corpus Warsh **aux droits clairs** : sources dont les conditions permettent
  l'entraînement, `sources.csv` par fichier (spec §9).
- Étiqueter avec le mode Warsh de `quranic-phonemizer`, entraîner une tête Warsh sur
  l'encodeur partagé.
- Évaluation par un muqriʾ maîtrisant Warsh (badal, taqlīl, naql, tarqīq du rāʾ, taghlīẓ du
  lām…).
- Jusque-là, les résultats acoustiques Warsh restent « مراجعة » (déjà le cas).

### Étape E : makharij et sifat fins (V2, serveur)
- ض/د, ظ/ذ, tafkhīm/tarqīq, imāla/taqlīl : gros modèle côté serveur, interrupteur
  « التحليل عبر الإنترنت » désactivé par défaut, conformément à la spec.

**Durée totale estimée : 4 à 8 mois**, selon la disponibilité du muqriʾ, des données Warsh et
du budget de calcul. Le suivi des mots plus rapide (étape A) pourrait arriver dans l'APK de
test en quelques semaines.

---

## 5. Décisions à prendre par le porteur du projet

1. **Licence QML 1.1 (modèles Muaalem).** Elle autorise l'usage commercial, mais impose :
   l'avertissement « modèle d'IA qui peut se tromper, pas un substitut à un enseignant
   qualifié » montré à chaque utilisateur, le respect de la charia, **aucune publicité**, et
   un **accès gratuit garanti**. L'application affiche déjà un avertissement de ce type.
   Accepter ces conditions donne accès au meilleur modèle Hafs. Sinon on part des versions MIT
   (`muaalem-model-v3_1`, `uabbas79`).
2. **Application gratuite ou commerciale ?** Les ressources Warsh trouvées
   (`warsh-ctc-v2`, `warsh-v3`) sont **non commerciales**. Une application commerciale
   oblige à construire notre propre corpus Warsh.
3. **Budget de calcul GPU (service payant).** L'affinage d'un modèle de cette taille demande
   de l'ordre de quelques dizaines à quelques centaines d'heures GPU selon l'étape (le
   FastConformer coranique a été affiné sur une seule carte de 12 Go). Le coût dépend du
   fournisseur : **à chiffrer avant tout lancement**, rien ne sera lancé sans votre accord.
4. **Muqriʾ.** Indispensable dès l'étape B pour relire le phonétiseur et annoter le jeu de
   test, et pour Warsh à l'étape D.

---

## 6. Risques

| Risque | Effet | Parade |
|---|---|---|
| Droits des enregistrements (EveryAyah, mp3quran.net) non documentés | Corpus inutilisable pour une version commerciale | Ne garder que des sources aux conditions écrites ; `sources.csv` obligatoire |
| Petit modèle trop imprécis après distillation | Fausses corrections | Porte des 90 % ; repli sur « مراجعة » ; mode « vérification à chaque waqf » sur téléphones puissants |
| Peu de données Warsh aux droits clairs | Warsh en retard sur Hafs | Warsh annoncé comme « expérimental » jusqu'à validation |
| Voix d'apprenants très différentes des récitants professionnels | Le modèle réussit les tests mais échoue chez l'utilisateur | Données d'apprenants (tlog, RetaSy) et tests séparés par locuteur |
| Résolution des trames (40–80 ms) pour les madd | Comptage approximatif des ḥarakāt | Mesure relative au tempo du récitant ; tolérance réglable ; avertissement seulement |
