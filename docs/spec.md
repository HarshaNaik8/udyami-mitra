# Udyami Mitra: Prototype Spec (Tech4Bharat GAVS 2026, PS 3.2)

**Deadline:** 13 December 2026, 23:59 IST (organiser email and event page). Judged on technical merit and entrepreneurial potential.

## Problem statement boundaries (PS 3.2, binding)
- Financial data is used only with consent.
- The entrepreneur approves every application.
- Every eligibility claim cites its source.
- Risk assessment is calibrated, explainable, fair across gender and region.

## What the prototype must demonstrate end to end
Owner speaks or taps in Kannada / Hindi / Tamil / Telugu / English → read-back and confirm → per-purpose consent → UPI statement analysis → cited scheme matches → explainable risk view → appraisal memo → owner OTP approval bound to the packet hash → simulated submission, or a JanAI Café code/QR for assisted KYC and upload. Works with a flaky network (local outbox, idempotent retries). Works with no Lyzr key (deterministic fallback); uses Lyzr agents when configured.

## Architecture
- `msme_credit/` (existing, tested): deterministic core. All numbers, eligibility and scores come from here. An LLM never computes or decides them.
- `app/`: dialog engine, SQLite persistence, case service, Lyzr agent layer, stdlib HTTP API.
- `web/`: dependency-free PWA (owner app, Café operator screen, benchmarks page).
- `eval/`: reproducible benchmarks on synthetic data.

## Non-negotiables
- Python 3.12+ standard library only; the single optional dependency is `segno` (QR rendering). No JS build step, no CDN.
- Simulated integrations (bank submission, e-KYC, scheme portals, OTP SMS) are labelled `SIMULATED` wherever shown.
- No Aadhaar numbers, bank account numbers or raw statements are persisted.
- Secrets only from environment / `.env` (git-ignored). Never in code, logs or responses.
- No personal data is sent to Lyzr beyond what the owner consented to under `ai_processing`.
- Honest claims: anything not built is documented as not built.
