"""Vernacular voice intake: post-ASR parsing of code-mixed answers + question flow in 4 languages.
ASR/TTS are pluggable (open Indic models / Bhashini); this layer is deterministic and offline."""
import re
import unicodedata

TRANS = {ord(c): str(i) for m in ("०१२३४५६७८९", "೦೧೨೩೪೫೬೭೮೯", "௦௧௨௩௪௫௬௭௮௯", "౦౧౨౩౪౫౬౭౮౯") for i, c in enumerate(m)}
LAKH = ("lakh", "laksh", "lac", "latcham", "latsam", "लाख", "ಲಕ್ಷ", "லட்ச", "இலட்ச", "లక్ష")
THOUSAND = ("thousand", "hazar", "hazaar", "savira", "saavira", "aayiram", "ayiram", "vela", "velu", "veyi", "veyyi",
            "हज़ार", "हजार", "ಸಾವಿರ", "ஆயிர", "వేయి", "వెయ్యి", "వేల", "వేలు")
CRORE = ("crore", "karod", "koti", "kodi", "करोड़", "ಕೋಟಿ", "கோடி", "కోటి", "కోట్ల")
SHORT_UNITS = {"k": 1000, "l": 100_000, "cr": 10_000_000}
AND = ("and", "&", "aur", "और", "mattu", "ಮತ್ತು", "matrum", "மற்றும்", "mariyu", "మరియు")
UNSURE = ("not sure", "no idea", "don t know", "dont know", "do not know", "pata nahi", "pata nahin", "nahi pata", "nahin pata",
          "maloom nahi", "पता नहीं", "नहीं पता", "मालूम नहीं", "पक्का नहीं",
          "gottilla", "gottu illa", "ಗೊತ್ತಿಲ್ಲ", "ಗೊತ್ತು ಇಲ್ಲ", "ಖಚಿತವಿಲ್ಲ",
          "theriyadhu", "theriyathu", "theriyala", "theriyavillai", "தெரியாது", "தெரியவில்லை", "தெரியல",
          "teliyadu", "teliyadhu", "teliyaledu", "తెలియదు", "తెలీదు", "తెలియలేదు")

QUESTIONS = {   # fields asked in order; one question at a time, spoken via TTS
    "business": {"en": "What work does your business do?", "hi": "आपका काम क्या है?", "kn": "ನಿಮ್ಮ ವ್ಯವಹಾರ ಏನು?", "ta": "உங்கள் தொழில் என்ன?", "te": "మీ వ్యాపారం ఏమిటి?"},
    "loan_needed": {"en": "How much money do you need?", "hi": "आपको कितना पैसा चाहिए?", "kn": "ನಿಮಗೆ ಎಷ್ಟು ಹಣ ಬೇಕು?", "ta": "உங்களுக்கு எவ்வளவு பணம் வேண்டும்?", "te": "మీకు ఎంత డబ్బు కావాలి?"},
    "greenfield": {"en": "Is this a new business, or already running?", "hi": "नया काम है या चल रहा है?", "kn": "ಹೊಸ ವ್ಯವಹಾರವೇ ಅಥವಾ ನಡೆಯುತ್ತಿದೆಯೇ?", "ta": "புதிய தொழிலா, நடப்பதா?", "te": "కొత్త వ్యాపారమా, నడుస్తున్నదా?"},
    "consent_upi": {"en": "May I read your UPI payments for the last 12 months to find loans you qualify for? You can say no.", "hi": "क्या मैं योजनाएँ खोजने के लिए आपके पिछले 12 महीने के UPI भुगतान देख सकता हूँ? आप मना कर सकते हैं।", "kn": "ಯೋಜನೆಗಳನ್ನು ಹುಡುಕಲು ನಿಮ್ಮ ಕಳೆದ 12 ತಿಂಗಳ UPI ಪಾವತಿಗಳನ್ನು ನೋಡಬಹುದೇ? ನೀವು ಬೇಡ ಎನ್ನಬಹುದು.", "ta": "திட்டங்களைக் கண்டறிய உங்கள் 12 மாத UPI பணப்பரிமாற்றங்களைப் பார்க்கலாமா? நீங்கள் மறுக்கலாம்.", "te": "పథకాలు కనుగొనడానికి మీ 12 నెలల UPI చెల్లింపులను చూడవచ్చా? మీరు వద్దనవచ్చు."},
}
YES = ("yes", "yeah", "yep", "ok", "okay", "correct", "right", "haan", "haa", "han", "ji", "sahi", "theek", "हाँ", "हां", "जी", "सही", "ठीक",
       "haudu", "houdu", "howdu", "sari", "ಹೌದು", "ಸರಿ", "aam", "aama", "aamaa", "aamam", "ஆம்", "ஆமா", "ஆமாம்", "சரி",
       "avunu", "sare", "అవును", "సరే")
NO = ("no", "nope", "not", "wrong", "nahi", "nahin", "नहीं", "गलत", "illa", "alla", "beda", "ಇಲ್ಲ", "ಅಲ್ಲ", "ಬೇಡ", "ತಪ್ಪು",
      "illai", "இல்லை", "இல்ல", "வேண்டாம்", "தவறு", "kaadu", "kadu", "ledu", "vaddu", "కాదు", "లేదు", "వద్దు", "తప్పు")
# Fraction words ("saade 5 lakh" is 5.5 lakh). The parser does not compute them: an amount said with one is asked again.
FRACTIONS = ("sawa", "sava", "saade", "saadhe", "sade", "sadhe", "saadhey", "sadhey", "saarhe", "sarhe", "paune", "pauna",
             "paun", "dedh", "derh", "dhai", "dhaai", "adhai",
             "aadha", "adha", "half", "quarter",
             "सवा", "साढ़े", "साढे", "पौने", "पौना", "डेढ़", "डेढ", "ढाई", "अढ़ाई", "आधा",
             "ಅರ್ಧ", "ಕಾಲು", "ಮುಕ್ಕಾಲು", "அரை", "கால்", "முக்கால்", "అర", "పావు", "ముప్పావు")
HALF_ENDING = "న్నర"                  # Telugu "and a half", joined to the word: "లక్షన్నర"
# "5,00,000" (Indian) or "500,000" (Western); any other comma between digits is not understood
GROUPED = re.compile(r"\d{1,2}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+")
NEW = ("new", "naya", "नया", "hosa", "ಹೊಸ", "pudhu", "புதிய", "kotta", "కొత్త")


def normalise(text: str) -> str:
    """Lower-case, NFC, Indic digits to ASCII, zero-width joiners removed."""
    t = unicodedata.normalize("NFC", text.lower().translate(TRANS))
    return t.replace("\u200c", "").replace("\u200d", "")


def tokens(text: str) -> list:
    """Whole words. Indic vowel signs are combining marks, which regex \\w would split on."""
    return "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in normalise(text)).split()


def _words(group) -> set:
    return {normalise(w) for w in group}


def unit_scale(unit: str) -> int:
    """Multiplier of an amount unit word; 1 if it is not one."""
    unit = unit.strip(".,;:!?/-")
    if unit in SHORT_UNITS: return SHORT_UNITS[unit]
    for group, mult in ((CRORE, 10_000_000), (LAKH, 100_000), (THOUSAND, 1000)):
        if any(unit.startswith(normalise(u)) for u in group): return mult
    return 1


def parse_amount(text: str):
    """Rupees from "5 lakh", "₹5,00,000", "1 lakh 50 thousand".

    Several unrelated numbers, a fraction word or a comma that is not digit grouping ("5,5") -> None.
    """
    t = normalise(text)
    words = set(tokens(re.sub(r"\d", " ", t)))
    if words & _words(FRACTIONS) or any(w.endswith(normalise(HALF_ENDING)) for w in words):
        return None
    if any(not GROUPED.fullmatch(n) for n in re.findall(r"\d+(?:,\d+)+", t)):
        return None
    t = re.sub(r"(?<=\d),(?=\d)", "", t)
    found = list(re.finditer(r"(\d+(?:\.\d+)?|(?<![\w.])\.\d+)\s*([^\s\d,;]*)", t))
    if not found: return None
    pairs = [(float(m[1]), unit_scale(m[2])) for m in found]
    scales = [s for _, s in pairs]
    if len(pairs) > 1:
        if 1 in scales or any(a <= b for a, b in zip(scales, scales[1:])): return None
        # only groups that are next to each other add up: "<unit> [and] <number>", no comma, negator or other word
        joint = r"\s*[^\s\d,;.!?।]+\s*(?:(?:%s)\s*)?" % "|".join(re.escape(normalise(w)) for w in AND)
        if any(not re.fullmatch(joint, t[a.end(1):b.start()]) for a, b in zip(found, found[1:])): return None
    total = sum(n * s for n, s in pairs)
    return int(round(total)) if total < 1e15 else None


def is_unsure(text: str) -> bool:
    """"I don't know" in any supported language: neither yes nor no."""
    said = f" {' '.join(tokens(text))} "
    return any(f" {' '.join(tokens(p))} " in said for p in UNSURE)


def parse_yes_no(text: str):
    if is_unsure(text): return None
    toks = set(tokens(text))
    if toks & _words(NO): return False
    if toks & _words(YES): return True
    return None


def parse_greenfield(text: str):
    return True if set(tokens(text)) & _words(NEW) else None


def readback(field, value, lang="en"):
    """Always read the parsed value back; the owner confirms before it is stored."""
    return {"field": field, "value": value, "lang": lang, "ask": "confirm", "text": f"{field}: {value}. Correct?"}
