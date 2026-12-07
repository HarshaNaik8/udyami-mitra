"""Pre-record the fixed sentences of the conversation with Meta's MMS speech models (licence CC BY-NC 4.0:
non-commercial use only). Run on a developer machine with torch, transformers and soundfile; the app itself only
serves the MP3 files and web/audio/manifest.json (language -> sentence -> file).
Usage: python tools/make_audio.py [kn hi ta te]"""
import hashlib, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import dialog

OUT = ROOT / "web" / "audio"
MODELS = {"hi": "hin", "kn": "kan", "ta": "tam", "te": "tel"}
# the models cannot read Latin letters
SPELL = {"hi": {"SC": "एस सी", "ST": "एस टी", "OBC": "ओ बी सी"}, "kn": {"SC": "ಎಸ್ ಸಿ", "ST": "ಎಸ್ ಟಿ", "OBC": "ಒ ಬಿ ಸಿ"},
         "ta": {"SC": "எஸ் சி", "ST": "எஸ் டி", "OBC": "ஓ பி சி"}, "te": {"SC": "ఎస్ సి", "ST": "ఎస్ టి", "OBC": "ఓ బి సి"}}


def sentences(lang):
    """Every prompt that does not carry an amount or an age."""
    found = [dialog.DONE[lang]]
    for field, kind in dialog.FIELDS.items():
        state = {**dialog.new_state(lang), "answers": {f: None for f in list(dialog.FIELDS)[:list(dialog.FIELDS).index(field)]}}
        found.append(dialog.prompt(state)["text"])
        pending = []
        if kind == "choice":
            pending = [{"field": field, "value": v} for v in dialog.CHOICES[field]]
        elif kind == "yesno":
            pending = [{"field": field, "value": v} for v in (True, False)]
        if field in dialog.SKIP_VALUE:
            pending.append({"field": field, "value": dialog.SKIP_VALUE[field], "skipped": True})
        if kind in ("choice", "yesno"):
            found.append(dialog._retry(state)["text"])
        for p in pending:
            asked = {**state, "pending": p}
            found += [dialog.prompt(asked)["text"], dialog._retry(asked)["text"]]
    return list(dict.fromkeys(found))


def speakable(text, lang):
    for latin, native in SPELL[lang].items():
        text = re.sub(rf"\b{latin}\b", native, text)
    return None if re.search(r"[A-Za-z0-9]", text) else text


def main(langs):
    import soundfile, torch
    from transformers import AutoTokenizer, VitsModel
    OUT.mkdir(exist_ok=True)
    listing = OUT / "manifest.json"
    manifest = json.loads(listing.read_text(encoding="utf-8")) if listing.exists() else {}
    for lang in langs:
        name = "facebook/mms-tts-" + MODELS[lang]
        tokenizer, model = AutoTokenizer.from_pretrained(name), VitsModel.from_pretrained(name)
        model.speaking_rate = 0.9
        # a person's recording (tools/record_audio.py) is never replaced by a machine one
        recorded = {t: f for t, f in manifest.get(lang, {}).items() if f.startswith(f"{lang}-rec-")}
        manifest[lang], skipped = {}, 0
        for text in sentences(lang):
            if text in recorded:
                manifest[lang][text] = recorded[text]
                continue
            spoken = speakable(text, lang)
            if spoken is None:
                skipped += 1
                continue
            torch.manual_seed(7)
            with torch.no_grad():
                wave = model(**tokenizer(spoken, return_tensors="pt")).waveform[0].numpy()
            file = f"{lang}-{hashlib.sha256(text.encode()).hexdigest()[:12]}.mp3"
            soundfile.write(OUT / file, wave, model.config.sampling_rate, format="MP3")
            manifest[lang][text] = file
        print(lang, len(manifest[lang]), "clips,", skipped, "skipped")
    listing.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:] or list(MODELS))
