"""Chantier 7.4 : traduire une pose du modele (carte de la main + point du terrain) en deux touchers adb.

Geometrie de depart reprise de ClashRoyaleBuildABot (MIT, Copyright (c) 2022 Peter Batchelor,
clashroyalebuildabot/constants.py et bot/bot.py), mesuree par ce projet en 720x1280 sur une VRAIE partie
(joueur local en bas) :
    case (tx, ty) -> x = 52 + (tx + 0.5) * 34 ; y = 1280 - 296 - (ty + 0.5) * 27.6   (ty = 0 : ligne du fond, chez soi)
    carte n (0..3, de gauche a droite) -> x = 164 + 117 / 2 + n * 136 ; y = 1067 + 147 / 2
Mise a l'echelle par la largeur de l'ecran (900x1600 -> x1.25, meme format 9:16).
Verifie en vrai combat : positions et ordre des cartes (capture, 23/11) ; sens gauche/droite du camp 1 corrige le
23/11 apres mesure des positions reelles (voir arena_point).  Camp 0 : pas encore mesure avec ce journal.
"""

from __future__ import annotations

from dataclasses import dataclass
import subprocess
import time

from ..arena import GRID_HEIGHT, GRID_WIDTH

REFERENCE_WIDTH, REFERENCE_HEIGHT = 720, 1280


@dataclass(frozen=True)
class ScreenGeometry:
    width: int = 900
    height: int = 1600
    tile_origin_x: float = 52.0
    tile_bottom_offset: float = 296.0
    tile_width: float = 34.0
    tile_height: float = 27.6
    card_origin_x: float = 164.0 + 117.0 / 2
    card_delta_x: float = 136.0
    card_y: float = 1067.0 + 147.0 / 2
    # Si la verification 7.6 montre un sens inverse : True = gauche/droite echangees a l'ecran.
    mirror_x: bool = False
    # Ordre des cartes a l'ecran : screen_slot_for_hand_index[handIndex] = position 0..3 (gauche -> droite).
    screen_slot_for_hand_index: tuple[int, int, int, int] = (0, 1, 2, 3)

    def __post_init__(self) -> None:
        if abs(self.width * REFERENCE_HEIGHT - self.height * REFERENCE_WIDTH) > self.width:
            raise ValueError(f"ecran {self.width}x{self.height} : format different de 9:16, geometrie non valable")

    @property
    def scale(self) -> float:
        return self.width / REFERENCE_WIDTH

    def card_point(self, hand_index: int) -> tuple[int, int]:
        slot = self.screen_slot_for_hand_index[hand_index]
        return (round((self.card_origin_x + slot * self.card_delta_x) * self.scale), round(self.card_y * self.scale))

    def arena_point(self, world_x: int, world_y: int, owner: int) -> tuple[int, int]:
        """Point monde natif (0..17999, 0..31999) -> pixel, vu du joueur local ``owner`` (son camp en bas)."""
        if owner not in (0, 1):
            raise ValueError("owner must be 0 or 1")
        # Le camp 1 voit le terrain retourne HAUT/BAS seulement : la gauche de l'ecran reste la gauche du monde.
        # Mesure en vrai combat (23/11/2026, runs IA_CLASH_EN_LIGNE\parties\2026-11-23_14h52m38s_joue, IA camp 1) :
        # avec l'ancienne rotation de 180 degres, Chevaucheur vise x=1 -> apparu a x=16500, Esprit / Golem vises
        # x=8 -> apparus a x=9500 (= 17 - x) : gauche/droite inverses.  Donc pas d'inversion de x ici.
        # Le camp 0 voit le terrain avec la gauche et la droite echangees : mesure en vrai combat (25/11/2026,
        # IA_CLASH_EN_LIGNE/parties/2026-11-25_bgeneral_en_ligne_1, IA camp 0) : 10 / 10 poses apparues en 17 - x
        # (ex. vise 7 -> apparu 10500, vise 14 -> 3500) avec tx = world_x.  Donc inversion de x pour le camp 0.
        tx = (GRID_WIDTH * 1000 - world_x) / 1000 if owner == 0 else world_x / 1000
        ty = (GRID_HEIGHT * 1000 - 1 - world_y) / 1000 if owner == 1 else world_y / 1000
        if self.mirror_x:
            tx = GRID_WIDTH - tx
        x = self.tile_origin_x + tx * self.tile_width
        y = REFERENCE_HEIGHT - self.tile_bottom_offset - ty * self.tile_height
        return round(x * self.scale), round(y * self.scale)


class AdbTouch:
    """Deux touchers par pose : la carte, puis la case.  Un seul appel adb (les deux commandes a la suite)."""

    def __init__(self, adb: str, serial: str, *, dry_run: bool = False, pause_ms: int = 60) -> None:
        self.adb, self.serial, self.dry_run, self.pause_ms = adb, serial, dry_run, pause_ms
        self.log: list[dict] = []

    def play(self, card_xy: tuple[int, int], arena_xy: tuple[int, int]) -> float:
        start = time.perf_counter()
        script = (f"input tap {card_xy[0]} {card_xy[1]}; sleep {self.pause_ms / 1000:.3f}; "
                  f"input tap {arena_xy[0]} {arena_xy[1]}")
        if not self.dry_run:
            subprocess.run([self.adb, "-s", self.serial, "shell", script], check=True, timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elapsed_ms = (time.perf_counter() - start) * 1000
        self.log.append({"card": card_xy, "arena": arena_xy, "ms": round(elapsed_ms, 1), "dry_run": self.dry_run})
        return elapsed_ms
