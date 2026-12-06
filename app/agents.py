"""Five Lyzr agents: they read one utterance and narrate computed facts. They never compute, decide or approve.

Every method returns {"text" | "value", "source": "lyzr" | "fallback", "agent", "reason"} and never raises because of
Lyzr. Only whitelisted facts are sent; narration is used only if it passes the grounding guard, otherwise a local
template in the owner's language is returned.
"""
import json
import re
import secrets
import unicodedata

from msme_credit.cam import DOC_CHECKLIST
from msme_credit.intake import CRORE, LAKH, SHORT_UNITS, THOUSAND

from . import dialog
from .lyzr import DEFAULT_BASE_URL, DEFAULT_USER_ID, LyzrClient, LyzrError

AGENT_ENV = {"intake": "LYZR_AGENT_INTAKE", "cashflow": "LYZR_AGENT_CASHFLOW", "matcher": "LYZR_AGENT_MATCHER",
             "cam": "LYZR_AGENT_CAM", "cafe": "LYZR_AGENT_CAFE"}
MAX_CHARS = 1200
EXTRACT_TIMEOUT_S = 8             # someone is waiting for the next question: one short attempt
NOT_SENT = ("no_consent", "not_configured", "protected_field")      # reasons that mean no call was made

# ---- what may leave this process

# The utterance answering one of these *is* the protected value, so it is never sent.
PROTECTED_FIELDS = ("gender", "category", "age")
# These results depend on gender / social category, so sending them would disclose it. They are explained locally.
PROTECTED_SCHEMES = ("Stand-Up India",)
PROTECTED_RULES = ("PMEGP-2", "PMEGP-3")
CASHFLOW_KEYS = ("months", "avg_monthly_inflow", "inflow_cv", "excluded_non_business_credits", "monthly_surplus",
                 "margin_pct_assumed", "loan_needed", "annual_rate_pct", "tenure_months", "emi", "dscr", "risk_band")
MEMO_KEYS = CASHFLOW_KEYS + ("sector", "location", "greenfield")


def _pick(source, keys) -> dict:
    return {k: source[k] for k in keys if isinstance(source.get(k), (str, int, float))}


def _shared_schemes(matches) -> list:
    shared = []
    for match in matches:
        if match.get("scheme") in PROTECTED_SCHEMES:
            continue
        claims = []
        for claim in match.get("claims", ()):
            rules = [c["rule"] for c in claim.get("cites", ())]
            if not set(rules) & set(PROTECTED_RULES):
                claims.append({"text": claim["text"], "rules": rules,
                               "sources_conflict": any(c.get("status") == "CONFLICT" for c in claim.get("cites", ()))})
        shared.append({**_pick(match, ("scheme", "verdict", "tier")), "claims": claims})
    return shared


def _cafe_facts(facts) -> dict:
    return {**_pick(facts, ("sector", "requested_amount")),
            "document_checklist": [d for d in facts.get("document_checklist", ()) if d in DOC_CHECKLIST],
            "steps": [_pick(s, ("step", "status")) for s in facts.get("steps", ())]}


# ---- grounding guard

RULE_ID = re.compile(r"(?<![a-z])[a-z]{2,}-\d+")
GROUPED = re.compile(r"(?<!\d)(?<!\d,)\d{1,3}(?:,\d{2,3})*,\d{3}(?!,?\d)")        # 5,00,000 and 5,000,000
NUMBER = re.compile(r"((?<![\w.])-)?(\d+(?:\.\d+)?|(?<![\w.])\.\d+)(?=\s*([^\s\d,;]*))")


def _plain(text: str) -> str:
    """One spelling for comparison: lower case, ASCII digits and hyphens, no invisible characters or markdown
    emphasis, "'ll" written out."""
    out = []
    for c in unicodedata.normalize("NFKC", text).lower():
        kind = unicodedata.category(c)
        if kind == "Cf" or c in "*_~`":
            continue
        if kind == "Nd":
            c = str(unicodedata.decimal(c))
        elif kind == "Pd" or c == "−":
            c = "-"
        out.append(c)
    return re.sub(r"['’]ll\b", " will", "".join(out))


def _spaced(text: str) -> str:
    """Punctuation to spaces, keeping decimal points and minus signs: "6 (lakh)" reads as "6 lakh"."""
    text = "".join(" " if unicodedata.category(c)[0] in "PS" and c not in ".-%₹" else c for c in text)
    return re.sub(r"\.(?!\d)|-(?!\d)", " ", text)


def _any(*words) -> str:
    return "(?:%s)" % "|".join(re.escape(_plain(w)) for w in words)


# Phrases that state or promise a loan outcome. A deny-list: it catches known wordings, not every possible one.
OUTCOME = re.compile("|".join((
    r"\b(?:approved|guaranteed|sanctioned|disbursed|rejected|declined|assured)\b",
    r"\b(?:will|shall)\s+(?:\w+\s+)?(?:be\s+)?(?:approve|sanction|disburse|reject|grant|decline)",
    r"\b(?:you|your)\b[^.!?]*\bwill\s+(?:\w+\s+)?(?:get|receive)\b",
    r"\bloan\s+(?:is|has been)\s+(?:granted|confirmed)\b",
    r"\b(?:approval|sanction)\b[^.!?]*\b(?:certain|sure|confirmed|ready)\b",
    r"\b(?:bank|lender)\s+(?:has\s+)?(?:approves|sanctions|grants)\b",
    r"\bapproval\s+(?:is\s+|has\s+been\s+|was\s+)?(?:granted|given|received|done)\b",
    r"\b(?:loan|application)\b[^.!?]*\b(?:is|are|was|has\s+been|have\s+been|stands|got|gets)\s+(?:\w+\s+)?"
    r"(?:given|passed|accepted|granted|confirmed|cleared|released|credited|sanction|approv)",
    r"\b(?:loan|money|funds?|subsidy)\b[^.!?]*\bwill\s+(?:\w+\s+){0,2}?"
    r"(?:given|passed|accepted|released|credited|paid|provided|sent|come|reach)",
    r"\bcongratulations\b|\b(?:loan|money)(?:['’]s)?\s+(?:is\s+)?(?:yours|through|pakka)\b",
    _any("मंज़ूर", "मंजूर", "स्वीकृत", "अस्वीकार", "मिल जाएगा", "मिल जाएगी",
         "ಮಂಜೂರ", "ಅನುಮೋದಿಸಲ", "ತಿರಸ್ಕರಿಸಲ",
         "அங்கீகரிக்கப்பட", "அனுமதிக்கப்பட", "நிராகரிக்கப்பட",
         "మంజూర", "ఆమోదించబడ", "తిరస్కరించబడ"),
    # a word for the loan or money, later in the sentence a (colloquial) word for getting or passing it
    _any("लोन", "ऋण", "कर्ज", "पैस", "सब्सिडी") + r"[^.!?।]*(?:"
    + _any("पास हो", "पास कर", "मिल जा", "मिल गय", "मिल गई", "मिल गए", "मिल चुक", "मिलेग", "मिलने वाल", "दे दिया", "पक्का") + ")",
    _any("ಸಾಲ", "ಲೋನ್", "ಸಬ್ಸಿಡಿ", "ಹಣ") + r"[^.!?]*" + _any("ಸಿಗ", "ಸಿಕ್ಕ", "ದೊರೆ", "ದೊರಕ", "ಪಾಸ್"),
    _any("கடன", "லோன்", "மானியம்", "பணம்") + r"[^.!?]*" + _any("கிடைத்", "கிடைக்க", "கிடைக்கு", "கிடைச்ச", "பாஸ்"),
    r"(?:%s|%s(?!డ))" % (_any("రుణ", "లోన్", "సబ్సిడీ", "డబ్బు"), _any("అప్పు")) + r"[^.!?]*"
    + r"(?!%s)" % _any("వస్తువ") + _any("వస్తు", "వస్తా", "వచ్చే", "వచ్చింది", "లభిస్త", "లభించ", "దొరుకు", "దొరికి", "పాస్"))))

# no Devanagari letter or sign follows; the danda marks U+0964 and U+0965 do end a word
END_OF_HINDI_WORD = r"(?![\u0900-\u0963\u0971-\u097f])"

# Narration must never ask for a secret or an identity number, so it may not mention them at all.
SECRETS = re.compile("|".join((
    r"\b(?:otp|pin|password|passcode|cvv|aadhaa?r|adhaa?r|one[\s-]*time[\s-]*(?:code|password|pin))s?\b",
    _any("ओटीपी", "पासवर्ड"), _any("पिन") + END_OF_HINDI_WORD,
    _any("आधार") + END_OF_HINDI_WORD + r"(?!\s*(?:%s))" % _any("पर", "पे"),     # "के आधार पर" means "based on"
    _any("ಒಟಿಪಿ", "ಓಟಿಪಿ", "ಪಾಸ್ವರ್ಡ್", "ಪಿನ್", "ಆಧಾರ್"),
    _any("ஓடிபி", "ஒடிபி", "பாஸ்வேர்ட்", "கடவுச்சொல்", "பின் எண்", "ஆதார்"),
    _any("ఓటీపీ", "ఓటిపి", "ఒటిపి", "పాస్వర్డ్", "పిన్", "ఆధార్"))))

TOKEN = re.compile(r"-?(?:\d+(?:\.\d+)?|\.\d+)|[₹%]|[^\s\d₹%]+")
# units there is no check for: any use is refused
BIG_UNITS = re.compile(r"(?:million|billion|trillion|hundred)s?$|(?:mn|bn)$|(?:%s)$|%s" % (
    _any("सौ", "अरब")[3:-1], _any("मिलियन", "बिलियन", "ಮಿಲಿಯನ್", "ನೂರ", "மில்லியன்", "நூற", "మిలియన్", "వంద")))
CURRENCY = {_plain(w) for w in ("₹ % rs inr rupee rupees percent रु रुपये रुपए रुपया प्रतिशत ರೂಪಾಯಿ ಶೇಕಡಾ "
                                "ரூபாய் சதவீதம் రూపాయి రూపాయలు శాతం").split()}
NUMBER_WORDS = {_plain(w) for w in (
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety half quarter dozen "
    "एक दो तीन चार पांच पाँच छह छः सात आठ नौ दस बीस तीस चालीस पचास साठ सत्तर अस्सी नब्बे आधा डेढ़ ढाई "
    "ಒಂದು ಎರಡು ಮೂರು ನಾಲ್ಕು ಐದು ಆರು ಏಳು ಎಂಟು ಒಂಬತ್ತು ಹತ್ತು ಇಪ್ಪತ್ತು ಐವತ್ತು "
    "ஒரு ஒன்று இரண்டு மூன்று நான்கு ஐந்து ஆறு ஏழு எட்டு ஒன்பது பத்து இருபது ஐம்பது "
    "ఒక ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది పది ఇరవై యాభై").split()}


# Money units as whole words. Latin spellings take a listed ending only ("lack" is not a lakh).
LATIN_UNITS = ((10_000_000, r"crores?|karod(?:on)?|koti|kodi"),
               (100_000, r"(?:lakh|laksh|lac)(?:s|a|on|alu)?|latcham|latsam"),
               (1000, r"thousands?|hazaa?r(?:on)?|saa?vira|aa?yiram|vel[au]|veyy?i"))
# Indic units take endings, so they match as a prefix, but not when a vowel sign or virama then changes the last
# syllable (వేలి "finger", லட்சியம் "ambition"). Plurals that do start with one are listed as stems.
INDIC_PLURALS = {10_000_000: ("करोड़ो",), 100_000: ("लाखो", "ಲಕ್ಷಾ", "లక్షా"),
                 1000: ("हज़ारो", "हजारो", "ಸಾವಿರಾ", "వేలా" + "ది")}
INDIC_UNITS = tuple((scale, tuple(_plain(w) for w in (*words, *INDIC_PLURALS[scale]) if not w.isascii()))
                    for scale, words in ((10_000_000, CRORE), (100_000, LAKH), (1000, THOUSAND)))


def _scale(word: str) -> int:
    """Multiplier of a money-unit word; 1 if it is not one."""
    word = word.strip(".,;:!?/-₹%")
    if word in SHORT_UNITS:
        return SHORT_UNITS[word]
    for scale, pattern in LATIN_UNITS:
        if re.fullmatch(pattern, word):
            return scale
    for scale, stems in INDIC_UNITS:
        for stem in stems:
            after = unicodedata.name(word[len(stem):][:1] or " ", "")
            if word.startswith(stem) and "VOWEL SIGN" not in after and "VIRAMA" not in after:
                return scale
    return 1


def _loose_unit(text: str) -> bool:
    """A money unit that does not follow a digit, an unsupported unit, or a number word beside a currency."""
    words = [t if t[-1].isdigit() else t.strip(".-") for t in TOKEN.findall(_spaced(RULE_ID.sub(" ", text)))]
    for before, word in zip(["", *words], words):
        if BIG_UNITS.match(word):
            return True
        if word not in ("k", "l") and _scale(word) != 1 and not before[-1:].isdigit():
            return True
        if (word in NUMBER_WORDS and before in CURRENCY) or (word in CURRENCY and before in NUMBER_WORDS):
            return True
    return False


def _numbers(text: str) -> set:
    """Values of every number in plain text; "5 lakh" counts as 500000."""
    text = _spaced(GROUPED.sub(lambda m: m[0].replace(",", ""), RULE_ID.sub(" ", text)))
    return {round((-1 if sign else 1) * float(number) * _scale(unit), 6)
            for sign, number, unit in NUMBER.findall(text)}


def _leaves(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _objection(text: str, facts):
    """Why narration of `facts` cannot be used, or None."""
    if not text.strip():
        return "empty_response"
    if len(text) > MAX_CHARS:
        return "too_long"
    try:
        text.encode()
    except UnicodeEncodeError:
        return "bad_text"
    # fractions, superscripts and numerals such as Tamil "ten" would slip past the digit check
    odd_numeral = any(unicodedata.category(c) in ("No", "Nl") for c in text)
    said = _plain(text)
    if SECRETS.search(said):
        return "asks_for_secret"
    if OUTCOME.search(said):
        return "forbidden_claim"
    leaves = list(_leaves(facts))
    given = [_plain(v) for v in leaves if isinstance(v, str)]
    if not set(RULE_ID.findall(said)) <= {rule for v in given for rule in RULE_ID.findall(v)}:
        return "unknown_rule"
    allowed = {round(float(v), 6) for v in leaves if type(v) in (int, float)}
    allowed |= {n for v in given for n in _numbers(v)}
    if odd_numeral or _loose_unit(said) or not _numbers(said) <= allowed:
        return "ungrounded_number"
    return None


# ---- local templates

_t = dialog._t

VERDICTS = {
    "ELIGIBLE": _t("looks eligible", "पात्र लगता है", "ಅರ್ಹವೆಂದು ಕಾಣುತ್ತದೆ", "தகுதி இருப்பதாகத் தெரிகிறது",
                   "అర్హత ఉన్నట్లు కనిపిస్తోంది"),
    "NOT_ELIGIBLE": _t("does not fit", "लागू नहीं होती", "ಅನ್ವಯಿಸುವುದಿಲ್ಲ", "பொருந்தவில்லை", "వర్తించదు"),
    "CHECK_WITH_BANK": _t("confirm with the bank", "बैंक से पुष्टि करें", "ಬ್ಯಾಂಕಿನಲ್ಲಿ ಖಚಿತಪಡಿಸಿಕೊಳ್ಳಿ",
                          "வங்கியில் உறுதிப்படுத்துங்கள்", "బ్యాంకులో నిర్ధారించుకోండి"),
}
BANDS = {
    "LOW": _t("low risk", "कम जोखिम", "ಕಡಿಮೆ ಅಪಾಯ", "குறைந்த ஆபத்து", "తక్కువ రిస్క్"),
    "MEDIUM": _t("medium risk", "मध्यम जोखिम", "ಮಧ್ಯಮ ಅಪಾಯ", "நடுத்தர ஆபத்து", "మధ్యస్థ రిస్క్"),
    "HIGH_REFER": _t("needs a closer look by a bank officer", "बैंक अधिकारी को ध्यान से देखना होगा",
                     "ಬ್ಯಾಂಕ್ ಅಧಿಕಾರಿ ಹತ್ತಿರದಿಂದ ಪರಿಶೀಲಿಸಬೇಕು", "வங்கி அதிகாரி கூர்ந்து பார்க்க வேண்டும்",
                     "బ్యాంకు అధికారి నిశితంగా పరిశీలించాలి"),
    "NEEDS_MORE_DATA": _t("more months of data are needed", "और महीनों की जानकारी चाहिए",
                          "ಇನ್ನಷ್ಟು ತಿಂಗಳ ಮಾಹಿತಿ ಬೇಕು", "மேலும் சில மாதத் தகவல் தேவை", "మరికొన్ని నెలల సమాచారం కావాలి"),
}
CASHFLOW_TEXT = _t(
    "Months of statement read: {months}. Average monthly business income: {income}. Estimated monthly surplus at an "
    "assumed {margin}% margin: {surplus}. Estimated monthly instalment: {emi}. Debt-service cover: {dscr}. "
    "Risk view: {band}.",
    "पढ़े गए महीने: {months}। औसत मासिक कारोबारी आमदनी: {income}। {margin}% मार्जिन मानकर अनुमानित मासिक बचत: "
    "{surplus}। अनुमानित मासिक किस्त: {emi}। कर्ज़ चुकाने का अनुपात: {dscr}। जोखिम आकलन: {band}।",
    "ಓದಿದ ತಿಂಗಳುಗಳು: {months}. ಸರಾಸರಿ ಮಾಸಿಕ ವ್ಯವಹಾರ ಆದಾಯ: {income}. {margin}% ಲಾಭಾಂಶ ಎಂದು ಭಾವಿಸಿ ಅಂದಾಜು ಮಾಸಿಕ "
    "ಉಳಿತಾಯ: {surplus}. ಅಂದಾಜು ಮಾಸಿಕ ಕಂತು: {emi}. ಸಾಲ ತೀರಿಸುವ ಅನುಪಾತ: {dscr}. ಅಪಾಯದ ಅಂದಾಜು: {band}.",
    "படித்த மாதங்கள்: {months}. சராசரி மாத வணிக வருமானம்: {income}. {margin}% லாப விகிதம் எனக் கொண்டு மதிப்பிட்ட "
    "மாத உபரி: {surplus}. மதிப்பிட்ட மாதத் தவணை: {emi}. கடன் திருப்பும் விகிதம்: {dscr}. ஆபத்து மதிப்பீடு: {band}.",
    "చదివిన నెలలు: {months}. సగటు నెలవారీ వ్యాపార ఆదాయం: {income}. {margin}% మార్జిన్ అనుకుంటే అంచనా నెలవారీ మిగులు: "
    "{surplus}. అంచనా నెలవారీ వాయిదా: {emi}. రుణ చెల్లింపు నిష్పత్తి: {dscr}. రిస్క్ అంచనా: {band}.")
SUBSIDY_TEXT = _t(
    "PMEGP subsidy estimate: {amount} ({rate}%), assuming the project cost is about the loan amount.",
    "PMEGP सब्सिडी का अनुमान: {amount} ({rate}%), यह मानकर कि परियोजना लागत लगभग ऋण राशि के बराबर है।",
    "PMEGP ಸಬ್ಸಿಡಿ ಅಂದಾಜು: {amount} ({rate}%), ಯೋಜನಾ ವೆಚ್ಚ ಸುಮಾರು ಸಾಲದ ಮೊತ್ತದಷ್ಟು ಎಂದು ಭಾವಿಸಿ.",
    "PMEGP மானிய மதிப்பீடு: {amount} ({rate}%), திட்டச் செலவு ஏறக்குறைய கடன் தொகைக்குச் சமம் எனக் கொண்டு.",
    "PMEGP సబ్సిడీ అంచనా: {amount} ({rate}%), ప్రాజెక్టు వ్యయం సుమారు రుణ మొత్తమంత అనుకుంటే.")
MATCHES_FOOTER = _t("The bank makes the final decision.", "अंतिम फ़ैसला बैंक करता है।",
                    "ಅಂತಿಮ ನಿರ್ಧಾರ ಬ್ಯಾಂಕಿನದು.", "இறுதி முடிவு வங்கியுடையது.", "తుది నిర్ణయం బ్యాంకుదే.")
MEMO_TEXT = _t(
    "Draft note for the bank officer. Amount requested: {loan}. Average monthly business income: {income} (months "
    "read: {months}). Estimated monthly instalment: {emi}. Debt-service cover: {dscr}. Risk view: {band}. "
    "Schemes: {schemes}. This is not a credit decision.",
    "बैंक अधिकारी के लिए मसौदा। माँगी गई रकम: {loan}। औसत मासिक कारोबारी आमदनी: {income} (पढ़े गए महीने: {months})। "
    "अनुमानित मासिक किस्त: {emi}। कर्ज़ चुकाने का अनुपात: {dscr}। जोखिम आकलन: {band}। योजनाएँ: {schemes}। "
    "यह ऋण का फ़ैसला नहीं है।",
    "ಬ್ಯಾಂಕ್ ಅಧಿಕಾರಿಗೆ ಕರಡು ಟಿಪ್ಪಣಿ. ಕೇಳಿದ ಮೊತ್ತ: {loan}. ಸರಾಸರಿ ಮಾಸಿಕ ವ್ಯವಹಾರ ಆದಾಯ: {income} (ಓದಿದ ತಿಂಗಳುಗಳು: "
    "{months}). ಅಂದಾಜು ಮಾಸಿಕ ಕಂತು: {emi}. ಸಾಲ ತೀರಿಸುವ ಅನುಪಾತ: {dscr}. ಅಪಾಯದ ಅಂದಾಜು: {band}. ಯೋಜನೆಗಳು: {schemes}. "
    "ಇದು ಸಾಲದ ನಿರ್ಧಾರವಲ್ಲ.",
    "வங்கி அதிகாரிக்கான வரைவுக் குறிப்பு. கேட்ட தொகை: {loan}. சராசரி மாத வணிக வருமானம்: {income} (படித்த மாதங்கள்: "
    "{months}). மதிப்பிட்ட மாதத் தவணை: {emi}. கடன் திருப்பும் விகிதம்: {dscr}. ஆபத்து மதிப்பீடு: {band}. "
    "திட்டங்கள்: {schemes}. இது கடன் முடிவு அல்ல.",
    "బ్యాంకు అధికారి కోసం ముసాయిదా నోట్. కోరిన మొత్తం: {loan}. సగటు నెలవారీ వ్యాపార ఆదాయం: {income} (చదివిన నెలలు: "
    "{months}). అంచనా నెలవారీ వాయిదా: {emi}. రుణ చెల్లింపు నిష్పత్తి: {dscr}. రిస్క్ అంచనా: {band}. పథకాలు: {schemes}. "
    "ఇది రుణ నిర్ణయం కాదు.")
CAFE_TEXT = _t(
    "Business type: {sector}. Amount requested: {amount}. Check these documents: {documents}. Steps: {steps}. "
    "The operator can help but cannot approve or submit; only the owner can.",
    "काम का प्रकार: {sector}। माँगी गई रकम: {amount}। ये दस्तावेज़ जाँचें: {documents}। चरण: {steps}। ऑपरेटर मदद कर "
    "सकता है, पर आवेदन को हाँ कहना और भेजना केवल मालिक कर सकता है।",
    "ವ್ಯವಹಾರದ ಬಗೆ: {sector}. ಕೇಳಿದ ಮೊತ್ತ: {amount}. ಈ ದಾಖಲೆಗಳನ್ನು ಪರಿಶೀಲಿಸಿ: {documents}. ಹಂತಗಳು: {steps}. ಆಪರೇಟರ್ "
    "ಸಹಾಯ ಮಾಡಬಹುದು; ಒಪ್ಪಿಗೆ ನೀಡುವುದು ಮತ್ತು ಸಲ್ಲಿಸುವುದು ಮಾಲೀಕರಿಂದ ಮಾತ್ರ ಸಾಧ್ಯ.",
    "தொழில் வகை: {sector}. கேட்ட தொகை: {amount}. இந்த ஆவணங்களைச் சரிபாருங்கள்: {documents}. படிகள்: {steps}. "
    "ஆபரேட்டர் உதவலாம்; ஒப்புதல் தருவதும் சமர்ப்பிப்பதும் உரிமையாளரால் மட்டுமே முடியும்.",
    "వ్యాపార రకం: {sector}. కోరిన మొత్తం: {amount}. ఈ పత్రాలు సరిచూడండి: {documents}. దశలు: {steps}. ఆపరేటర్ సహాయం "
    "చేయగలరు; ఆమోదం ఇవ్వడం, సమర్పించడం యజమాని మాత్రమే చేయగలరు.")
STEP_NAMES = {
    "ekyc": _t("e-KYC (SIMULATED)", "e-KYC (SIMULATED)", "e-KYC (SIMULATED)", "e-KYC (SIMULATED)",
               "e-KYC (SIMULATED)"),
    "attest_documents": _t("document attestation", "दस्तावेज़ सत्यापन", "ದಾಖಲೆ ದೃಢೀಕರಣ", "ஆவணச் சான்றொப்பம்",
                           "పత్రాల ధృవీకరణ"),
    "portal_upload": _t("portal upload (SIMULATED)", "पोर्टल अपलोड (SIMULATED)", "ಪೋರ್ಟಲ್ ಅಪ್‌ಲೋಡ್ (SIMULATED)",
                        "இணையதளப் பதிவேற்றம் (SIMULATED)", "పోర్టల్ అప్‌లోడ్ (SIMULATED)"),
}


def _money(value) -> str:
    if not isinstance(value, int):
        return "-"
    return "₹" + ("-" if value < 0 else "") + dialog._rupees(abs(value))[1:]


def _shown(value) -> str:
    return "-" if value is None else str(value)


def _label(table, key, lang) -> str:
    return table[key][lang] if key in table else _shown(key)


def _figures(facts, lang) -> dict:
    return {"months": _shown(facts.get("months")), "income": _money(facts.get("avg_monthly_inflow")),
            "margin": _shown(facts.get("margin_pct_assumed")), "surplus": _money(facts.get("monthly_surplus")),
            "emi": _money(facts.get("emi")), "dscr": _shown(facts.get("dscr")), "loan": _money(facts.get("loan_needed")),
            "band": _label(BANDS, facts.get("risk_band"), lang)}


def _match_lines(matches, lang) -> list:
    lines = []
    for match in matches:
        rules = dict.fromkeys(c["rule"] for claim in match.get("claims", ()) for c in claim.get("cites", ()))
        line = f"{match.get('scheme')}: {_label(VERDICTS, match.get('verdict'), lang)}."
        lines.append(line + (f" [{', '.join(rules)}]" if rules else ""))
    return lines


def _subsidy_lines(matches, lang) -> list:
    return [SUBSIDY_TEXT[lang].format(amount=_money(m["subsidy_estimate"]), rate=m.get("subsidy_rate_pct"))
            for m in matches if "subsidy_estimate" in m]


def _matches_text(matches, lang) -> str:
    return "\n".join([*_match_lines(matches, lang), *_subsidy_lines(matches, lang), MATCHES_FOOTER[lang]])


def _memo_text(facts, lang) -> str:
    schemes = "; ".join(f"{m.get('scheme')}: {_label(VERDICTS, m.get('verdict'), lang)}"
                        for m in facts.get("schemes", ()))
    return MEMO_TEXT[lang].format(schemes=schemes or "-", **_figures(facts, lang))


def _cafe_text(facts, lang) -> str:
    sector = facts.get("sector")
    sectors = {value: labels for value, (labels, _) in dialog.CHOICES["sector"].items()}
    return CAFE_TEXT[lang].format(
        sector=_label(sectors, sector, lang), amount=_money(facts.get("requested_amount")),
        documents="; ".join(facts.get("document_checklist", ())) or "-",
        steps=", ".join(_label(STEP_NAMES, s.get("step"), lang) for s in facts.get("steps", ())) or "-")


# ---- the agents

class AgentHub:
    def __init__(self, client=None, agent_ids=None):
        self._client, self._ids = client, dict(agent_ids or {})

    @classmethod
    def from_env(cls, env, transport=None):
        def read(name):
            return (env.get(name) or "").strip()

        key, user_id = read("LYZR_API_KEY"), read("LYZR_USER_ID")
        if not user_id or "@" in user_id:                     # never identify anyone by email
            user_id = DEFAULT_USER_ID
        client = LyzrClient(key, DEFAULT_BASE_URL, transport, user_id) if key else None
        return cls(client, {name: read(var) for name, var in AGENT_ENV.items() if read(var)})

    @property
    def configured(self) -> bool:
        """A key and at least one agent id: some calls can reach Lyzr."""
        return self._client is not None and bool(self._ids)

    def _ask(self, agent, payload, use_llm, **limits):
        """(reply text, None) or (None, reason)."""
        if not use_llm:
            return None, "no_consent"
        if self._client is None or agent not in self._ids:
            return None, "not_configured"
        try:                                                  # a fresh session: nothing carries between cases
            return self._client.chat(self._ids[agent], f"{agent}-{secrets.token_hex(8)}",
                                     json.dumps(payload, ensure_ascii=False), **limits), None
        except LyzrError:
            return None, "lyzr_error"

    def extract(self, field, utterance, lang, *, use_llm) -> dict:
        """The value the utterance gives for `field`, if the dialog engine accepts it. The owner still confirms."""
        def result(value, reason):
            return {"value": value, "source": "fallback" if reason else "lyzr", "agent": "intake", "reason": reason}

        if field in PROTECTED_FIELDS:
            return result(None, "protected_field" if use_llm else "no_consent")
        kind = dialog.FIELDS[field]
        payload = {"task": "extract", "language": lang, "field": field, "kind": kind}
        if kind == "amount":
            payload.update(min=dialog.AMOUNT_MIN, max=dialog.AMOUNT_MAX)
        else:
            payload["allowed"] = list(dialog.CHOICES[field]) if kind == "choice" else [True, False]
        payload["utterance"] = utterance
        reply, reason = self._ask("intake", payload, use_llm, timeout=EXTRACT_TIMEOUT_S, attempts=1)
        if reason:
            return result(None, reason)
        try:
            data = json.loads(reply)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict) or set(data) != {"value"}:
            return result(None, "bad_json")
        if data["value"] is None:
            return result(None, "no_value")
        # a scratch state in which every question, including the Tarun one, applies
        scratch = {"lang": lang, "answers": {"loan_needed": dialog.AMOUNT_MAX}, "pending": None, "done": False}
        try:
            value = dialog.set_answer(scratch, field, data["value"])["pending"]["value"]
        except ValueError:
            return result(None, "invalid_value")
        return result(value, None)

    def _narrate(self, agent, task, facts, local, lang, use_llm) -> dict:
        reply, reason = self._ask(agent, {"task": task, "language": lang, "facts": facts}, use_llm)
        reason = reason or _objection(reply, facts)
        return {"text": local if reason else reply.strip(), "source": "fallback" if reason else "lyzr",
                "agent": agent, "reason": reason}

    def explain_cashflow(self, facts, lang, *, use_llm) -> dict:
        local = CASHFLOW_TEXT[lang].format(**_figures(facts, lang))
        return self._narrate("cashflow", "explain_cashflow", _pick(facts, CASHFLOW_KEYS), local, lang, use_llm)

    def explain_matches(self, matches, lang, *, use_llm) -> dict:
        out = self._narrate("matcher", "explain_matches", _shared_schemes(matches), _matches_text(matches, lang),
                            lang, use_llm)
        if out["source"] == "lyzr":                           # add what was deliberately not sent
            withheld = [m for m in matches if m.get("scheme") in PROTECTED_SCHEMES]
            out["text"] = "\n".join([out["text"], *_match_lines(withheld, lang), *_subsidy_lines(matches, lang),
                                     MATCHES_FOOTER[lang]])
        return out

    def summarise_memo(self, facts, lang, *, use_llm) -> dict:
        schemes = [_pick(m, ("scheme", "verdict", "tier")) for m in _shared_schemes(facts.get("schemes", ()))]
        return self._narrate("cam", "summarise_memo", {**_pick(facts, MEMO_KEYS), "schemes": schemes},
                             _memo_text(facts, lang), lang, use_llm)

    def cafe_guide(self, facts, lang, *, use_llm) -> dict:
        return self._narrate("cafe", "cafe_guide", _cafe_facts(facts), _cafe_text(facts, lang), lang, use_llm)
