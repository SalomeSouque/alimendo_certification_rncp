# ADR 0002 · VLM sur le CPU du serveur : Qwen3.5-0.8B servi par llama-server

- **Statut** : acceptée
- **Date** : 10/12/2026
- **Remplace** : Qwen3-VL 4B (q4_K_M) servi par Ollama, retenu au benchmark de l'E2 (C7) et
  paramétré sur le poste de développement (03/11/2026)

## Contexte

Le benchmark de l'E2 a retenu **Qwen3-VL 4B servi par Ollama**. Sur le poste de développement
(RTX 3060), il reconnaissait les 8 photos du jeu de contrôle en 0,5 s par photo.

Au moment de publier la reconnaissance photo (lot 40), il fallait vérifier ce choix sur le
serveur de production. Ce serveur n'a pas de carte graphique :

| Élément | Valeur relevée le 10/12/2026 |
|---|---|
| Processeur | Intel Xeon X5570 (2009) : SSE4.2, **ni AVX ni F16C** |
| Machine | VM de 16 processeurs virtuels, 15 Gio de mémoire, hôte peu chargé |

Mesuré sur ce serveur, **Qwen3-VL 2B prend environ 8 minutes par photo** (le 4B serait encore
deux fois plus lent). La taille de l'image ne change rien : Ollama impose environ 1 300 tokens
par image aux modèles Qwen-VL, et ne permet pas de régler ce minimum.

Contraintes : une photo en moins de 45 s environ (l'US « Analyser un aliment » demande un
résultat en moins d'une minute) ; un modèle local et open source (photo jamais envoyée à un
tiers) ; un projet mené seule, en temps limité.

## Options étudiées

Mesures faites sur le serveur, 8 cœurs réservés au conteneur (`cpuset`), sur le jeu de 8 photos
de contrôle (4 aliments seuls, un assortiment, une assiette, une souris, une photo très floue).

| Configuration | Moteur | Temps par photo | Aliments seuls (4) | Souris | Verdict |
|---|---|---|---|---|---|
| Qwen3-VL 4B, GPU (référence du poste de développement) | Ollama | 0,5 à 0,6 s | 4/4 | ✅ | Pas de GPU sur le serveur |
| Qwen3-VL 2B, CPU | Ollama | **≈ 8 min** | banane seule testée ✅ | — | Trop lent |
| SmolVLM-256M | Ollama | 10 à 28 s | 1/4, en anglais | ❌ | Ne suit pas le prompt |
| LFM2.5-VL-450M, 512 px | Ollama | 8 à 12 s | 3/4, dont 2 en anglais | ❌ | Répond « tomate » à presque tout |
| LFM2.5-VL-450M, 512 px | llama-server | 6,5 à 7,7 s | 1/4 | non testé | Même défaut : le moteur n'est pas en cause |
| LFM2.5-VL-1.6B, 512 px | Ollama | non relevé | « plusieurs aliments » presque partout | ❌ | Moins bon que le 450M |
| Qwen3.5-0.8B, prompt du backend (v2) | llama-server | 16,0 à 18,2 s | 4/4 | ❌ (« rouille ») | Faux positif |
| **Qwen3.5-0.8B, prompt v7, 2 catégories** | **llama-server** | **15,6 à 17,1 s** | **4/4 (8/8 au total)** | ✅ | **Retenu** |

Ce que les mesures ont appris :

- **Le moteur compte autant que le modèle.** llama-server, le moteur qu'Ollama utilise en
  interne, permet de plafonner les tokens par image (`--image-min-tokens`,
  `--image-max-tokens`). C'est ce réglage qui rend la famille Qwen utilisable sur ce CPU.
- **Réserver des cœurs, pas les plafonner.** Avec un plafond `--cpus` et trop de threads,
  Docker suspend les threads par à-coups et la vitesse s'effondre. Il faut réserver des cœurs
  (`cpuset`) et aligner le nombre de threads dessus.
- **Les très petits modèles sont rapides mais ne suivent pas une consigne à trois champs.**
- **Un petit modèle est sensible au moindre détail du prompt.** Corriger 4 fautes
  d'orthographe a changé une réponse (tomates cerises). Deux catégories (`aliment`,
  `aucun_aliment`) et des consignes simples ont corrigé le faux positif de la souris.

## Décision

**Qwen3.5-0.8B (licence Apache 2.0), quantifié en Q8_0, servi par llama-server**, sur 8 cœurs
réservés, avec 64 à 256 tokens par image, des images réduites à 512 px et le prompt v7 à deux
catégories. Réglages, installation et tests : [`docs/services/vlm.md`](../services/vlm.md).

Règle produit qui accompagne ce choix : sur une assiette ou un assortiment, nommer l'aliment
principal visible est correct ; seul un objet qui n'est pas un aliment doit sortir en
`aucun_aliment`. La distinction « plusieurs aliments / plat préparé » est abandonnée.

## Conséquences

- **Positives** : environ 16 s par photo au lieu de 8 minutes, sur le matériel réel. Le service
  reste local et open source : rien ne change pour le registre des traitements. Les fichiers
  du modèle sont posés une fois, rien n'est téléchargé à l'exécution.
- **Négatives** :
  - le serveur traite une photo à la fois : au-delà de deux photos simultanées, l'API répond
    « service photo très sollicité » (503) ;
  - la distinction assiette / assortiment est perdue ;
  - le modèle préfère « aucun aliment » à une invention : une photo de mauvaise qualité aboutit
    à « non reconnu » ;
  - la confiance déclarée reste peu informative (0,9 sur toutes les photos) ;
  - le prompt ne peut plus être modifié sans rejouer le jeu de contrôle : un test du backend
    vérifie qu'il reste identique au fichier validé (`scripts/vlm_prompts/v7_final.txt`).
- **Limite de la preuve** : 8 photos valident un comportement, pas une précision.
- **Seuil de réexamen** : un serveur avec GPU ou CPU récent (retour à Qwen3-VL 4B), ou un jeu de
  photos étiqueté assez grand pour mesurer une précision. Autre piste : un classifieur
  image-texte (SigLIP multilingue) sur une liste fermée d'aliments. À citer dans les évolutions (V2).
