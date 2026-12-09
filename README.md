# Udyami Mitra

A prototype consent-based loan-scheme assistant for micro-enterprise owners (Tech4Bharat GAVS 2026, PS 3.2). The app is titled **Udyami**.

An owner answers questions by voice, tap or typing in English, Hindi, Kannada, Tamil or Telugu; confirms each answer; permits each use of their data separately; and gets a list of government schemes (MUDRA, PMEGP, Stand-Up India, CGTMSE) in which every claim names its rule and source, a cashflow and risk view from a UPI/bank statement, and a draft appraisal memo. Only the owner can approve, with a one-time code, and only the exact application they saw. A JanAI Cafe operator can assist but cannot approve or submit.

Team **team doom**, KLE Technological University, Hubballi: Harsha Naik, Laxmi Madiwalar, Vikas Badiger, Sonu Vaishnavi.
Prototype deadline: **13 December 2026, 23:59 IST**.

Bank submission, SMS, e-KYC and portal upload are **SIMULATED**. All sample and benchmark data is **synthetic**.

## Run it (about 60 seconds)

Needs Python 3.12 or newer (developed on 3.14.4, Linux; 3.12 and 3.13 not tried). No other installs are required. From this folder:

```
python3 -m app
```

1. Open `http://localhost:8000` in Chrome. Pick a language.
2. Answer the questions (for example: manufacturing, 10 lakh, new, village, 34, female, OBC, no), confirming each.
3. Allow "Read my bank / UPI statement" and "Share my application with the lender"; choose **Use sample data (synthetic)**.
4. Open **Result**, then **Send**: get the code (shown on screen, no SMS is sent), approve, send.
5. Cafe screen: `http://localhost:8000/cafe.html`. The operator PIN is printed when the server starts unless you set one.
6. Benchmarks: `http://localhost:8000/benchmarks.html`.

For a QR picture of the Cafe code, install the one optional package (without it the app shows the code only):

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app
```

## Settings and Lyzr (`.env`)

`python3 -m app` reads a `.env` file in the folder it is started from (git-ignored; variables already in the environment win). All are optional.

```
# Put comments on their own lines: anything after "=" is taken as the value.
HOST=127.0.0.1
PORT=8000
DB_PATH=udyami.db
# 1 shows the simulated one-time code. With 0 nobody receives a code, so nothing can be approved.
DEMO_MODE=1
# At least 8 characters. If empty, 8 random digits are printed at each start.
CAFE_OPERATOR_PIN=

LYZR_API_KEY=
LYZR_AGENT_INTAKE=
LYZR_AGENT_CASHFLOW=
LYZR_AGENT_MATCHER=
LYZR_AGENT_CAM=
LYZR_AGENT_CAFE=
# Optional; never an email address.
LYZR_USER_ID=
```

How to create the five agents in Lyzr Agent Studio: [`docs/lyzr_agents.md`](docs/lyzr_agents.md). Without a key the app uses its own templates and says so on screen. With a key, calls are made only for a case whose owner allowed "AI processing". An agent with no ID stays on its template.

## Tests and benchmarks

```
python3 -W error -m unittest discover -s tests     # 272 tests; some need node and are skipped without it
python3 eval/run_benchmarks.py                     # writes eval/results.json and web/benchmarks.json
python3 demo.py                                    # command-line run of the core only
```

Results of 6 December 2026 ([`eval/results.json`](eval/results.json)), offline, synthetic data, no AI model:

| Benchmark | Result |
|---|---|
| Answer parser, 147 short typed test utterances in five languages, some code-mixed | **120 correct (81.6%)**, 27 not understood (asked again), 0 read as a wrong value |
| Of these, the 135 written before the last fixes | 108 correct (80%), unchanged by the fixes |
| By language | English 78.1%, Hindi 83.9%, Kannada 85.2%, Tamil 85.2%, Telugu 76.7% |
| Weakest questions | age 66.7%, village or town 73.3%, gender 73.3% |
| Claims naming a known rule, 27,648 profiles | 151,904 of 151,904 (100%), from only 51 distinct claim texts |
| Claims on conflicting sources that state a number | 0 of 27,648 (1 distinct text) |
| Forbidden code-request, approve and submit attempts blocked | 26 of 26 (a properly approved one goes through) |
| Risk scorecard on 4,000 synthetic businesses | Brier 0.096; approval parity by gender 0.959, by region 0.984; thin files: women 4.3%, men 1.0% |
| Review build, no AI, 50 runs on the development laptop | median 3 ms |

How to read these:

- The utterances were composed by an AI coding assistant that had read the parser's code, so they may favour it. 12 of them were added together with fixes for known faults (fraction words, odd commas, more negations) and pass by design, so they raise the headline figure. In those, "correct" for a phrase the parser cannot read means it asked again. Many are single words. They are typed text, not speech from real users, and not native-speaker checked. Expect lower accuracy in the field.
- The main misses are numbers said as words ("two lakh", "अट्ठाईस"), verb forms and endings the word lists lack, and indirect answers ("nothing is pending").
- "0 wrong values" holds for this set only. Found outside it: "less than 5 lakh", "above 5 lakh" and "not 5 lakh" are read as 5,00,000; "it won't be new", "hardly new" and "కొత్తది కాదులెండి" as New business; "wife is a woman" as Female. The read-back is the protection: nothing is stored until the owner says yes.
- Citation coverage is **enforced by construction** (the matcher cannot create a claim without a known rule ID), so this is a regression check, not a finding. It does not show that the source supports the sentence.
- The synthetic population draws defaults from the scorecard's own formula, so it is calibrated by construction. It tests the audit harness and says nothing about real borrowers.
- The safety suite is our own scripted scenarios, not a penetration test.

## Architecture

```mermaid
flowchart TB
    subgraph Browser
        O["Owner app (PWA)<br/>voice, tap, type"]
        Q["Outbox (IndexedDB)<br/>answers and consents only"]
        C["JanAI Cafe screen"]
    end
    subgraph Server["Python server, standard library"]
        H["app/server.py<br/>HTTP API, tokens, rate limits"]
        S["app/service.py<br/>orchestrator: consent, review, approval"]
        D["app/dialog.py<br/>questions and read-back"]
        A["app/agents.py<br/>five agent roles + grounding guard"]
        K["msme_credit/<br/>rules, matcher, cashflow, risk, memo, consent gate"]
        DB[("SQLite<br/>cases, consents, hash-chained audit")]
    end
    L["Lyzr Agent Studio<br/>(optional, not yet run live)"]
    O --> Q --> H
    O --> H
    C --> H
    H --> S
    S --> D
    S --> K
    S --> DB
    S --> A
    A -. "only with ai_processing consent" .-> L
```

All eligibility verdicts, figures and risk scores come from `msme_credit/`. A language model never computes or decides them; it can only propose an answer the rules could not read (which the owner must still confirm) or add a labelled explanation.

## What is real, simulated, and not built

**Real (working code with tests)**
- Dialog in five languages with confirm-before-store. (Voice input and output use the browser and have not been tested with a real microphone or device voices.)
- Rule base with source links and verification date; conflicting sources give "Ask the bank".
- Cashflow analysis from a CSV statement; point-by-point risk scorecard that never auto-rejects.
- Separate consents that expire after 24 hours and can be withdrawn.
- One-time-code approval bound to a hash of the application; changes void it.
- Hash-chained activity log; delete-my-data.
- Queued answers and consents on a lost connection, replayed once with idempotency keys.
- Cafe operator view without statement, risk, gender or category.

**Simulated (labelled `SIMULATED`)**
- SMS delivery of the code (shown on screen in demo mode).
- Submission to a bank, e-KYC, document attestation, scheme-portal upload.
- The sample statement and every benchmark population.

**Not built**
- Live Lyzr agents (the client and prompts exist; never run against Lyzr). The Manager Agent / SuperFlow role is the deterministic code in `app/service.py`.
- Our own speech recognition or speech synthesis (the browser's are used).
- WhatsApp or SMS fallback, hand-ledger digitisation, document capture or identity checks.
- Account Aggregator, bank, UDYAM or scheme-portal integrations.
- A native Android app, user accounts, officer-side dashboard.

## Honest limits

**Rules and scoring**
- Scheme rules carry their own check date: the Stand-Up India terms of the 11 November 2026 Cabinet decision were checked on **6 December 2026**, all other rules on **18 November 2026**. All must be re-verified before any use. Several are secondary summaries; the CGTMSE coverage percentage conflicts between sources.
- The Stand-Up India rules cite the pmindia.gov.in release. Automated fetching of that page was refused, so the terms were read from the copy of the same release on narendramodi.in; open the cited link by hand before submitting. The release does not mention the age and loan-default conditions: those still rest on an older secondary (bank) page.
- The PMEGP subsidy is an estimate that assumes the project cost is about the loan amount.
- A skipped social category is read back as "Not given" but treated as General, and the PMEGP line then says "General category".
- Scorecard weights are set by hand, not fitted to any repayment data. Points add up, so a business whose estimated surplus does not cover the instalment can still show "medium risk" (the sample data with a 10 lakh loan does: cover 0.94).

- Credits that are not business income are spotted by words anywhere in the description ("loan", "emi", "self", "salary" and so on), so a sale described as "premium order" would be wrongly left out.

**Language and voice**
- Hindi, Kannada, Tamil and Telugu texts have **not been reviewed by native speakers**.
- An amount said with a fraction word ("saade", "sawa", "डेढ़") is asked again, not calculated. Only listed spellings are caught.
- Server-side texts (claims, risk reasons, memo, document checklist) are **English only**; so is the benchmarks page.
- Browser speech recognition may send audio to the browser vendor (the screen says the browser's service is used, but it is not a separate consent). It needs a supporting browser such as Chrome, and a network.
- Voice input and output have **not been tested with a real microphone or device voices**, and there has been **no real phone test**.

**Network and devices**
- Microphone and offline support need **localhost or HTTPS**. Opening the app by a LAN address over plain HTTP gets neither.
- The server has **no TLS**. It listens on localhost by default; do not expose it as it is.
- "Offline" means answers and consents wait on the device. Results, approval and the Cafe need the server.
- The QR picture needs `segno` (`pip install -r requirements.txt`); it was not tested here with the real package.

**Security and data**
- Owner tokens **do not expire**.
- There is no SMS gateway. In demo mode the code appears on the same screen, so it is not a second factor; there are no user accounts.
- The Cafe operator PIN must be at least 8 characters.
- Rate limits trade availability for safety: once 256 clients with wrong PINs are being tracked, addresses not among them are refused until entries lapse; once 30 unknown Cafe codes are counted, **all** Cafe lookups are blocked for up to 5 minutes.
- The database is not encrypted. It holds the answers (including gender and category, if given) and the derived cashflow figures; the statement file itself is not kept.
- Data under a lapsed consent is deleted when the case is next opened, not by a background job.
- The activity log detects edited rows, but not rows cut off its end.

**AI layer**
- The check on AI narration is a **deny-list and number check, not a proof**; a promise worded in an unforeseen way can pass.
- **Live Lyzr has not been tested** (no key yet).

**Editing**
- In the app a **confirmed answer cannot be edited**; delete the data and start again. A pending answer can be corrected.

## Folders

`msme_credit/` core · `app/` dialog, store, service, agents, server · `web/` owner app, Cafe screen, benchmarks page · `eval/` benchmarks and sample statement · `tests/` · `docs/` spec, plan, [demo script](docs/DEMO_SCRIPT.md), [submission text](docs/SUBMISSION.md), [Lyzr agents](docs/lyzr_agents.md)

## Recorded prompts

The MP3 files in `web/audio/` were generated with `tools/make_audio.py` using Meta MMS text-to-speech models (`facebook/mms-tts-hin`, `-kan`, `-tam`, `-tel`), licensed CC BY-NC 4.0: non-commercial use only. The Kannada clips were generated with `tools/make_audio_svara.py` (Svara-TTS v1, Apache-2.0, male voice; a CPU run takes about an hour); `make_audio.py` keeps them. Regenerate after changing any question.

To replace a machine clip with a team member's own voice: `python tools/record_audio.py kn`, open http://127.0.0.1:8765, then commit `web/audio/`.
