# Conformité RGPD de la base de données

Projet Alimendo, projet étudiant (certification RNCP37827, compétence C4).

## Contenu du dossier

| Fichier | Rôle |
|---|---|
| `registre-traitement-alimendo.ods` | Registre des traitements, rempli dans le modèle de registre simplifié de la CNIL. C'est le document de référence. |
| `registre-traitement-alimendo.pdf` | Export lisible du registre (onglets 2 et 3), pour l'annexe du rapport. |
| `procedure_tri.md` | Procédure de tri des données personnelles : règles de conservation, traitements, fréquence, mode opératoire, journal. |
| `../../sql/rgpd_tri.sql` | Requêtes de la procédure de tri. |
| `../../sql/demo_rgpd_comptes.sql` | Comptes fictifs pour tester la procédure. |

## Périmètre du registre

Le registre couvre les traitements de données personnelles réalisés dans la base PostgreSQL. Chaque table a été examinée.

| Table | Données personnelles | Conclusion |
|---|---|---|
| utilisateur | Oui : email, mot de passe haché, rôle, dates de création et de dernière connexion, accès IA validé ou non (`acces_ia`) | Fiche ref-001 « Gestion des comptes utilisateurs » |
| role | Non : deux libellés techniques (user, admin) | Hors registre |
| aliment | Non : données nutritionnelles ouvertes (CIQUAL) | Hors registre |
| categorie | Non : catégories d'aliments | Hors registre |
| log_vlm | Non : label reconnu, score de confiance, statut, horodatage. Aucun identifiant d'utilisateur, aucune adresse IP, aucune photo | Hors registre |

Les photos envoyées à la reconnaissance d'aliments sont traitées en mémoire et ne sont jamais enregistrées. Les photos et le flux caméra servant à lire un code-barre ne quittent pas l'appareil : le code est lu dans le navigateur, seuls ses chiffres sont envoyés à l'API. Les questions posées au chatbot ne sont pas stockées en base, ni journalisées (les logs ne gardent que l'intention détectée). Celles que le routeur classe dans le périmètre (`in_scope`) sont transmises à l'API Mistral AI pour générer la réponse. Un avertissement sous le champ de saisie le rappelle : « N'indiquez pas d'informations personnelles ou de santé. Vos questions ne sont pas enregistrées, mais peuvent être transmises à un service d'IA externe (Mistral AI) pour générer la réponse. »

## Choix assumés

**Adresse de contact dédiée.** Le site étant ouvert en ligne, les personnes doivent pouvoir exercer leurs droits (accès, suppression). Une adresse dédiée au projet, contact.alimendo@gmail.com, sert de canal : elle figure dans le registre et sur la page Confidentialité, vers laquelle renvoie la mention d'information de la page Connexion. L'adresse personnelle de la responsable n'est publiée nulle part (le dépôt est public).

**Copies hors de la base.** Deux copies de données personnelles existent hors des tables : les sauvegardes quotidiennes de la base (7 jours, puis suppression automatique) et les journaux techniques du serveur, qui contiennent les adresses IP (6 mois au plus). Elles sont inscrites au registre et dans `procedure_tri.md`.

**Métriques du monitorage, hors champ du registre.** Prometheus conserve 15 jours des métriques sur le fonctionnement de l'application et des modèles (`docs/monitoring.md`). Ce sont des compteurs agrégés, dont les étiquettes n'ont que des valeurs fixes (route, statut, intention, résultat) : aucune adresse IP, aucun email, aucun identifiant, aucun texte de question. Elles ne permettent de retrouver ni une requête ni une personne, et ne sont donc pas un traitement de données personnelles. Un contrôle de `deploy/verif_ouverture.sh` vérifie avant l'ouverture qu'aucune étiquette ne contient d'adresse email ou IP. Les alertes envoyées sur Discord ne contiennent pas non plus de donnée personnelle.

**Base légale.** Le modèle simplifié de la CNIL n'a pas de rubrique dédiée. Elle est indiquée dans la fiche ref-001, ligne « Sous-finalité 3 » : exécution d'un contrat (article 6.1.b du RGPD) pour la gestion du compte, complétée par le consentement explicite (article 9.2.a), voir ci-dessous.

**Consentement explicite à l'inscription.** Alimendo ne demande aucune donnée de santé. Mais la CJUE (1er août 2022, C-184/20) retient qu'une donnée peut révéler indirectement une information de santé : un compte sur un service consacré à l'endométriose en fait partie. L'article 9.2.a du RGPD exige alors un consentement explicite. Mise en œuvre :

- page Inscription : case obligatoire, non pré-cochée, qui explique ce que révèle le compte et comment retirer le consentement ;
- API : `POST /auth/register` exige `consentement: true`, sinon 422 avant tout accès à la base (test `test_register_refuse_sans_consentement_explicite`) ;
- preuve (article 7.1) : aucun compte ne peut être créé sans consentement, la date `created_at` du compte est donc la date du consentement. Pas de colonne supplémentaire ;
- retrait : suppression du compte sur demande auprès de l'administratrice, comme décrit dans `procedure_tri.md`.

Limite assumée : la version du texte de consentement n'est pas enregistrée par compte. Si le texte change, il faudra ajouter une colonne `consentement_version` (évolution V2).

**Exemple CNIL retiré.** L'onglet d'exemple du modèle (traitement fictif « Gestion de la paie ») a été supprimé pour éviter toute confusion. Les onglets Tutoriel et Listes sont conservés : les listes déroulantes en dépendent.

## Mettre à jour le registre et refaire le PDF

1. Modifier la fiche dans `registre-traitement-alimendo.ods` (LibreOffice Calc) et changer la date de « Mise à jour du traitement », sur l'onglet 2 et dans la fiche.
2. Fichier, Exporter au format PDF, cocher « PDF balisé ».

La mise en page est enregistrée dans le fichier : seuls les onglets 2 et 3 ont une zone d'impression (sans la colonne des liens vers le site de la CNIL), en paysage, ajustés à la largeur d'une page, sans commentaires ni pied de page. L'export donne 3 pages. Si une ligne ajoutée sort de la zone d'impression, l'étendre avec Format, Plages d'impression, Éditer.