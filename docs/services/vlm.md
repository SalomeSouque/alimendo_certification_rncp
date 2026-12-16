# Service VLM (Qwen3.5-0.8B sur llama-server) : installation, accès, monitorage et tests

Ce document décrit le VLM de reconnaissance photo tel qu'il est installé et paramétré dans
Alimendo. Il sert de preuve pour la compétence C8 (critères CR1 à CR5), au même titre que
[la documentation du service Mistral](mistral.md).

Public visé : toute personne qui doit installer, tester ou maintenir la reconnaissance
d'aliment par photo.

Le choix de ce modèle et de ce moteur, et les mesures qui le justifient, sont dans
[l'ADR 0002](../adr/0002-vlm-llama-server-qwen35.md). Il remplace Qwen3-VL 4B servi par Ollama
(partie 10).

## Sommaire

1. [Rôle du service](#1-rôle-du-service)
2. [Gestion des accès](#2-gestion-des-accès)
3. [Installation](#3-installation)
4. [Configuration](#4-configuration)
5. [Interconnexions avec les autres composants](#5-interconnexions-avec-les-autres-composants)
6. [Données impliquées](#6-données-impliquées)
7. [Monitorage](#7-monitorage)
8. [Procédure de test](#8-procédure-de-test)
9. [Limites connues](#9-limites-connues)
10. [Historique : Qwen3-VL 4B sur Ollama](#10-historique--qwen3-vl-4b-sur-ollama)
11. [Accessibilité de ce document](#11-accessibilité-de-ce-document)

## 1. Rôle du service

llama-server (llama.cpp) sert le modèle de vision Qwen3.5-0.8B en local, sur le CPU. Le
backend lui envoie la photo d'un aliment et reçoit, au format JSON, ce que le modèle voit
(`aliment` ou `aucun_aliment`), le nom de l'aliment et une confiance. Ce nom est ensuite
rapproché d'un aliment de la table CIQUAL.

| Élément | Valeur |
|---|---|
| Moteur d'inférence | llama-server de llama.cpp, version `1.1.1-dev` (build 13151, commit `f7c9e791e`), image `ghcr.io/ggml-org/llama.cpp@sha256:a43fd2e2f8bb0caf7cf5ba80cbd017e4ba350ee72cfa91dcde8777b6950b444b` |
| Modèle | Qwen3.5-0.8B (licence Apache 2.0), quantifié en Q8_0 : `Qwen3.5-0.8B-Q8_0.gguf` (775 Mo) et sa partie vision `mmproj-BF16.gguf` (198 Mo) |
| Origine des fichiers | Dépôt Hugging Face `unsloth/Qwen3.5-0.8B-GGUF`, révision `6ab461498e2023f6e3c1baea90a8f0fe38ab64d0` |
| Hébergement | Local, service `vlm` des deux fichiers compose (profil `ai`) |
| Point d'accès | `POST http://vlm:8080/v1/chat/completions` (API compatible OpenAI, réseau Docker) |
| Code qui appelle le service | `backend/app/services/vision_service.py` |
| Choix du service | Benchmark du rapport E2 (C7), puis mesures sur le serveur : ADR 0002 |

**Pourquoi tout est épinglé.** Le tag `server` de l'image llama.cpp change tous les jours, et
un dépôt Hugging Face peut être mis à jour. L'image est désignée par son empreinte et les
fichiers du modèle par leur révision : ce sont exactement ceux mesurés sur le serveur le
10/12/2026. Avec un petit modèle, un changement de version peut changer les réponses.

## 2. Gestion des accès

| Accès | Qui | Comment |
|---|---|---|
| API de llama-server (port 8080) | Le backend FastAPI, par le réseau Docker | `VLM_BASE_URL=http://vlm:8080` |
| API depuis la machine hôte, en développement | La développeuse, pour les tests (curl, `scripts/vlm_curl_test.sh`) | Port publié sur `127.0.0.1` seulement (`VLM_PORT`) |
| API en production | Personne en dehors de l'API | Aucun port publié, réseau Docker privé |
| Reconnaissance photo (route `/ai/vision`) | Utilisatrices connectées dont l'accès IA est validé | Jeton JWT, voir `docs/securite_owasp.md` |

llama-server tourne ici sans authentification. Il ne doit donc jamais être exposé sur le
réseau : en production, il n'est que sur le réseau privé, invisible de Traefik. Le frontend
ne l'appelle jamais directement.

Aucune clé ni aucun compte n'est nécessaire : les fichiers du modèle sont publics.

## 3. Installation

### Prérequis

| Élément | Exigence | Serveur de production |
|---|---|---|
| Système | Linux avec Docker Engine et Docker Compose | Linux, Docker |
| Processeur | x86-64. Aucune instruction récente n'est exigée | Xeon X5570 (SSE4.2, sans AVX ni F16C) : fonctionne, mesuré le 10/12/2026 |
| Cœurs | 8 cœurs réservés au service (`VLM_CPUSET`) | 8 sur 16 |
| Mémoire | 6 Go pour le conteneur, sans swap | 15 Gio au total |
| Disque | 1 Go pour les fichiers du modèle, plus l'image | — |
| GPU | Aucun | Aucun |

### Étape 1 : poser les fichiers du modèle

Les deux fichiers sont téléchargés une fois, à la main, dans le dossier `VLM_MODELES_DIR`
(défaut : `modeles/vlm/` à la racine du dépôt, ignoré par Git). Depuis la racine du dépôt :

```bash
mkdir -p modeles/vlm
REV=6ab461498e2023f6e3c1baea90a8f0fe38ab64d0
curl -L -o modeles/vlm/Qwen3.5-0.8B-Q8_0.gguf https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/resolve/$REV/Qwen3.5-0.8B-Q8_0.gguf
curl -L -o modeles/vlm/mmproj-BF16.gguf      https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/resolve/$REV/mmproj-BF16.gguf
ls -lh modeles/vlm                            # 775 Mo et 198 Mo
```

Les noms doivent rester exactement ceux-ci : le compose les cite. La partie vision en BF16
tourne aussi sur un processeur sans instruction BF16 : c'est la configuration mesurée.

### Étape 2 : démarrer le service

```bash
docker compose --profile ai up -d vlm          # en production : docker compose -f docker-compose.prod.yml --profile ai up -d vlm
docker compose logs -f vlm                     # attendre « server is listening », puis Ctrl+C
docker compose ps vlm                          # STATUS : (healthy)
```

En développement, le service répond aussi depuis l'hôte : `curl -s http://localhost:8080/health`
renvoie `{"status":"ok"}`. Tant que le modèle se charge, `/health` répond 503.

### Problèmes rencontrés et résolutions

| Symptôme | Cause | Résolution |
|---|---|---|
| Photo en plusieurs minutes, ou lecture du prompt à 3 tokens/s (mesuré le 10/12/2026) | Plafond `--cpus` avec plus de threads que de cœurs autorisés : Docker suspend les threads par à-coups | Réserver des cœurs (`cpuset`) et aligner les threads (`-t`) sur leur nombre (`VLM_CPUSET`, `VLM_THREADS`) |
| Environ 1 300 tokens par image quelle que soit la taille de la photo, 8 min par photo (Ollama) | Ollama impose un minimum de tokens par image aux modèles Qwen-VL, sans réglage possible | llama-server, avec `--image-min-tokens 64 --image-max-tokens 256` (ADR 0002) |
| Une requête de test répond en 2 s au lieu de 16 s | Cache de llama-server : une requête déjà vue n'est pas recalculée | Mesurer avec des photos jamais envoyées, ou redémarrer le service |
| `Found orphan containers (alimendo-ollama-1)` au lancement (11/12/2026) | Conteneur de l'ancien service `ollama`, retiré du compose | `docker compose … up -d --remove-orphans` (déjà fait par `deploy/deploy.sh`) |
| `vlm` s'arrête ou redémarre en boucle, ses logs signalent un fichier `.gguf` introuvable | Fichiers absents de `VLM_MODELES_DIR`, ou mal nommés | Étape 1 |

## 4. Configuration

### Service Docker (`docker-compose.yml`, `docker-compose.prod.yml`)

Les deux fichiers déclarent le même service, avec les mêmes réglages.

| Paramètre | Valeur | Rôle |
|---|---|---|
| `image` | `ghcr.io/ggml-org/llama.cpp@sha256:a43fd2e2…b444b` | Version épinglée (partie 1) |
| `profiles` | `ai` | Le service ne démarre qu'à la demande : la CI n'en a pas besoin |
| `volumes` | `VLM_MODELES_DIR` monté en lecture seule sur `/modeles` | Fichiers du modèle posés à la main (partie 3) |
| `cpuset` | `VLM_CPUSET` (défaut `0-7`) | 8 cœurs réservés, les 8 autres restent au reste de la stack |
| `-t` | `VLM_THREADS` (défaut `8`) | Autant de threads que de cœurs réservés |
| `mem_limit`, `memswap_limit` | `VLM_MEMOIRE` (défaut `6g`) | Mémoire bornée, sans swap |
| `-c 4096` | Contexte de 4 096 tokens | Une photo et le prompt en coûtent environ 340 à 400 |
| `--jinja` | Modèle de conversation du fichier GGUF | Nécessaire pour `chat_template_kwargs` (réflexion coupée) |
| `--parallel 1` | Une requête à la fois | La suivante attend son tour au lieu de partager les 8 cœurs |
| `--image-min-tokens 64 --image-max-tokens 256` | Tokens par image | Le réglage qui ramène une photo de 8 min à environ 16 s |
| `healthcheck` | `curl -f http://localhost:8080/health` | Sain une fois le modèle chargé |

### Backend (`.env`)

| Variable | Valeur par défaut | Rôle | Justification |
|---|---|---|---|
| `VLM_BASE_URL` | `http://vlm:8080` | Adresse du service. En local, hors Docker : `http://localhost:8080` | — |
| `VLM_TIMEOUT_SECONDS` | `50` | Délai maximal d'attente d'une réponse | 15,6 à 17,1 s par photo sur le serveur, et une photo peut attendre la précédente. Le front attend 57 s |
| `VLM_IMAGE_MAX_PX` | `512` | Plus grand côté de l'image envoyée, après réduction par le backend | Taille mesurée sur le serveur. Au-delà, plus de calcul sans gain |
| `VLM_CONFIDENCE_THRESHOLD` | `0.5` | En dessous, l'aliment est considéré comme non identifié | Garde-fou seulement : la confiance déclarée est peu informative (partie 9) |
| `VLM_REQUETES_MAX` | `2` | Photos analysées en même temps (une en calcul, une en attente) | Au-delà, l'API répond tout de suite « service photo très sollicité » (503) au lieu de laisser la photo attendre jusqu'au délai |

Ces valeurs sont lues et validées par `get_vlm_settings()` (`backend/app/core/config.py`). Une
valeur absurde (délai, taille d'image ou nombre de requêtes nul ou négatif, seuil hors de
[0, 1]) bloque le démarrage avec un message explicite. Tests : `backend/tests/test_config_vlm.py`.

Le modèle, les threads et le contexte ne sont pas lus par l'API : avec llama-server, ils se
fixent au lancement du serveur.

### Prompt et format de sortie

Le prompt et le schéma sont dans `backend/app/services/vision_service.py`
(`PROMPT_SYSTEME`, `PROMPT_UTILISATEUR`, `SCHEMA_REPONSE`). Le prompt utilisateur et le schéma
sont la version 7, validée sur le jeu de contrôle. Ils sont aussi dans
`scripts/vlm_prompts/v7_final.txt` et `v7_final_schema.json`, que l'outil de test utilise par
défaut. Un test du backend vérifie que les deux restent identiques.

> Un petit modèle est sensible au moindre détail : corriger 4 fautes d'orthographe a changé une
> réponse. Toute modification du prompt, même de ponctuation, se rejoue sur le jeu de contrôle
> (partie 8).

La sortie est contrainte par un schéma JSON (`response_format`) : le modèle ne peut produire que
des objets qui le respectent.

```json
{
  "contenu": "aliment | aucun_aliment",
  "label": "nom de l'aliment en français, ou \"\" si aucun aliment",
  "confiance": 0.9
}
```

L'ordre des propriétés compte : le modèle dit d'abord s'il voit un aliment (`contenu`), puis le
nomme (`label`). Sur une assiette ou un assortiment, nommer l'aliment principal visible est la
réponse attendue (ADR 0002).

| Option de la requête | Valeur | Pourquoi |
|---|---|---|
| Ordre du message utilisateur | Texte, puis image  | L'ordre validé sur le jeu de contrôle |
| `temperature` | `0` | Réponse la plus probable, identique d'un appel à l'autre |
| `max_tokens` | `200` | La réponse tient en une trentaine de tokens |
| `chat_template_kwargs` | `{"enable_thinking": false}` | Qwen3.5 « réfléchit » par défaut avant de répondre : des centaines de tokens en plus |

La sortie est revérifiée par le backend (`analyser_reponse`) : valeur de `contenu` connue,
`label` texte, `confiance` nombre entre 0 et 1. Une sortie inexploitable donne le statut
`echec`, jamais une erreur 500.

## 5. Interconnexions avec les autres composants

```
Frontend ──(photo, JWT)──▶ POST /ai/vision ──▶ vision_service
                                                 │ 1. Pillow : vérifie, redresse, réduit à 512 px, retire les EXIF
                                                 │ 2. place réservée (2 photos au plus), sinon 503 « très sollicité »
                                                 │ 3. llama-server : POST /v1/chat/completions (prompt v7 + schéma)
                                                 │ 4. si aliment : aliment_repository.rechercher_par_nom (pg_trgm)
                                                 │    puis choisir_aliment (écarte « Pomme de terre » pour « pomme »)
                                                 │ 5. score_service + alternative_service
                                                 │ 6. log_vlm_repository (PostgreSQL)
Frontend ◀──(statut, score, disclaimer)──────────┘
```

Description du schéma : le frontend envoie la photo, avec le jeton JWT, à `POST /ai/vision`,
qui la confie à `vision_service`. Le service vérifie l'image avec Pillow, la redresse, la
réduit à 512 px et retire les métadonnées EXIF. Il réserve ensuite une place (deux photos
au plus en même temps, sinon réponse 503) et interroge llama-server. Si un aliment est
reconnu, il le cherche dans la base CIQUAL en écartant les rapprochements trompeurs, puis
calcule le score et les alternatives. Il journalise l'appel dans PostgreSQL et renvoie au
frontend le statut, le score et l'avertissement.

| Issue | Code HTTP | Contenu de la réponse |
|---|---|---|
| Aliment reconnu et présent dans CIQUAL | 200 | `statut: reconnu`, `resultat` = même charge utile que `GET /score/aliment/{id}` (score, badges, alternatives, disclaimer, mention projet étudiant) |
| Aliment reconnu, absent de CIQUAL | 200 | `statut: non_rapproche`, message vers la recherche par nom |
| Aucun aliment, confiance trop basse, sortie inexploitable | 200 | `statut: echec`, `contenu`, message vers la recherche par nom |
| Fichier qui n'est pas une image lisible | 422 | Message d'erreur, rien n'est envoyé au VLM |
| Deux photos déjà en cours d'analyse | 503, en-tête `Retry-After: 30` | « Le service photo est très sollicité en ce moment : votre photo n'a pas été analysée. Réessayez dans une minute, ou utilisez la recherche par nom. » |
| VLM injoignable, trop lent ou en erreur | 503 | « Le service de reconnaissance photo est temporairement indisponible, essayez la recherche textuelle. » |

Les contrôles 415 (type de fichier) et 413 (plus de 5 Mo) sont faits par la route, avant le
service. La limite de débit par compte (429) passe avant aussi.

## 6. Données impliquées

| Donnée | Où elle va | Conservée ? |
|---|---|---|
| Photo envoyée | Mémoire du backend, puis llama-server (local, même machine) | **Non.** Elle n'est écrite ni sur disque, ni en base, ni dans les logs |
| Métadonnées EXIF (dont position GPS) | Supprimées par le réencodage JPEG, avant l'envoi au VLM | Non : elles ne sortent jamais du backend |
| `contenu`, `label`, `confiance` | Réponse API + log applicatif (`contenu` seulement) | Libellé et confiance dans `log_vlm` |
| Statut et aliment rapproché | Table `log_vlm` | Oui, sans lien avec l'utilisatrice (aucun identifiant de compte) |

Aucune donnée ne quitte la machine : le modèle tourne en local, contrairement à une API de
vision hébergée. Le changement de moteur ne change rien au traitement inscrit au registre.

## 7. Monitorage

| Source | Contenu | Commande |
|---|---|---|
| Log applicatif, une ligne par appel | `appel vlm : statut=200 modele=… latence_ms=… tokens_entree=… tokens_sortie=… contenu=… json_valide=…` ; en cas de panne : `appel vlm en échec : statut=…` ou `erreur_reseau=…` ; refus : `photo refusée : vlm occupé` | `docker compose logs api \| grep -E "appel vlm\|vlm occupé"` |
| Table `log_vlm`, une ligne par inférence | Statut (`reconnu`, `non_rapproche`, `echec`), libellé, confiance, aliment, horodatage | `SELECT statut, count(*) FROM log_vlm GROUP BY statut;` |
| Métriques Prometheus | `alimendo_vlm_analyses_total`, `alimendo_vlm_duree_secondes`, `alimendo_vlm_confiance`, `alimendo_dependance_disponible{dependance="vlm"}` | Dashboard « Alimendo · Modèles » ([`docs/monitoring.md`](../monitoring.md), partie 4) |
| Logs de llama-server | Chargement du modèle, temps de lecture et de génération de chaque requête | `docker compose logs vlm` |
| Processeur et mémoire du conteneur | 8 cœurs à 100 % pendant une analyse, environ 15 s | `docker stats` |

La table `log_vlm` permet de suivre le taux de reconnaissance et sa dérive dans le temps. C'est
l'entrée du monitorage du modèle (compétence C11).

## 8. Procédure de test

### Tests automatisés, sans réseau ni modèle

```bash
cd backend
uv run pytest tests/test_vision_service.py tests/test_config_vlm.py -v
```

llama-server est remplacé par `httpx.MockTransport`, la base par des doublures.

| Famille de cas | Ce qui est vérifié |
|---|---|
| Préparation de l'image | Réduction, proportions conservées, pas d'agrandissement, EXIF et GPS supprimés, orientation appliquée, fichiers illisibles refusés |
| Prompt et schéma | Identiques aux fichiers validés de `scripts/vlm_prompts/` (ordre envoi différent)|
| Requête envoyée | URL, texte avant l'image, schéma (ordre `contenu` → `label`), `temperature: 0`, `max_tokens`, réflexion coupée, image réduite à 512 px en JPEG |
| Reconnu | Score et disclaimer renvoyés, ligne `log_vlm` complète |
| Non reconnu | `aucun_aliment`, confiance sous le seuil, label vide, absent de CIQUAL, 8 sorties de modèle inexploitables (dont les anciens noms `confidence` et `aliment_unique`), corps sans `choices` |
| Image invalide | Exception levée, VLM jamais appelé, rien journalisé |
| Service indisponible | Connexion refusée, timeout, HTTP 400 / 500 / 503 : exception levée et échec journalisé |
| Service occupé | Troisième photo simultanée refusée sans appel ni journal, place libérée après un succès et après une panne |
| Rapprochement CIQUAL | « pomme » ne donne pas « Pomme de terre », accents ignorés, ordre de la recherche conservé |
| Monitorage | Ligne `appel vlm` présente, image absente des logs, panne de journalisation sans effet sur la réponse |

Les tests de la route (`tests/test_ai_endpoints.py`) vérifient les codes 200, 422 et 503
(indisponible, et occupé avec `Retry-After`) de `POST /ai/vision`.

### Test sur le vrai modèle : jeu de photos de contrôle

Outil : `scripts/vlm_curl_test.sh`. Par défaut, il envoie la même requête que le backend.
Photos personnelles, sans personne visible, réduites à 512 px comme le fait le backend :

```bash
uv run --project backend python scripts/vlm_reduire_photos.py --taille 512 --sortie /tmp/photos_512 photos/*.jpg
scripts/vlm_curl_test.sh /tmp/photos_512/*.jpg
```

Sur le serveur, le service n'a pas de port publié : la mesure du 10/12/2026 a été faite dans un
conteneur d'essai joignable par un tunnel SSH. Pour une nouvelle mesure, redémarrer le service
avant, pour vider son cache.

**Résultats sur le serveur, prompt v7, 10/12/2026** (cache vidé, 8 cœurs réservés) :

| Photo | Réponse | Durée | Tokens d'entrée | Verdict |
|---|---|---|---|---|
| 01 tomates cerises | aliment · tomate | 17,1 s | 393 | ✅ |
| 02 banane | aliment · banane | 15,9 s | 341 | ✅ |
| 03 brocoli | aliment · broccoli | 15,6 s | 341 | ✅ orthographe anglaise, rattrapée par la recherche approximative |
| 04 pomme tenue en main | aliment · pomme | 16,5 s | 357 | ✅ |
| 05 assortiment de légumes | aliment · carotte | 16,6 s | 357 | ✅ un aliment présent |
| 06 assiette repas | aliment · brocoli | 16,4 s | 357 | ✅ un aliment présent |
| 07 souris d'ordinateur | aucun_aliment | 16,4 s | 357 | ✅ |
| 08 pommes, photo très floue | aucun_aliment | 16,5 s | 357 | ✅ rien d'identifiable |

**8 photos conformes sur 8**, JSON valide à chaque appel, confiance de 0,9 partout.

**Interprétation.** Ces 8 photos forment un **jeu de contrôle** : elles valident le
paramétrage, elles ne mesurent pas une précision. Le chemin qui a mené à ce réglage (modèles et
prompts écartés) est dans l'ADR 0002.

## 9. Limites connues

- **Une photo à la fois, environ 16 s.** Le serveur n'a qu'un CPU de 2009. Au-delà de deux
  photos simultanées, l'API répond « service photo très sollicité ». Ce refus compte dans le
  quota du compte (5 photos par minute).
- **Confiance peu informative.** Le modèle déclare 0,9 sur toutes les photos. La décision
  repose sur `contenu`, et le seuil de confiance n'est qu'un garde-fou.
- **Aliment principal seulement.** Sur une assiette ou un assortiment, le modèle nomme un
  aliment présent. La reconnaissance de plusieurs aliments est une prochaine étape (« recettes
  via photo du frigo »).
- **Prudence du modèle.** Il préfère « aucun aliment » à une invention : une photo floue ou
  sombre aboutit à « non reconnu », pas à un mauvais score.
- **Orthographe variable.** Le modèle a écrit « broccoli » sur une photo et « brocoli » sur une
  autre. La recherche approximative (`pg_trgm`) retrouve « Brocoli » dans les deux cas.
- **Sensibilité au prompt.** Toute modification se rejoue sur le jeu de contrôle.
- **Jeu de contrôle réduit.** 8 photos personnelles. Une évaluation sérieuse demanderait un jeu
  étiqueté de plusieurs centaines de photos.
- **Rapprochement CIQUAL heuristique.** Le libellé du modèle est rapproché par recherche floue,
  puis on privilégie le nom exact et les aliments crus. Une variété précise (« tomate cerise »)
  est ramenée à l'aliment générique.
- **Format HEIC.** Les photos d'iPhone en HEIC sont refusées (415). En général, les navigateurs
  mobiles les convertissent en JPEG à l'envoi.

## 10. Historique : Qwen3-VL 4B sur Ollama

Du 03/11 au 10/12/2026, le VLM était **Qwen3-VL 4B (`qwen3-vl:4b-instruct-q4_K_M`) servi par
Ollama 0.40.12**, sur le GPU du poste de développement (RTX 3060, 6 Go). Avec un prompt à quatre
catégories (`aliment_unique`, `plusieurs_aliments`, `plat_prepare`, `aucun_aliment`) et des
photos réduites à 1024 px, il reconnaissait les 8 photos du jeu de contrôle en 0,5 à 0,6 s.

Le serveur de production n'a pas de GPU. Sur son CPU, Qwen3-VL 2B prenait environ 8 minutes par
photo : d'où le changement de modèle et de moteur du 10/12/2026 (ADR 0002). Le paramétrage
détaillé de cette version (installation du NVIDIA Container Toolkit, choix du tag, mesures) reste
consultable dans l'historique Git, fichier `docs/services/ollama.md`.

## 11. Accessibilité de ce document

Ce document suit les recommandations de l'association Valentin Haüy et du guide AcceDe
d'Atalan pour les documents numériques :

- titres hiérarchisés sans saut de niveau, un seul titre de niveau 1, et sommaire avec
  un lien vers chaque partie ;
- tableaux simples : une ligne d'en-tête, aucune cellule fusionnée, le même nombre de
  colonnes à chaque ligne ;
- le schéma du § 5 est dessiné en caractères, que les lecteurs d'écran restituent mal :
  il est suivi d'une description en texte qui suffit à le comprendre seule ;
- aucune image : pas de texte alternatif à fournir ;
- liens dont l'intitulé dit où ils mènent (nom du fichier ou de la partie visée) ;
- aucune information transmise par la couleur seule : l'état d'un contrôle ou d'une
  étape est toujours écrit en toutes lettres ;
- format Markdown : texte structuré que les lecteurs d'écran restituent, affiché en HTML
  par GitHub et convertible en PDF balisé ou en document Word.

**Vérification.** La structure (niveaux de titres, liens du sommaire, intitulés de lien,
textes alternatifs, régularité des tableaux) est contrôlée par `npx markdownlint-cli2`,
configuré dans [`.markdownlint-cli2.jsonc`](../../.markdownlint-cli2.jsonc) à la racine du dépôt, qui n'active que
les règles liées à l'accessibilité. Ce qu'un outil ne peut pas juger (clarté des
intitulés, fidélité de la description des schémas) a été relu à la main.
