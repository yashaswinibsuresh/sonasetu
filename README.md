# SonaSetu

**A shared, signed gold khata for job-work between jewellers and karigars.**

Tech4Bharat × GAVS hackathon, problem 2.2 (Agentic AI, JewelTech): gold issued to karigars for job-work is tracked on trust.

When a jeweller gives a karigar 100 g of 22K gold to make a necklace, the gold leaves the shop on the strength of a notebook entry. When the necklace comes back lighter, nobody can say how much of the gap is the agreed wastage, how much is dust still sitting in the workshop's polishing water, how much is a scale that has drifted, and how much is gold kept back. The karigar usually takes the blame, and the karigar usually has no record of their own to answer with.

SonaSetu fixes the record first and then puts agents on top of it.

| Part | What it does |
|---|---|
| **Signed ledger** | Append-only, hash-chained (SHA-256), Ed25519 signatures. Every movement of gold or money is double-entry, sums to zero, and needs two human signatures. Agents can never sign. Every view is rebuilt by replaying the ledger. |
| **Do-Kaanta** | Both sides weigh on their own scales, blind. A reading is shown to the other side only once both are in. Integer milligrams, exact fine gold in micrograms. |
| **Kaanta network** | A joint Kalman filter over every scale's bias, learned from paired weighings (two scales, same piece) and check weights. Flags a drifting scale only when its bias is beyond tolerance with z > 3. |
| **Tula** | Weighted-least-squares data reconciliation with a chi-square global test. Splits a job's gap into scale bias, dilution, recoverable dust and true process loss, sets aside outlier readings, and explains each line in plain words. |
| **FairLoss** | Bayesian loss norms per type of work and a CUSUM per karigar. Flags a sustained pattern, never one job. |
| **Three agents** | **Saathi** works only for the karigar, **Munim** only for the jeweller, **Panch** for neither. A tool gateway binds each agent to its principal and enforces data walls in code. When a wedding order is at risk they agree options in a fixed offer format, ranked by Nash product; each side picks privately. |
| **Gold credit** | A suggested gold limit from signed facts only (on-time rate, within-allowance rate, monthly volume), with the formula shown. A karigar can share a signed, expiring **Sona Patra** with any jeweller, bank or NBFC, verifiable by QR. |
| **Capacity** | Monte Carlo over the karigar's open steps at their own pace. Shops see only a coarse busy level. |
| **Water test** | Density screen with temperature-corrected water density, an Au/Ag/Cu alloy model, porosity allowance and reference-piece calibration. It can request an assay; it never changes a balance. |
| **GST** | Section 143 job-work challans, register with one-year alerts, ITC-04 CSV. |
| **Dust lots** | The karigar sends a month's dust to a refiner; the assay is allocated back to each jeweller by WLS on Tula's estimates, exact to the microgram. |
| **Number-safe voice** | Grammar-constrained parsing of Hindi, Kannada and English number words, Devanagari and Kannada numerals, tola and pavan, with a digit-by-digit read-back before anything is saved. |

## Try it

The app has two worlds:

- **Demo**: six months of simulated job-work between 3 shops and 10 karigars, with faults planted on purpose (a drifting scale, a karigar keeping extra gold, diluted returns, typing errors). Tap a person on the home page to log in as them. Demo signing PIN: `1234`. Anyone can reset it from *More → Reset demo*.
- **Live**: real accounts. Sign up with a mobile number and a PIN. A jeweller adds karigars by number and sends them an invite link on WhatsApp; the karigar sets their own PIN. Karigars can also add their jewellers, setters, polishers and refiner.

### Demo walkthrough (about 5 minutes)

1. **Manjunath** (karigar): *Mera Khata* shows what each of three shops owes and how much of their gold is in the workshop. Three wedding orders are due the same week; Saathi has flagged them.
2. **Agreements**: Panch shows up to three options per job (a helper for one step, split delivery, a later due date), scored for both sides. Pick one, then log in as the jeweller and pick the same one: the job's due date or steps update.
3. **Jobs → plain haar → Tula**: a notebook would say Manjunath owes 0.169 g. Tula shows that Ravi Jewellers' counter scale reads about +17 mg, 0.870 g is in dust waiting for the refiner, and the karigar actually saved 0.688 g under the allowance.
4. **Ravi Jewellers** (jeweller): a red card says the counter scale has drifted since 18 Nov; *Kaanta* shows the evidence.
5. **More → Evaluation**: detection results against the planted truth.
6. **Water test** (extra): on any in-progress job, *Water test*. Try 10 g in air with 0.562 g displaced, claimed 916: consistent.

### Evaluation (demo world, seed 11)

Recomputed on every rebuild; see `sonasetu/metrics.py`.

| Check | Result |
|---|---|
| Drifting counter scale (planted from 12 Nov) | detected 18 Nov, estimated +17.5 mg, 0 false alerts on 12 other scales |
| Karigar keeping ~0.9% extra (planted 23 Sep) | flagged 8 Oct, 0 of 9 honest karigars flagged |
| Typing errors at the counter | 78 of 78 caught by two-scale capture |
| Diluted returns | 11 of 16 surfaced via hallmark records, 0 false positives |
| Jobs where a single-scale notebook blames an honest karigar | 82 of 473 |
| Agent data-wall attacks | 5 of 5 blocked |
| Ledger | 7,913 signed entries, chain verified |

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn sonasetu.app:app --reload
# open http://localhost:8000
```

The first start builds the demo world (about 8 seconds). Data is kept in `./data` (set `SONASETU_DATA` to move it).

Tests:

```bash
pip install pytest
pytest -q
```

## Deploy

**Render** (recommended): *New → Blueprint* and pick this repository. `render.yaml` creates a web service from the `Dockerfile` on the free plan with a generated session secret. The free plan sleeps when idle and does not keep data across restarts; for real use switch to the `starter` plan and enable the disk block in `render.yaml` so data lives on a persistent disk at `/data`.

**Any Docker host**:

```bash
docker build -t sonasetu .
docker run -p 8000:8000 -v sonasetu-data:/data -e SONASETU_SECRET=$(openssl rand -hex 32) sonasetu
```

Run a single worker: the in-memory views are rebuilt from the ledger and owned by one process. Put it behind HTTPS and set `SONASETU_SECURE_COOKIE=1`.

### Environment variables

| Variable | Needed | Purpose |
|---|---|---|
| `SONASETU_SECRET` | yes, in production | Signs session cookies and seeds the platform key for Sona Patra. Generated into `data/secret.key` if not set. |
| `SONASETU_DATA` | no | Data folder (default `./data`, `/data` in Docker). |
| `SONASETU_SECURE_COOKIE` | behind HTTPS | Set to `1` to mark cookies secure. |
| `ANTHROPIC_API_KEY` | optional | Turns on Claude for Saathi, Munim and Panch chat and for reading a photo of a scale display. Without it, agents answer in a deterministic offline mode and the photo button is hidden. |
| `SONASETU_MODEL` | optional | Claude model id (default `claude-opus-5-5`). |
| `SARVAM_API_KEY` | optional | Turns on spoken weights (Sarvam `saaras:v4` speech-to-text). Without it, typed and spoken-style text still work. |
| `SONASETU_NO_DEMO` | optional | Set to `1` to run without the demo world. |

## What is real and what is not yet

Honest limits of this version:

- **Login is phone number + PIN without OTP.** SMS OTP needs a DLT-registered sender; add it before wide use.
- **Keys are custodial.** Each party's Ed25519 key is held by the server and used only after that party re-enters their PIN. Device-held keys are the next step.
- **Payments are UPI deep links plus a UTR the payer enters, countersigned by the payee.** SonaSetu never holds money. Gateway payouts need business verification.
- **WhatsApp** is used through `wa.me` share links, not the Business API.
- **The demo world is simulated.** The evaluation measures the method against planted truth, not field data. Capacity forecasts have not been calibrated prospectively.
- **A new scale starts with a wide tolerance** (tens of mg) that narrows as Kaanta learns it; a check weight speeds this up.
- **The water test is a screen, not an assay**, and says so on every result.
- **The fair-pay benchmark is illustrative**; set your state's notified minimum wage for skilled work.

## Layout

```
sonasetu/
  kernel/        ledger, units, kaanta, tula, fairloss, capacity, water, gst
  agents/        gateway (data walls), negotiation, agents (Saathi, Munim, Panch)
  perception/    number-safe parsing, speech and photo adapters
  sim/           market simulator with planted faults
  service.py     every flow, replayed from the ledger
  accounts.py    phone + PIN accounts, invites, contacts
  app.py         HTTP API (FastAPI)
  metrics.py     evaluation against planted truth
web/             phone-first PWA (vanilla JS, ECharts, offline shell)
tests/           kernel properties and an end-to-end two-account job
```

All people and shops in the demo are fictional.
