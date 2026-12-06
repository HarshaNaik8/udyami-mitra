import copy, json, os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import dialog
from msme_credit import intake, matcher
from msme_credit.matcher import Profile

LANGS = ("en", "hi", "kn", "ta", "te")
FIELDS = ("sector", "loan_needed", "greenfield", "location", "age", "gender", "category", "prior_tarun_repaid", "in_default")


def say(state, *texts):
    reply = None
    for t in texts:
        state, reply = dialog.turn(state, t)
    return state, reply


def at(field, lang="en", loan="5 lakh"):
    """A state whose current question is `field`."""
    s = dialog.new_state(lang)
    answers = {"sector": "service", "loan_needed": loan, "greenfield": "new", "location": "rural",
               "age": "30", "gender": "female", "category": "obc", "prior_tarun_repaid": "yes", "in_default": "no"}
    while dialog.current_field(s) != field:
        s, _ = say(s, answers[dialog.current_field(s)], "yes")
    return s


class HappyPath(unittest.TestCase):
    def run_flow(self, lang, answers, yes):
        s = dialog.new_state(lang)
        self.assertEqual(s, {"lang": lang, "answers": {}, "pending": None, "done": False})
        for field, text in answers:
            self.assertEqual(dialog.current_field(s), field)
            s, r = dialog.turn(s, text)
            self.assertEqual((r["type"], r["field"]), ("readback", field), text)
            self.assertNotIn(field, s["answers"])          # nothing stored before confirmation
            s, r = dialog.turn(s, yes)
            self.assertIn(field, s["answers"])
            self.assertIn(r["type"], ("question", "done"))
        self.assertEqual(r["type"], "done")
        self.assertIsNone(r["field"])
        self.assertEqual(r["options"], [])
        self.assertTrue(s["done"])
        self.assertIsNone(dialog.current_field(s))
        self.assertTrue(dialog.prompt(s)["done"])
        return s

    def test_english(self):
        s = self.run_flow("en", [("sector", "manufacturing"), ("loan_needed", "5 lakh"), ("greenfield", "it is a new business"),
                                 ("location", "village"), ("age", "34 years"), ("gender", "female"), ("category", "OBC"),
                                 ("in_default", "no")], "yes")
        self.assertEqual(dialog.profile_kwargs(s), dict(
            sector="manufacturing", loan_needed=500_000, greenfield=True, location="rural", age=34,
            gender="FEMALE", category="OBC", prior_tarun_repaid=False, in_default=False))

    def test_kannada(self):
        s = self.run_flow("kn", [("sector", "ತಯಾರಿಕೆ"), ("loan_needed", "೫ ಲಕ್ಷ"), ("greenfield", "ಹೊಸ ವ್ಯವಹಾರ"),
                                 ("location", "ಹಳ್ಳಿ"), ("age", "೩೪"), ("gender", "ಮಹಿಳೆ"), ("category", "ಹಿಂದುಳಿದ ವರ್ಗ"),
                                 ("in_default", "ಇಲ್ಲ")], "ಹೌದು")
        k = dialog.profile_kwargs(s)
        self.assertEqual((k["sector"], k["loan_needed"], k["age"], k["gender"], k["category"], k["in_default"]),
                         ("manufacturing", 500_000, 34, "FEMALE", "OBC", False))

    def test_profile_builds(self):
        s = self.run_flow("en", [("sector", "trading"), ("loan_needed", "50 thousand"), ("greenfield", "already running"),
                                 ("location", "city"), ("age", "40"), ("gender", "male"), ("category", "general"),
                                 ("in_default", "no")], "yes")
        p = Profile(**dialog.profile_kwargs(s))
        self.assertTrue(matcher.assert_all_cited(matcher.match(p)))

    def test_profile_kwargs_needs_done(self):
        with self.assertRaises(ValueError): dialog.profile_kwargs(dialog.new_state("en"))
        with self.assertRaises(ValueError): dialog.profile_kwargs(at("in_default"))

    def test_unknown_language(self):
        with self.assertRaises(ValueError): dialog.new_state("fr")


class Confirmation(unittest.TestCase):
    def test_correction_while_pending(self):
        s, _ = say(at("loan_needed"), "5 lakh")
        s, r = dialog.turn(s, "no, 6 lakh")
        self.assertEqual(r["type"], "readback")
        self.assertIn("₹6,00,000", r["text"])
        s, _ = dialog.turn(s, "yes")
        self.assertEqual(s["answers"]["loan_needed"], 600_000)

    def test_same_value_with_yes_confirms(self):
        s, _ = say(at("age"), "34", "yes, 34")
        self.assertEqual(s["answers"]["age"], 34)

    def test_reject(self):
        s0 = at("sector")
        s, r = say(s0, "service", "no")
        self.assertEqual((r["type"], r["field"]), ("question", "sector"))
        self.assertIsNone(s["pending"])
        self.assertNotIn("sector", s["answers"])
        self.assertEqual(r["text"], dialog.prompt(s0)["text"])

    def test_unparseable(self):
        s, r = dialog.turn(at("sector"), "banana")
        self.assertEqual((r["type"], r["field"]), ("retry", "sector"))
        self.assertIsNone(s["pending"])
        for o in r["options"]: self.assertIn(o["label"], r["text"])
        self.assertEqual(len(r["options"]), 4)

    def test_unparseable_while_pending_keeps_pending(self):
        s, _ = say(at("sector"), "service")
        s2, r = dialog.turn(s, "hmm")
        self.assertEqual(r["type"], "retry")
        self.assertEqual(s2["pending"], s["pending"])
        self.assertEqual([o["value"] for o in r["options"]], [True, False])

    def test_bad_number_while_pending_does_not_confirm(self):
        s, _ = say(at("loan_needed"), "5 lakh")
        s2, r = dialog.turn(s, "ok 50")
        self.assertEqual(r["type"], "retry")
        self.assertNotIn("loan_needed", s2["answers"])

    def test_ambiguous_choice(self):
        _, r = dialog.turn(at("location"), "village or city")
        self.assertEqual(r["type"], "retry")

    def test_yesno_field(self):
        s, r = say(at("in_default"), "yes")
        self.assertEqual(r["type"], "readback")
        s, r = dialog.turn(s, "yes")
        self.assertTrue(s["answers"]["in_default"])

    def test_turn_never_mutates(self):
        for s in (at("sector"), say(at("sector"), "service")[0]):
            before = copy.deepcopy(s)
            for t in ("service", "yes", "no", "zzz"):
                dialog.turn(s, t)
                self.assertEqual(s, before)

    def test_turn_after_done(self):
        s, _ = say(at("in_default"), "no", "yes")
        s2, r = dialog.turn(s, "manufacturing")
        self.assertEqual((r["type"], s2), ("done", s))


class Limits(unittest.TestCase):
    def test_age_range(self):
        for bad in ("17", "101", "1" * 5000, "30.5", "18 or 19", "old"):
            s, r = dialog.turn(at("age"), bad)
            self.assertEqual(r["type"], "retry", bad[:10])
            self.assertIsNone(s["pending"])
        for ok in ("18", "100", "౪౫"):
            self.assertEqual(dialog.turn(at("age"), ok)[1]["type"], "readback", ok)

    def test_amount_range(self):
        for bad in ("500", "11 crore", "9" * 400, "5 or 6 lakh"):
            self.assertEqual(dialog.turn(at("loan_needed"), bad)[1]["type"], "retry", bad[:10])
        for ok, v in (("1000", 1000), ("10 crore", 100_000_000)):
            self.assertEqual(dialog.turn(at("loan_needed"), ok)[0]["pending"]["value"], v)

    def test_amount_forms(self):
        for text, v in (("5 लाख", 500_000), ("5 లక్షలు", 500_000), ("5 లక్ష", 500_000), ("5 லட்சம்", 500_000),
                        ("50 వేల", 50_000), ("50 ஆயிரம்", 50_000), ("50 हज़ार", 50_000), ("2 कोटी रुपये", None),
                        ("₹5,00,000", 500_000), ("5,00,000", 500_000), ("1 lakh 50 thousand", 150_000),
                        ("50k", 50_000), ("2 కోట్లు", 20_000_000), ("2 கோடி", 20_000_000)):
            if v is not None:
                self.assertEqual(intake.parse_amount(text), v, text)

    def test_leading_decimal_point(self):
        self.assertEqual(intake.parse_amount(".5 lakh"), 50_000)
        self.assertEqual(intake.parse_amount("Rs.5 lakh"), 500_000)

    def test_indian_grouping(self):
        for text, shown in (("5 lakh", "₹5,00,000"), ("1000", "₹1,000"), ("10 crore", "₹10,00,00,000"),
                            ("12,34,567", "₹12,34,567")):
            self.assertIn(shown, dialog.turn(at("loan_needed"), text)[1]["text"])


class Tarun(unittest.TestCase):
    def test_not_asked_at_or_below_ten_lakh(self):
        s = at("in_default", loan="10 lakh")
        self.assertIs(s["answers"]["prior_tarun_repaid"], False)

    def test_asked_above_ten_lakh(self):
        s = at("prior_tarun_repaid", loan="15 lakh")
        self.assertNotIn("prior_tarun_repaid", s["answers"])
        s, r = say(s, "yes", "yes")
        self.assertIs(s["answers"]["prior_tarun_repaid"], True)
        self.assertEqual(r["field"], "in_default")

    def test_editing_amount_re_evaluates(self):
        s, _ = say(at("in_default"), "no", "yes")
        s = dialog.set_answer(s, "loan_needed", 1_500_000)
        self.assertFalse(s["done"])
        s, r = dialog.turn(s, "yes")
        self.assertEqual((r["field"], s["done"]), ("prior_tarun_repaid", False))
        s, _ = say(s, "yes", "yes")
        self.assertTrue(s["done"])
        s, _ = say(dialog.set_answer(s, "loan_needed", 200_000), "yes")
        self.assertIs(s["answers"]["prior_tarun_repaid"], False)
        self.assertTrue(s["done"])


class Skip(unittest.TestCase):
    WORDS = ("skip", "छोड़ें", "ಬಿಡಿ", "தவிர்", "వదిలేయి")

    def test_skip_words(self):
        for field, stored in (("gender", "UNDISCLOSED"), ("category", "GENERAL")):
            for w in self.WORDS:
                s, r = dialog.turn(at(field), w)
                self.assertEqual(r["type"], "readback", w)
                self.assertNotIn(field, s["answers"])
                s, _ = dialog.turn(s, "yes")
                self.assertEqual(s["answers"][field], stored, w)

    def test_cannot_skip_required(self):
        for field in ("sector", "loan_needed", "age", "location", "greenfield", "in_default"):
            self.assertEqual(dialog.turn(at(field), "skip")[1]["type"], "retry", field)

    def test_sensitive_questions_explain(self):
        only = {"en": "only", "hi": "केवल", "kn": "ಮಾತ್ರ", "ta": "மட்டுமே", "te": "మాత్రమే"}
        skip = dict(zip(LANGS, self.WORDS))
        for field in ("gender", "category"):
            for lang in LANGS:
                text = dialog.prompt(at(field, lang))["text"]
                self.assertIn(only[lang], text)
                self.assertIn(skip[lang], text)


class SetAnswer(unittest.TestCase):
    def test_pending_needs_confirm(self):
        s0 = at("sector")
        before = copy.deepcopy(s0)
        s = dialog.set_answer(s0, "sector", "trading")
        self.assertEqual(s0, before)
        self.assertEqual(s["pending"], {"field": "sector", "value": "trading"})
        self.assertNotIn("sector", s["answers"])
        self.assertIn("Is this correct?", dialog.prompt(s)["text"])
        s, _ = dialog.turn(s, "yes")
        self.assertEqual(s["answers"]["sector"], "trading")

    def test_rejects_invalid(self):
        s = dialog.new_state("en")
        for field, value in (("nope", 1), ("sector", "mining"), ("sector", ["service"]), ("loan_needed", 999),
                             ("loan_needed", "5 lakh"), ("loan_needed", True), ("loan_needed", 5000.5),
                             ("loan_needed", float("inf")), ("age", 17), ("age", 101), ("greenfield", 1),
                             ("in_default", "no"), ("gender", None), ("prior_tarun_repaid", True)):
            with self.assertRaises(ValueError, msg=(field, value)):
                dialog.set_answer(s, field, value)

    def test_non_string_field(self):
        with self.assertRaises(ValueError): dialog.set_answer(dialog.new_state("en"), ["sector"], "service")

    def test_rejected_edit_keeps_confirmed_answer(self):
        s, _ = say(at("in_default"), "no", "yes")
        s2, r = dialog.turn(dialog.set_answer(s, "age", 50), "no")
        self.assertEqual((r["type"], s2), ("done", s))

    def test_accepts_integral_float(self):
        s = dialog.set_answer(dialog.new_state("en"), "loan_needed", 500000.0)
        self.assertIs(type(s["pending"]["value"]), int)


class Languages(unittest.TestCase):
    def all_prompts(self, lang):
        loan = "15 lakh"
        for field in FIELDS:
            yield field, at(field, lang, loan)

    def test_constants(self):
        self.assertEqual(dialog.LANGS, LANGS)

    def test_every_text_in_all_languages(self):
        seen = {}
        for lang in LANGS:
            for field, s in self.all_prompts(lang):
                p = dialog.prompt(s)
                self.assertEqual((p["field"], p["done"]), (field, False))
                self.assertIn(p["kind"], ("choice", "amount", "number", "yesno"))
                _, retry = dialog.turn(s, "qqq")
                value = {"choice": p["options"][0]["value"] if p["options"] else None,
                         "amount": 1_500_000, "number": 30, "yesno": True}[p["kind"]]
                pending = dialog.set_answer(s, field, value)
                readback = dialog.prompt(pending)["text"]
                _, unsure = dialog.turn(pending, "qqq")
                texts = [p["text"], retry["text"], readback, unsure["text"]] + [o["label"] for o in p["options"]]
                for t in texts: self.assertTrue(t.strip())
                seen.setdefault(field, []).append((p["text"], retry["text"], readback, unsure["text"]))
            done, _ = say(at("in_default", lang), dialog.prompt(at("in_default", lang))["options"][1]["label"],
                          dialog.prompt(at("in_default", lang))["options"][0]["label"])
            seen.setdefault("done", []).append((dialog.prompt(done)["text"],))
        for field, rows in seen.items():
            self.assertEqual(len(rows), 5)
            for column in zip(*rows):
                self.assertEqual(len(set(column)), 5, (field, column))

    def test_every_displayed_label_parses(self):
        for lang in LANGS:
            for field, s in self.all_prompts(lang):
                for o in dialog.prompt(s)["options"]:
                    s2, r = dialog.turn(s, o["label"])
                    self.assertEqual(r["type"], "readback", (lang, field, o["label"]))
                    self.assertEqual(s2["pending"]["value"], o["value"], (lang, field, o["label"]))
                    yes = r["options"][0]["label"]
                    s3, _ = dialog.turn(s2, yes)
                    if field not in s3["answers"]:
                        self.fail(f"confirm label {yes!r} not accepted for {lang} {field}")

    def test_native_and_romanised_words(self):
        cases = {
            "sector": [("सेवा", "service"), ("vyapar", "trading"), ("ಕೃಷಿ", "agri_allied"), ("உற்பத்தி", "manufacturing"), ("సేవ", "service")],
            "greenfield": [("naya kaam hai", True), ("पहले से चल रहा है", False), ("hosa", True), ("புதிய", True), ("కొత్త", True)],
            "location": [("gaon", "rural"), ("शहर", "urban"), ("ಹಳ್ಳಿಯಲ್ಲಿ", "rural"), ("கிராமம்", "rural"), ("పట్టణం", "urban")],
            "gender": [("mahila", "FEMALE"), ("पुरुष", "MALE"), ("பெண்", "FEMALE"), ("పురుషుడు", "MALE")],
            "category": [("S.C.", "SC"), ("scheduled tribe", "ST"), ("अल्पसंख्यक", "MINORITY"), ("ओबीसी", "OBC")],
        }
        for field, pairs in cases.items():
            s = at(field)
            for text, value in pairs:
                s2, r = dialog.turn(s, text)
                self.assertEqual(r["type"], "readback", text)
                self.assertEqual(s2["pending"]["value"], value, text)

    def test_yes_no_words(self):
        for w in ("yes", "haan", "हाँ", "हां", "ಹೌದು", "ஆம்", "ஆமாம்", "అవును", "avunu"):
            self.assertIs(intake.parse_yes_no(w), True, w)
        for w in ("no", "nahi", "नहीं", "ಇಲ್ಲ", "இல்லை", "కాదు", "లేదు", "not correct", "सही नहीं"):
            self.assertIs(intake.parse_yes_no(w), False, w)

    def test_no_never_inside_a_word(self):
        for w in ("know", "nobody knows", "november", "north", "ಇಲ್ಲಿ"):
            self.assertIsNone(intake.parse_yes_no(w), w)
        s, _ = say(at("sector"), "service")
        s2, r = dialog.turn(s, "I know")
        self.assertEqual((r["type"], s2["pending"]), ("retry", s["pending"]))


class ReviewRound1(unittest.TestCase):
    def test_only_a_plain_confirmation_commits(self):
        pending, _ = say(at("loan_needed"), "5 lakh")
        for text in ("ok two lakh", "yes but make it two lakh", "right, actually fifty thousand", "wait is that right",
                     "ok wait", "is that right", "yes?", "हाँ लेकिन दो लाख", "ಸರಿ ಆದರೆ ಎರಡು ಲಕ್ಷ"):
            s, r = dialog.turn(pending, text)
            self.assertEqual(r["type"], "retry", text)
            self.assertEqual((s["pending"], s["answers"]), (pending["pending"], pending["answers"]), text)

    def test_confirmations_with_fillers_commit(self):
        pending, _ = say(at("loan_needed"), "5 lakh")
        for text in ("yes", "ok", "yes that is correct", "that's right", "haan ji", "हाँ सही है", "ಹೌದು ಸರಿ",
                     "ஆம் சரி", "అవును అండి", "yes 5 lakh", "yes, ₹5,00,000", "ಹೌದು, 5 ಲಕ್ಷ", "yes 5 lakh rupees"):
            s, _ = dialog.turn(pending, text)
            self.assertEqual(s["answers"].get("loan_needed"), 500_000, text)
        for field, first, again in (("location", "village", "yes village"), ("age", "34", "yes I am 34 years old"),
                                    ("gender", "skip", "yes skip"), ("in_default", "no", "yes that is right")):
            s, _ = say(at(field), first, again)
            self.assertIn(field, s["answers"], again)

    def test_unsure_is_not_no(self):
        for text in ("pata nahi", "पता नहीं", "नहीं पता", "not sure", "no idea", "don't know", "I don’t know", "do not know",
                     "ಗೊತ್ತಿಲ್ಲ", "ಇಲ್ಲ ಗೊತ್ತಿಲ್ಲ", "gottu illa", "தெரியாது", "இல்லை தெரியவில்லை", "theriyadhu",
                     "తెలియదు", "లేదు తెలీదు", "teliyadu"):
            self.assertIsNone(intake.parse_yes_no(text), text)
            s, r = dialog.turn(at("in_default"), text)
            self.assertEqual((r["type"], s["pending"]), ("retry", None), text)

    def test_negated_choice_is_not_selected(self):
        for field, text in (("greenfield", "it is not new"), ("greenfield", "naya nahi hai"), ("greenfield", "hosa alla"),
                            ("greenfield", "புதிய தொழில் இல்லை"), ("greenfield", "కొత్త కాదు"), ("greenfield", "नया नहीं है"),
                            ("greenfield", "it isn't new"), ("category", "I am not SC"), ("location", "not a village"),
                            ("gender", "not a man"), ("gender", "don't skip")):
            s, r = dialog.turn(at(field), text)
            self.assertEqual((r["type"], s["pending"]), ("retry", None), text)

    def test_negator_inside_a_label_is_fine(self):
        for text in ("prefer not to say", "बताना नहीं चाहते"):
            self.assertEqual(dialog.turn(at("gender"), text)[0]["pending"]["value"], "UNDISCLOSED", text)

    def test_choice_correction_after_leading_no(self):
        pending, _ = say(at("location"), "village")
        self.assertEqual(dialog.turn(pending, "no, city")[0]["pending"]["value"], "urban")
        for text in ("not a village", "no, not city"):
            s, r = dialog.turn(pending, text)
            self.assertEqual((r["type"], s["pending"]), ("question", None), text)

    def test_amount_sums_only_adjacent_groups(self):
        for text in ("not 5 lakh, 50 thousand", "5 lakh, 50 thousand", "5 lakh not 50 thousand",
                     "5 lakh नहीं 50 हज़ार", "5 lakh or 50 thousand", "5 lakh. 50 thousand"):
            self.assertIsNone(intake.parse_amount(text), text)
        for text in ("1 lakh 50 thousand", "1 lakh and 50 thousand", "1 लाख और 50 हज़ार", "1 ಲಕ್ಷ ಮತ್ತು 50 ಸಾವಿರ",
                     "1 லட்சம் மற்றும் 50 ஆயிரம்", "1 లక్ష మరియు 50 వేలు", "1lakh 50k"):
            self.assertEqual(intake.parse_amount(text), 150_000, text)
        self.assertEqual(intake.parse_amount("5,00,000"), 500_000)
        self.assertEqual(intake.parse_amount("no, 6 lakh"), 600_000)


class FinalReview(unittest.TestCase):
    def test_fraction_words_are_asked_again(self):
        for text in ("saade 5 lakh", "sade 5 lakh", "साढ़े 5 लाख", "sawa 5 lakh", "सवा 5 लाख", "paune 2 lakh", "पौने 2 लाख",
                     "dedh 1 lakh", "डेढ़ 1 लाख", "dhai 2 lakh", "ढाई 2 लाख", "saade5 lakh", "5 lakh and a half",
                     "5 ಲಕ್ಷ ಅರ್ಧ", "5 லட்சம் அரை", "5 లక్షల అర", "5 లక్షన్నర"):
            self.assertIsNone(intake.parse_amount(text), text)
            self.assertEqual(dialog.turn(at("loan_needed"), text)[1]["type"], "retry", text)
        # words that only look similar
        self.assertEqual(intake.parse_amount("5 ಲಕ್ಷ ವರೆಗೆ"), 500_000)
        self.assertEqual(intake.parse_amount("5 savira"), 5000)

    def test_only_real_digit_grouping(self):
        for text in ("5,5 lakh", "2,50 thousand", "50,00", "1,000,00", "5,0000", "12,3456"):
            self.assertIsNone(intake.parse_amount(text), text)
        for text, value in (("5,00,000", 500_000), ("500,000", 500_000), ("1,00,00,000", 10_000_000),
                            ("10,000,000", 10_000_000), ("Rs 75,000.", 75_000), ("1,500 thousand", 1_500_000)):
            self.assertEqual(intake.parse_amount(text), value, text)

    def test_more_negators(self):
        for text in ("it wasn't new", "it wasnt new", "we weren't new", "werent new", "didn't start new", "didnt new",
                     "it doesn't look new", "doesnt new", "hasn't been new", "hasnt new", "haven't any new", "havent new",
                     "కొత్తది కాదండి", "కొత్తది లేదండి", "kotta kaadandi", "kotta ledandi"):
            s, r = dialog.turn(at("greenfield"), text)
            self.assertEqual((r["type"], s["pending"]), ("retry", None), text)

    def test_default_question_is_about_missed_instalments(self):
        texts = dialog.QUESTIONS["in_default"]
        for lang, text in texts.items():
            self.assertIn("90", text, lang)
        self.assertNotIn("बकाया", texts["hi"])
        self.assertNotIn("ಬಾಕಿ", texts["kn"])

    def test_skipped_category_reads_back_as_not_given(self):
        for lang, skip, shown in (("en", "skip", "Not given"), ("hi", "छोड़ें", "नहीं बताया"), ("kn", "ಬಿಡಿ", "ತಿಳಿಸಿಲ್ಲ"),
                                  ("ta", "தவிர்", "தெரிவிக்கவில்லை"), ("te", "వదిలేయి", "చెప్పలేదు")):
            s, r = dialog.turn(at("category", lang=lang), skip)
            self.assertTrue(r["text"].startswith(shown), r["text"])
            self.assertEqual(dialog.prompt(s)["text"], r["text"])          # also after a reload
            self.assertEqual(s["pending"]["value"], "GENERAL")
        s, _ = say(at("category"), "skip", "yes")
        self.assertEqual(s["answers"]["category"], "GENERAL")
        self.assertTrue(dialog.turn(at("category"), "general")[1]["text"].startswith("General"))
        pending, _ = say(at("category"), "skip")
        self.assertTrue(dialog.turn(pending, "general")[1]["text"].startswith("General"))
        self.assertTrue(dialog.turn(pending, "no, skip")[1]["text"].startswith("Not given"))
        pending, _ = say(at("category"), "obc")
        self.assertTrue(dialog.turn(pending, "no, skip")[1]["text"].startswith("Not given"))


class Json(unittest.TestCase):
    def test_round_trip_mid_flow(self):
        s = dialog.new_state("ta")
        for text in ("சேவை", "ஆம்", "5 லட்சம்", "ஆம்", "புதிய", "ஆம்"):
            s, _ = dialog.turn(s, text)
            back = json.loads(json.dumps(s))
            self.assertEqual(back, s)
            self.assertEqual(dialog.prompt(back), dialog.prompt(s))
        self.assertEqual(dialog.current_field(s), "location")


if __name__ == "__main__":
    unittest.main()
