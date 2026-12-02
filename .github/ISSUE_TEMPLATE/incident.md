---
name: Incident
about: Suivre un incident de production, de sa détection à sa correction
title: "[Incident] "
labels: incident
---

<!--
Une issue par incident. On l'ouvre dès la détection, et on la complète au fil
du débogage : chaque étape datée, dans l'ordre où elle a été faite.
Aucune donnée personnelle ici : ni email, ni adresse IP, ni texte de question.
-->

## Détection

- **Date et heure** :
- **Signal** : <!-- alerte Grafana (nom, gravité, valeur), log, signalement… -->
- **Capture** : <!-- alerte Discord, panneau Grafana -->

## Impact

- **Parcours touchés** :
- **Gravité** : <!-- warning / critique, et pourquoi -->

## Reproduction en développement

- **Étapes** :
- **Résultat observé** :
- **Résultat attendu** :

## Journal du diagnostic

<!-- Une ligne par étape : date, hypothèse, ce qui a été fait, ce que ça a montré. -->

| Date | Hypothèse | Action | Résultat |
|---|---|---|---|
| | | | |

**Cause identifiée** :

## Correction

- **Branche** : `fix/…`
- **Pull request** : #
- **Principe de la correction** :

## Validation

| Mesure | Avant | Après |
|---|---|---|
| | | |

- **Tests ajoutés** :

## Clôture

- [ ] PR fusionnée
- [ ] Mesures avant / après jointes
- [ ] Alerte revenue à l'état normal
- [ ] Documentation mise à jour si besoin
