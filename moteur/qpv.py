# -*- coding: utf-8 -*-
"""
Croisement des points geocodes avec les Quartiers prioritaires de la
politique de la ville (QPV) : dans le QPV, ou a moins de N metres.

Source attendue : un GeoJSON des contours QPV (ex. QPV 2024 de l'ANCT,
publie sur data.gouv.fr / sig.ville.gouv.fr), en WGS84 (EPSG:4326) ou en
Lambert 93 (EPSG:2154). Aucune dependance (pas de shapely / geopandas) :
les calculs se font en Lambert 93, en metres.
"""

import json
import math
from pathlib import Path

CHAMPS_CODE = ("code_qp", "code_qpv", "codeqp", "code_quartier", "qp", "code")
CHAMPS_NOM = ("lib_qp", "nom_qp", "nom_qpv", "libelle", "lib_qpv", "nom")
CHAMPS_COMMUNE = ("lib_com", "commune_qp", "communes", "lib_coms", "nom_com", "commune")


def _champ(props, noms):
    bas = {k.lower(): v for k, v in (props or {}).items()}
    for n in noms:
        if bas.get(n) not in (None, ""):
            return str(bas[n])
    return ""


def _anneaux(geom):
    """Liste de polygones, chacun = liste d'anneaux [(x, y), ...]."""
    t, c = geom.get("type"), geom.get("coordinates") or []
    if t == "Polygon":
        return [c]
    if t == "MultiPolygon":
        return c
    return []


class ReferentielQPV:
    def __init__(self, fichier, vers_lambert93):
        data = json.loads(Path(fichier).read_text(encoding="utf-8"))
        crs = json.dumps(data.get("crs") or {})
        self.quartiers = []
        for f in data.get("features") or []:
            polys = _anneaux(f.get("geometry") or {})
            if not polys:
                continue
            x0, y0 = polys[0][0][0][:2]
            if "3857" in crs or (abs(x0) > 180 and not 6.0e6 <= y0 <= 7.2e6):
                raise ValueError("Contours QPV ni en WGS84 ni en Lambert 93 (Web Mercator ?) : "
                                 "fournir un GeoJSON en EPSG:4326 ou EPSG:2154.")
            if abs(x0) <= 180:      # WGS84 -> Lambert 93
                polys = [[[vers_lambert93(p[0], p[1]) for p in a] for a in poly] for poly in polys]
            else:
                polys = [[[(p[0], p[1]) for p in a] for a in poly] for poly in polys]
            xs = [p[0] for poly in polys for p in poly[0]]
            ys = [p[1] for poly in polys for p in poly[0]]
            props = f.get("properties") or {}
            self.quartiers.append({
                "code": _champ(props, CHAMPS_CODE), "nom": _champ(props, CHAMPS_NOM),
                "commune": _champ(props, CHAMPS_COMMUNE), "polys": polys,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
            })
        if not self.quartiers:
            raise ValueError(f"Aucun contour QPV lisible dans {fichier}")

    @staticmethod
    def _dedans(x, y, anneau):
        dedans = False
        n = len(anneau)
        j = n - 1
        for i in range(n):
            xi, yi = anneau[i]
            xj, yj = anneau[j]
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
                dedans = not dedans
            j = i
        return dedans

    @staticmethod
    def _dist_segment(x, y, a, b):
        (x1, y1), (x2, y2) = a, b
        dx, dy = x2 - x1, y2 - y1
        if dx == dy == 0:
            return math.hypot(x - x1, y - y1)
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
        return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))

    def distance(self, x, y, q):
        """0 si le point est dans le quartier, sinon distance au contour (m)."""
        best = float("inf")
        for poly in q["polys"]:
            if self._dedans(x, y, poly[0]) and not any(self._dedans(x, y, trou) for trou in poly[1:]):
                return 0.0
            for anneau in poly:
                for i in range(len(anneau) - 1):
                    best = min(best, self._dist_segment(x, y, anneau[i], anneau[i + 1]))
        return best

    def localiser(self, x, y, rayon=500):
        """(code, nom, commune, distance_m) du QPV le plus proche a moins de `rayon` m, ou None."""
        if x is None or y is None:
            return None
        trouve = None
        for q in self.quartiers:
            x0, y0, x1, y1 = q["bbox"]
            if x < x0 - rayon or x > x1 + rayon or y < y0 - rayon or y > y1 + rayon:
                continue
            d = self.distance(x, y, q)
            if d <= rayon and (trouve is None or d < trouve[3]):
                trouve = (q["code"], q["nom"], q["commune"], d)
        return trouve


def enrichir(res, referentiel, rayon=500):
    """Ajoute qpv_code, qpv_nom, qpv_commune, qpv_distance_m, qpv_situation au DataFrame
    de resultats (colonnes x_l93 / y_l93). Les points localises seulement a la commune
    ne sont pas croises (position trop imprecise)."""
    codes, noms, communes, dists, situations = [], [], [], [], []
    for x, y, q in zip(res["x_l93"], res["y_l93"], res["qualite_geocodage"]):
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            x = y = None
        if x is None or q in ("à la commune", "non localisé"):
            codes.append(""); noms.append(""); communes.append(""); dists.append("")
            situations.append("non calcule (localisation trop imprecise)" if x is not None else "")
            continue
        t = referentiel.localiser(x, y, rayon)
        if t is None:
            codes.append(""); noms.append(""); communes.append(""); dists.append("")
            situations.append(f"hors QPV (> {rayon} m)")
        else:
            codes.append(t[0]); noms.append(t[1]); communes.append(t[2]); dists.append(round(t[3]))
            situations.append("dans le QPV" if t[3] == 0 else f"a moins de {rayon} m")
    res["qpv_code"], res["qpv_nom"], res["qpv_commune"] = codes, noms, communes
    res["qpv_distance_m"], res["qpv_situation"] = dists, situations
    return res
