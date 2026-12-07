// Browser speech in and out. Both are optional: every flow also works by tapping and typing.
(function (root) {
  "use strict";
  const Recognition = root.SpeechRecognition || root.webkitSpeechRecognition;
  const synth = root.speechSynthesis;
  let active = null;
  let playing = null;
  let clips = {};            // language -> sentence -> recorded file (tools/make_audio.py)
  let ready = () => {};

  if (root.fetch) {
    root.fetch("audio/manifest.json").then((r) => (r.ok ? r.json() : {})).then((m) => { clips = m; ready(); }).catch(() => {});
  }

  function clipFor(text, locale) {
    const known = clips[locale.slice(0, 2)];
    return known && Object.prototype.hasOwnProperty.call(known, text) ? "audio/" + known[text] : null;
  }

  // Resolves with the best transcript; rejects if nothing was heard.
  function listen(locale) {
    stop();
    return new Promise((resolve, reject) => {
      const recognition = new Recognition();
      let heard = "";
      recognition.lang = locale;
      recognition.interimResults = false;
      recognition.maxAlternatives = 1;
      recognition.onresult = (event) => { heard = event.results[0][0].transcript.trim(); };
      recognition.onerror = () => {};                       // onend always follows
      recognition.onend = () => { active = null; if (heard) resolve(heard); else reject(new Error("nothing heard")); };
      active = recognition;
      recognition.start();
    });
  }

  function stop() {
    if (active) { active.abort(); active = null; }
    hush();
  }

  function hush() {
    if (playing) { playing.pause(); playing = null; }
    if (synth) synth.cancel();
  }

  function voiceFor(locale) {
    const prefix = locale.slice(0, 2);
    return synth.getVoices().find((v) => v.lang.replace("_", "-").startsWith(prefix));
  }

  // False only when we know the device cannot speak this language.
  function canSpeak(locale, text) {
    if (text !== undefined && clipFor(text, locale)) return true;
    return Boolean(synth) && (synth.getVoices().length === 0 || Boolean(voiceFor(locale)));
  }

  function speak(text, locale) {
    hush();
    const clip = clipFor(text, locale);
    if (clip) {
      playing = new root.Audio(clip);
      playing.play().catch(() => {});          // a browser may hold sound back until the first tap
      return;
    }
    if (!synth) return;
    // the default voice would spell out another script with English sounds: silence is better
    if (!canSpeak(locale)) return;
    const utterance = new root.SpeechSynthesisUtterance(text);
    utterance.lang = locale;
    const voice = voiceFor(locale);
    if (voice) utterance.voice = voice;
    utterance.rate = 0.9;
    synth.speak(utterance);
  }

  function onVoices(callback) {
    ready = callback;
    if (synth && synth.addEventListener) synth.addEventListener("voiceschanged", callback);
  }

  root.Voice = { onVoices: onVoices, canListen: Boolean(Recognition), canSpeak: canSpeak, listen: listen, speak: speak, stop: stop };
})(this);
