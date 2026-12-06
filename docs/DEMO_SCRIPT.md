# Demo script (about 4 minutes)

Steps walked through once in a browser pane before the last round of fixes, and not repeated in a browser since; not yet rehearsed or timed. Voice input and output have not been tested with a real microphone or device voices, and the QR has not been tried with the real `segno`. Speak the quoted lines in your own words. All data is synthetic.

## Before you start

1. In `.env`, set `CAFE_OPERATOR_PIN` to your own value (at least 8 characters). Otherwise a new PIN is printed at every start, including the restart in step 2.
2. `python3 -m app` (or `.venv/bin/python -m app` with `segno`, to show the QR). Keep this terminal visible to the presenter.
3. Open `http://localhost:8000` in Chrome. If an old case shows, use **Delete my data**.
4. If using voice, allow the microphone once beforehand and check it hears you. Typing and tapping always work.

## 0:00 Problem and language (25 s)

"A micro-business owner with steady UPI income often cannot tell which scheme fits, or what a form will claim on their behalf. Here the owner stays in control."

Show the five language buttons. Pick **English** (or Kannada for one question, if a speaker is presenting).

## 0:25 Conversation and offline replay (60 s)

Answer, pressing **Yes** after each read-back:

| Question | Say, tap or type |
|---|---|
| Kind of work | manufacturing |
| Money needed | 10 lakh |
| New or running | new |
| Village or town | village |

"Nothing is stored until the owner confirms the read-back."

**Lose the network:** in the terminal press `Ctrl-C`. At "How old are you?" type `34` and send. The screen shows **"Saved on this phone"** and the badge **"Offline: 1 waiting"**. Do not reload the page.

**Bring it back:** run the same command again. Within 15 seconds the badge clears and the read-back "34 years. Is this correct?" appears. Press **Yes**.

Finish: gender `female`, category `OBC`, instalment unpaid for more than 90 days `no`. (The MUDRA Tarun question is asked only above 10 lakh.) Gender and category can be skipped, and are not inputs to the risk score.

## 1:25 Consent and statement (20 s)

Press **Next**. "Each use has its own switch, off by default." Turn on:
- Read my bank / UPI statement
- Share my application with the lender
- Let a JanAI Cafe operator help me

Leave AI processing off. Press **Next**, then **Use sample data (synthetic)**, then **See results**.

## 1:45 Results and a conflict flag (50 s)

- **MUDRA Tarun** and **PMEGP** (35%, estimate ₹3,50,000) look eligible. Open **Why? Show rules and sources**: rule ID, official or secondary, verification date, link.
- **Conflict flag:** CGTMSE says **"Ask the bank"** and **"Sources disagree. Confirm with the bank."** "Public sources give different guarantee percentages, so we state none."
- Stand-Up India says **Does not fit**: the loan must be above Rs 10 lakh, and this one is exactly 10 lakh.
- Cashflow: average ₹1,36,450 a month; instalment ₹36,152; cover 0.94.
- Risk view: **medium**, with each point shown. Say it honestly: "The estimated surplus does not quite cover this instalment (0.94). The tool does not reject anyone; a bank officer decides. The weights are not yet fitted to real repayment data."
- The explanation boxes say **built-in template**: no AI model is being used in this run.

## 2:35 A blocked approval (40 s)

Open **Send**. Show the full list of what will be sent and its reference code.

1. **Get my approval code.** The code appears in a box marked SIMULATED SMS.
2. Type a **wrong** code and press **I approve**: "Wrong code", nothing is approved.
3. Type the right code: "You approved this application."
4. Open **Permit** and turn **Share my application** off, then return to **Send**. The approval is gone. Turn sharing on again; a new approval is needed.

Say: "Approval is tied to this exact application. If the statement or margin changes, or sharing permission is withdrawn, the approval is void."

## 3:15 JanAI Cafe path (30 s)

1. On **Send**, press **Get Cafe code** (QR too, if `segno` is installed).
2. Open **Open Cafe screen (demo)**. Log in with an operator ID such as `demo-operator` and your PIN. Enter the code.
3. Point out: **"You can assist, you cannot approve"**; no statement, risk, gender or category; there is no approve or submit button.
4. Mark the three steps done in order (all **SIMULATED**).

## 3:45 Submit and close (15 s)

Back on the owner tab: **Get my approval code**, enter it, **I approve**, **Send to lender (SIMULATED)**: "No real bank received it." Open **Show activity log**: refused code, cancelled approval, "Log is intact".

If there is time, open `/benchmarks.html`: "81.6% of 147 short typed test utterances handled correctly, the rest asked again; 26 of 26 forbidden code, approve and submit attempts blocked; synthetic data."

## If something goes wrong

- Voice fails: tap or type.
- Badge does not clear: press **Try again**.
- "Too many wrong codes" or "too many code requests": delete the data and start a new case.
- Cafe login refused after several wrong PINs: wait 5 minutes or restart the server.

## Be ready to answer

- **Is Lyzr running?** Only say yes if you have created the agents, set `.env` and seen a "Lyzr agent" label yourself. Otherwise: the client and five prompts are written and tested against a fake service only.
- **Is anything sent to a bank?** No. Simulated.
- **A new business with a year of statements?** The sample statement is synthetic and is not tied to the answers.
- **Does it work without internet?** Answers and consents queue; results and approval need the server.
