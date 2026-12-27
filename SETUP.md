# Run Pramaan AI locally

Start with the [quick start](./README.md#steps-to-run-the-project). This guide covers the one-time setup for your own services.

## Start the app

Run `python pramaan.py setup` once from the extracted project root. After configuration use `python pramaan.py start`. If you prefer separate terminals, the equivalent Windows commands after setup are below.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir api --host 127.0.0.1 --port 8000 --no-access-log
```

```powershell
npm --prefix web run dev
```

Open [the local app](http://localhost:5173/). Stop each server with Ctrl+C. The [health check](http://localhost:5173/api/v1/health) should return `{"status":"ok"}`. It verifies the local connection only. Without configuration, Continue with Google explains the missing setup. There is no guest account.

## Connect your accounts

1. Create a dedicated **Free** Supabase project. Use an asymmetric ES256 or RS256 signing key. Keep the private application schemas out of the exposed schemas. Disable the Data API if unused.
2. Follow the [Google provider guide](https://supabase.com/docs/guides/auth/social-sign-in/auth-google). Create a Google OAuth web client, enable only basic email and profile scopes plus OpenID and add your Google account as a test user if the consent screen is in testing. Add the exact callback shown by Supabase to Google. For a standard project it is `https://<project-ref>.supabase.co/auth/v1/callback`. Use `http://localhost:5173` for the local web origin. Put the client ID and client secret in Supabase's Google provider settings.
3. Enable Google only. Disable email, phone, anonymous access and other providers. In Supabase [URL configuration](https://supabase.com/docs/guides/auth/redirect-urls), use `http://localhost:5173/` for the site and exact allowed return URL. Open the app using that same origin.
4. For a **fresh** project, open the generated `.local/supabase.sql` in a text editor and run its contents once in the Supabase SQL Editor as administrator. This applies [migrations 001–006](./api/migrations) in order in one transaction and enables login for `pramaan_dev_app`. Leave the production role locked. To apply manually instead, run each numbered migration in order followed by `alter role pramaan_dev_app login;`.
5. Give **`pramaan_dev_app`** its own strong password. In a private administrator [psql](https://www.postgresql.org/docs/current/app-psql.html) session connected to this project, enter `\password pramaan_dev_app` and follow the prompts. This is a psql command, not SQL. Keep the administrator password out of the app. Use the new role password in the connection string below.
6. Fill in the server settings and run `python pramaan.py check --database`. Then start the app. Never put a database URL, Google secret, service role secret or Sarvam key in the web project.

### Server settings

Edit the generated **`api/.env`** in a local editor. Keep the tracked template blank. Git ignore rules do not control cloud synchronization. If your folder is synced, you can instead create a local configuration file outside the checkout and set its path in the PowerShell window used for the API. Repeat the first line in new terminals.

```powershell
$env:PRAMAAN_ENV_FILE = Join-Path $env:LOCALAPPDATA 'PramaanAI.env'
if (-not (Test-Path -LiteralPath $env:PRAMAAN_ENV_FILE)) {
  Copy-Item -LiteralPath api/.env.example -Destination $env:PRAMAAN_ENV_FILE
}
```

Edit that file in a local editor. Without this override the server reads the ignored `api/.env`. Existing process environment variables take precedence. [The template](./api/.env.example) lists every setting.

| Setting | Value |
| --- | --- |
| SUPABASE_URL | Project origin such as `https://<project-ref>.supabase.co` |
| SUPABASE_PUBLISHABLE_KEY | Public key beginning with `sb_publishable_` from the same project |
| DATABASE_URL | Copy the project's [connection details](https://supabase.com/docs/guides/database/connecting-to-postgres). For a direct connection use `postgresql://pramaan_dev_app:<encoded-password>@db.<project-ref>.supabase.co:5432/postgres?sslmode=require`. For IPv4 use the session pooler hostname from Connect and the username `pramaan_dev_app.<project-ref>`. URL-encode special characters in the role password. |
| APP_ENV | Keep `development`. The API rejects other database roles for this environment. |

Simulated practice still needs Google and Supabase. Live practice also requires the server's Sarvam key, the initialized credit ledger and verified per-call limits in `PRACTICE_MAX_105B`, `PRACTICE_MAX_PRISM`, `PRACTICE_MAX_BULBUL`, `PRACTICE_MAX_SAARAS` and `PRACTICE_MAX_DOCUMENT` for the services you use. Leave operator probes disabled during practice.

### Verify private history with real accounts

- In browser one sign in as A. Create a simulated draft. Refresh and reopen it. Switch to Live and confirm that the simulated draft disappears. Save a separate live draft. Saving a title never calls Sarvam.
- In browser two sign in as A and reopen the first draft. Delete it. Refocus the first browser and confirm that the draft disappears. Verify deletion persists after restarting FastAPI.
- Sign out in browser two with two tabs open. Both tabs must hide history. Back navigation must not restore private content. Browser one should stay signed in.
- Sign in as B in browser two. Confirm that A's live draft is absent. Create a separate draft and confirm that A cannot see it. Clean up the test drafts. Record outcomes only, with no names, tokens or personal content.

## Enable live practice

Skip this section for simulated practice. Live mode sends relevant study material and answers to the configured Sarvam services and may incur charges. Use a dedicated key. Set `SARVAM_API_KEY` and enter verified maximum costs in credits, with up to six decimal places. A value such as `0.25` means a reservation of one quarter credit, not a price quote or a provider-side spending cap.

| Setting | Enables |
| --- | --- |
| `PRACTICE_MAX_105B` | Required for live text questions and assessment |
| `PRACTICE_MAX_PRISM` | Optional verdict cross-check |
| `PRACTICE_MAX_BULBUL` | Optional spoken prompts |
| `PRACTICE_MAX_SAARAS` | Optional transcription |
| `PRACTICE_MAX_DOCUMENT` | Optional PDF and image extraction |

Leave unused limits blank. Keep operator probes disabled. Use [Indus](https://indus.sarvam.ai/) to check the real balance. Initialize the shared record **once** as an administrator, replacing the placeholder with the verified numeric balance.

```sql
insert into pramaan_control.budget(initial)
values (floor(<verified_balance> * 1000000)::bigint)
on conflict do nothing;

select phase, initial/1000000.0 as starting_credits,
       (initial/2-development)/1000000.0 as development_left,
       (initial-initial/2-demo)/1000000.0 as demo_left
from pramaan_control.budget;
```

Keep the phase at `development` for local use. The ledger reserves half the initial balance for development and half for rehearsal and hosted use. Each request reserves its configured maximum before dispatch. Never reset the ledger to free reservations. Run `python pramaan.py check --live --database`, restart and choose **Live**. The check validates configuration and schema only. Confirm the ledger row with the query above and verify your key and balance separately.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Sign-in returns to a different page | Use `http://localhost:5173/` consistently. Check the Google callback, consent test users and Supabase redirect URL. |
| Database check fails | Use the development role password and the correct project. For IPv4 use the session pooler on port 5432. Check URL encoding and all six migrations. |
| Live practice unavailable | Check the key, positive limits and remaining development allocation. Simulated mode works without Sarvam. |
| Port in use | Stop other servers on 8000 or 5173. Reopen the terminal after installing Node or Python. |
| Settings appear unchanged | Restart both servers. Check existing environment variables and `PRAMAAN_ENV_FILE` overrides. |

## Optional live Sarvam checks

These operator probes are separate from practice. Skip them for normal use. Set `SARVAM_API_KEY`, `PROBE_USER_ID` (the operator's Supabase user UUID), and each verified `PROBE_MAX_*` in **credits** to at most six decimal places. Blank limits disable individual calls. Set `SARVAM_PROBES_ENABLED=true` only for the check window. Restart the API with one worker. Sign in as the operator and open **My History → Live → Operator · Live service checks**.

| Check | Verify |
| --- | --- |
| [105B](https://docs.sarvam.ai/api/token-factory/chat-completions) | A short question with the expected passage ID, maximum 2048 generated tokens (`reasoning_effort: "none"`) |
| [Prism](https://docs.sarvam.ai/api/token-factory/decisions-api) | A valid choice and the expected application rating of 2 |
| [Bulbul](https://docs.sarvam.ai/api-reference/text-to-speech/convert) | Play the synthetic question in the browser |
| [Saaras](https://docs.sarvam.ai/api-reference/speech-to-text/transcribe) | Within ten minutes of Bulbul in the same session, check and edit the transcript |
| [Document AI](https://docs.sarvam.ai/doc-ai/parse/response-format) | One synthetic image wrapped as a one-page PDF. Confirm the known sentence on page one. |

Each click reserves the full bound before dispatch. Document status polling reads the original job. No automated billable retries occur. Review `select service, created_at, units, outcome, elapsed_ms, usage from pramaan_control.reservations order by created_at desc;` as administrator. Usage contains available numeric counters only. No charge is automatically released, including after timeout or restart. Compare with Indus before retrying. Pause on discrepancies or missing cost data. Disable probes after testing. Never reinitialize the budget to reclaim a reservation.

## Reproduce the automated checks

For a fresh checkout on Windows x64, use Python 3.13, Node 24, npm and Chrome. The isolated database tests use a separate PostgreSQL 17 binary package under the ignored `.local` directory. They create a temporary loopback cluster with random credentials and synthetic Auth tables, then shut it down. Without those binaries pytest skips the database suite.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r api/requirements.txt
npm --prefix web ci
npm --prefix .local/pg install --ignore-scripts --no-save @embedded-postgres/windows-x64@17.12.0-beta.19
```

Run the following from the root. Browser tests use intercepted traffic and an isolated Chrome profile on port 5175. They require no live credentials.

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\ruff.exe check api
.\.venv\Scripts\ruff.exe format --check api
.\.venv\Scripts\python.exe -m pytest api -q
npm --prefix web test
npm --prefix web run build
```

When a backend contract changes, regenerate the browser types before building.

```powershell
.\.venv\Scripts\python.exe api/export_schema.py
npm --prefix web run schema
```
