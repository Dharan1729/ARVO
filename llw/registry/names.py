"""Name normalisation and similarity for Telugu place/waterbody names written in English.

Waterbody names in the sources are inconsistent romanisations of Telugu ("Pedda Cheruvu",
"Pedha cheruvu", "PEDDACHERUVU", "Voora Cheruvu" / "Oora Cheruvu" / "Vura Cheruvu"). The generic
waterbody word (cheruvu/kunta/tank...) says little about identity, so it is removed before
comparison; the specific part ("pedda", "nalla", "mallareddy") is what is compared.

Two layers:
* ``normalise_name`` — the documented, human-readable normal form: lowercase, alias brackets turned
  into separators, digits/punctuation removed, generic tokens stripped (also when glued, e.g.
  "Ralakunta" → "rala"), spaces collapsed.
* ``translit_key`` — spaces removed plus phonetic folding, used only for *scoring*
  (aa→a, ee→i, oo/ou→u, aspirates th/dh/bh/kh/gh/ph/sh/ch → plain, w→v, z→j, doubled letters
  collapsed, word-final y/e → i, initial 'vu' → 'u').

``name_similarity`` returns None when either side has no specific part (blank or purely generic,
e.g. "Kunta"), so callers can treat the component as *missing* instead of as a mismatch.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from functools import lru_cache

# Generic waterbody words (and common spellings) — removed before comparison.
GENERIC_TOKENS = frozenset({
    "cheruvu", "cheru", "chervu", "cheruv", "churuvu", "cheruvo", "cheruvulu", "vheruvu",
    "kunta", "kunt", "kuntalu", "kunte",
    "tank", "tanks", "lake", "lakes", "pond", "ponds", "talab", "talav", "reservoir", "wb",
})
# Kind words that distinguish tank-class from kunta-class names (used for a mild penalty).
_KIND_OF = {"cheruvu": "TANK", "cheru": "TANK", "chervu": "TANK", "cheruv": "TANK", "churuvu": "TANK",
            "cheruvo": "TANK", "vheruvu": "TANK", "tank": "TANK", "kunta": "KUNTA", "kunt": "KUNTA",
            "kunte": "KUNTA", "kuntalu": "KUNTA"}
_GLUED = sorted((t for t in GENERIC_TOKENS if len(t) >= 4), key=len, reverse=True)
KIND_MISMATCH_FACTOR = 0.85

# Village-name suffix variants (palli/pally/palle/pelly/palem…) folded for village comparison.
_VILLAGE_SUFFIXES = [(re.compile(r"(pall[iey]|pell[iey]|pal[iey]|palem|palam)$"), "pali"),
                     (re.compile(r"(gudem|guda|gudam)$"), "guda"),
                     (re.compile(r"(peta|pet|pettai)$"), "pet"),
                     (re.compile(r"(puram|pur|pura)$"), "pur"),
                     (re.compile(r"(abad)$"), "abad")]


def _tokens(s: str | None) -> list[str]:
    if s is None:
        return []
    s = str(s)
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)          # VuraCheruvu → Vura Cheruvu
    s = s.lower()
    s = re.sub(r"[()\[\]/,;:&\-_.]", " ", s)             # alias brackets and separators
    s = re.sub(r"[^a-z ]", " ", s)                       # digits (survey nos.), other punctuation
    return s.split()


def _strip_generic(tok: str) -> str:
    if tok in GENERIC_TOKENS:
        return ""
    for g in _GLUED:
        if tok.endswith(g) and len(tok) > len(g) + 1:
            return tok[: -len(g)]
    return tok


def normalise_name(s: str | None) -> str:
    """Lowercase, strip generic waterbody tokens (cheruvu/cheru/kunta/tank/lake/pond/chervu/kunt…),
    drop digits/punctuation, collapse spaces. '' when nothing specific remains."""
    return " ".join(t for t in (_strip_generic(t) for t in _tokens(s)) if t)


def name_kind(s: str | None) -> str | None:
    """'TANK' / 'KUNTA' if the raw name carries that generic word (also glued), else None."""
    for t in _tokens(s):
        if t in _KIND_OF:
            return _KIND_OF[t]
        for g in _GLUED:
            if t.endswith(g) and g in _KIND_OF:
                return _KIND_OF[g]
    return None


def _fold(word: str) -> str:
    w = word
    if w.startswith("vu") or w.startswith("vo"):
        w = w[1:]
    for a, b in (("aa", "a"), ("ee", "i"), ("oo", "u"), ("ou", "u"), ("th", "t"), ("dh", "d"), ("bh", "b"),
                 ("kh", "k"), ("gh", "g"), ("ph", "p"), ("sh", "s"), ("ch", "c"), ("jh", "j"), ("w", "v"),
                 ("z", "j"), ("q", "k")):
        w = w.replace(a, b)
    w = re.sub(r"(.)\1+", r"\1", w)
    if len(w) > 2 and w[-1] in "ye":
        w = w[:-1] + "i"
    return w


@lru_cache(maxsize=200_000)
def translit_key(s: str | None) -> str:
    """Phonetic key of the normalised name with spaces removed (for similarity scoring only):
    'Manne Vani Kunta' and 'Mannevani Kunta' both → 'manevani'."""
    return _fold(normalise_name(s).replace(" ", ""))


@lru_cache(maxsize=200_000)
def village_key(s: str | None) -> str:
    t = _fold("".join(_tokens(s)))   # villages: spacing is arbitrary ("Bolle Palle" = "Bollepalle")
    for rx, rep in _VILLAGE_SUFFIXES:
        t = rx.sub(rep, t)
    return t


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _variants(s: str) -> list[str]:
    """The name and its bracketed/slashed aliases: 'Fox Sagar (Kotta Cheruvu)' → 3 variants."""
    parts = [p for p in re.split(r"[()\[\]/]", s) if p.strip()]
    return [s] + parts if len(parts) > 1 else [s]


@lru_cache(maxsize=200_000)
def name_similarity(a: str | None, b: str | None) -> float | None:
    """Similarity in [0, 1] of two waterbody names, or None if either has no specific part.

    Max over alias variants of SequenceMatcher ratio of the phonetic keys (spaces removed, so
    'pedda cheruvu' = 'peddacheruvu'). If both names carry a kind word and they differ
    (cheruvu vs kunta) the score is multiplied by ``KIND_MISMATCH_FACTOR``.
    """
    if not a or not b:
        return None
    best = None
    for va in _variants(str(a)):
        ka = translit_key(va)
        if not ka:
            continue
        for vb in _variants(str(b)):
            kb = translit_key(vb)
            if not kb:
                continue
            r = _ratio(ka, kb)
            best = r if best is None else max(best, r)
    if best is None:
        return None
    ka, kb = name_kind(a), name_kind(b)
    if ka and kb and ka != kb:
        best *= KIND_MISMATCH_FACTOR
    return round(best, 4)


@lru_cache(maxsize=200_000)
def village_similarity(a: str | None, b: str | None) -> float | None:
    """Similarity in [0, 1] of two village names (None if either blank)."""
    ka, kb = village_key(a), village_key(b)
    if not ka or not kb:
        return None
    return round(_ratio(ka, kb), 4)
