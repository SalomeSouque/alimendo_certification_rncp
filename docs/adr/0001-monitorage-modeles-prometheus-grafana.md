# ADR 0001 · Monitorage des modèles avec Prometheus et Grafana, sans Langfuse

- **Statut** : acceptée
- **Date** : 01/12/2026
- **Remplace** : le choix de Langfuse noté dans la synthèse de cadrage E3 (septembre 2026), jamais implémenté

## Contexte

Le monitorage des modèles (C11) doit suivre le classifieur d'intention, Mistral Small et le
VLM Qwen3-VL dans le temps, avec une restitution en temps réel. Le monitorage de
l'application (C20) utilisera de toute façon Prometheus et Grafana.

Trois contraintes pèsent sur le choix :

1. **Données de santé.** Une question au chatbot peut révéler une information de santé.
   Le 12/10/2026, j'ai décidé qu'aucun journal ne contiendrait le texte des questions
   (registre des traitements, `docs/rgpd/README.md`).
2. **Serveur partagé.** Le serveur héberge déjà PostgreSQL, ChromaDB, l'API et Ollama, qui
   occupe une grande partie de la mémoire.
3. **Projet mené seule, en temps limité** : le strict minimum qui réponde au référentiel et
   au besoin.

## Options étudiées

| Option | Pour | Contre |
|---|---|---|
| **A. Langfuse auto-hébergé** | Conçu pour les applications LLM : trace de chaque appel, coût, évaluation des réponses | La version 3 demande un conteneur web, un conteneur worker, PostgreSQL, ClickHouse, Redis et un stockage S3. Minimum indiqué par l'éditeur : 2 CPU et 4 Gio pour chaque conteneur applicatif, 8 Gio pour ClickHouse. Incompatible avec le serveur. Son intérêt vient des traces, qui contiennent le texte des questions et des réponses (contrainte 1) |
| **B. Langfuse Cloud** | Aucune infrastructure | Les traces partent chez un tiers : un sous-traitant de plus au registre, et des données de santé transférées. Masquer les textes retire l'essentiel de l'intérêt de l'outil |
| **C. MLflow** | Standard pour suivre les entraînements et versionner les modèles | Fait pour la phase d'entraînement, déjà couverte par la chaîne `ml-intent` et les métadonnées du modèle (C12, C13). Pas de monitorage en production ni d'alerte |
| **D. Evidently** | Rapports de dérive des données | Compare les données de production à une référence : il faudrait conserver les questions ou leurs vecteurs (contrainte 1). Produit des rapports périodiques, pas un suivi en temps réel. Un outil de plus |
| **E. Prometheus et Grafana, déjà retenus pour C20** | Aucun service de plus. Métriques agrégées, sans texte. Dashboards et alertes versionnés. Un seul outil à apprendre et à montrer | Pas de vue trace par trace ni d'évaluation de la qualité des réponses. Les métriques des modèles sont à écrire soi-même |

## Décision

**Option E.** Les métriques des modèles sont exposées par l'API sur `/metrics`, à côté des
métriques HTTP, et restituées dans un second dashboard Grafana, « Alimendo · Modèles ».

Les métriques retenues remplacent l'évaluation de la qualité par des indicateurs indirects :
répartition des intentions, confiance du classifieur comparée au jeu de test, part des
réponses du RAG en repli, échecs et durées des appels Mistral et Ollama, tokens consommés,
résultats du VLM. Le détail est dans `docs/monitoring.md`, partie 4.

## Conséquences

- **Positives** : la stack ne grossit que de deux conteneurs, communs aux deux monitorages.
  Aucune donnée personnelle ne quitte le serveur ni n'entre dans une métrique. Les alertes
  des modèles et de l'application passent par le même canal.
- **Négatives** : pas de relecture appel par appel. Impossible de savoir si une réponse
  était bonne. Une baisse de qualité n'est visible que si elle modifie un indicateur suivi.
- **Seuil de réexamen** : si le projet obtient un jour des questions réelles annotées, avec
  un consentement adapté, ou un serveur plus puissant, Langfuse redevient pertinent pour
  évaluer la qualité des réponses. À citer dans les évolutions (V2).
