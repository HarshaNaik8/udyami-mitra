"""Every fixed English sentence the server can show must have a translation in web/content.js."""
import itertools, json, os, shutil, subprocess, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from msme_credit import cam, risk
from msme_credit.matcher import Profile, match
from msme_credit.rules import RULES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sentences():
    found = set(cam.DOC_CHECKLIST) | {r.note for r in RULES.values() if r.note}
    for age, gender, sector, new, place, amount, default in itertools.product(
            (17, 30), ("MALE", "FEMALE"), ("manufacturing", "service", "trading", "agri_allied"), (True, False),
            ("rural", "urban"), (40_000, 400_000, 900_000, 1_500_000, 9_000_000), (False, True)):
        profile = Profile(age, gender, "GENERAL", sector, new, place, amount, in_default=default)
        found.update(c.text for m in match(profile) for c in m["claims"])
    profile = Profile(30, "MALE", "GENERAL", "service", True, "urban", 400_000, entity="company")
    found.update(c.text for m in match(profile) for c in m["claims"])
    return found


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Translations(unittest.TestCase):
    def test_every_server_sentence_is_translated(self):
        english = sorted(sentences())
        script = ("const c=require('./web/content.js');const s=JSON.parse(process.argv[1]);"
                  "console.log(JSON.stringify(['hi','kn','ta','te'].flatMap(l=>s.filter(x=>c.text(l,x)===x))))")
        out = subprocess.run(["node", "-e", script, json.dumps(english)], cwd=ROOT, capture_output=True, text=True,
                             check=True)
        self.assertEqual(json.loads(out.stdout), [])


class Audio(unittest.TestCase):
    def test_every_listed_clip_exists_and_matches_a_current_prompt(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        from make_audio import sentences
        with open(os.path.join(ROOT, "web", "audio", "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(sorted(manifest), ["hi", "kn", "ta", "te"])
        for lang, clips in manifest.items():
            self.assertLessEqual(set(clips), set(sentences(lang)), lang)
            for file in clips.values():
                self.assertTrue(os.path.isfile(os.path.join(ROOT, "web", "audio", file)), file)


if __name__ == "__main__":
    unittest.main()
