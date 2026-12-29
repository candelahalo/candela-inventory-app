"""Product names in one pattern: FAMILY + SIZE + VERSION + WATTAGE.

    KOR RECESSED TRIMLESS 17W 3000K     ->  KOR S TRIMLESS 17W   (Quattrobi: both versions exist)
    KRILL S 17W 3000K WHITE (HALO)       ->  KRILL S 17W          category Recessed Invisible

Colour temperature, finish and beam are options picked on the quote, so they
leave the name. HALO families come in one version only, so TRIMLESS / TRIMMED
leave the name too: the category (Recessed Invisible / Visible) says it, as on
halolights.uk. Only light fittings are touched; SKUs stay as they are.
"""
import re

# halolights.uk/products, by category
HALO_FAMILIES = {
    "Recessed Invisible": ["VOID", "MINUS", "ZERO", "SOLE", "ATOLLA", "KIARA", "KRILL"],
    "Recessed Visible": ["ARCH", "DOT", "EYENIC", "ORBIX", "VIORA", "LUMO", "EDGE"],
    "Semi Recessed": ["RIZ", "SOLIX", "IBALL", "URI", "RUHA"],
    "Low Voltage Track": ["TERRA"],
    "Suspended": ["DROP", "HOPE"],
    "LED Flex": ["ILUX", "I LINE"],
    "Surface Mounted": ["VOX", "ATOM"],
}
HALO_CATEGORY = {f: c for c, fams in HALO_FAMILIES.items() for f in fams}
LIGHTS = {"Spotlight", "Downlight", "Recessed Invisible", "Recessed Visible", "Semi Recessed", "Surface Mounted",
          "Suspended", "230V Track Light", "Low Voltage Track", "Custom Light", "LED Flex", "Neon Light", ""}
SIZES = {"XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL"}
FINISHES = r"WHITE|BLACK|GREY|GRAY|SILVER|GOLD|BRONZE|BRASS|CHAMPAGNE|ANTHRACITE|WH|BK"
DROP = [
    r"\b\d{4}\s?K\b",                       # 3000K
    r"\b(?:RAL)\s?-?\d{4}\b",               # RAL 9010
    rf"\b(?:{FINISHES})\b",                 # WHITE
    r"\b\d{1,2}\s?(?:°|DEG(?:REES?)?)",     # 24°
    r"\bCRI\s?\d{2}\b|\bRA\s?\d{2}\b",      # CRI90
    r"\bRECESSED\b",
]
VERSION = {"TRIMLESS": "TRIMLESS", "TRIM-LESS": "TRIMLESS", "INVISIBLE": "TRIMLESS",
           "TRIMMED": "TRIMMED", "TRIM": "TRIMMED", "VISIBLE": "TRIMMED"}


def _family(words, series):
    if series:  # KOR TRIMLESS, KRILL ADJUSTABLE: the family is the first word; the rest stays in the name after the size
        sw = series.upper().split()
        return "I LINE" if sw[:2] == ["I", "LINE"] else sw[0]
    if len(words) > 1 and words[0] == "I" and words[1] == "LINE":
        return "I LINE"
    return words[0] if words else ""


def suggest(p):
    """(new name, new category, what changed) for one product; None when it isn't a light fitting."""
    cat = p.category or ""
    if cat not in LIGHTS:
        return None
    name = " ".join((p.name or "").upper().split())
    if not name or re.search(r"\bDRIVER\b|\bPROFILE\b|\bENDCAP\b|\bCONNECTOR\b|\bFRAME\b", name):
        return None
    halo = (p.brand or "").strip().upper() == "HALO"
    t = name
    for rx in DROP:
        t = re.sub(rx, " ", t, flags=re.I)
    t = re.sub(r"[,/]+", " ", t)
    words = t.split()
    family = _family(words, p.series)
    rest = words[len(family.split()):] if words[:len(family.split())] == family.split() else [w for w in words if w not in family.split()]
    version = next((VERSION[w] for w in rest + (p.series or "").upper().split() if w in VERSION), "")
    isw = lambda w: re.fullmatch(r"\d+(?:\.\d+)?W", w)  # noqa: E731
    watt = next((w for w in rest if isw(w)), "")
    if not watt:
        m = re.search(r"(\d+(?:\.\d+)?)\s?W\b", name)
        watt = m.group(1) + "W" if m else ""
    # size and other words keep their order; the size goes in when it's only in the Size field
    other = [w for w in rest if w not in VERSION and not isw(w)]
    size = (p.variant or "").upper()
    if size and size not in other:
        other.insert(0, size)
    new_cat = cat
    if halo:
        new_cat = HALO_CATEGORY.get(family) or ({"TRIMLESS": "Recessed Invisible", "TRIMMED": "Recessed Visible"}.get(version) or cat)
        version = ""  # one version per HALO family: the category says it
    new = " ".join(x for x in [family, *other, version, watt] if x)
    notes = []
    if new != name:
        gone = [w for w in name.split() if w not in new.split()]
        if gone:
            notes.append("removed " + " ".join(gone).lower())
        if [w for w in new.split() if w in name.split()] != [w for w in name.split() if w in new.split()]:
            notes.append("order")
    if new_cat != cat:
        notes.append(f"category {cat or '—'} → {new_cat}")
    return new, new_cat, notes
