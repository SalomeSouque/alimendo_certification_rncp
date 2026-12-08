"""Reproduction de l'incident E5 : une rafale d'inscriptions fige l'API.

Le script mesure la latence de `/health` au repos, puis pendant une rafale de
requêtes sur `/auth/register` (ou `/auth/login`). Il mesure chaque requête
directement, au lieu de lire le p95 de Prometheus : avec les tranches de
l'histogramme, « 95 ms » y veut seulement dire « moins de 100 ms ».

À lancer UNIQUEMENT en local : le script refuse toute autre adresse que la
machine elle-même. Les comptes créés ont un email en `@flood.example` et se
suppriment avec la requête SQL donnée dans l'issue de l'incident.

Exemples, depuis la racine du dépôt (API lancée par docker compose) :

    # Mesure ponctuelle : 20 inscriptions envoyées en même temps
    uv run python scripts/mesure_concurrence.py --simultanees 20

    # Rafale soutenue pendant 4 minutes, pour déclencher les alertes Grafana
    uv run python scripts/mesure_concurrence.py --simultanees 20 --duree 240

    # Même mesure sur la connexion (mauvais mot de passe sur un compte existant)
    uv run python scripts/mesure_concurrence.py --route connexion --simultanees 20
"""

from __future__ import annotations

import argparse
import asyncio
import math
import secrets
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

HOTES_LOCAUX = frozenset({"localhost", "127.0.0.1", "::1"})

# Domaine réservé aux exemples (RFC 2606). `.test` serait plus parlant, mais la
# validation des emails de l'API le refuse (422) : aucun hachage n'aurait lieu.
DOMAINE_FACTICE = "flood.example"

# Intervalle entre deux sondes /health.
INTERVALLE_SONDE = 0.2

# Délai maximal d'une requête. Au-delà de 10 s, Prometheus abandonne déjà sa collecte.
DELAI_MAX_REQUETE = 60.0


@dataclass
class Mesures:
    """Durées en secondes et issues des requêtes d'une phase."""

    durees: list[float] = field(default_factory=list)
    statuts: Counter[str] = field(default_factory=Counter)

    def noter(self, duree: float, statut: str) -> None:
        self.durees.append(duree)
        self.statuts[statut] += 1


def centile(valeurs: list[float], rang: float) -> float:
    """Centile par la méthode du rang le plus proche (simple et sans interpolation)."""
    if not valeurs:
        return math.nan
    triees = sorted(valeurs)
    indice = max(0, math.ceil(rang / 100 * len(triees)) - 1)
    return triees[indice]


def en_ms(secondes: float) -> str:
    return "-" if math.isnan(secondes) else f"{secondes * 1000:.0f} ms"


async def appeler(
    client: httpx.AsyncClient, methode: str, route: str, **kwargs
) -> tuple[float, str]:
    """Envoie une requête et renvoie sa durée et son issue (code HTTP ou erreur)."""
    debut = time.perf_counter()
    try:
        reponse = await client.request(methode, route, **kwargs)
        issue = str(reponse.status_code)
    except httpx.TimeoutException:
        issue = "délai dépassé"
    except httpx.TransportError as exc:
        issue = type(exc).__name__
    return time.perf_counter() - debut, issue


async def sonder(
    client: httpx.AsyncClient, mesures: Mesures, arret: asyncio.Event
) -> None:
    """Appelle /health en boucle jusqu'à `arret`, une requête à la fois."""
    while not arret.is_set():
        duree, issue = await appeler(client, "GET", "/health")
        mesures.noter(duree, issue)
        try:
            await asyncio.wait_for(arret.wait(), timeout=INTERVALLE_SONDE)
        except TimeoutError:
            pass


def corps_inscription(identifiant: str, numero: int) -> dict[str, object]:
    return {
        "email": f"flood-{identifiant}-{numero:04d}@{DOMAINE_FACTICE}",
        "password": secrets.token_urlsafe(16),
        "consentement": True,
    }


async def preparer_connexion(client: httpx.AsyncClient, identifiant: str) -> str:
    """Crée le compte visé par la rafale de connexions et renvoie son email."""
    corps = corps_inscription(identifiant, 0)
    reponse = await client.post("/auth/register", json=corps)
    if reponse.status_code != 201:
        sys.exit(
            f"Création du compte de test impossible ({reponse.status_code}) : {reponse.text}"
        )
    return str(corps["email"])


async def lancer(args: argparse.Namespace) -> None:
    identifiant = time.strftime("%m%d%H%M%S")
    limites = httpx.Limits(max_connections=args.simultanees + 5)
    # trust_env=False : aucun proxy système entre le script et l'API locale.
    options = {"base_url": args.url, "timeout": DELAI_MAX_REQUETE, "trust_env": False}

    async with (
        httpx.AsyncClient(limits=limites, **options) as client_rafale,
        httpx.AsyncClient(**options) as client_sonde,
    ):
        _, issue = await appeler(client_sonde, "GET", "/health")
        if issue != "200":
            sys.exit(f"L'API ne répond pas sur {args.url}/health ({issue}).")

        email_connexion = ""
        if args.route == "connexion":
            email_connexion = await preparer_connexion(client_rafale, identifiant)

        # Phase 1 : repos.
        print(f"Repos : sonde /health pendant {args.repos} s…", flush=True)
        repos = Mesures()
        arret = asyncio.Event()
        tache = asyncio.create_task(sonder(client_sonde, repos, arret))
        await asyncio.sleep(args.repos)
        arret.set()
        await tache

        # Phase 2 : rafale, avec la sonde en parallèle.
        mode = f"pendant {args.duree} s" if args.duree else "une requête chacune"
        print(
            f"Rafale : {args.simultanees} requêtes simultanées sur {args.route}, {mode}…",
            flush=True,
        )
        charge, rafale = Mesures(), Mesures()
        compteur = 0
        fin = time.perf_counter() + args.duree

        async def travailleur() -> None:
            nonlocal compteur
            while True:
                compteur += 1
                if args.route == "inscription":
                    route, corps = (
                        "/auth/register",
                        corps_inscription(identifiant, compteur),
                    )
                else:
                    route, corps = (
                        "/auth/login",
                        {"email": email_connexion, "password": "mauvais-mot-de-passe"},
                    )
                duree, issue = await appeler(client_rafale, "POST", route, json=corps)
                rafale.noter(duree, issue)
                if time.perf_counter() >= fin:
                    return

        arret = asyncio.Event()
        tache = asyncio.create_task(sonder(client_sonde, charge, arret))
        debut = time.perf_counter()
        await asyncio.gather(*(travailleur() for _ in range(args.simultanees)))
        duree_rafale = time.perf_counter() - debut
        arret.set()
        await tache

    afficher(args, repos, charge, rafale, duree_rafale)


def afficher(
    args: argparse.Namespace,
    repos: Mesures,
    charge: Mesures,
    rafale: Mesures,
    duree_rafale: float,
) -> None:
    """Affiche un résumé en Markdown, prêt à coller dans l'issue."""
    route = "/auth/register" if args.route == "inscription" else "/auth/login"
    mode = f"pendant {args.duree} s" if args.duree else "une requête chacune"
    print()
    print(f"### Mesure du {time.strftime('%d/%m/%Y à %H:%M')}")
    print()
    print(f"{args.simultanees} requêtes simultanées sur `{route}`, {mode}.")
    print()
    print("| Sonde `/health` | Repos | Pendant la rafale |")
    print("|---|---|---|")
    for libelle, rang in (("médiane", 50), ("p95", 95)):
        print(
            f"| {libelle} | {en_ms(centile(repos.durees, rang))} | {en_ms(centile(charge.durees, rang))} |"
        )
    print(
        f"| max | {en_ms(max(repos.durees, default=math.nan))} | {en_ms(max(charge.durees, default=math.nan))} |"
    )
    print(f"| sondes | {len(repos.durees)} | {len(charge.durees)} |")
    hors_200 = {k: v for k, v in charge.statuts.items() if k != "200"}
    print(
        f"| sondes en échec | {sum(repos.statuts.values()) - repos.statuts['200']} | {sum(hors_200.values())} |"
    )
    print()
    statuts = ", ".join(
        f"{code} × {nombre}" for code, nombre in sorted(rafale.statuts.items())
    )
    print(
        f"Rafale : {len(rafale.durees)} requêtes en {duree_rafale:.1f} s ({statuts})."
    )
    print(
        f"Durée d'une requête de la rafale : médiane {en_ms(centile(rafale.durees, 50))}, "
        f"p95 {en_ms(centile(rafale.durees, 95))}, max {en_ms(max(rafale.durees, default=math.nan))}."
    )
    crees = rafale.statuts["201"] + (1 if args.route == "connexion" else 0)
    if crees:
        print()
        print(
            f"{crees} compte(s) créé(s) en @{DOMAINE_FACTICE} : pense à les supprimer (requête SQL de l'issue)."
        )


def lire_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--url",
        default="http://localhost:8000",
        help="API locale (défaut : %(default)s)",
    )
    parser.add_argument(
        "--route", choices=("inscription", "connexion"), default="inscription"
    )
    parser.add_argument(
        "--simultanees",
        type=int,
        default=20,
        help="requêtes en parallèle (défaut : %(default)s)",
    )
    parser.add_argument(
        "--duree",
        type=int,
        default=0,
        help="secondes de rafale soutenue ; 0 = une requête par travailleur (défaut : %(default)s)",
    )
    parser.add_argument(
        "--repos",
        type=int,
        default=5,
        help="secondes de mesure au repos (défaut : %(default)s)",
    )
    args = parser.parse_args()

    hote = urlparse(args.url).hostname
    if hote not in HOTES_LOCAUX:
        parser.error(
            f"{hote} n'est pas la machine locale : ce script ne se lance jamais sur le serveur."
        )
    if args.simultanees < 1 or args.duree < 0 or args.repos < 1:
        parser.error(
            "--simultanees et --repos doivent valoir au moins 1, --duree au moins 0."
        )
    args.url = args.url.rstrip("/")
    return args


if __name__ == "__main__":
    asyncio.run(lancer(lire_arguments()))
