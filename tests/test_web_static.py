"""Static checks of web/: every referenced file exists, CSP-safe markup and scripts, complete translations,
and the outbox replay rules (with node, when it is installed)."""
import json, os, re, shutil, subprocess, sys, tempfile, unittest
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import dialog
from app.server import TYPES
from app.service import CaseService
from app.store import Store
from test_service import ANSWERS, CSV

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
NODE = shutil.which("node")
HTML = sorted(WEB.glob("*.html"))
JS = sorted(WEB.glob("*.js"))
SOURCES = HTML + JS + sorted(WEB.glob("*.css")) + sorted(WEB.glob("*.svg")) + sorted(WEB.glob("*.webmanifest"))
NAMESPACE = "http://www.w3.org/2000/svg"          # an XML name, never fetched


def read(path):
    return path.read_text(encoding="utf-8")


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags, self.inline_script, self._script = [], [], False
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._script = tag == "script"

    def handle_endtag(self, tag):
        self._script = False

    def handle_data(self, data):
        if self._script and data.strip():
            self.inline_script.append(data)

    def references(self):
        return [value for _, attrs in self.tags for name, value in attrs.items() if name in ("src", "href")]


def node(*args, stdin=None):
    return subprocess.run([NODE, *args], input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=60)


def real_review():
    """A review exactly as the service builds it."""
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "t.db"))
        try:
            service = CaseService(store)
            case_id = service.create_case("en")["case_id"]
            for text in ANSWERS:
                service.dialog_turn(case_id, text)
                service.dialog_turn(case_id, "yes")
            service.set_consent(case_id, "upi_statement", True)
            service.upload_statement(case_id, CSV)
            return service.build_review(case_id)
        finally:
            store.close()


def shell():
    listed = re.search(r"const SHELL = (\[.*?\]);", read(WEB / "sw.js"), re.S)
    return json.loads(listed[1])


def local(reference):
    return WEB / (reference.lstrip("/") or "index.html")


class Files(unittest.TestCase):
    def test_expected_files(self):
        for name in ("index.html", "app.js", "voice.js", "outbox.js", "i18n.js", "styles.css", "sw.js",
                     "manifest.webmanifest", "icon.svg", "app.html", "home.js", "home.css", "cafe.html", "cafe.js"):
            self.assertTrue((WEB / name).is_file(), name)

    def test_html_references_exist_and_are_cached(self):
        for page in HTML:
            for reference in Page(read(page)).references():
                self.assertTrue(local(reference).is_file(), f"{page.name}: {reference}")
                self.assertIn("/" + reference, shell(), f"{page.name}: {reference} is not in the offline shell")

    def test_worker_and_manifest_references_exist(self):
        for reference in shell():
            self.assertTrue(local(reference).is_file(), reference)
            self.assertFalse(reference.startswith("/api"), reference)
            self.assertIn(local(reference).suffix, TYPES)
        for icon in json.loads(read(WEB / "manifest.webmanifest"))["icons"]:
            self.assertTrue(local(icon["src"]).is_file())
        for page in ("/", "/index.html", "/cafe.html"):
            self.assertIn(page, shell())
        for script in JS:
            if script.name != "sw.js":
                self.assertIn("/" + script.name, shell())

    def test_worker_never_handles_the_api(self):
        self.assertIn('url.pathname.startsWith("/api")', read(WEB / "sw.js"))


class Policy(unittest.TestCase):
    def test_no_inline_code_or_styles(self):
        for page in HTML:
            parsed = Page(read(page))
            self.assertEqual(parsed.inline_script, [], page.name)
            for tag, attrs in parsed.tags:
                self.assertNotEqual(tag, "style", page.name)
                self.assertNotIn("style", attrs, f"{page.name}: <{tag}>")
                self.assertEqual([a for a in attrs if a.startswith("on")], [], f"{page.name}: <{tag}>")
                if tag == "script":
                    self.assertIn("src", attrs, page.name)

    def test_scripts_build_the_dom_safely(self):
        banned = (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\(", r"new Function",
                  r"""setAttribute\(\s*["']style""", r"""\bstyle\s*:\s*["'`]""", r"\blocalStorage\b")
        for script in JS:
            for pattern in banned:
                self.assertNotRegex(read(script), pattern, script.name)

    def test_nothing_is_loaded_from_elsewhere(self):
        for path in SOURCES:
            text = read(path).replace(NAMESPACE, "")
            self.assertNotRegex(text, r"https?://", path.name)
            self.assertNotRegex(text, r"""(?:src|href)=["']//|url\(\s*["']?//|@import""", path.name)

    def test_one_time_codes_and_statements_are_not_stored(self):
        app = read(WEB / "app.js")
        self.assertEqual(set(re.findall(r'stored\("(\w+)"', app)), {"lang", "case_id", "owner_token", "screen"})
        self.assertEqual(len(re.findall(r"sessionStorage\.setItem", app)), 1)
        for script in JS:
            if script.name != "app.js":
                self.assertNotIn("sessionStorage", read(script), script.name)

    def test_one_live_region_outside_the_redrawn_content(self):
        for page in HTML:
            parsed = Page(read(page))
            live = [attrs for _, attrs in parsed.tags if "aria-live" in attrs]
            self.assertEqual([a.get("id") for a in live], ["live"], page.name)
            self.assertRegex(read(page), r'</main>[\s\S]*id="live"')
        for script in JS:
            self.assertNotIn("aria-live", read(script), script.name)

    def test_code_refusals_are_the_ones_the_service_gives(self):
        table = re.search(r"const OTP_ERRORS = \{(.*?)\};", read(WEB / "app.js"), re.S)[1]
        messages = re.findall(r'"([^"]+)":', table)
        self.assertEqual(len(messages), 6)
        for message in messages:
            self.assertIn(f'"{message}"', read(ROOT / "app" / "service.py"))

    def test_only_safe_actions_are_queued(self):
        self.assertEqual(set(re.findall(r'queue\("([\w-]+)"', read(WEB / "app.js"))), {"dialog", "answer", "consent"})


@unittest.skipUnless(NODE, "node is not installed")
class Scripts(unittest.TestCase):
    def test_syntax(self):
        for script in JS:
            done = node("--check", str(script))
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_outbox_replay(self):
        done = node(str(ROOT / "tests" / "outbox_replay.js"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_app_state_transitions(self):
        done = node(str(ROOT / "tests" / "app_states.js"), stdin=json.dumps(real_review()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


@unittest.skipUnless(NODE, "node is not installed")
class Translations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = node("-e", "const i = require(process.argv[1]); console.log(JSON.stringify(i.STRINGS))",
                    str(WEB / "i18n.js"))
        assert done.returncode == 0, done.stderr
        cls.strings = json.loads(done.stdout)

    def test_five_languages_with_the_same_keys(self):
        self.assertEqual(set(self.strings), set(dialog.LANGS))
        english = self.strings["en"]
        for lang, table in self.strings.items():
            self.assertEqual(set(table), set(english), lang)
            for key, text in table.items():
                self.assertTrue(isinstance(text, str) and text.strip(), f"{lang}.{key}")
                self.assertEqual(sorted(re.findall(r"\{\w+\}", text)),
                                 sorted(re.findall(r"\{\w+\}", english[key])), f"{lang}.{key}")

    def test_every_key_used_exists(self):
        used = set()
        for script in JS:
            if script.name != "i18n.js":
                used |= set(re.findall(r"""(?<![\w.])(?:t|heading)\(\s*["'](\w+)["']\s*[,)]""", read(script)))
        used |= set(re.findall(r'(?:key:|\.key =|nextButton\("\w+",) *"(\w+)"', "".join(map(read, JS))))
        for prefix, names in (
                ("nav_", ("talk", "consent", "statement", "review", "send")),
                ("consent_", ("upi_statement", "ai_processing", "share_with_lender", "cafe_assist")),
                ("verdict_", ("ELIGIBLE", "CHECK_WITH_BANK", "NOT_ELIGIBLE")),
                ("band_", ("LOW", "MEDIUM", "HIGH_REFER", "NEEDS_MORE_DATA")),
                ("sector_", tuple(dialog.CHOICES["sector"])),
                ("step_", ("ekyc", "attest_documents", "portal_upload")),
                ("otp_", ("wrong", "expired", "attempts", "none", "locked", "requests")),
                ("pk_", ("application_id", "schemes", "risk", "mode")),
                ("loc_", tuple(dialog.CHOICES["location"])),
                ("ent_", ("individual",)),
                ("err_", ("bad_request", "conflict", "consent_required", "forbidden", "unauthorized", "not_found",
                          "too_many_requests", "other"))):
            used |= {prefix + name for name in names}
        used |= {f"consent_{s}_why" for s in ("upi_statement", "ai_processing", "share_with_lender", "cafe_assist")}
        used |= {"server_stuck", "saved_waiting"}
        used.discard("network")
        self.assertGreater(len(used), 100)
        self.assertEqual(used - set(self.strings["en"]), set())

    def test_yes_and_no_match_the_dialog_engine(self):
        for lang in dialog.LANGS:                      # the app sends these words and recognises them on buttons
            self.assertEqual(self.strings[lang]["yes"], dialog.YESNO_LABELS[True][lang])
            self.assertEqual(self.strings[lang]["no"], dialog.YESNO_LABELS[False][lang])


if __name__ == "__main__":
    unittest.main()
