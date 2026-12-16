# Documentation de l'API REST

Ce document complète la spécification OpenAPI générée par FastAPI (critères C5-CR1, C5-CR2,
C5-CR3). La référence complète des routes, des paramètres et des schémas de réponse est dans
[`openapi.json`](openapi.json).

## Sommaire

1. [Où lire la documentation](#1-où-lire-la-documentation)
2. [Points de terminaison](#2-points-de-terminaison)
3. [Règles d'authentification et d'autorisation](#3-règles-dauthentification-et-dautorisation)
4. [Autres codes de réponse](#4-autres-codes-de-réponse)
5. [Sécurité](#5-sécurité)
6. [Couverture des besoins en données](#6-couverture-des-besoins-en-données)
7. [Accessibilité de ce document](#7-accessibilité-de-ce-document)

## 1. Où lire la documentation

| Support | Accès | Quand |
|---|---|---|
| Swagger UI | `http://localhost:8000/docs` | en développement (`ENVIRONMENT=local`), désactivé ailleurs : il expose la carte complète de l'API |
| Fichier OpenAPI 3.1 | [`docs/openapi.json`](openapi.json) | toujours, versionné dans Git, lisible dans [Swagger Editor](https://editor.swagger.io) |

URL de base selon l'environnement :

| Environnement | URL de base | Remarque |
|---|---|---|
| Développement | `http://localhost:8000` | routes appelées telles quelles (`/search/aliments`, `/ai/chat`…) |
| Production | `https://DOMAINE/api` | Traefik retire le préfixe `/api` avant de transmettre : `https://DOMAINE/api/search/aliments` arrive à l'API comme `/search/aliments`. Voir [`deploiement.md`](deploiement.md) |

Le fichier se régénère après chaque changement de route ou de schéma :

```bash
# Depuis backend/, sans base ni service démarré
uv run python ../scripts/export_openapi.py
```

## 2. Points de terminaison

| Méthode | Route | Accès | Rôle | Données servies |
|---|---|---|---|---|
| GET | `/health` | public | Sonde de vivacité | |
| GET | `/health/detail` | public en développement, **non routé en production** | État de chaque dépendance | |
| POST | `/auth/register` | public | Créer un compte, renvoie un jeton. Corps : `email`, `password` (8 caractères min.), `consentement: true` obligatoire | table `utilisateur` |
| POST | `/auth/login` | public | Se connecter, renvoie un jeton | |
| GET | `/auth/me` | JWT | Utilisatrice du jeton, relue en base (avec `acces_ia`) | table `utilisateur` |
| GET | `/search/aliments?q=` | public | Recherche tolérante aux fautes | CIQUAL (table `aliment`) |
| GET | `/search/categories` | public | Liste des catégories | table `categorie` |
| GET | `/score/aliment/{id}` | public | Score, badges et alternatives | CIQUAL + référentiel de score |
| GET | `/score/code-barre/{code}` | public | Score d'un produit scanné | API Open Food Facts, à la demande |
| POST | `/ai/chat` | JWT + accès IA validé | Chatbot RAG | corpus RAG (ChromaDB) + Mistral |
| POST | `/ai/vision` | JWT + accès IA validé | Reconnaissance photo, puis score de l'aliment reconnu | VLM Qwen3.5-0.8B (llama-server, local) + CIQUAL + référentiel de score |

| GET | `/admin/utilisateurs` | JWT, rôle admin | Liste des comptes (id, email, rôle, date d'inscription, accès IA) | table `utilisateur` |
| PATCH | `/admin/utilisateurs/{id}/acces-ia` | JWT, rôle admin | Ouvrir ou fermer l'accès IA d'un compte. Corps : `{ "acces_ia": true }` | table `utilisateur` |

## 3. Règles d'authentification et d'autorisation

**Périmètre.** Les données aliments sont des données ouvertes (CIQUAL, Open Food Facts) : leur
consultation est publique, sans compte. Seules les features IA et les données de l'utilisatrice
(`/auth/me`) demandent une authentification.

**Obtenir un jeton.** `POST /auth/login` (ou `/auth/register`) renvoie :

```json
{ "access_token": "eyJhbGciOi...", "token_type": "bearer", "user": { "id": 1, "email": "lea@example.com", "role": "user", "acces_ia": false } }
```

**Utiliser le jeton.** Chaque appel à une route protégée porte l'en-tête :

```
Authorization: Bearer eyJhbGciOi...
```

| Règle | Valeur | Configuration |
|---|---|---|
| Format du jeton | JWT signé HS256, contient `sub` (id), `email`, `role`, `exp` | `JWT_ALGORITHM` |
| Durée de validité | 60 minutes, pas de renouvellement automatique : l'utilisatrice se reconnecte | `ACCESS_TOKEN_EXPIRE_MINUTES` |
| Clé de signature | secrète, jamais dans le code | `JWT_SECRET_KEY` (`.env`) |
| Mots de passe | hachés avec bcrypt, 8 caractères minimum | `BCRYPT_ROUNDS` |
| Accès IA | `/ai/*` exige `acces_ia = true`, relu en base à chaque appel : une validation ou une révocation agit au prochain appel, sans attendre l'expiration du jeton. Faux à l'inscription | colonne `utilisateur.acces_ia` |
| Rôles | `user` à l'inscription ; `/admin/*` réservé au rôle `admin`, lu dans le jeton | table `role` |
| Gestion sans interface | `python -m app.cli lister`, `ouvrir-ia EMAIL`, `fermer-ia EMAIL`, `promouvoir-admin EMAIL` (ouvre aussi l'accès IA), lancé dans le conteneur `api` | `backend/app/cli.py` |

**Réponses en cas de refus.**

| Code | Cas | Message |
|---|---|---|
| 401 | jeton absent | « Authentification requise. » |
| 401 | jeton expiré | « Session expirée, reconnectez-vous. » |
| 401 | jeton invalide ou mal signé | « Jeton d'authentification invalide. » |
| 401 | mauvais identifiants au login | « Email ou mot de passe incorrect. » (même message que l'email existe ou non) |
| 401 | compte supprimé alors que le jeton est encore valide | « Compte introuvable, reconnectez-vous. » |
| 403 | accès IA pas encore validé, ou révoqué | « Votre accès au chatbot et à la reconnaissance photo est en attente de validation par l'administratrice du site. » |
| 403 | route `/admin` appelée sans le rôle admin | « Droits insuffisants pour accéder à cette ressource. » |

## 4. Autres codes de réponse

| Code | Signification |
|---|---|
| 404 | Aliment ou produit introuvable |
| 409 | Email déjà utilisé à l'inscription |
| 413 / 415 | Photo trop lourde (5 Mo maximum) ou format non supporté |
| 422 | Entrée refusée par la validation (terme de recherche trop court, code-barre qui n'est pas fait de 8 à 14 chiffres, email mal formé, photo illisible...) |
| 503 | Service externe indisponible (Open Food Facts, Mistral, ChromaDB, VLM), ou VLM occupé par d'autres photos (avec l'en-tête `Retry-After`) |

Les erreurs ont toujours la forme `{ "detail": "message" }`, ce que lit le frontend
(`frontend/src/services/api.js`).

## 5. Sécurité

Mesures prises face au Top 10 OWASP API : voir [`securite_owasp.md`](securite_owasp.md).
Accès direct à la base, hors API : voir [`acces_base.md`](acces_base.md).
## 6. Couverture des besoins en données

Correspondance entre les données que le projet doit mettre à disposition (spécifications :
[`specs_extraction.md`](specs_extraction.md) § 3 et 4, user stories) et les routes qui les servent
(critère C5-CR5). Le frontend consomme chacune de ces routes : voir
[`integration_frontend.md`](integration_frontend.md).

| Besoin (spécification) | Source | Route | Données renvoyées | Preuve |
|---|---|---|---|---|
| Trouver un aliment par son nom, même mal orthographié | CIQUAL 2020, en base (3 184 aliments importés) | `GET /search/aliments?q=` | id, nom, catégorie | capture Swagger « pome » |
| Parcourir les catégories | CIQUAL, en base | `GET /search/categories` | id, nom, image | capture Swagger |
| Score d'un aliment, badges fer / magnésium, alternatives de la même catégorie | CIQUAL + référentiel de score | `GET /score/aliment/{id}` | `AlimentDetail` : score, badges, alternatives, disclaimer, citation | capture Swagger + page `/aliment/:id` |
| Score d'un produit emballé à partir de son code-barre | API Open Food Facts, à la demande, sans stockage | `GET /score/code-barre/{code}` | `AlimentDetail` : nom, image (vignette de face, avec repli), score calculé depuis les nutriments | capture de la route avec un vrai code + page `/produit/:code` |
| Réponses documentaires sourcées sur l'endométriose et l'alimentation | Corpus RAG, index ChromaDB | `POST /ai/chat` (JWT) | réponse, sources (titre, URL), disclaimer | page `/chatbot` |
| Score d'un aliment brut identifié sur une photo | VLM Qwen3.5-0.8B + CIQUAL | `POST /ai/vision` (JWT) | label reconnu, `AlimentDetail` | page `/aliment-frais` |
| Compte de l'utilisatrice | table `utilisateur` | `POST /auth/register`, `POST /auth/login`, `GET /auth/me` | jeton, id, email, rôle | `test_endpoints.py`, page `/connexion` |

**Limites connues.** Beaucoup de produits Open Food Facts ont des micronutriments non renseignés :
leur score est alors « indisponible », ce qui est le comportement prévu (`specs_extraction.md` § 4.2).
La recherche par nom utilise `similarity()`, qui n'exploite pas l'index trigramme : la lenteur
qui en découle est traitée comme incident technique (lot C21), volontairement pas corrigée ici.

## 7. Accessibilité de ce document

Ce document suit les recommandations de l'association Valentin Haüy et du guide AcceDe
d'Atalan pour les documents numériques :

- titres hiérarchisés sans saut de niveau, un seul titre de niveau 1, et sommaire avec
  un lien vers chaque partie ;
- tableaux simples : une ligne d'en-tête, aucune cellule fusionnée, le même nombre de
  colonnes à chaque ligne ;
- pas de schéma dessiné en caractères : les enchaînements sont décrits en texte ;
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
