"""Vernacular voice intake: post-ASR parsing of code-mixed answers + question flow in 4 languages.
ASR/TTS are pluggable (open Indic models / Bhashini); this layer is deterministic and offline."""
import re

TRANS = {ord(c): str(i) for m in ("०१२३४५६७८९", "೦೧೨೩೪೫೬೭೮೯", "௦௧௨௩௪௫௬௭௮௯", "౦౧౨౩౪౫౬౭౮౯") for i, c in enumerate(m)}
LAKH = ("lakh", "lac", "लाख", "ಲಕ್ಷ", "லட்சம்", "లక్ష")
THOUSAND = ("thousand", "hazar", "hazaar", "हज़ार", "हजार", "ಸಾವಿರ", "ஆயிரம்", "వేయి", "వెయ్యి")
CRORE = ("crore", "करोड़", "ಕೋಟಿ")

QUESTIONS = {   # fields asked in order; one question at a time, spoken via TTS
    "business": {"en": "What work does your business do?", "hi": "आपका काम क्या है?", "kn": "ನಿಮ್ಮ ವ್ಯವಹಾರ ಏನು?", "ta": "உங்கள் தொழில் என்ன?", "te": "మీ వ్యాపారం ఏమిటి?"},
    "loan_needed": {"en": "How much money do you need?", "hi": "आपको कितना पैसा चाहिए?", "kn": "ನಿಮಗೆ ಎಷ್ಟು ಹಣ ಬೇಕು?", "ta": "உங்களுக்கு எவ்வளவு பணம் வேண்டும்?", "te": "మీకు ఎంత డబ్బు కావాలి?"},
    "greenfield": {"en": "Is this a new business, or already running?", "hi": "नया काम है या चल रहा है?", "kn": "ಹೊಸ ವ್ಯವಹಾರವೇ ಅಥವಾ ನಡೆಯುತ್ತಿದೆಯೇ?", "ta": "புதிய தொழிலா, நடப்பதா?", "te": "కొత్త వ్యాపారమా, నడుస్తున్నదా?"},
    "consent_upi": {"en": "May I read your UPI payments for the last 12 months to find loans you qualify for? You can say no.", "hi": "क्या मैं योजनाएँ खोजने के लिए आपके पिछले 12 महीने के UPI भुगतान देख सकता हूँ? आप मना कर सकते हैं।", "kn": "ಯೋಜನೆಗಳನ್ನು ಹುಡುಕಲು ನಿಮ್ಮ ಕಳೆದ 12 ತಿಂಗಳ UPI ಪಾವತಿಗಳನ್ನು ನೋಡಬಹುದೇ? ನೀವು ಬೇಡ ಎನ್ನಬಹುದು.", "ta": "திட்டங்களைக் கண்டறிய உங்கள் 12 மாத UPI பணப்பரிமாற்றங்களைப் பார்க்கலாமா? நீங்கள் மறுக்கலாம்.", "te": "పథకాలు కనుగొనడానికి మీ 12 నెలల UPI చెల్లింపులను చూడవచ్చా? మీరు వద్దనవచ్చు."},
}
YES = ("yes", "haan", "han", "हाँ", "हां", "haudu", "ಹೌದು", "aam", "ஆம்", "avunu", "అవును", "ok")
NO = ("no", "nahi", "नहीं", "illa", "ಇಲ್ಲ", "illai", "இல்லை", "kaadu", "కాదు")
NEW = ("new", "naya", "नया", "hosa", "ಹೊಸ", "pudhu", "புதிய", "kotta", "కొత్త")


def parse_amount(text: str):
    t = text.lower().translate(TRANS)
    m = re.search(r"(\d+(?:\.\d+)?)\s*(\S+)?", t)
    if not m: return None
    val, unit = float(m.group(1)), (m.group(2) or "")
    if any(unit.startswith(u) for u in CRORE): val *= 10_000_000
    elif any(unit.startswith(u) for u in LAKH): val *= 100_000
    elif any(unit.startswith(u) for u in THOUSAND): val *= 1000
    return int(round(val))


def parse_yes_no(text: str):
    toks = re.findall(r"\w+", text.lower())
    if any(t in YES for t in toks) and not any(t in NO for t in toks): return True
    if any(t in NO for t in toks): return False
    return None


def parse_greenfield(text: str):
    toks = re.findall(r"\w+", text.lower())
    return True if any(t in NEW for t in toks) else None


def readback(field, value, lang="en"):
    """Always read the parsed value back; the owner confirms before it is stored."""
    return {"field": field, "value": value, "lang": lang, "ask": "confirm", "text": f"{field}: {value}. Correct?"}
