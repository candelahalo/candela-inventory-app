"""Product categories: one list for products, stock and datasheets (keep in
step with PRODUCT_CATEGORIES in app/static/app.js)."""
import re

# The defaults; Settings → Product categories can add, rename, reorder and remove them.
# The lists below are changed in place when that is saved, so every module that
# imported them sees the current ones.
DEFAULTS = [
    # as on halolights.uk
    ("Recessed Invisible", "lighting", "RI"), ("Recessed Visible", "lighting", "RV"), ("Semi Recessed", "lighting", "SR"),
    ("Low Voltage Track", "lighting", "LV"), ("Suspended", "lighting", "PL"), ("LED Flex", "lighting", "LF"),
    ("Surface Mounted", "lighting", "SM"), ("Accessories", "lighting", "AC"),
    # ours as well
    ("Spotlight", "lighting", "SP"), ("Downlight", "lighting", "DL"), ("230V Track Light", "lighting", "TL"),
    ("Custom Light", "lighting", "LL"), ("Neon Light", "lighting", "NL"), ("Drivers", "lighting", "DR"),
    ("Track Accessories", "lighting", "TA"), ("BOH", "lighting", "BOH"),
    # Automation
    ("Lighting Control", "automation", "LC"), ("Keypads & Switches", "automation", "KP"), ("Curtains & Blinds", "automation", "CB"),
    ("CCTV", "automation", "CC"), ("Wi-Fi & Network", "automation", "WN"), ("Background Music", "automation", "BM"),
    ("AC Controls", "automation", "ACC"), ("Sensors", "automation", "SN"), ("Intercom", "automation", "IC"),
    ("Automation Accessories", "automation", "AA"), ("Testing & Commissioning", "automation", "TC"),
]
SETTING_KEY = "product_categories"
PRODUCT_CATEGORIES = [n for n, _, _ in DEFAULTS]
AUTOMATION_CATEGORIES = [n for n, d, _ in DEFAULTS if d == "automation"]
TYPE_PREFIX = {n: c for n, _, c in DEFAULTS}
_loaded = {"at": 0.0, "stamp": None}


def config():
    """The current list, for pages: [{name, division, code}]."""
    return [{"name": n, "division": "automation" if n in AUTOMATION_CATEGORIES else "lighting", "code": TYPE_PREFIX.get(n, "")}
            for n in PRODUCT_CATEGORIES]


def _apply(items):
    PRODUCT_CATEGORIES[:] = [i["name"] for i in items]
    AUTOMATION_CATEGORIES[:] = [i["name"] for i in items if i["division"] == "automation"]
    TYPE_PREFIX.clear()
    TYPE_PREFIX.update({i["name"]: i.get("code") or "" for i in items})


def refresh(db, force=False):
    """Reads the saved list (at most every 10 s per server process, or now when force)."""
    import json
    import time
    from app import models
    if not force and time.time() - _loaded["at"] < 10:
        return
    _loaded["at"] = time.time()
    row = db.get(models.AppSetting, SETTING_KEY)
    stamp = (row.updated_at, len(row.value or "")) if row else None
    if stamp == _loaded["stamp"] and not force:
        return
    _loaded["stamp"] = stamp
    items = None
    if row and row.value:
        try:
            items = [i for i in json.loads(row.value) if i.get("name")]
        except (ValueError, TypeError, AttributeError):
            items = None
    _apply(items or [{"name": n, "division": d, "code": c} for n, d, c in DEFAULTS])


# Earlier category / type names and where they belong now
_OLD_TYPE = {
    "spotlight": "Spotlight", "downlight": "Downlight", "track light": "230V Track Light",
    "low voltage track": "Low Voltage Track", "strip light": "LED Flex", "neon": "Neon Light",
    "accessories": "Accessories",
}
_OLD_CATEGORY = {
    "semi recessed light": "Semi Recessed", "48v track light": "Low Voltage Track", "strip light": "LED Flex",
    "semi recessed": "Semi Recessed", "low voltage track": "Low Voltage Track",
    "led flex": "LED Flex", "surface mounted": "Surface Mounted", "accessories": "Accessories",
}

CCTV_RE = r"cctv|camera|\bnvr\b|\bdvr\b|video recorder|surveillance|\bhdd\b|hard dis[ck]"
WIFI_RE = (r"wi-?fi|access point|\brouter\b|cloud gateway|firewall|poe switch|network switch|\bswitch\b.*\bport\b"
           r"|\d+\s*-?\s*port\b.*switch|it rack|\brack\b|patch panel")
MUSIC_RE = r"speaker|amplifier|\bamp\b|subwoofer|streamer|audio|music|soundbar|\bsonos\b"
_DRIVER = r"\bdriver|power supply|\bpsu\b|transformer"
_ACCESSORY = r"connector|channel|end ?cap|\bkit\b|feeder|bracket|accessor"


def classify(text):
    """Best-guess category from a product's name / spec, or None."""
    t = (text or "").lower()
    if re.search(r"installation|commissioning|testing|programming|labou?r|site coordination", t):
        return None  # a service line, not a product category
    if re.search(r"intercom|door ?phone|door ?station|video entry|villa station", t):
        return "Intercom"
    if re.search(r"thermostat|\bhvac\b|\bfcu\b|fan coil|\bvrf\b|\bvrv\b|a/?c (control|gateway|interface|integration)"
                 r"|for ac\b|air[- ]?condition|coolmaster|temperature control", t):
        return "AC Controls"
    if re.search(r"keypad|touch ?screen|touch ?panel|push ?button|wall switch|scene switch|\b\d+\s*buttons?\b", t):
        return "Keypads & Switches"
    if re.search(r"\bcables?\b", t):
        # bus / data cable is for automation; anything else stays with the lighting accessories
        return "Automation Accessories" if re.search(r"knx|\beib\b|cat ?6|cat ?5|\butp\b|\bbus\b|dali|network|ethernet", t) else "Accessories"
    if re.search(r"enclosure|db box|distribution box|din rail|patch panel", t):
        return "Automation Accessories"
    if re.search(r"(motion|presence|occupancy|daylight|lux|pir|leak|smoke|temperature|humidity|door|window)\s*(/\s*\w+\s*)?sensor"
                 r"|\bsensors?\b|presence detector|motion detector", t) \
            and not re.search(r"\bdriver\b|luminaire|spotlight|downlight", t):
        return "Sensors"
    if re.search(r"curtain|\bblinds?\b|roller shade|shade motor|tubular motor", t):
        return "Curtains & Blinds"
    if re.search(CCTV_RE, t):
        return "CCTV"
    if re.search(WIFI_RE, t):
        return "Wi-Fi & Network"
    if re.search(MUSIC_RE, t):
        return "Background Music"
    if re.search(r"access control|rfid|exit button|em lock|maglock", t):
        return "Intercom"
    if re.search(r"\bknx\b|actuator|dimmer module|relay module|dali (gateway|controller|master)|lighting control", t):
        return "Lighting Control"
    if re.search(_DRIVER, t):
        return "Drivers"
    if re.search(_ACCESSORY, t):
        return "Track Accessories" if "track" in t else "Accessories"
    if re.search(r"back[ -]of[ -]house|\bboh\b", t):
        return "BOH"
    if "neon" in t:
        return "Neon Light"
    if re.search(r"strip|led flex|\btape\b", t):
        return "LED Flex"
    if re.search(r"48 ?v|low voltage track|magnetic", t):
        return "Low Voltage Track"
    if "track" in t:
        return "230V Track Light"
    if re.search(r"semi[ -]?recessed", t):
        return "Semi Recessed"
    if re.search(r"linear|profile|w/m\b", t):
        return "Custom Light"
    if re.search(r"downlight|panel", t):
        return "Downlight"
    if re.search(r"spot|adjustable", t):
        return "Spotlight"
    if "surface" in t:
        return "Surface Mounted"
    return None


def from_old(category, product_type, text=""):
    """New category for a product saved with the earlier category / type, or
    None when there's no good match (it then shows under "Other")."""
    t = (text or "").lower()
    if re.search(_DRIVER, t):
        return "Drivers"
    if re.search(_ACCESSORY, t):
        return "Accessories"
    return (_OLD_TYPE.get((product_type or "").strip().lower())
            or (category if category in PRODUCT_CATEGORIES else None)
            or _OLD_CATEGORY.get((category or "").strip().lower())
            or classify(text))
