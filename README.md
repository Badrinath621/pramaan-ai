# Pramaan AI

Turn a missed viva question into interview practice. **MindCourt** asks you to defend a claim from your own notes. Review the cited passage, correct your answer, or challenge the verdict. Once you accept an assessment, **InterviewMitra** tests the same reasoning step in a new scenario. Your learning profile tracks technical mastery separately from English communication feedback.

Use typed answers throughout or opt into Telugu–English voice practice. Paste notes directly or upload a PDF or image for text extraction.

[Project overview & problem statement](./PROJECT.md) · [Setup guide](./SETUP.md) · [Architecture](./ARCHITECTURE.md)

## Tech stack

| Layer | Technologies |
| --- | --- |
| Frontend | React 19, TypeScript 5.9, Vite 7, `@supabase/supabase-js`, `lucide-react`, DM Sans & Newsreader fonts |
| Backend | Python 3.13, FastAPI, Uvicorn, Pydantic v2, `httpx`, Pillow |
| Auth & Database | Supabase Auth (Google OAuth, PKCE, `ES256`/`RS256` via `PyJWT[crypto]`), PostgreSQL (`psycopg` v3, Row-Level Security) |
| AI Services (Live mode) | Sarvam `sarvam-105b` (chat/assessment), `sarvam-prism` (rubric cross-check), `bulbul:v4-flash` (TTS), `saaras:v4` (STT codemix), Document AI (PDF/image parsing) |
| API Contracts | OpenAPI 3 generated from FastAPI → `openapi-typescript` (`web/src/api/schema.ts`) |
| Testing & Tooling | `pytest` (with isolated embedded PostgreSQL 17), `ruff`, Playwright (Chrome), Prettier |

## Project structure

```text
pramaan-ai/
├── README.md                  # Quick start, tech stack, and project layout
├── PROJECT.md                 # Problem statement, solution flow, and sample scenario
├── ARCHITECTURE.md            # Mermaid diagrams, DB schema, API surface, and rules
├── SETUP.md                   # Account setup, live mode, troubleshooting, and test guide
├── pramaan.py                 # Local launcher (setup, check, start)
├── fixtures/
│   └── evaluation.json        # Synthetic study notes and sample evaluation cases
├── api/
│   ├── app/
│   │   ├── main.py            # FastAPI app and /api/v1 routes
│   │   ├── auth.py            # Supabase JWKS verifier (Google-only policy)
│   │   ├── config.py          # Environment loader and credit-bound settings
│   │   ├── domain/            # Contracts, citation/rubric validation, progression rules
│   │   ├── providers/         # Sarvam AI adapters (live and simulated doubles)
│   │   └── storage/           # Owner-scoped PostgreSQL store and RLS session gate
│   ├── migrations/            # Ordered idempotent SQL migrations (001–006)
│   ├── tests/                 # Unit, API, setup, and isolated PostgreSQL 17 tests
│   ├── check_config.py        # Secret-free configuration and schema diagnostic
│   ├── export_schema.py       # Exports FastAPI OpenAPI spec to web/openapi.json
│   ├── pytest.ini
│   ├── requirements.in
│   └── requirements.txt       # Pinned Python dependencies
└── web/
    ├── src/
    │   ├── main.tsx           # Auth bootstrap and cross-tab sign-out handling
    │   ├── Landing.tsx        # Public landing page and Google sign-in
    │   ├── History.tsx        # Session list, mode switcher, URL resume, deletion dialog
    │   ├── Practice.tsx       # Notes intake, MindCourt, InterviewMitra, verdict review
    │   ├── VoiceControls.tsx  # Consent prompt, Bulbul playback, Saaras <=30s recorder
    │   ├── Profile.tsx        # Recommended task, mastery comparison, English retries
    │   ├── style.css
    │   └── api/               # Generated OpenAPI types and typed fetch client
    ├── tests/                 # Playwright Chrome end-to-end tests
    ├── index.html
    ├── openapi.json
    ├── package.json
    ├── package-lock.json
    ├── playwright.config.ts
    ├── tsconfig.json
    └── vite.config.ts
```

## Steps to run the project

### Prerequisites

- **Python 3.13**
- **Node.js 24** with **npm**
- **Google Chrome** *(only needed to run Playwright browser tests)*
- A free **Supabase** project + **Google OAuth** client *(required for sign-in and private history; there is no guest mode)*
- A **Sarvam AI** API key *(optional — required only for **Live** mode; **Simulated** mode needs none)*

### 1. Download or clone the repository

```sh
git clone <your-repo-url>
cd pramaan-ai
```

*(Or choose **Code → Download ZIP** on GitHub and extract the folder.)*

### 2. Install dependencies and prepare local files

```sh
python pramaan.py setup
```

*(Use `python3.13` instead of `python` if needed.)* This command:
- Creates `.venv/` and installs pinned Python packages from `api/requirements.txt`
- Installs frontend packages in `web/` with `npm ci`
- Copies `api/.env.example` to `api/.env` (if not already present)
- Generates `.local/supabase.sql` combining migrations `001`–`006`

To preview just the landing page without connecting accounts, skip to **Step 5**.

### 3. Configure Google, Supabase, and `api/.env`

| Mode | Required setup |
| --- | --- |
| Landing page preview | Local install only |
| **Simulated** practice (private history, zero Sarvam calls) | Supabase project + Google OAuth + migrations + `api/.env` |
| **Live** practice (real Sarvam AI calls) | Same setup + `SARVAM_API_KEY`, credit ledger row, and `PRACTICE_MAX_*` bounds |

Follow the one-time walkthrough in [SETUP.md](./SETUP.md#connect-your-accounts) to:
1. Create a Supabase Free project with Google enabled as the only auth provider and `http://localhost:5173/` as the allowed redirect URL.
2. Run the generated `.local/supabase.sql` once in the Supabase SQL Editor as administrator.
3. Set a strong password for the restricted `pramaan_dev_app` database role.
4. Fill in `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and `DATABASE_URL` in **`api/.env`** (keep secrets out of `web/` and Git).
5. *(Optional, for Live mode)* Follow [Enable live practice](./SETUP.md#enable-live-practice) to initialize `pramaan_control.budget` once and set `SARVAM_API_KEY` plus the `PRACTICE_MAX_*` limits you want enabled.

### 4. Verify your configuration

```sh
python pramaan.py check --database
```

For Live mode, run:

```sh
python pramaan.py check --live --database
```

Both checks validate settings and schema access as `pramaan_dev_app` without printing secrets or calling Sarvam.

### 5. Start the app

```sh
python pramaan.py start
```

This starts both servers together:
- **Frontend:** [http://localhost:5173/](http://localhost:5173/)
- **Backend API:** `http://127.0.0.1:8000` (health check: `http://localhost:5173/api/v1/health`)

Press **Ctrl+C** to stop both servers. If you prefer two separate terminals on Windows:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir api --host 127.0.0.1 --port 8000 --no-access-log
npm --prefix web run dev
```

### 6. Try a practice session

1. Open [http://localhost:5173/](http://localhost:5173/) and click **Continue with Google**.
2. Choose **My History → Simulated → New draft**.
3. Follow the [sample notes and two-answer walkthrough](./PROJECT.md#try-the-same-notes-with-two-different-answers) to test:
   - **A1.** Inspect the cited passage behind a MindCourt verdict.
   - **A2.** Correct a confirmed answer and review the updated verdict before accepting.
   - **A3.** Challenge unsupported feedback and confirm unresolved verdicts stay unrated.
   - **A4.** Try two different weak answers on the same notes to see distinct interview questions.
   - **A5.** Follow an interview mistake back to a focused MindCourt exercise.
   - **A6.** Compare technical progress separately from English communication feedback.

Live requests can time out or return incomplete results and may still consume credits. Check your saved progress and remaining balance before retrying.

## Run automated checks

No live credentials or API credits are required. See [Reproduce the automated checks](./SETUP.md#reproduce-the-automated-checks) for installing the optional embedded PostgreSQL 17 binaries used by the isolated database tests.

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\ruff.exe check api
.\.venv\Scripts\ruff.exe format --check api
.\.venv\Scripts\python.exe -m pytest api -q
npm --prefix web run build
npm --prefix web test
```

See [Troubleshooting](./SETUP.md#troubleshooting) if sign-in, database connection, or ports (`8000`/`5173`) fail.
