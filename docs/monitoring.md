# Monitorage d'Alimendo

> **État du document (01/12/2026)** : les parties 1 à 7 sont rédigées. Elles fixent ce qui
> est surveillé, avec quels seuils, et pourquoi. Les parties 8 (installation et
> configuration) et 9 (utilisation) seront complétées pendant la mise en place de la stack
> (lots 22 à 24). Tant que la stack n'est pas en place, les noms de métriques de ce document
> servent de contrat pour le code.

Ce document décrit le monitorage d'Alimendo : ce qui est mesuré, les seuils d'alerte, le
choix de l'outillage, son installation et son utilisation. Il s'adresse aux personnes qui
exploitent l'application.

## Sommaire

1. Périmètre : deux monitorages, un seul outillage
2. Architecture
3. Métriques de l'application (C20)
4. Métriques des modèles (C11)
5. Alertes et canal de notification
6. Choix de l'outillage
7. Accessibilité de l'outil de restitution
8. Installation et configuration *(à compléter)*
9. Utilisation *(à compléter)*
10. Données personnelles
11. Limites connues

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
                                              └──────> alertes ──> Slack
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
| État de chaque dépendance | `alimendo_dependance_disponible{dependance}` (1 ou 0) | Mêmes vérifications que `/health/detail` |
| Tokens Mistral consommés | `alimendo_llm_tokens_total{type}` | Défini en partie 4, utilisé ici pour le coût |

`dependance` prend les valeurs `base_de_donnees`, `index_vectoriel` et `ollama`.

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
| Latence p95 de la photo (`/ai/vision`), sur 5 min | > 30 s | voir la ligne « échecs du VLM » (partie 4) | US « Analyser un aliment » : moins d'une minute. Au-delà du délai d'attente d'Ollama, la requête échoue au lieu d'être lente |
| Latence p95 de la sonde `/health`, sur 5 min | > 0,5 s | > 2 s | La sonde ne fait aucun calcul : si elle ralentit, c'est toute l'API qui est ralentie |
| Taux de réponses 5xx, toutes routes, sur 5 min | > 5 % | > 10 % | Seuils d'usage pour un service web |
| API joignable | — | `up == 0` pendant 1 min | Plus rien ne fonctionne |
| Dépendance indisponible (base, index, Ollama) | — | `== 0` pendant 2 min | Une fonction entière est coupée (recherche, chatbot ou photo) |
| Tokens Mistral consommés sur 24 h | > 50 % du budget journalier | > 80 % du budget journalier | Prévenir avant que le plafond de dépense de la console Mistral ne coupe le chatbot |

**Budget journalier en tokens.** Il se calcule à partir du plafond mensuel de la clé de
production, réglé dans la console Mistral : plafond mensuel ÷ 30 ÷ prix moyen du token. La
valeur retenue est notée dans la configuration des alertes (partie 8).

**Faible trafic.** Les alertes de taux et de latence ne sont évaluées que s'il y a eu au
moins une requête sur la fenêtre. Sans trafic, Grafana classe la règle « sans données » et
ne notifie pas. Voir la partie 11.

## 4. Métriques des modèles (C11)

Alimendo utilise trois modèles : le classifieur d'intention (entraîné dans le projet),
Mistral Small (génération des réponses du chatbot) et Qwen3-VL (reconnaissance d'un aliment
sur photo). Aucune de ces métriques ne contient le texte d'une question, une image ou un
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
| VLM | Analyses par résultat | `alimendo_vlm_analyses_total{resultat}` | `reconnu`, `non_rapproche` (aliment nommé mais absent de la base), `echec` (rien d'identifié) ou `indisponible` (Ollama en erreur ou délai dépassé) |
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
| Part des analyses VLM `indisponible`, sur 15 min | > 10 % | > 20 % | Ollama arrêté, saturé ou trop lent pour le délai d'attente |

Ne déclenchent pas d'alerte, et sont affichés seulement sur le dashboard :

- **La part des détresses détectées par le filet.** Une alerte notifierait chaque détresse,
  ce qui revient à surveiller des personnes, pas un modèle. Le suivi reste agrégé.
- **La confiance du VLM et la part de photos reconnues.** Sans photo étiquetée en
  production, une baisse peut venir des photos envoyées autant que du modèle.

## 5. Alertes et canal de notification

Les règles d'alerte sont évaluées par Grafana (Grafana Alerting). Les notifications partent
vers un canal Slack dédié (`#alimendo-alertes`), par un webhook entrant.

- **Pourquoi Grafana Alerting plutôt qu'Alertmanager.** Alertmanager, le composant d'alerte
  historique de Prometheus, est un service de plus à installer et à configurer. Grafana
  évalue les règles sur les mêmes requêtes que les dashboards et gère lui-même les
  notifications. C'est suffisant pour une seule application.
- **Pourquoi Slack.** Aucun serveur SMTP n'est disponible, l'email est donc exclu. Slack et
  Microsoft Teams sont les canaux de notification d'équipe les plus répandus en entreprise,
  et Grafana les prend en charge nativement. Slack se crée gratuitement, sans compte
  Microsoft 365. Discord est pris en charge lui aussi, mais il est surtout utilisé par des
  communautés, rarement en entreprise. PagerDuty et Opsgenie servent aux astreintes, que ce
  projet n'a pas.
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

**Alternatives écartées**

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
  par une couleur ou un emoji seul. Ils sont lisibles par un lecteur d'écran dans Slack.
- **Limite** : les graphiques restent difficiles d'accès avec un lecteur d'écran. La vue en
  tableau et ce document, qui décrit chaque métrique et chaque seuil, en sont l'alternative
  textuelle.

## 8. Installation et configuration

*À compléter pendant la mise en place (lots 22 à 24) : services dans `docker-compose.yml`
et `docker-compose.prod.yml`, configuration de Prometheus, provisionnement de Grafana
(source de données, dashboards, règles d'alerte, point de contact Slack), variables
d'environnement, budget journalier de tokens, test de la chaîne en local (bac à sable) puis
sur le serveur.*

## 9. Utilisation

*À compléter : ouvrir Grafana (en local, puis par tunnel SSH en production), lire chaque
dashboard, réagir à une alerte, déclencher une alerte de test.*

## 10. Données personnelles

- Les étiquettes des métriques ont des valeurs fixes et en petit nombre (route, statut,
  intention, résultat). Aucune adresse IP, aucun email, aucun identifiant, aucun texte de
  question ni aucune image n'entre dans une métrique.
- Les métriques sont des compteurs agrégés : elles ne permettent pas de retrouver une
  requête ni une personne.
- Prometheus conserve les métriques 15 jours. Cette durée figure dans le registre des
  traitements, à la ligne « journaux techniques ».

## 11. Limites connues

- **Faible trafic.** Avec quelques utilisatrices, un p95 calculé sur 5 minutes repose sur
  très peu de requêtes : une seule requête lente suffit à le faire monter. Les seuils
  restent pertinents, mais une alerte isolée doit être lue avec le nombre de requêtes de la
  fenêtre.
- **Pas d'étiquette en production.** Le monitorage des modèles suit des indicateurs
  indirects (confiance, replis, répartition), pas l'exactitude. Mesurer l'exactitude
  demanderait de conserver et d'étiqueter des questions réelles, ce que le choix RGPD du
  projet exclut.
- **Matériel du serveur.** Les seuils de la photo dépendent du temps d'inférence du VLM sur
  le serveur, pas encore mesuré. Ils seront revus après la mesure.
