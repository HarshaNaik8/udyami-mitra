"""Pre-record the fixed sentences with Svara-TTS (Apache-2.0; Orpheus-style: a language model writes SNAC audio codes).
Run on a developer machine with llama-cpp-python, snac, torch and soundfile, and the two model files in
~/.cache/udyami-tts/svara: svara-tts-v1.Q4_K_M.gguf (mradermacher/svara-tts-v1-GGUF) and
snac/{config.json,pytorch_model.bin} (hubertsiuzdak/snac_24khz). Slow on a CPU (about a minute per sentence);
a clip already in the manifest is kept, so an interrupted run resumes. Recordings by a person (<lang>-rec-*) are kept.
Usage: python tools/make_audio_svara.py kn [Male|Female]"""
import hashlib, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_audio import OUT, sentences, speakable

HOME = Path.home() / ".cache/udyami-tts/svara"
NAMES = {"kn": "Kannada", "hi": "Hindi", "ta": "Tamil", "te": "Telugu"}
START_HUMAN, BOS, END_TEXT, END_HUMAN, END_SPEECH, FIRST_CODE = 128259, 128000, 128009, 128260, 128258, 128266


def main(lang, voice="Male"):
    import soundfile, torch
    from llama_cpp import Llama
    from snac import SNAC
    llm = Llama(str(HOME / "svara-tts-v1.Q4_K_M.gguf"), n_ctx=4096, n_threads=4, verbose=False, seed=7)
    snac = SNAC(**json.loads((HOME / "snac/config.json").read_text())).eval()
    snac.load_state_dict(torch.load(HOME / "snac/pytorch_model.bin", map_location="cpu", weights_only=True))
    listing = OUT / "manifest.json"
    tag = f"{lang}-sv{voice[0].lower()}"
    for text in sentences(lang):
        spoken = speakable(text, lang)
        manifest = json.loads(listing.read_text(encoding="utf-8"))
        have = manifest.get(lang, {}).get(text, "")
        if spoken is None or have.startswith((f"{lang}-rec-", tag)):
            continue
        ids = llm.tokenize(f"{NAMES[lang]} ({voice}): {spoken}".encode(), add_bos=False, special=False)
        codes, finished = [], False
        for token in llm.generate([START_HUMAN, BOS, *ids, END_TEXT, END_HUMAN], temp=0.6, top_p=0.9, repeat_penalty=1.1):
            if token in (END_SPEECH, END_TEXT):
                finished = True
                break
            if token >= FIRST_CODE:
                codes.append(token - FIRST_CODE - 4096 * (len(codes) % 7))
            if len(codes) >= 3500:
                break
        frames = [codes[i:i + 7] for i in range(0, len(codes) - 6, 7)]
        if not finished or not frames or any(not 0 <= c < 4096 for f in frames for c in f):
            print("FAILED", text, flush=True)
            continue
        layers = [[f[0] for f in frames], [f[i] for f in frames for i in (1, 4)], [f[i] for f in frames for i in (2, 3, 5, 6)]]
        with torch.no_grad():
            wave = snac.decode([torch.tensor([x]) for x in layers])[0, 0].numpy()
        file = f"{tag}-{hashlib.sha256(text.encode()).hexdigest()[:12]}.mp3"
        soundfile.write(OUT / file, wave, 24000, format="MP3")
        manifest = json.loads(listing.read_text(encoding="utf-8"))
        manifest.setdefault(lang, {})[text] = file
        listing.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        print("ok", round(len(wave) / 24000, 1), "s", flush=True)


if __name__ == "__main__":
    main(sys.argv[1], *sys.argv[2:3])
