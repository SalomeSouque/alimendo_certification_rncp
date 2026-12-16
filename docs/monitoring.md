# Monitorage d'Alimendo

> **État du document (01/12/2026)** : toutes les parties sont rédigées. Les commandes des
> parties 8 et 9 restent à confirmer au premier lancement de la stack en local (lot 22),
> puis sur le serveur. Les captures seront ajoutées à ce moment-là.

Ce document décrit le monitorage d'Alimendo : ce qui est mesuré, les seuils d'alerte, le
choix de l'outillage, son installation et son utilisation. Il s'adresse aux personnes qui
exploitent l'application.

## Sommaire

1. [Périmètre : deux monitorages, un seul outillage](#1-périmètre--deux-monitorages-un-seul-outillage)
2. [Architecture](#2-architecture)
3. [Métriques de l'application (C20)](#3-métriques-de-lapplication-c20)
4. [Métriques des modèles (C11)](#4-métriques-des-modèles-c11)
5. [Alertes et canal de notification](#5-alertes-et-canal-de-notification)
6. [Choix de l'outillage](#6-choix-de-loutillage)
7. [Accessibilité de l'outil de restitution](#7-accessibilité-de-loutil-de-restitution)
8. [Installation et configuration](#8-installation-et-configuration)
9. [Utilisation](#9-utilisation)
10. [Données personnelles](#10-données-personnelles)
11. [Limites connues](#11-limites-connues)
12. [Accessibilité de ce document](#12-accessibilité-de-ce-document)

## 1. Périmètre : deux monitorages, un seul outillage

Alimendo distingue deux questions.

| | Monitorage de l'application (C20) | Monitorage des modèles (C11) |
|---|---|---|
| Question posée | L'application répond-elle, assez vite et sans erreur ? | Les modèles se comportent-ils comme lors de leur évaluation ? |
| Exemples | Disponibilité, temps de réponse, taux d'erreurs, état des dépendances, coût | Répartition des intentions, confiance du classifieur, replis du RAG, résultats du VLM |
| Dashboard Grafana | « Alimendo · Application » | « Alimendo · Modèles » |

Les deux reposent sur le même outillage (Prometheus et Grafana, voir la partie 6). Cette
mise en commun est une décision documentée dans
[`docs/adr/0001-monitorage-modeles-prometheus-grafana.md`](adr/0001-monitorage-modeles-prometheus-grafana.md).

## 2. Architecture

```
API FastAPI ──(/metrics)──> Prometheus ──> Grafana ──> dashboards
                                              └──────> alertes ──> Discord
```

- L'API expose ses métriques au format Prometheus sur `/metrics`. Cette route n'est pas
  publiée par le proxy.
- Prometheus collecte `/metrics` à intervalle régulier et conserve l'historique.
- Grafana lit Prometheus, affiche les deux dashboards et évalue les règles d'alerte.
- Grafana et Prometheus n'ont aucune route publique : en production, on y accède par un
  tunnel SSH.

Les dashboards, la source de données et les règles d'alerte sont décrits dans des fichiers
versionnés (provisionnement Grafana), et non créés à la main dans l'interface.

## 3. Métriques de l'application (C20)

### 3.1 Ce qui est mesuré

| Métrique | Nom Prometheus | Source |
|---|---|---|
| Requêtes par route et par statut | `http_requests_total{handler, method, status}` | `prometheus-fastapi-instrumentator` |
| Temps de réponse par route | `http_request_duration_seconds{handler, method}` (histogramme) | `prometheus-fastapi-instrumentator` |
| API joignable | `up{job="api"}` | Prometheus lui-même |
| Durée d'une collecte de `/metrics` | `scrape_duration_seconds{job="api"}` | Prometheus lui-même, mesurée de l'extérieur de l'API |
| État de chaque dépendance | `alimendo_dependance_disponible{dependance}` (1 ou 0) | Mêmes vérifications que `/health/detail` |
| Tokens Mistral consommés | `alimendo_llm_tokens_total{type}` | Défini en partie 4, utilisé ici pour le coût |
| Budget journalier de tokens | `alimendo_llm_budget_tokens_jour` | Variable `MISTRAL_BUDGET_TOKENS_JOUR`, exposée par l'API |

`dependance` prend les valeurs `base_de_donnees`, `index_vectoriel` et `vlm` (`/health` de llama-server). L'API les
vérifie toutes les 30 secondes, en tâche de fond (`app/main.py`).

Les tranches de l'histogramme de temps de réponse doivent contenir les seuils ci-dessous,
sinon le p95 ne peut pas être comparé à ces seuils :
`0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30, 60` secondes.

### 3.2 Seuils d'alerte

Le seuil **critique** reprend le critère de validation de la user story concernée : c'est
le point où la promesse faite à l'utilisatrice n'est plus tenue. Le seuil **warning** est
fixé à la moitié environ, pour prévenir avant.

| Métrique | Warning | Critique | Justification |
|---|---|---|---|
| Latence p95 de la recherche et du score (`/search/aliments`, `/score/aliment/{id_aliment}`, `/score/code-barre/{code}`), sur 5 min | > 2,5 s | > 5 s | US « Analyser un aliment » : résultat en moins de 5 s par nom ou code-barre |
| Latence p95 du chatbot (`/ai/chat`), sur 5 min | > 15 s | > 30 s | US « Poser une question au chatbot » : réponse en moins de 30 s |
| Latence p95 de la photo (`/ai/vision`), sur 5 min | > 30 s | voir la ligne « échecs du VLM » (partie 4) | US « Analyser un aliment » : moins d'une minute. Une photo prend 15 à 18 s sur le serveur. Au-delà du délai d'attente du VLM (50 s), la requête échoue au lieu d'être lente |
| Latence p95 de la sonde `/health`, sur 5 min | > 0,5 s | > 2 s | La sonde ne fait aucun calcul : si elle ralentit, c'est toute l'API qui est ralentie |
| Durée maximale d'une collecte de `/metrics`, sur 2 min (« API figée ») | > 0,5 s pendant 2 min | — | Quelques millisecondes en temps normal. Voit une boucle d'événements figée, que le p95 de `/health` ne voit pas (incident #56, partie 11) |
| Taux de réponses 5xx, toutes routes, sur 5 min | > 5 % | > 10 % | Seuils d'usage pour un service web |
| API joignable | — | `up == 0` pendant 1 min | Plus rien ne fonctionne |
| Dépendance indisponible (base, index, VLM) | — | `== 0` pendant 2 min | Une fonction entière est coupée (recherche, chatbot ou photo) |
| Tokens Mistral consommés sur 24 h | > 50 % du budget journalier | > 80 % du budget journalier | Prévenir avant que le plafond de dépense de la console Mistral ne coupe le chatbot |

**Budget journalier en tokens.** Il se calcule à partir du plafond mensuel de la clé de
production, réglé dans la console Mistral : plafond mensuel ÷ 30 ÷ prix moyen du token. La
valeur va dans la variable `MISTRAL_BUDGET_TOKENS_JOUR` du fichier `.env`, jamais dans le
dépôt. L'API l'expose comme métrique, parce que Grafana ne lit pas les variables
d'environnement dans ses règles d'alerte. Sans valeur, l'alerte de coût reste muette.

**Faible trafic.** Les alertes de taux et de latence ne sont évaluées que s'il y a eu au
moins une requête sur la fenêtre. Sans trafic, Grafana classe la règle « sans données » et
ne notifie pas. Voir la partie 11.

### 3.3 Journalisation

Les métriques disent **quand** et **combien** ; les logs disent **quoi**, pour le
diagnostic. Chaque événement suivi par une métrique laisse aussi une ligne de log, au
format `clé=valeur`, écrite sur la sortie standard et conservée par Docker (rotation :
3 fichiers de 10 Mo).

| Événement | Ligne de log | Métrique associée |
|---|---|---|
| Routage d'une question | `routage intent=… source=… confidence=…` (WARNING pour une détresse) | `alimendo_intent_predictions_total` |
| Appel à Mistral | `appel mistral : statut=… latence_ms=… tokens_entree=… tokens_sortie=…` | `alimendo_llm_*` |
| Appel au VLM | `appel vlm : statut=… modele=… latence_ms=… tokens_entree=… json_valide=…` | `alimendo_vlm_*` |
| Photo refusée, VLM occupé | `photo refusée : vlm occupé, analyses_en_cours=…` (WARNING) | 503 de `/ai/vision` dans `http_requests_total` |
| Repli du RAG | `aucun extrait remonté - bascule sur le repli §7.3` | `alimendo_rag_reponses_total` |
| Requête HTTP | journal d'accès d'uvicorn (adresse IP du client, méthode, chemin, statut) | `http_requests_total` |

Règles appliquées (`app/core/logging_config.py`) : jamais le texte d'une question, une
image, un email ni une clé. Un filtre masque les en-têtes `Authorization` et les clés
d'API si l'une d'elles apparaissait par erreur.

Les logs restent au format texte : sans outil de centralisation (partie 6), un format JSON
n'apporterait rien de plus pour la lecture avec `docker compose logs`.

## 4. Métriques des modèles (C11)

Alimendo utilise trois modèles : le classifieur d'intention (entraîné dans le projet),
Mistral Small (génération des réponses du chatbot) et Qwen3.5-0.8B (reconnaissance d'un
aliment sur photo). Aucune de ces métriques ne contient le texte d'une question, une image ou un
identifiant d'utilisatrice.

### 4.1 Ce qui est mesuré

| Modèle | Métrique | Nom Prometheus | Ce qu'elle montre |
|---|---|---|---|
| Classifieur | Prédictions par intention et par étage | `alimendo_intent_predictions_total{intent, source}` | La répartition des cinq classes, la part décidée par le filet (`source="safety_net"`), par le modèle (`"model"`) ou par le repli à mots-clés (`"heuristique_provisoire"`) |
| Classifieur | Confiance du modèle | `alimendo_intent_confidence` (histogramme, étage `model` seulement) | La probabilité de la classe retenue. Une confiance basse signale une question éloignée des données d'entraînement |
| RAG | Réponses avec sources ou repli | `alimendo_rag_reponses_total{resultat}` (`sources` ou `repli`) | La part des questions pour lesquelles le corpus n'a rien remonté (repli de la guideline §7.3) |
| Mistral | Appels réussis ou en échec | `alimendo_llm_requetes_total{statut}` | La disponibilité du service de génération |
| Mistral | Durée d'un appel | `alimendo_llm_duree_secondes` (histogramme) | La part du temps de réponse du chatbot due au modèle de langage |
| Mistral | Tokens consommés | `alimendo_llm_tokens_total{type}` (`entree` ou `sortie`) | Le coût, et la taille des contextes envoyés |
| VLM | Analyses par résultat | `alimendo_vlm_analyses_total{resultat}` | `reconnu`, `non_rapproche` (aliment nommé mais absent de la base), `echec` (rien d'identifié) ou `indisponible` (VLM en erreur ou délai dépassé). Une photo refusée parce que le VLM est occupé n'est pas une analyse : elle n'est pas comptée ici |
| VLM | Durée d'une analyse | `alimendo_vlm_duree_secondes` (histogramme) | Le temps d'inférence, très dépendant du matériel du serveur |
| VLM | Confiance déclarée | `alimendo_vlm_confiance` (histogramme) | La confiance renvoyée par le modèle. Elle n'est pas calibrée : on suit son évolution, pas sa valeur absolue |

### 4.2 Valeur de référence du classifieur

Le classifieur n'a pas d'étiquette en production : on ne sait pas si une prédiction est
juste. On suit donc des indicateurs indirects, comparés à leur valeur sur le jeu de test
(125 questions, générateur jamais vu à l'entraînement, modèle du 30/11/2026) :

| Indicateur | Valeur sur le jeu de test |
|---|---|
| Confiance médiane du modèle | 0,35 |
| Part des prédictions dont la confiance est inférieure à 0,3 | 30 % |
| Exactitude de ces prédictions peu confiantes | 0,40 (contre 0,78 au-dessus de 0,3) |

Une confiance inférieure à 0,3 annonce donc une prédiction deux fois moins fiable. Les
questions générales mal routées relevées en recette (« Quelle est la capitale de
l'Italie ? », « Qui a gagné la coupe du monde ? ») ont toutes une confiance comprise entre
0,22 et 0,31.

### 4.3 Seuils et déclencheurs

Le classifieur n'est jamais réentraîné automatiquement. Une alerte déclenche une **revue** :
lire les tendances, décider s'il faut enrichir le jeu de données. Si oui, la modification
passe par une pull request, qui lance la chaîne `ml-intent` (réentraînement, rapport
d'évaluation, barrière de qualité ; voir `docs/ci_ml.md`).

| Indicateur | Warning | Critique | Action |
|---|---|---|---|
| Prédictions faites par le repli à mots-clés | — | > 0 sur 5 min | Le fichier du modèle n'est pas chargé. Vérifier le déploiement (`/health/detail`) |
| Part des prédictions du modèle avec une confiance < 0,3, sur 7 jours (au moins 20 prédictions) | > 50 % | — | Revue : les questions s'éloignent du jeu d'entraînement. Candidat au réentraînement |
| Part des réponses du RAG en repli, sur 24 h (au moins 10 réponses) | > 50 % | — | Revue : index vide ou corpus mal adapté aux questions posées |
| Taux d'échec des appels Mistral, sur 15 min | > 10 % | > 25 % | Vérifier le statut de Mistral, la clé et le plafond de dépense |
| Part des analyses VLM `indisponible`, sur 15 min | > 10 % | > 20 % | VLM (llama-server) arrêté ou trop lent pour le délai d'attente |

Ne déclenchent pas d'alerte, et sont affichés seulement sur le dashboard :

- **La part des détresses détectées par le filet.** Une alerte notifierait chaque détresse,
  ce qui revient à surveiller des personnes, pas un modèle. Le suivi reste agrégé.
- **La confiance du VLM et la part de photos reconnues.** Sans photo étiquetée en
  production, une baisse peut venir des photos envoyées autant que du modèle.

## 5. Alertes et canal de notification

Les règles d'alerte sont évaluées par Grafana (Grafana Alerting). Les notifications partent
vers un salon Discord dédié (`#alimendo-alertes`), par un webhook.

- **Pourquoi Grafana Alerting plutôt qu'Alertmanager.** Alertmanager, le composant d'alerte
  historique de Prometheus, est un service de plus à installer et à configurer. Grafana
  évalue les règles sur les mêmes requêtes que les dashboards et gère lui-même les
  notifications. C'est suffisant pour une seule application.
- **Pourquoi Discord.** L'hébergeur ne fournit pas de serveur SMTP, l'email demanderait donc
  un service d'envoi externe. Grafana prend en charge Discord nativement : un webhook suffit,
  sans serveur à configurer, et j'y avais déjà un compte. En entreprise, ce rôle revient
  plutôt à Slack ou à Microsoft Teams, et PagerDuty ou Opsgenie servent aux astreintes. Le
  choix est provisoire et peu coûteux à changer : seul le point de contact de
  `alertes.yml` serait à remplacer, les règles restent identiques. Passer à l'email ou à
  Slack est une évolution prévue (V2).
- **Contenu d'une notification.** Le nom de l'alerte, sa gravité, la valeur mesurée, le
  seuil et un lien vers le dashboard. Jamais de donnée d'utilisatrice.
- **Gravité.** Chaque règle porte une étiquette `severite` (`warning` ou `critique`), qui
  apparaît dans le message.

## 6. Choix de l'outillage

| Besoin | Outil retenu | Raisons |
|---|---|---|
| Exposer les métriques de l'API | `prometheus-fastapi-instrumentator` et `prometheus-client` | Quelques lignes dans `main.py` pour les métriques HTTP. Métriques des modèles ajoutées là où les logs existent déjà |
| Collecter et conserver | Prometheus | Standard de fait pour les métriques d'applications conteneurisées. Open source, une image Docker, aucune base de données à gérer |
| Restituer et alerter | Grafana | Lit Prometheus nativement, dashboards et alertes décrits en fichiers versionnés, open source |

Alternatives écartées, avec la raison de chaque choix :

| Outil | Raison |
|---|---|
| ELK / Loki (centralisation des logs) | Utile pour chercher dans les logs, pas pour mesurer des tendances. Les logs Docker et leur rotation suffisent au débogage à cette échelle |
| Sentry | Suit les exceptions, pas les temps de réponse ni l'état des dépendances. Service externe de plus |
| Langfuse, MLflow, Evidently (monitorage des modèles) | Voir l'ADR 0001 |

**Sobriété.** Deux conteneurs légers s'ajoutent à la stack, sans base de données
supplémentaire. La collecte toutes les 30 secondes et une rétention de 15 jours suffisent au
besoin et limitent le stockage.

## 7. Accessibilité de l'outil de restitution

Les dashboards sont consultés par l'administratrice du projet et, lors de la soutenance,
par le jury.

- Grafana Labs publie une déclaration d'accessibilité : l'interface est **partiellement
  conforme au niveau AA des WCAG 2.1** (déclaration du 09/09/2025), et l'éditeur vise la
  conformité complète.
- **Règles appliquées aux dashboards d'Alimendo** :
  - chaque panneau a un titre explicite et une description qui dit ce qu'il mesure et quel
    seuil s'applique ;
  - les unités sont affichées (secondes, pourcentage, tokens) ;
  - les seuils sont matérialisés par une ligne et écrits dans la description, la couleur
    n'est jamais la seule information ;
  - la palette de couleurs reste lisible pour les daltonismes courants ;
  - chaque panneau peut s'afficher en tableau (« Inspect › Data »), plus lisible avec un
    lecteur d'écran qu'un graphique.
- **Notifications** : les messages d'alerte sont du texte simple, sans information portée
  par une couleur ou un emoji seul. Ils sont lisibles par un lecteur d'écran dans Discord.
- **Limite** : les graphiques restent difficiles d'accès avec un lecteur d'écran. La vue en
  tableau et ce document, qui décrit chaque métrique et chaque seuil, en sont l'alternative
  textuelle.

## 8. Installation et configuration

### 8.1 Fichiers

| Fichier | Rôle |
|---|---|
| `backend/app/core/metriques.py` | Définition des métriques, route `/metrics`, vérification des dépendances |
| `monitoring/prometheus/prometheus.yml` | Cible collectée (`api:8000/metrics`) et fréquence (30 s) |
| `monitoring/grafana/provisioning/datasources/prometheus.yml` | Source de données Prometheus |
| `monitoring/grafana/provisioning/dashboards/alimendo.yml` | Chargement des dashboards depuis les fichiers JSON |
| `monitoring/grafana/dashboards/application.json` | Dashboard « Alimendo · Application » (C20) |
| `monitoring/grafana/dashboards/modeles.json` | Dashboard « Alimendo · Modèles » (C11) |
| `monitoring/grafana/provisioning/alerting/alertes.yml` | Point de contact Discord, politique de notification, 21 règles d'alerte |

Tout est provisionné au démarrage de Grafana : rien ne se configure à la main dans
l'interface. Une modification faite dans l'interface n'est pas conservée. Pour changer un
dashboard, l'exporter en JSON et remplacer le fichier du dépôt.

### 8.2 Variables d'environnement

| Variable | Où | Rôle |
|---|---|---|
| `GRAFANA_PORT` | `.env` | Port de Grafana sur la boucle locale (3001 par défaut) |
| `PROMETHEUS_PORT` | `.env` (local) | Port de Prometheus sur la boucle locale (9090 par défaut) |
| `GRAFANA_ADMIN_PASSWORD` | `.env` | Mot de passe du compte `admin` de Grafana. Obligatoire en production |
| `DISCORD_WEBHOOK_URL` | `.env` | Webhook du salon Discord `#alimendo-alertes`. Secret |
| `MISTRAL_BUDGET_TOKENS_JOUR` | `.env` | Budget journalier de tokens (entier) |

### 8.3 En local (bac à sable)

```bash
# Prérequis : .env rempli (dont DISCORD_WEBHOOK_URL pour recevoir les alertes)
docker compose --profile app --profile ai --profile monitoring up -d --build
```

Pour ne pas répéter les profils, ajouter `COMPOSE_PROFILES=app,ai,monitoring` au `.env`.
Sans cette variable, `docker compose ps grafana` ou `docker compose logs grafana` lancés
sans `--profile monitoring` ne voient pas le service et répondent « not running », quel que
soit son état réel. Pour voir un conteneur arrêté :
`docker ps -a --filter name=grafana`.

| Service | Adresse |
|---|---|
| Grafana | http://localhost:3001 (compte `admin`) |
| Prometheus | http://localhost:9090 |
| Métriques brutes de l'API | http://localhost:8000/metrics |

Vérifications :

1. Prometheus › *Status* › *Targets* : la cible `api` est `UP`.
2. Grafana › *Dashboards* › dossier *Alimendo* : les deux dashboards s'affichent.
3. Grafana › *Alerting* › *Alert rules* : 21 règles dans les groupes `application` et
   `modeles`.
4. Alerte de test : voir la partie 9.3.

Sans le profil `ai`, le VLM ne tourne pas : la dépendance `vlm` passe à 0 et l'alerte
« Dépendance indisponible » se déclenche au bout de 2 minutes. C'est attendu.

**Si Grafana s'arrête au démarrage** (`Exited (1)`) : une erreur de provisionnement l'empêche
de démarrer. La cause est dans `docker logs alimendo-grafana-1`, sur une ligne
`level=error` qui contient `provisioning`. Corriger le fichier, puis
`docker compose up -d grafana`. Exemple rencontré au premier lancement (07/12/2026) :
Grafana 13 refuse une règle d'alerte qui porte l'annotation `__dashboardUid__` sans
`__panelId__` (« both annotations __dashboardUid__ and __panelId__ must be specified »).
Chaque règle de `alertes.yml` désigne donc le panneau qui affiche sa métrique, et le lien
« Dashboard » de la notification Discord ouvre ce panneau.

### 8.4 Sur le serveur

Prometheus et Grafana n'ont pas de profil dans `docker-compose.prod.yml` : `deploy/deploy.sh`
les démarre avec le reste de la stack. Ils sont sur le réseau interne, sans label Traefik.
Grafana écoute seulement sur la boucle locale du serveur. La route publique `/api/metrics`
est renvoyée vers la page de maintenance, comme `/api/health/detail`.

```bash
# Depuis le poste : tunnel SSH vers Grafana, puis http://localhost:3001
ssh -L 3001:127.0.0.1:3001 <serveur>
```

Avant l'ouverture, `deploy/verif_ouverture.sh` (section « Monitorage ») contrôle sur le
serveur : `/api/metrics` en 503 depuis le domaine, Grafana sur la seule boucle locale,
aucun port publié pour Prometheus, la cible `api` à l'état UP, aucune adresse email ou IP
dans les étiquettes, le budget de tokens exposé et le webhook Discord renseigné.

## 9. Utilisation

### 9.1 Lire le dashboard « Application »

- **Disponibilité** : l'API et chaque dépendance, écrites « Disponible » ou
  « Indisponible ».
- **Temps de réponse** : le p95 de chaque parcours, avec ses lignes de seuil. À lire avec
  le panneau « Requêtes par minute » : avec peu de requêtes, un seul appel lent fait monter
  le p95. Le panneau « Sonde /health et collecte des métriques » montre aussi la durée des
  collectes de `/metrics` vue par Prometheus : si elle monte alors que le p95 de `/health`
  reste plat, la boucle d'événements est figée (partie 11).
- **Trafic et erreurs** : requêtes par route, taux de réponses 5xx.
- **Coût** : tokens des dernières 24 h et budget journalier.

### 9.2 Lire le dashboard « Modèles »

- **Classifieur** : répartition des intentions, étage de décision, confiance médiane et part
  des prédictions sous 0,3, à comparer aux valeurs de référence (partie 4.2).
- **RAG et Mistral** : part des replis, taux d'échec et durée des appels.
- **VLM** : résultats des analyses, part sans réponse du VLM, durée et confiance.

### 9.3 Réagir à une alerte

Chaque notification Discord donne la gravité, le nom de l'alerte, la valeur mesurée, le seuil
et un lien vers le panneau du dashboard qui affiche la métrique. La colonne « Action » des parties 3.2 et 4.3 dit quoi vérifier.

**Déclencher une alerte de test** : arrêter un service suivi, par exemple
`docker compose stop chromadb`, avec un trafic de fond sur `/health` et la recherche pour
alimenter le dashboard. Délais mesurés en local le 07/12/2026 : le panneau « Dépendances »
passe à « Indisponible » en 1 min environ (collecte toutes les 30 s), et l'alerte arrive sur
Discord environ 3 min après l'arrêt (évaluation toutes les minutes, 2 min de panne exigées,
30 s de regroupement). Relancer le service (`docker compose start chromadb`) : le message
« RÉSOLU » arrive environ 4 min plus tard, car les notifications qui suivent la première
sont regroupées par tranches de 5 min (`group_interval`).

## 10. Données personnelles

- Les étiquettes des métriques ont des valeurs fixes et en petit nombre (route, statut,
  intention, résultat). Aucune adresse IP, aucun email, aucun identifiant, aucun texte de
  question ni aucune image n'entre dans une métrique.
- Les métriques sont des compteurs agrégés : elles ne permettent pas de retrouver une
  requête ni une personne.
- Les journaux d'accès contiennent l'adresse IP des clients. Ils relèvent de la ligne
  « journaux techniques » du registre (6 mois au plus), comme les logs de Traefik.
- Prometheus conserve les métriques 15 jours. Sans donnée personnelle, elles sont hors champ
  du registre : ce choix est expliqué dans `docs/rgpd/README.md` (« Choix assumés »).
- `deploy/verif_ouverture.sh` vérifie avant l'ouverture qu'aucune étiquette de métrique ne
  contient d'adresse email ou IP.

## 11. Limites connues

- **Le p95 de `/health` ne voit pas une boucle d'événements figée** (constaté sur l'incident
  #56). Le chronomètre de l'instrumentation démarre quand l'API commence à traiter une
  requête : le temps passé à attendre dans la file, pendant qu'un calcul bloque la boucle,
  n'est pas compté. Et `/health` n'a aucun `await` : une fois commencée, elle finit en 1 ms.
  Pendant l'incident, le script de mesure voyait `/health` à près de 3 s, le panneau restait
  sous 0,1 s. Seules les routes qui attendent une dépendance (la recherche attend
  PostgreSQL) rendaient le blocage visible. Depuis, l'alerte « API figée » s'appuie sur la
  durée des collectes de `/metrics`, mesurée par Prometheus lui-même, qui compte cette
  attente. Elle ne voit un blocage qu'au moment d'une collecte (toutes les 30 s) : d'où le
  maximum sur 2 minutes.

- **Premier événement d'une série.** Une métrique HTTP n'existe qu'après la première requête
  sur sa route, et `rate()` ne compte pas cet événement. En trafic continu, l'effet est
  négligeable. Pour tester une alerte de latence ou d'erreur, il faut envoyer du trafic
  pendant plusieurs minutes. Les métriques des modèles, elles, sont créées à 0 au démarrage
  de l'API : leur premier événement est compté.

- **Précision des temps de réponse.** Le p95 est calculé à partir de tranches
  (`TRANCHES_DUREE_HTTP` : 0,1 s, 0,25 s, 0,5 s, 1 s…), avec une interpolation à l'intérieur
  de la tranche. Une valeur de « 95 ms », mesurée le 07/12/2026 sur `/health` et sur la
  recherche, veut donc dire « moins de 100 ms », pas 95 ms exactement. C'est suffisant pour
  comparer aux seuils (0,5 s et 2,5 s). Pour une mesure fine avant / après (incident E5), on
  utilise une mesure directe des requêtes en plus de Grafana.

- **Faible trafic.** Avec quelques utilisatrices, un p95 calculé sur 5 minutes repose sur
  très peu de requêtes : une seule requête lente suffit à le faire monter. Les seuils
  restent pertinents, mais une alerte isolée doit être lue avec le nombre de requêtes de la
  fenêtre.
- **Pas d'étiquette en production.** Le monitorage des modèles suit des indicateurs
  indirects (confiance, replis, répartition), pas l'exactitude. Mesurer l'exactitude
  demanderait de conserver et d'étiqueter des questions réelles, ce que le choix RGPD du
  projet exclut.
- **Coût approché par les tokens.** L'alerte de coût additionne les tokens d'entrée et de
  sortie, alors qu'un token de sortie coûte quatre fois plus cher. Le budget journalier
  dépend donc du ratio entre les deux. Estimé d'abord à 2 500 tokens d'entrée pour 300 de
  sortie par question, il a été mesuré le 07/12/2026 dans les logs (`tokens_entree`,
  `tokens_sortie`) : 2 155 en entrée et 600 à 690 en sortie (moyenne d'environ 630). La
  part de sortie double, ce qui fait monter le prix moyen du token d'environ 0,17 € à
  0,22 € par million. Pour un plafond de 10 € par mois, le budget passe de 1 900 000 à
  **1 540 000 tokens par jour**, soit environ 550 questions par jour. Avec l'ancienne valeur,
  l'alerte critique (80 %) ne se serait déclenchée qu'une fois le budget réel presque
  entièrement consommé. Si les réponses s'allongent encore, refaire la mesure.
- **Matériel du serveur.** Les seuils de la photo dépendent du temps d'inférence du VLM sur
  le serveur, pas encore mesuré. Ils seront revus après la mesure.

## 12. Accessibilité de ce document

Ce document suit les recommandations de l'association Valentin Haüy et du guide AcceDe
d'Atalan pour les documents numériques :

- titres hiérarchisés sans saut de niveau, un seul titre de niveau 1, et sommaire avec
  un lien vers chaque partie ;
- tableaux simples : une ligne d'en-tête, aucune cellule fusionnée, le même nombre de
  colonnes à chaque ligne ;
- le schéma du § 2 est dessiné en caractères, que les lecteurs d'écran restituent mal :
  la liste qui le suit le décrit entièrement en texte ;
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

L'accessibilité des dashboards eux-mêmes, pour les personnes qui les consultent, est
traitée au § 7.
