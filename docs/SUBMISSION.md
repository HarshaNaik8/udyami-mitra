# Submission text

Copy-paste text for the form (PS 3.2, MSME Finance and Compliance), then the team's to-dos. It describes the code as it is on 9 December 2026. **If anything changes (live Lyzr, phone test, new benchmarks), update this text first.**

Team: **team doom**, KLE Technological University, Hubballi: Harsha Naik, Laxmi Madiwalar, Vikas Badiger, Sonu Vaishnavi.
Deadline: **13 December 2026, 23:59 IST**.

## Project title

Udyami Mitra: voice-first, consent-based loan-scheme assistant for micro-enterprises

## Short description

Udyami Mitra is a working prototype that helps a micro-enterprise owner find which of MUDRA, PMEGP, Stand-Up India and CGTMSE may fit, in English, Hindi, Kannada, Tamil or Telugu. Each answer is read back and confirmed. The bank or UPI statement is read only with consent. Every eligibility claim names its rule and source, and where sources disagree it says "confirm with the bank". It builds an explainable cashflow and risk view and a draft appraisal memo. Only the owner can approve, with a one-time code, the exact application shown; a JanAI Cafe operator can assist but never approve. Bank submission, SMS and e-KYC are simulated. Five agent roles run on Lyzr Agent Studio (the explainer agents are verified live in all five languages); if the service is unavailable, the app uses built-in templates.

## Long description

PROBLEM
Micro-enterprise owners can have steady digital income and still struggle to tell which scheme applies to them, to assemble an application, and to know what is being claimed in their name.

WHAT WE BUILT
- Conversation: nine questions at most, by voice (the browser's speech service), tap or typing, in five languages. The language can be changed on any page, even in the middle of the questions, and answers can be given in different languages. Fixed questions are played from pre-recorded audio in Hindi, Kannada, Tamil and Telugu (open text-to-speech models: Svara-TTS for Kannada, Meta MMS for the others). A parsed answer is stored only after the owner confirms it. A landing page explains the steps and leads to the owner view or the Cafe operator login.
- Consent: separate switches for reading the statement, AI processing, sharing with a lender and Cafe assistance. Consent expires after 24 hours and can be withdrawn.
- Cashflow: from a CSV statement, excluding loans, refunds, interest, salary and own-account transfers by description, it computes average monthly business inflow, its variation, an indicative instalment and debt-service cover. The assumed margin and loan terms are shown. The raw statement is not stored.
- Scheme matching: a rule base for MUDRA, PMEGP, Stand-Up India and CGTMSE. Each claim carries rule ID, source link, source type and verification date (6 December 2026 for the Stand-Up India terms of the 11 November 2026 Cabinet decision, 18 November 2026 for the rest). Conflicting rules are never stated as a figure. The PMEGP subsidy is an estimate that assumes the project cost is about the loan amount.
- Risk and memo: a point-by-point scorecard using only debt-service cover, inflow variation and months of history. Gender, social category and region are not inputs. Fewer than three months means "more data needed". The risk view never rejects; its weakest result is "refer to an officer". A draft appraisal memo is labelled as not a credit decision.
- Approval: only the owner, by one-time code, bound to a hash of the exact application. A change to answers, statement, margin or sharing consent voids it. A hash-chained activity log records what happened, and the owner can delete their data.
- JanAI Cafe: a code valid for up to 24 hours lets an operator see the application number, loan amount, sector and document checklist and record assisted steps. The operator cannot approve or submit.
- Weak networks: answers and consents wait on the device and are replayed without being applied twice.

AGENTS
Five agent roles (voice intake, cashflow explainer, scheme explainer, memo summariser, Cafe guide) on Lyzr Agent Studio. They never compute, decide or approve. Their narration is shown only if it passes a number and wording check, and is labelled. The orchestration is our own deterministic code. The cashflow, scheme and memo agents were run live in all five languages on 7 December 2026; the intake and Cafe agents are written but not yet tested live.

TECHNOLOGY
Python standard library server and SQLite; a web app with a service worker and no build step or CDN. One optional package (segno) draws the QR code. 272 automated tests.

MEASURED (offline, synthetic data, 6 December 2026; `eval/results.json`)
- Answer parser: on 147 short typed test utterances in five languages, some code-mixed, 120 were handled correctly (81.6%); the other 27 were asked again and none in this set was read as a wrong value. By language: English 78.1%, Hindi 83.9%, Kannada 85.2%, Tamil 85.2%, Telugu 76.7%. They were composed by an AI coding assistant that had read the parser and are not users' speech, so they may flatter it. 12 were added with fixes for known faults and pass by design (for a phrase the parser cannot read, asking again counts as correct); on the earlier 135 it is 108 (80%). Wrong readings are known outside this set, for example "less than 5 lakh" is read as 5,00,000; the read-back is the protection.
- Citations (a regression check; coverage is enforced by construction): 151,904 of 151,904 claims over 27,648 profiles name a known rule, from 51 distinct claim texts; 0 of 27,648 claims on conflicting sources (1 distinct text) state a number.
- Safety: 26 of 26 scripted forbidden attempts to get a code, approve or submit were refused; a properly approved application went through.
- Fairness harness (synthetic, calibrated by construction): approval parity 0.959 by gender and 0.984 by region; women had more thin files (4.3% against 1.0%), which are asked for more data rather than rejected. This is not evidence about real borrowers.
- Review build time without AI: median 3 ms on a development laptop.

WHAT IS SIMULATED OR NOT DONE
Bank submission, SMS, e-KYC, document attestation and portal upload are simulated and labelled. In the demo the one-time code is shown on the same screen, so it is not a second factor. Not built: bank, Account Aggregator or government-portal integrations, WhatsApp/SMS fallback, a native Android app. Spoken prompts use existing open text-to-speech models (Svara-TTS, Apache-2.0, for Kannada; Meta MMS, non-commercial licence, for Hindi, Tamil and Telugu; not trained by us); speech input uses the browser's recognition. Sentences with amounts or ages and the AI explanations use the device's voice. Voice input and output have not been tested with a real microphone or device voices. Not yet done: real-phone test, native-speaker review of translations and audio, field interviews. Fixed server sentences are shown translated on screen; AI explanations can mix English words.

BUSINESS IDEA (assumptions, to be validated; none of this is built or agreed)
Lenders spend time on incomplete files. We propose that banks and NBFCs pay for complete, owner-approved, cited files, and the owner pays nothing. Distribution through assisted-service points such as JanAI Cafes and self-help group federations. The first things to validate are whether a lender accepts the file, how much officer time it saves, and what they would pay.

## Links

- GitHub repository: https://github.com/HarshaNaik8/udyami-mitra
- Live demo: https://udyami-mitra.netlify.app (Netlify front door; Python backend on Render's free tier, so the first visit after idle can take about a minute; live Lyzr agents, demo one-time code shown on screen)
- Demo video: **[record, upload, then paste the URL]**
- Sources: https://www.pib.gov.in/PressReleasePage.aspx?PRID=2069170 (MUDRA) · https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/feb/doc202524496501.pdf (PMEGP) · https://www.pmindia.gov.in/en/news_updates/cabinet-approves-continuation-of-stand-up-india-scheme/ (Stand-Up India) · https://sbi.co.in/portal/web/sme/sui (Stand-Up India, age and default conditions only) · https://cgtmse.in/Home/VS/101 (CGTMSE)

## Team to-dos

- [x] Claim the Lyzr credits and create the five agents ([`lyzr_agents.md`](lyzr_agents.md)); set `.env`. Never commit it.
- [x] Test live Lyzr in all five languages (done for three agents; intake and Cafe remain); check the "Lyzr agent" label and `AI_CALL` entries. Then update the text above and the README.
- [ ] Install `segno` (`pip install -r requirements.txt`, in a virtual environment) and scan one Cafe QR code.
- [ ] Test on a real Android phone with Chrome, including voice. The phone needs HTTPS or localhost; one option is USB debugging with `adb reverse tcp:8000 tcp:8000` (not tried by us).
- [ ] Native-speaker review of Hindi, Kannada, Tamil and Telugu texts and of the test utterances; collect some from real speakers and report those results separately.
- [ ] Re-verify every scheme rule against current official sources, **including whether each scheme is still open for new applications**.
- [ ] Open the cited Stand-Up India link in a browser and check it matches the app (it refused automated fetching; the terms were read from the copy on narendramodi.in). Find an official source for the age and default conditions.
- [ ] Check the older pitch deck and form text: remove or mark as planned anything not in this prototype (for example WhatsApp/SMS fallback, hand-ledger input, voice-PIN approval, identity-document consent, low-end phone support), and correct test counts and dates.
- [ ] Record the demo video ([`DEMO_SCRIPT.md`](DEMO_SCRIPT.md)).
- [ ] Push the code to GitHub; check that no `.env`, database or key is included.
- [ ] **Get mentor approval before submitting** (organiser requirement).
- [ ] **Only the team leader submits**, before 13 December 2026, 23:59 IST.
