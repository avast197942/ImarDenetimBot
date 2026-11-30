"""DXF katman adlarına göre rol önerici (13 rol, Türkçe karakter destekli, token alt küme eşlemesi)."""
from __future__ import annotations

import re

from .belgeler import normalize_metin

KATMAN_ONERILERI: dict[str, list[str]] = {
    "parsel_siniri": ["parsel", "parsel sinir", "parsel siniri", "sinir", "a-area", "pafta"],
    "bina_oturumu": ["bina oturum", "bina oturumu", "oturum", "taban", "bina", "a-wall"],
    "yol_siniri": ["yol sinir", "yol siniri", "yol", "road", "a-road"],
    "cikma": ["cikma", "balkon", "cikinti", "a-glaz"],
    "emsal_alani": ["emsal", "emsal alani", "kapali alan", "brut alan"],
    "otopark": ["otopark", "park", "a-park"],
    "bagimsiz_bolum": ["bagimsiz bolum", "bagimsiz", "daire", "bb", "bolum"],
    "kapici_dairesi": ["kapici", "kapici dairesi"],
    "asma_kat": ["asma kat", "asma"],
    "bodrum": ["bodrum kat", "bodrum"],
    "kuranglez": ["kuranglez", "isiklik", "isik"],
    "kademe": ["kademe", "kademeli"],
    "kat_yuksekligi": ["kat yuksekligi", "kat yukseklik", "yukseklik", "kat h"],
}


def _tokenlere_ayir(metin: str) -> set[str]:
    norm = normalize_metin(metin)
    return {t for t in re.split(r"[_\-\s./]+", norm) if t}


def katman_oneri(katman_listesi: list[str]) -> dict[str, list[str]]:
    """Verilen DXF katman adları için her role en fazla 2 öneri döndürür."""
    oneriler: dict[str, list[str]] = {}
    for rol, anahtarlar in KATMAN_ONERILERI.items():
        eslesen: list[str] = []
        for katman in katman_listesi:
            tokenler = _tokenlere_ayir(katman)
            for a in anahtarlar:
                anahtar_tokenler = _tokenlere_ayir(a)
                if anahtar_tokenler and anahtar_tokenler.issubset(tokenler):
                    eslesen.append(katman)
                    break
        if eslesen:
            oneriler[rol] = eslesen[:2]
    return oneriler
