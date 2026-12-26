"""Every text of the pages, by key and language."""

TEXTS = {
    "online": {"en": "Online", "de": "Online"},
    "offline": {"en": "Offline", "de": "Offline"},
    "disk": {"en": "Disk nearly full", "de": "Platte fast voll"},
    "outdated": {"en": "Outdated: {running}, minimum {minimum}", "de": "Veraltet: {running}, Minimum {minimum}"},
}


def text(key: str, lang: str, **values: str) -> str:
    return TEXTS[key][lang].format(**values)
