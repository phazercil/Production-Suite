"""A second language for work instructions (Admin › Rules › Screens › Second language). The plant network has no
internet, so nothing is machine-translated: whoever writes the step types its translation in the editor. A step keeps
it as "tr": {"lang", "text", "caution"}; the kiosk shows it under the English, and a step whose English changed while
its translation didn't is flagged when the revision is compared."""
from plant.models import PlantSettings

LANGS = [("", "Off"), ("es", "Español (Spanish)"), ("vi", "Tiếng Việt (Vietnamese)"), ("pt", "Português (Portuguese)"),
         ("fr", "Français (French)"), ("ht", "Kreyòl ayisyen (Haitian Creole)"), ("zh", "中文 (Chinese)"), ("ar", "العربية (Arabic)"),
         ("ne", "नेपाली (Nepali)"), ("so", "Soomaali (Somali)"), ("my", "မြန်မာ (Burmese)"), ("sw", "Kiswahili (Swahili)")]
NAMES = {k: v.split(" (")[0] for k, v in LANGS if k}


def second():
    """{"code", "name"} of the plant's second language, or None when it's off."""
    code = str((PlantSettings.load().settings or {}).get("wiLang") or "")
    return {"code": code, "name": NAMES[code]} if code in NAMES else None


def shown(tr, lang):
    """A step's translation to show: only one in the plant's current second language (a translation typed for a
    language since switched off isn't passed off as the new one)."""
    return tr if tr and lang and tr.get("lang") == lang["code"] and (tr.get("text") or tr.get("caution")) else None
