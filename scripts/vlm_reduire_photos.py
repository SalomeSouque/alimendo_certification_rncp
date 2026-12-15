"""Réduit des photos exactement comme le backend avant de les envoyer au VLM.

Sert aux mesures de `scripts/vlm_curl_test.sh` à une autre taille que celle du
backend (lot 40 : VLM sur le CPU du serveur, essais à 512 et 384 px). La
réduction passe par `vision_service.preparer_image` : même redimensionnement,
même réencodage JPEG, EXIF et GPS supprimés. Les photos d'origine ne sont pas
modifiées.

Usage (depuis la racine du dépôt ; environnement du backend, qui contient Pillow) :
    uv run --project backend python scripts/vlm_reduire_photos.py \
        --taille 512 --sortie /tmp/photos_512 photos/*.jpg
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.vision_service import ImageInvalideError, preparer_image


def main() -> int:
    """Réduit chaque photo et l'écrit en JPEG dans le dossier de sortie.

    Returns:
        0 si toutes les photos ont été réduites, 1 si au moins une a été refusée.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--taille", type=int, required=True, help="plus grand côté, en pixels")
    parser.add_argument("--sortie", type=Path, required=True, help="dossier des photos réduites")
    parser.add_argument("photos", type=Path, nargs="+")
    args = parser.parse_args()

    if args.taille <= 0:
        parser.error("--taille doit être strictement positive")
    args.sortie.mkdir(parents=True, exist_ok=True)

    refusees = 0
    for photo in args.photos:
        try:
            jpeg = preparer_image(photo.read_bytes(), args.taille)
        except (OSError, ImageInvalideError) as exc:
            print(f"refusée : {photo} ({exc})", file=sys.stderr)
            refusees += 1
            continue
        cible = args.sortie / f"{photo.stem}_{args.taille}px.jpg"
        cible.write_bytes(jpeg)
        print(f"{cible} ({len(jpeg) // 1024} Kio)")
    return 1 if refusees else 0


if __name__ == "__main__":
    sys.exit(main())
