# Livraison continue (CD)

Ce document décrit la chaîne de livraison continue d'Alimendo : ce qu'elle fait, ce qui la
déclenche, comment l'installer, la tester et la déboguer (critère C19). La chaîne
d'intégration continue qui la précède (lint, tests) est décrite dans `docs/ci.md`, et le
déploiement sur le serveur dans `docs/deploiement.md`.

## Sommaire

1. [Rôle de la chaîne](#1-rôle-de-la-chaîne)
2. [Vue d'ensemble](#2-vue-densemble)
3. [Déclencheurs](#3-déclencheurs)
4. [Étapes et tâches](#4-étapes-et-tâches)
5. [La pull request de livraison](#5-la-pull-request-de-livraison)
6. [Utilisation](#6-utilisation)
7. [Ce qui n'est pas automatisé, et pourquoi](#7-ce-qui-nest-pas-automatisé-et-pourquoi)
8. [Installation et configuration](#8-installation-et-configuration)
9. [Tester la chaîne](#9-tester-la-chaîne)
10. [Débogage](#10-débogage)
11. [Limites connues](#11-limites-connues)
12. [Accessibilité de ce document](#12-accessibilité-de-ce-document)

## 1. Rôle de la chaîne

La chaîne fait de la **livraison continue**, pas du déploiement continu :

- **Livraison continue** : chaque version validée par les tests est emballée (images
  Docker) puis proposée à la mise en production par une pull request. Une personne décide.
- **Déploiement continu** : la version validée partirait en production sans intervention.
  Ce n'est pas le cas ici (voir § 7).

Concrètement, chaque push sur `develop` qui passe la CI produit deux images Docker publiées
sur GHCR, puis ouvre ou met à jour la pull request `develop → main`. Fusionner cette PR,
c'est accepter la version comme version de référence.

## 2. Vue d'ensemble

```
push sur develop
  └─ ci.yml ─ job frontend : lint, tests, build          ┐ intégration continue
             job backend  : lint, tests, couverture       ┘ (docs/ci.md)
                 │ les deux réussis
                 ▼
     cd.yml ─ job build-push (api et frontend en parallèle) : packaging
                 │ les deux images publiées sur GHCR
                 ▼
              job delivery-pr : livraison
                 │
                 ▼
     PR « Livraison : develop → main » ouverte ou mise à jour
                 │ décision humaine
                 ▼
     fusion dans main, puis ./deploy/deploy.sh sha-xxxxxxx sur le serveur (manuel)
```

Description du schéma : un push sur develop lance la CI ; si le frontend et le backend
passent, les deux images sont construites et publiées ; une fois les deux publiées, la PR de
livraison est ouverte ou mise à jour ; la fusion et le déploiement sur le serveur restent
manuels.

Fichiers de la chaîne, tous versionnés dans le dépôt :

| Fichier | Rôle |
|---|---|
| `.github/workflows/ci.yml` | Lint et tests, puis appel de `cd.yml` (job `images`) |
| `.github/workflows/cd.yml` | Packaging (`build-push`) et livraison (`delivery-pr`) |
| `backend/Dockerfile` | Image de l'API, dépendances installées depuis `backend/uv.lock` |
| `frontend/Dockerfile` | Image du frontend (build Vite, puis nginx) |
| `deploy/deploy.sh` | Déploiement manuel d'une image livrée sur le serveur |

## 3. Déclencheurs

| Événement | Ce qui tourne |
|---|---|
| Push sur `develop` | CI, puis packaging, puis livraison (PR `develop → main`) |
| Push sur `main` (fusion de la PR de livraison) | CI, puis packaging (images taguées `main`). Pas de PR. |
| Pull request vers `develop` ou `main` | CI seulement : rien n'est publié depuis une PR |
| Autre branche | Rien |

Il n'y a pas de déclenchement manuel ni planifié : une nouvelle version n'existe que si du
code a été poussé.

## 4. Étapes et tâches

| Job | Étape | Tâche | Condition |
|---|---|---|---|
| `images` (ci.yml) | Appel de `cd.yml` | Transmet les droits `packages: write` et `pull-requests: write` | Push, jobs `frontend` et `backend` réussis |
| `build-push` | Checkout, Buildx | Prépare la construction | Pour chaque image (api, frontend) |
| `build-push` | Connexion à GHCR | Avec le jeton fourni par GitHub, aucun secret à créer | |
| `build-push` | Calcul des tags | `sha-<7 caractères du commit>` et nom de la branche | |
| `build-push` | Construction et publication | Build de l'image, envoi sur GHCR, cache GitHub Actions | |
| `delivery-pr` | Checkout | Récupère le dépôt pour l'outil `gh` | Push sur `develop`, les deux images publiées |
| `delivery-pr` | Rien à livrer ? | Compare `main` et `develop` ; s'arrête sans erreur si `develop` n'a aucun commit d'avance | |
| `delivery-pr` | PR de livraison | Crée la PR si aucune n'est ouverte, sinon remplace sa description | |
| `delivery-pr` | Résumé | Écrit le lien de la PR dans le résumé de l'exécution | |

### Ce qui est livré

Deux images, publiées à chaque push sur `develop` ou `main` :

- `ghcr.io/salomesouque/alimendo-api:sha-xxxxxxx`
- `ghcr.io/salomesouque/alimendo-frontend:sha-xxxxxxx`

Le tag `sha-xxxxxxx` ne change jamais : c'est lui qu'on déploie, et vers lui qu'on revient
en cas de problème. Le tag de branche (`develop`, `main`) pointe toujours vers la dernière
image de la branche.

L'image de l'API est **reproductible** : `backend/Dockerfile` installe les dépendances avec
`uv sync --locked`, depuis `backend/uv.lock`, le même fichier que la CI. Si `uv.lock` ne
correspond plus à `pyproject.toml`, le build échoue au lieu d'installer d'autres versions.
torch est pris dans sa version CPU (index `pytorch-cpu` déclaré dans
`backend/pyproject.toml`), puisque le serveur n'a pas de GPU.

## 5. La pull request de livraison

Titre : « Livraison : develop → main ». Sa description donne le commit, les deux images à
déployer, le nombre de commits d'avance sur `main`, le lien vers l'exécution de la chaîne et
une courte liste à cocher avant la fusion. Elle est réécrite à chaque nouveau push sur
`develop` : il n'y a jamais qu'une seule PR de livraison ouverte.

**Pourquoi la CI ne se relance pas sur cette PR.** Une PR créée avec le jeton de GitHub
Actions ne déclenche pas d'autre workflow : c'est une protection de GitHub contre les
boucles de workflows. Ce n'est pas un manque : la PR porte exactement le commit de
`develop` qui vient d'être testé et emballé au push, et ces vérifications s'affichent dans
la PR.

## 6. Utilisation

1. Pousser sur `develop` (en pratique : fusionner une PR de fonctionnalité dans `develop`).
2. Suivre l'exécution dans l'onglet **Actions** du dépôt, workflow **CI**. Le résumé de
   l'exécution donne le lien de la PR de livraison.
3. Ouvrir la PR « Livraison : develop → main » et relever le tag `sha-xxxxxxx`.
4. Déployer ce tag sur le serveur : `./deploy/deploy.sh sha-xxxxxxx`
   (docs/deploiement.md § 5), puis vérifier le site.
5. Fusionner la PR pour faire de cette version la référence sur `main`.

## 7. Ce qui n'est pas automatisé, et pourquoi

| Étape manuelle | Raison |
|---|---|
| Déploiement sur le serveur | Le serveur est fourni par un hébergeur particulier ; GitHub n'y a pas d'accès SSH, et en ouvrir un exposerait son serveur. `deploy/deploy.sh` rend l'opération courte et reproductible, retour arrière compris. |
| Fusion de la PR de livraison | C'est la validation humaine qui distingue la livraison continue du déploiement continu. |

## 8. Installation et configuration

La chaîne tourne sur les machines de GitHub : rien à installer sur un poste. Une fois par
dépôt :

1. **Autoriser GitHub Actions à créer des PR** : Settings → Actions → General → Workflow
   permissions → cocher « Allow GitHub Actions to create and approve pull requests » →
   Save. Sans ce réglage, le job `delivery-pr` échoue.
2. **Variable `VITE_API_URL`** : Settings → Secrets and variables → Actions → Variables.
   Elle est figée dans l'image du frontend au build (par exemple `https://DOMAINE/api`).
3. **Packages GHCR publics** : le serveur télécharge les images sans authentification.
   Réglage sur la page de chaque package (Package settings → Change visibility).

Droits utilisés, tous accordés au jeton temporaire de GitHub Actions (aucun secret créé) :

| Job | Droits | Pourquoi |
|---|---|---|
| `images` (ci.yml) | `contents: read`, `packages: write`, `pull-requests: write` | Un workflow appelé ne peut pas avoir plus de droits que le job qui l'appelle |
| `build-push` | `contents: read`, `packages: write` | Publier les images sur GHCR |
| `delivery-pr` | `contents: read`, `pull-requests: write` | Créer ou modifier la PR |

Ajouter une dépendance Python : modifier `backend/pyproject.toml`, lancer `uv lock` dans
`backend/`, puis versionner `pyproject.toml` et `uv.lock` ensemble.

## 9. Tester la chaîne

1. **Image en local**, depuis la racine du dépôt :
   `docker compose --profile app build api`, puis
   `docker compose --profile app up -d` et `curl http://localhost:8000/health` → 200.
2. **Création de la PR** : pousser un commit sur `develop`. Attendu : CI verte, jobs
   `Image api` et `Image frontend` verts, job `Livraison` vert, PR « Livraison : develop →
   main » ouverte avec le bon tag.
3. **Mise à jour sans doublon** : pousser un second commit. Attendu : toujours une seule
   PR, dont la description porte le nouveau tag.
4. **Packaging avant livraison** : si une image échoue, le job `Livraison` est ignoré
   (« skipped ») et la PR n'est pas modifiée.
5. **Image livrée déployable** : sur le serveur, `./deploy/deploy.sh sha-xxxxxxx`.
   Attendu : migrations jouées sans réinstallation de paquets, API « healthy ».

## 10. Débogage

| Symptôme | Cause probable | Solution |
|---|---|---|
| `GitHub Actions is not permitted to create or approve pull requests` | Réglage du dépôt non coché | § 8, étape 1 |
| `Resource not accessible by integration` dans `delivery-pr` | `pull-requests: write` absent du job `images` de `ci.yml` | Ajouter le droit (§ 8) |
| Job `Livraison` ignoré (« skipped ») | Push sur une autre branche que `develop`, ou une image a échoué | Normal sur `main` ; sinon lire les logs de `Image api` / `Image frontend` |
| Build de l'API : `uv.lock` doit être mis à jour, alors que `--locked` est demandé | `pyproject.toml` modifié sans relancer `uv lock` | `cd backend && uv lock`, versionner `uv.lock` |
| Build très long ou image énorme, paquets `nvidia-*` dans les logs | torch résolu depuis PyPI (version CUDA) | Vérifier `[tool.uv.sources]` dans `backend/pyproject.toml`, relancer `uv lock` |
| `denied` ou `permission_denied` à la publication sur GHCR | Droit `packages: write` absent, ou package non relié au dépôt | Droits du § 8 ; Package settings → Manage Actions access |
| `deploy.sh` : `manifest unknown` | Le tag n'a pas été publié (CD en échec ou encore en cours) | Vérifier le tag sur la page du package GHCR |
| La PR ne montre aucune vérification | Les vérifications du push ne sont pas encore terminées | Attendre la fin de l'exécution du workflow CI sur `develop` |

## 11. Limites connues

- Le déploiement sur le serveur est manuel (§ 7).
- La PR de livraison ne relance pas la CI elle-même (§ 5). La protection de `main` n'exige
  donc que les contrôles du push (`Frontend` et `Backend`), présents sur le commit livré.
  Un contrôle qui ne tourne que sur les pull requests (comme ceux de `ml-intent`)
  n'apparaîtrait jamais sur cette PR et bloquerait la fusion : il n'est exigé que sur
  `develop` (voir `docs/ci.md` § 7).

## 12. Accessibilité de ce document

Ce document suit les recommandations de l'association Valentin Haüy et du guide AcceDe
d'Atalan pour les documents numériques :

- titres hiérarchisés sans saut de niveau, un seul titre de niveau 1, et sommaire avec
  un lien vers chaque partie ;
- tableaux simples : une ligne d'en-tête, aucune cellule fusionnée, le même nombre de
  colonnes à chaque ligne ;
- le schéma du § 2 est dessiné en caractères, que les lecteurs d'écran restituent mal :
  il est suivi d'une description en texte qui suffit à le comprendre seule ;
- aucune image : pas de texte alternatif à fournir ;
- liens dont l'intitulé dit où ils mènent (nom du fichier ou de la partie visée) ;
- aucune information transmise par la couleur seule : l'état d'un contrôle ou d'une
  étape est toujours écrit en toutes lettres ;
- format Markdown : texte structuré que les lecteurs d'écran restituent, affiché en HTML
  par GitHub et convertible en PDF balisé ou en document Word.

**Vérification.** La structure (niveaux de titres, liens du sommaire, intitulés de lien,
textes alternatifs, régularité des tableaux) est contrôlée par `npx markdownlint-cli2`,
configuré dans [`.markdownlint-cli2.jsonc`](../.markdownlint-cli2.jsonc) à la racine du dépôt, qui n'active que
les règles liées à l'accessibilité. Ce qu'un outil ne peut pas juger (clarté des
intitulés, fidélité de la description des schémas) a été relu à la main.
