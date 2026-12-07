"""Record the fixed sentences in your own voice, replacing the machine-made clips. Runs on this computer only.
Usage: python tools/record_audio.py [kn|hi|ta|te]   then open http://127.0.0.1:8765
Needs numpy and soundfile. Recordings go to web/audio/<lang>-rec-*.mp3; suggested wording goes to
tools/wording_<lang>.json for a developer to apply to the app's text."""
import hashlib, io, json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy
import soundfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_audio import MODELS, OUT, sentences

PORT = 8765
PAGE = """<!doctype html><meta charset="utf-8"><title>Record prompts</title>
<style>body{font:18px sans-serif;max-width:44rem;margin:2rem auto;padding:0 1rem}li{margin:1.5rem 0}
p{font-size:1.4rem;margin:.3rem 0}button{font-size:1rem;padding:.5rem 1rem;margin-right:.5rem}
input{width:100%;font-size:1rem;padding:.4rem;box-sizing:border-box}</style>
<h1>Record each line</h1>
<p>Quiet room. Press Record, say the line naturally, press Stop. Play to check; Record again to redo.
If the wording is unnatural, type how you would really say it, then record that.</p>
<ol id="list"></ol>
<script>
const el = (tag, text) => Object.assign(document.createElement(tag), {textContent: text || ""});
let active = null;
async function toWav(blob) {
  const context = new AudioContext();
  const data = (await context.decodeAudioData(await blob.arrayBuffer())).getChannelData(0);
  const view = new DataView(new ArrayBuffer(44 + data.length * 2));
  const text = (at, s) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF"); view.setUint32(4, 36 + data.length * 2, true); text(8, "WAVEfmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, context.sampleRate, true); view.setUint32(28, context.sampleRate * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true); text(36, "data"); view.setUint32(40, data.length * 2, true);
  data.forEach((x, i) => view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, x)) * 32767, true));
  context.close();
  return new Blob([view], {type: "audio/wav"});
}
fetch("/lines").then(r => r.json()).then(lines => lines.forEach((line, i) => {
  const item = el("li"), record = el("button", "Record"), play = el("button", "Play"),
        state = el("span", line.file ? "recorded ✓" : ""), wording = el("input");
  wording.placeholder = "Better wording (optional)"; wording.value = line.wording;
  let file = line.file;
  wording.onchange = () => fetch("/wording/" + i, {method: "POST", headers: {"Content-Type": "application/json"},
                                                   body: JSON.stringify(wording.value)});
  play.onclick = () => file && new Audio("/clip/" + file + "?" + Date.now()).play();
  record.onclick = async () => {
    if (active) { if (active.button === record) active.recorder.stop(); return; }
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    const recorder = new MediaRecorder(stream), parts = [];
    active = {recorder, button: record}; record.textContent = "Stop"; state.textContent = "recording…";
    recorder.ondataavailable = e => parts.push(e.data);
    recorder.onstop = async () => {
      stream.getTracks().forEach(t => t.stop()); active = null; record.textContent = "Record";
      const reply = await fetch("/record/" + i, {method: "POST", headers: {"Content-Type": "audio/wav"},
                                                 body: await toWav(new Blob(parts))});
      if (reply.ok) { file = (await reply.json()).file; state.textContent = "recorded ✓"; }
      else state.textContent = "not saved, try again";
    };
    recorder.start();
  };
  item.append(el("p", line.text), record, play, state, wording);
  document.getElementById("list").append(item);
}));
</script>"""


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def trim(wave, rate):
    """Drop the silence before and after, keep a short margin, and bring the peak to a standard level."""
    peak = float(numpy.abs(wave).max()) if len(wave) else 0.0
    if peak < 0.01:
        raise ValueError("silent recording")
    loud = numpy.flatnonzero(numpy.abs(wave) > peak * 0.04)
    margin = int(rate * 0.15)
    return wave[max(loud[0] - margin, 0):loud[-1] + margin] * (0.9 / peak)


def make_handler(lang, out=OUT, wording_file=None):
    lines = sentences(lang)
    wording_file = wording_file or Path(__file__).resolve().parent / f"wording_{lang}.json"

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, kind="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            """Only this computer's own page: refuses a website that points its name at 127.0.0.1."""
            return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self.local():
                return self.reply(403, b"{}")
            if self.path == "/":
                return self.reply(200, PAGE.encode(), "text/html; charset=utf-8")
            if self.path == "/lines":
                clips, notes = load(out / "manifest.json").get(lang, {}), load(wording_file)
                data = [{"text": t, "wording": notes.get(t, ""),
                         "file": clips.get(t) if clips.get(t, "").startswith(f"{lang}-rec-") else None} for t in lines]
                return self.reply(200, json.dumps(data, ensure_ascii=False).encode())
            name = self.path.split("?")[0].removeprefix("/clip/")
            if name in load(out / "manifest.json").get(lang, {}).values():
                return self.reply(200, (out / name).read_bytes(), "audio/mpeg")
            return self.reply(404, b"{}")

        def do_POST(self):
            try:
                _, action, index = self.path.split("/")
                text = lines[int(index)]
                length = int(self.headers.get("Content-Length", 0))
                wanted = {"record": "audio/wav", "wording": "application/json"}[action]
                if not self.local() or self.headers.get("Content-Type") != wanted or not 0 < length < 5_000_000:
                    return self.reply(403, b"{}")
                body = self.rfile.read(length)
                if action == "wording":
                    save(wording_file, {**load(wording_file), text: str(json.loads(body)).strip()})
                    return self.reply(200, b"{}")
                wave, rate = soundfile.read(io.BytesIO(body), dtype="float32")
                file = f"{lang}-rec-{hashlib.sha256(text.encode()).hexdigest()[:12]}.mp3"
                soundfile.write(out / file, trim(wave, rate), rate, format="MP3")
                manifest = load(out / "manifest.json")
                old = manifest.setdefault(lang, {}).get(text)
                manifest[lang][text] = file
                save(out / "manifest.json", manifest)
                if old and old != file:
                    (out / old).unlink(missing_ok=True)
                return self.reply(200, json.dumps({"file": file}).encode())
            except (ValueError, KeyError, IndexError, RuntimeError):
                return self.reply(400, b"{}")

        def log_message(self, *args):
            pass

    return Handler


if __name__ == "__main__":
    chosen = sys.argv[1] if len(sys.argv) > 1 else "kn"
    if chosen not in MODELS:
        raise SystemExit("Language must be one of: " + " ".join(MODELS))
    print(f"Open http://127.0.0.1:{PORT}  (Ctrl-C stops)", flush=True)
    HTTPServer(("127.0.0.1", PORT), make_handler(chosen)).serve_forever()
