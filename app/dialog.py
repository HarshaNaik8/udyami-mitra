"""Multilingual dialog engine: collects the matcher profile one question at a time.

Pure functions over a JSON-serialisable state. A parsed value is only `pending` until the owner confirms it;
nothing here calls a network or a model. State: {"lang", "answers": {}, "pending": None | {"field", "value"}, "done"}.
"""
import copy
import re

from msme_credit.intake import AND, YES, normalise, parse_amount, parse_yes_no, tokens, unit_scale

LANGS = ("en", "hi", "kn", "ta", "te")

AMOUNT_MIN, AMOUNT_MAX = 1_000, 100_000_000
AGE_MIN, AGE_MAX = 18, 100
TARUN_THRESHOLD = 1_000_000      # above this, MUDRA Tarun Plus needs a repaid Tarun loan


def _t(en, hi, kn, ta, te):
    return dict(zip(LANGS, (en, hi, kn, ta, te)))


# Order of FIELDS is the order of questions.
FIELDS = {
    "sector": "choice", "loan_needed": "amount", "greenfield": "choice", "location": "choice", "age": "number",
    "gender": "choice", "category": "choice", "prior_tarun_repaid": "yesno", "in_default": "yesno",
}
SKIP_VALUE = {"gender": "UNDISCLOSED", "category": "GENERAL"}

QUESTIONS = {
    "sector": _t("What kind of work is your business: manufacturing, service, trading, or farm-related?",
                 "आपका काम किस तरह का है: निर्माण, सेवा, व्यापार, या खेती से जुड़ा?",
                 "ನಿಮ್ಮ ವ್ಯವಹಾರ ಯಾವ ರೀತಿಯದು: ತಯಾರಿಕೆ, ಸೇವೆ, ವ್ಯಾಪಾರ, ಅಥವಾ ಕೃಷಿ ಸಂಬಂಧಿತ?",
                 "உங்கள் தொழில் எந்த வகை: உற்பத்தி, சேவை, வர்த்தகம், அல்லது விவசாயம் சார்ந்ததா?",
                 "మీ వ్యాపారం ఏ రకం: తయారీ, సేవ, వర్తకం, లేదా వ్యవసాయ అనుబంధమా?"),
    "loan_needed": _t("How much money do you need?", "आपको कितना पैसा चाहिए?", "ನಿಮಗೆ ಎಷ್ಟು ಹಣ ಬೇಕು?",
                      "உங்களுக்கு எவ்வளவு பணம் வேண்டும்?", "మీకు ఎంత డబ్బు కావాలి?"),
    "greenfield": _t("Is this a new business, or already running?", "नया काम है या पहले से चल रहा है?",
                     "ಇದು ಹೊಸ ವ್ಯವಹಾರವೇ ಅಥವಾ ಈಗಾಗಲೇ ನಡೆಯುತ್ತಿದೆಯೇ?",
                     "இது புதிய தொழிலா, அல்லது ஏற்கனவே நடக்கிறதா?",
                     "ఇది కొత్త వ్యాపారమా, లేక ఇప్పటికే నడుస్తున్నదా?"),
    "location": _t("Is your business in a village or in a town or city?", "आपका काम गाँव में है या शहर में?",
                   "ನಿಮ್ಮ ವ್ಯವಹಾರ ಹಳ್ಳಿಯಲ್ಲಿದೆಯೇ ಅಥವಾ ಪಟ್ಟಣದಲ್ಲಿದೆಯೇ?",
                   "உங்கள் தொழில் கிராமத்தில் உள்ளதா, நகரத்தில் உள்ளதா?",
                   "మీ వ్యాపారం గ్రామంలో ఉందా, పట్టణంలో ఉందా?"),
    "age": _t("How old are you?", "आपकी उम्र कितनी है?", "ನಿಮ್ಮ ವಯಸ್ಸು ಎಷ್ಟು?", "உங்கள் வயது என்ன?", "మీ వయసు ఎంత?"),
    "gender": _t(
        "What is your gender? This is used only to check scheme eligibility. You can say skip.",
        "आपका लिंग क्या है? इसका उपयोग केवल योजना की पात्रता जाँचने के लिए होता है। आप 'छोड़ें' कह सकते हैं।",
        "ನಿಮ್ಮ ಲಿಂಗ ಯಾವುದು? ಇದನ್ನು ಯೋಜನೆಯ ಅರ್ಹತೆ ಪರಿಶೀಲಿಸಲು ಮಾತ್ರ ಬಳಸಲಾಗುತ್ತದೆ. ನೀವು 'ಬಿಡಿ' ಎನ್ನಬಹುದು.",
        "உங்கள் பாலினம் என்ன? இது திட்டத் தகுதியைச் சரிபார்க்க மட்டுமே பயன்படும். நீங்கள் 'தவிர்' என்று சொல்லலாம்.",
        "మీ లింగం ఏమిటి? ఇది పథక అర్హతను పరిశీలించడానికి మాత్రమే ఉపయోగిస్తాము. మీరు 'వదిలేయి' అనవచ్చు."),
    "category": _t(
        "Which social category are you in? This is used only to check scheme eligibility. You can say skip.",
        "आप किस सामाजिक वर्ग से हैं? इसका उपयोग केवल योजना की पात्रता जाँचने के लिए होता है। आप 'छोड़ें' कह सकते हैं।",
        "ನೀವು ಯಾವ ಸಾಮಾಜಿಕ ವರ್ಗಕ್ಕೆ ಸೇರಿದವರು? ಇದನ್ನು ಯೋಜನೆಯ ಅರ್ಹತೆ ಪರಿಶೀಲಿಸಲು ಮಾತ್ರ ಬಳಸಲಾಗುತ್ತದೆ. ನೀವು 'ಬಿಡಿ' ಎನ್ನಬಹುದು.",
        "நீங்கள் எந்த சமூகப் பிரிவைச் சேர்ந்தவர்? இது திட்டத் தகுதியைச் சரிபார்க்க மட்டுமே பயன்படும். நீங்கள் 'தவிர்' என்று சொல்லலாம்.",
        "మీరు ఏ సామాజిక వర్గానికి చెందినవారు? ఇది పథక అర్హతను పరిశీలించడానికి మాత్రమే ఉపయోగిస్తాము. మీరు 'వదిలేయి' అనవచ్చు."),
    "prior_tarun_repaid": _t(
        "Have you taken a MUDRA Tarun loan before and repaid it fully?",
        "क्या आपने पहले मुद्रा तरुण ऋण लेकर पूरा चुका दिया है?",
        "ನೀವು ಹಿಂದೆ ಮುದ್ರಾ ತರುಣ್ ಸಾಲ ಪಡೆದು ಪೂರ್ತಿಯಾಗಿ ತೀರಿಸಿದ್ದೀರಾ?",
        "நீங்கள் முன்பு முத்ரா தருண் கடன் வாங்கி முழுமையாகத் திருப்பிச் செலுத்தியுள்ளீர்களா?",
        "మీరు ఇంతకు ముందు ముద్రా తరుణ్ రుణం తీసుకుని పూర్తిగా తిరిగి చెల్లించారా?"),
    "in_default": _t(
        "Do you have any bank loan instalment unpaid for more than 90 days?",
        "क्या आपके किसी बैंक ऋण की कोई किस्त 90 दिन से अधिक समय से नहीं भरी गई है?",
        "ನಿಮ್ಮ ಯಾವುದಾದರೂ ಬ್ಯಾಂಕ್ ಸಾಲದ ಕಂತನ್ನು 90 ದಿನಗಳಿಗಿಂತ ಹೆಚ್ಚು ಕಾಲ ಕಟ್ಟದೆ ಬಿಟ್ಟಿದ್ದೀರಾ?",
        "ஏதேனும் வங்கிக் கடனின் தவணையை 90 நாட்களுக்கு மேலாகச் செலுத்தாமல் வைத்துள்ளீர்களா?",
        "మీ బ్యాంకు రుణ వాయిదా ఏదైనా 90 రోజులకు మించి చెల్లించకుండా ఉందా?"),
}

YESNO_LABELS = {True: _t("Yes", "हाँ", "ಹೌದು", "ஆம்", "అవును"), False: _t("No", "नहीं", "ಇಲ್ಲ", "இல்லை", "కాదు")}

# choice field -> value -> (displayed labels, extra spoken words/phrases separated by "|")
CHOICES = {
    "sector": {
        "manufacturing": (_t("Manufacturing", "निर्माण", "ತಯಾರಿಕೆ", "உற்பத்தி", "తయారీ"),
                          "factory|production|making|nirman|utpadan|विनिर्माण|उत्पादन|tayarike|ಉತ್ಪಾದನೆ|urpathi|utpatti|thayari|tayari|ఉత్పత్తి"),
        "service": (_t("Service", "सेवा", "ಸೇವೆ", "சேவை", "సేవ"), "services|seva|sewa|seve|sevai|సేవలు|सर्विस|ಸರ್ವಿಸ್|சர்வீஸ்|సర్వీస్"),
        "trading": (_t("Trading", "व्यापार", "ವ್ಯಾಪಾರ", "வர்த்தகம்", "వర్తకం"),
                    "trade|trader|shop|retail|vyapar|vyaapar|dukaan|dukan|दुकान|vyapara|angadi|ಅಂಗಡಿ|vyabaram|viyaparam|kadai|வியாபாரம்|கடை|vyaparam|dukanam|వ్యాపారం|దుకాణం"),
        "agri_allied": (_t("Farm-related work", "खेती से जुड़ा काम", "ಕೃಷಿ ಸಂಬಂಧಿತ", "விவசாயம் சார்ந்தது", "వ్యవసాయ అనుబంధం"),
                        "farm|farming|agriculture|agri|dairy|poultry|fishery|kheti|krishi|खेती|कृषि|डेयरी|ಕೃಷಿ|ಹೈನುಗಾರಿಕೆ|vivasayam|vivasaayam|விவசாயம்|vyavasayam|వ్యవసాయం|వ్యవసాయ"),
    },
    "greenfield": {
        True: (_t("New business", "नया काम", "ಹೊಸ ವ್ಯವಹಾರ", "புதிய தொழில்", "కొత్త వ్యాపారం"),
               "new|naya|नया|नई|hosa|ಹೊಸ|ಹೊಸದು|pudhu|pudhiya|puthiya|புதிய|புதிது|புதுசு|kotta|kottha|కొత్త|కొత్తది"),
        False: (_t("Already running", "पहले से चल रहा है", "ಈಗಾಗಲೇ ನಡೆಯುತ್ತಿದೆ", "ஏற்கனவே நடக்கிறது", "ఇప్పటికే నడుస్తోంది"),
                "running|already|existing|old|chal raha|chalu|purana|चल रहा|चालू|पुराना|nadeyutide|nadeyuttide|haleya|ನಡೆಯುತ್ತಿದೆ|ಹಳೆಯ|"
                "nadakkiradhu|nadakkudhu|pazhaya|நடக்கிறது|நடக்குது|நடப்பது|பழைய|nadustondi|nadustunnadi|paata|నడుస్తున్నది|నడుస్తోంది|నడుస్తుంది|పాత"),
    },
    "location": {
        "rural": (_t("Village", "गाँव", "ಹಳ್ಳಿ", "கிராமம்", "గ్రామం"),
                  "rural|gaon|gaav|gav|gramin|गांव|ग्रामीण|halli|halliyalli|grama|ಹಳ್ಳಿಯಲ್ಲಿ|ಗ್ರಾಮ|ಗ್ರಾಮೀಣ|gramam|kiramam|giramam|கிராமத்தில்|ooru|palle|గ్రామంలో|పల్లె|పల్లెటూరు"),
        "urban": (_t("Town or city", "शहर या कस्बा", "ಪಟ್ಟಣ ಅಥವಾ ನಗರ", "நகரம்", "పట్టణం లేదా నగరం"),
                  "urban|town|city|shahar|shehar|sheher|kasba|शहर|कस्बा|pattana|nagara|ಪಟ್ಟಣ|ಪಟ್ಟಣದಲ್ಲಿ|ನಗರ|ನಗರದಲ್ಲಿ|nagaram|pattanam|நகரத்தில்|பட்டணம்|టౌన్|సిటీ|పట్టణం|పట్టణంలో|నగరం|నగరంలో"),
    },
    "gender": {
        "FEMALE": (_t("Female", "महिला", "ಮಹಿಳೆ", "பெண்", "మహిళ"),
                   "woman|lady|mahila|aurat|stree|औरत|स्त्री|mahile|hennu|ಹೆಣ್ಣು|ಸ್ತ್ರೀ|penn|ponnu|பெண்மணி|aada|స్త్రీ|ఆడ"),
        "MALE": (_t("Male", "पुरुष", "ಪುರುಷ", "ஆண்", "పురుషుడు"),
                 "man|gents|purush|aadmi|admi|mard|आदमी|मर्द|purusha|ಗಂಡು|aan|aambala|ஆம்பளை|purushudu|maga|పురుష|మగ"),
        "OTHER": (_t("Other", "अन्य", "ಇತರೆ", "மற்றவை", "ఇతర"),
                  "transgender|anya|itare|ಇತರ|matravai|மற்றவர்|itara|ఇతరులు"),
        "UNDISCLOSED": (_t("Prefer not to say", "बताना नहीं चाहते", "ಹೇಳಲು ಇಷ್ಟವಿಲ್ಲ", "சொல்ல விரும்பவில்லை", "చెప్పదలచుకోలేదు"),
                        "undisclosed"),
    },
    "category": {
        "SC": (_t("Scheduled Caste (SC)", "अनुसूचित जाति (SC)", "ಪರಿಶಿಷ್ಟ ಜಾತಿ (SC)", "பட்டியல் சாதி (SC)", "షెడ్యూల్డ్ కులం (SC)"),
               "sc|s c|scheduled caste|अनुसूचित जाति|एससी|ಪರಿಶಿಷ್ಟ ಜಾತಿ|ಎಸ್‌ಸಿ|பட்டியல் சாதி|எஸ்சி|షెడ్యూల్డ్ కులం|ఎస్సీ"),
        "ST": (_t("Scheduled Tribe (ST)", "अनुसूचित जनजाति (ST)", "ಪರಿಶಿಷ್ಟ ಪಂಗಡ (ST)", "பட்டியல் பழங்குடி (ST)", "షెడ్యూల్డ్ తెగ (ST)"),
               "st|s t|scheduled tribe|अनुसूचित जनजाति|एसटी|ಪರಿಶಿಷ್ಟ ಪಂಗಡ|ಎಸ್‌ಟಿ|பட்டியல் பழங்குடி|எஸ்டி|షెడ్యూల్డ్ తెగ|ఎస్టీ"),
        "OBC": (_t("Other Backward Class (OBC)", "अन्य पिछड़ा वर्ग (OBC)", "ಇತರೆ ಹಿಂದುಳಿದ ವರ್ಗ (OBC)", "இதர பிற்படுத்தப்பட்டோர் (OBC)", "ఇతర వెనుకబడిన తరగతి (OBC)"),
                "obc|o b c|backward class|पिछड़ा वर्ग|ओबीसी|ಹಿಂದುಳಿದ ವರ್ಗ|ಒಬಿಸಿ|பிற்படுத்தப்பட்டோர்|ஓபிசி|వెనుకబడిన తరగతి|ఓబీసీ|బీసీ"),
        "MINORITY": (_t("Minority", "अल्पसंख्यक", "ಅಲ್ಪಸಂಖ್ಯಾತ", "சிறுபான்மையினர்", "మైనారిటీ"),
                     "alpasankhyak|alpasankhyata|sirupanmai|ಅಲ್ಪಸಂಖ್ಯಾತರು|சிறுபான்மை|అల్పసంఖ్యాక"),
        "GENERAL": (_t("General", "सामान्य", "ಸಾಮಾನ್ಯ", "பொதுப் பிரிவு", "జనరల్"),
                    "samanya|जनरल|ಜನರಲ್|pothu|பொது|ஜெனரல்|sadharana|సాధారణ"),
    },
}

SKIP_WORDS = ("skip|chodo|chhodo|chod do|छोड़ें|छोड़ दो|छोड़ो|bidi|bittubidi|ಬಿಡಿ|ಬಿಡು|ಬಿಟ್ಟುಬಿಡಿ|"
              "thavir|tavir|தவிர்|தவிர்க்கவும்|vadileyi|vadiley|వదిలేయి|వదిలేయండి")

# A choice is not selected if one of these is said outside the matched phrase ("not new", "hosa alla").
NEGATORS = set(tokens(
    "not no nope never isn aren don isnt arent dont wasn weren didn doesn hasn haven wasnt werent didnt doesnt hasnt havent "
    "nahi nahin nai mat नहीं नही ना मत illa alla beda ಇಲ್ಲ ಅಲ್ಲ ಬೇಡ "
    "illai இல்லை இல்ல அல்ல வேண்டாம் kaadu kadu ledu vaddu kaadandi ledandi కాదు లేదు వద్దు కాదండి లేదండి"))
# "no, city" while a read-back is pending: the leading "no" rejects the old value, the rest is the correction.
LEADING_NO = re.compile(r"\s*(?:%s)\s*[,.;:!।]" % "|".join(
    normalise(w) for w in "no nope nahi nahin नहीं illa alla ಇಲ್ಲ ಅಲ್ಲ illai இல்லை kaadu ledu కాదు లేదు".split()))
# A read-back is confirmed only by yes words plus these; anything else keeps the value pending.
FILLERS = set(tokens(
    "that s is it its this the absolutely please sir madam hai ho bilkul है हो बिल्कुल ide ಇದೆ thaan தான் andi అండి"))
VALUE_WORDS = set(tokens(
    "i am my age rs rupees rupee रुपये रुपए ರೂಪಾಯಿ ரூபாய் రూపాయలు years year old साल वर्ष ವರ್ಷ வயது సంవత్సరాలు " + " ".join(AND)))
CONFIRM_WORDS = set(tokens(" ".join(YES))) | FILLERS

# a skipped category is stored as GENERAL (no special-category benefit) but read back as what the owner did
NOT_GIVEN = _t("Not given", "नहीं बताया", "ತಿಳಿಸಿಲ್ಲ", "தெரிவிக்கவில்லை", "చెప్పలేదు")

CONFIRM = _t("{v}. Is this correct?", "{v}। क्या यह सही है?", "{v}. ಇದು ಸರಿಯೇ?", "{v}. இது சரியா?", "{v}. ఇది సరైనదేనా?")
YEARS = _t("{v} years", "{v} साल", "{v} ವರ್ಷ", "{v} வயது", "{v} సంవత్సరాలు")
SORRY = _t("Sorry, I did not understand.", "माफ़ कीजिए, मैं समझ नहीं पाया।", "ಕ್ಷಮಿಸಿ, ನನಗೆ ಅರ್ಥವಾಗಲಿಲ್ಲ.",
           "மன்னிக்கவும், எனக்குப் புரியவில்லை.", "క్షమించండి, నాకు అర్థం కాలేదు.")
OPTIONS_ARE = _t("Please choose one: {v}.", "इनमें से एक चुनें: {v}।", "ಇವುಗಳಲ್ಲಿ ಒಂದನ್ನು ಹೇಳಿ: {v}.",
                 "இவற்றில் ஒன்றைச் சொல்லுங்கள்: {v}.", "వీటిలో ఒకటి చెప్పండి: {v}.")
OR_SKIP = _t("Or say skip.", "या 'छोड़ें' कहें।", "ಅಥವಾ 'ಬಿಡಿ' ಎನ್ನಿ.", "அல்லது 'தவிர்' என்று சொல்லுங்கள்.", "లేదా 'వదిలేయి' అనండి.")
HINTS = {
    "loan_needed": _t("Please say an amount from {lo} to {hi}, for example 5 lakh.",
                      "{lo} से {hi} तक की रकम बताएँ, जैसे 5 लाख।",
                      "{lo} ರಿಂದ {hi} ವರೆಗಿನ ಮೊತ್ತ ಹೇಳಿ, ಉದಾಹರಣೆಗೆ 5 ಲಕ್ಷ.",
                      "{lo} முதல் {hi} வரை ஒரு தொகையைச் சொல்லுங்கள், உதாரணமாக 5 லட்சம்.",
                      "{lo} నుండి {hi} వరకు మొత్తం చెప్పండి, ఉదాహరణకు 5 లక్షలు."),
    "age": _t("Please say your age in numbers. The applicant must be {lo} to {hi} years old.",
              "अपनी उम्र अंकों में बताएँ। आवेदक की उम्र {lo} से {hi} साल होनी चाहिए।",
              "ನಿಮ್ಮ ವಯಸ್ಸನ್ನು ಅಂಕಿಗಳಲ್ಲಿ ಹೇಳಿ. ಅರ್ಜಿದಾರರ ವಯಸ್ಸು {lo} ರಿಂದ {hi} ವರ್ಷ ಇರಬೇಕು.",
              "உங்கள் வயதை எண்ணில் சொல்லுங்கள். விண்ணப்பதாரரின் வயது {lo} முதல் {hi} வரை இருக்க வேண்டும்.",
              "మీ వయసును అంకెల్లో చెప్పండి. దరఖాస్తుదారు వయసు {lo} నుండి {hi} సంవత్సరాలు ఉండాలి."),
}
SAY_YES_NO = _t("Please say yes or no.", "कृपया हाँ या नहीं कहें।", "ದಯವಿಟ್ಟು ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಹೇಳಿ.",
                "ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.", "దయచేసి అవును లేదా కాదు అని చెప్పండి.")
DONE = _t("Thank you. I have all your details.", "धन्यवाद। मुझे आपकी सारी जानकारी मिल गई है।",
          "ಧನ್ಯವಾದಗಳು. ನಿಮ್ಮ ಎಲ್ಲಾ ವಿವರಗಳು ಸಿಕ್ಕಿವೆ.", "நன்றி. உங்கள் விவரங்கள் அனைத்தும் கிடைத்தன.",
          "ధన్యవాదాలు. మీ వివరాలన్నీ అందాయి.")


# ---- state helpers

def new_state(lang: str) -> dict:
    if lang not in LANGS:
        raise ValueError(f"unsupported language: {lang!r}")
    return {"lang": lang, "answers": {}, "pending": None, "done": False}


def _tarun_applies(answers) -> bool:
    return answers.get("loan_needed", 0) > TARUN_THRESHOLD


def _next_unanswered(answers):
    return next((f for f in FIELDS if f not in answers), None)


def current_field(state):
    if state["pending"]:
        return state["pending"]["field"]
    return _next_unanswered(state["answers"])


def _commit(state):
    """Move the confirmed pending value into answers (mutates `state`, which is already a private copy)."""
    answers, field, value = state["answers"], state["pending"]["field"], state["pending"]["value"]
    was_asked = _tarun_applies(answers)
    answers[field] = value
    state["pending"] = None
    if field == "loan_needed":
        if not _tarun_applies(answers):
            answers["prior_tarun_repaid"] = False        # not asked
        elif not was_asked:
            answers.pop("prior_tarun_repaid", None)      # an automatic False must now be asked
    state["done"] = _next_unanswered(answers) is None


# ---- texts

def _rupees(n: int) -> str:
    """Indian grouping: 500000 -> ₹5,00,000."""
    s = str(n)
    head, tail = s[:-3], s[-3:]
    if head:
        tail = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    return "₹" + tail


def _options(field, lang) -> list:
    if field in CHOICES:
        return [{"value": v, "label": labels[lang]} for v, (labels, _) in CHOICES[field].items()]
    if FIELDS[field] == "yesno":
        return _yesno_options(lang)
    return []


def _yesno_options(lang) -> list:
    return [{"value": v, "label": labels[lang]} for v, labels in YESNO_LABELS.items()]


def _shown(field, value, lang) -> str:
    kind = FIELDS[field]
    if kind == "choice":
        return CHOICES[field][value][0][lang]
    if kind == "amount":
        return _rupees(value)
    if kind == "number":
        return YEARS[lang].format(v=value)
    return YESNO_LABELS[value][lang]


def _readback_text(state) -> str:
    lang, p = state["lang"], state["pending"]
    shown = NOT_GIVEN[lang] if p.get("skipped") else _shown(p["field"], p["value"], lang)
    return CONFIRM[lang].format(v=shown)


def _reply(kind, text, field=None, options=()):
    return {"type": kind, "text": text, "field": field, "options": list(options)}


def prompt(state) -> dict:
    """What the screen should show now: the question, the pending read-back, or the closing message."""
    lang, field = state["lang"], current_field(state)
    if field is None:
        return {"field": None, "kind": None, "text": DONE[lang], "options": [], "done": True}
    if state["pending"]:
        text, options = _readback_text(state), _yesno_options(lang)
    else:
        text, options = QUESTIONS[field][lang], _options(field, lang)
    return {"field": field, "kind": FIELDS[field], "text": text, "options": options, "done": False}


def _ask(state) -> dict:
    p = prompt(state)
    return _reply("done" if p["done"] else "question", p["text"], p["field"], p["options"])


def _readback(state) -> dict:
    return _reply("readback", _readback_text(state), state["pending"]["field"], _yesno_options(state["lang"]))


def _retry(state) -> dict:
    lang, field = state["lang"], current_field(state)
    if state["pending"]:
        text = " ".join((SORRY[lang], _readback_text(state), SAY_YES_NO[lang]))
        return _reply("retry", text, field, _yesno_options(lang))
    options = _options(field, lang)
    if FIELDS[field] == "yesno":
        hint = SAY_YES_NO[lang]
    elif options:
        hint = OPTIONS_ARE[lang].format(v=", ".join(o["label"] for o in options))
        if field in SKIP_VALUE:
            hint += " " + OR_SKIP[lang]
    elif field == "loan_needed":
        hint = HINTS[field][lang].format(lo=_rupees(AMOUNT_MIN), hi=_rupees(AMOUNT_MAX))
    else:
        hint = HINTS[field][lang].format(lo=AGE_MIN, hi=AGE_MAX)
    return _reply("retry", SORRY[lang] + " " + hint, field, options)


# ---- parsing

def _spans(toks, phrases):
    """(start, end) of every whole-word occurrence of any phrase in `toks`."""
    found = []
    for phrase in phrases:
        p = tokens(phrase)
        found += [(i, i + len(p)) for i in range(len(toks) - len(p) + 1) if toks[i:i + len(p)] == p]
    return found


def _negated(toks, spans) -> bool:
    return any(t in NEGATORS and not any(a <= i < b for a, b in spans) for i, t in enumerate(toks))


def _phrases(field, value):
    labels, extra = CHOICES[field][value]
    return [*labels.values(), *extra.split("|"), *([value] if isinstance(value, str) else [])]


def _parse_choice(field, text):
    toks = tokens(text)
    hits = []
    for value in CHOICES[field]:
        hits += [(span, value) for span in _spans(toks, _phrases(field, value))]
    if _negated(toks, [span for span, _ in hits]):
        return None
    # a match inside a longer one does not count ("other" inside "other backward class")
    values = {v for (a, b), v in hits
              if not any(c <= a and b <= d and d - c > b - a for (c, d), _ in hits)}
    return values.pop() if len(values) == 1 else None


def _pending(field, value, text) -> dict:
    pending = {"field": field, "value": value}
    if field == "category" and value == SKIP_VALUE[field] and _spans(tokens(text), SKIP_WORDS.split("|")):
        pending["skipped"] = True
    return pending


def _parse(field, text):
    """The value spoken for `field`, or None if it is missing, ambiguous or out of range."""
    if field in SKIP_VALUE:
        toks = tokens(text)
        skip = _spans(toks, SKIP_WORDS.split("|"))
        if skip:
            return None if _negated(toks, skip) else SKIP_VALUE[field]
    kind = FIELDS[field]
    if kind == "choice":
        return _parse_choice(field, text)
    if kind == "amount":
        value = parse_amount(text)
        return value if value is not None and AMOUNT_MIN <= value <= AMOUNT_MAX else None
    if kind == "number":
        numbers = re.findall(r"\d+(?:\.\d+)?", normalise(text))
        if len(numbers) != 1 or not re.fullmatch(r"\d{1,3}", numbers[0]):
            return None
        return int(numbers[0]) if AGE_MIN <= int(numbers[0]) <= AGE_MAX else None
    return parse_yes_no(text)


def _is_confirmation(field, value, text) -> bool:
    """True only if the whole utterance says yes, optionally repeating the pending value."""
    toks = tokens(text)
    if parse_yes_no(text) is not True or "?" in text or toks[0] in ("is", "क्या"):
        return False
    allowed = CONFIRM_WORDS
    if FIELDS[field] != "yesno" and _parse(field, text) == value:        # the value is repeated
        if FIELDS[field] == "choice":
            phrases = _phrases(field, value)
            if field in SKIP_VALUE and value == SKIP_VALUE[field]:
                phrases += SKIP_WORDS.split("|")
            said = {i for a, b in _spans(toks, phrases) for i in range(a, b)}
            toks = [t for i, t in enumerate(toks) if i not in said]
        else:
            toks = [t for t in toks if not (t.isdecimal() or unit_scale(t) != 1)]
        allowed = allowed | VALUE_WORDS
    return all(t in allowed for t in toks)


# ---- transitions

def turn(state, text: str):
    """One utterance (or tapped label) -> (new_state, reply). `state` is not modified."""
    state = copy.deepcopy(state)
    field = current_field(state)
    if field is None:
        return state, _ask(state)

    pending = state["pending"]
    if pending is None:
        value = _parse(field, text)
        if value is None:
            return state, _retry(state)
        state["pending"] = _pending(field, value, text)
        return state, _readback(state)

    # For a yes/no field, "yes"/"no" can only mean confirm/reject.
    value = None
    if FIELDS[field] != "yesno":
        lead = LEADING_NO.match(normalise(text))
        value = _parse(field, normalise(text)[lead.end():] if lead else text)
    confirmed = (value is None or value == pending["value"]) and _is_confirmation(field, pending["value"], text)
    if value is not None and not confirmed:
        state["pending"] = _pending(field, value, text)             # the owner corrects themselves
        return state, _readback(state)
    if value is None and FIELDS[field] in ("amount", "number") and re.search(r"\d", text):
        return state, _retry(state)                                  # never act on an unreadable number
    if confirmed:
        _commit(state)
    elif parse_yes_no(text) is False:
        state["pending"] = None
        state["done"] = _next_unanswered(state["answers"]) is None
    else:
        return state, _retry(state)
    return state, _ask(state)


def _valid(field, value):
    """`value` in stored form, or ValueError."""
    kind = FIELDS[field]
    if kind == "choice":
        # type check as well: 1 == True, and an LLM may send either
        if any(type(value) is type(v) and value == v for v in CHOICES[field]):
            return value
    elif kind == "yesno":
        if isinstance(value, bool):
            return value
    elif type(value) is int or (type(value) is float and value.is_integer()):
        lo, hi = (AMOUNT_MIN, AMOUNT_MAX) if kind == "amount" else (AGE_MIN, AGE_MAX)
        if lo <= value <= hi:
            return int(value)
    raise ValueError(f"invalid value for {field}")


def set_answer(state, field: str, value) -> dict:
    """Validated direct set (tap input or model extraction). The value becomes pending and still needs a yes."""
    if not isinstance(field, str) or field not in FIELDS:
        raise ValueError(f"unknown field: {field!r}")
    if field == "prior_tarun_repaid" and not _tarun_applies(state["answers"]):
        raise ValueError("prior_tarun_repaid is only asked for loans above the Tarun limit")
    value = _valid(field, value)
    state = copy.deepcopy(state)
    state["pending"] = {"field": field, "value": value}
    state["done"] = False
    return state


def profile_kwargs(state) -> dict:
    if not state["done"]:
        raise ValueError("profile is not complete")
    return {f: state["answers"][f] for f in FIELDS}
