# Postman collection

End-to-end API checks, one folder per milestone phase. Each request has test scripts
(status code + key fields), and the negative cases (401/404/409/422) sit next to the
happy path.

| File | What it is |
|---|---|
| `PersonaLearn.postman_collection.json` | The requests and their tests |
| `local.postman_environment.json` | `baseUrl` (http://localhost:8000) and the test `password` |
| `fixtures/` | Files the upload requests send |

## Run it in the Postman app

1. Start the server with the stand-in providers (`AI_PROVIDER=fake`, `EMAIL_BACKEND=console`).
2. **Import** both JSON files, then pick the **PersonaLearn local** environment (top right).
3. Open the collection → **Run**. Untick everything after **1. Auth → Sign up (new student)**
   for the first pass, or just run that one request.
4. Copy the 6-digit code from the server terminal (box `DEV EMAIL (not actually sent)`)
   into the collection variable **verificationCode** (collection → *Variables* tab).
5. Run the whole collection. Tokens, IDs and file links are captured automatically.

If an upload request shows the file as missing, open it and re-select the file from
`postman/fixtures/` (the Postman app sometimes needs this once after import).

## Run it from the command line (Newman)

```bash
npm install -g newman
newman run postman/PersonaLearn.postman_collection.json \
  -e postman/local.postman_environment.json \
  --working-dir postman \
  --env-var verificationCode=123456   # the code from the server terminal
```

### Unattended (CI)

Start the server with a fixed test code, then pass the same code to Newman. Nothing needs
copying, and the whole collection runs on its own (this is what CI does):

```bash
APP_ENV=development EMAIL_BACKEND=console AI_PROVIDER=fake VIDEO_PROVIDER=fake \
  RATE_LIMIT_ENABLED=false FAKE_VIDEO_DELAY_SECONDS=1 TEST_VERIFICATION_CODE=123456 \
  python -m uvicorn app.main:app

newman run postman/PersonaLearn.postman_collection.json \
  -e postman/local.postman_environment.json --working-dir postman \
  --env-var verificationCode=123456
```

`TEST_VERIFICATION_CODE` makes every verification code that value. The server refuses to
start with it unless `APP_ENV` is development/test and `EMAIL_BACKEND=console`.

## Keeping it up to date

Folders: 0 Health (also checks the security headers), 1 Auth, 2 Curriculum,
3 Personalize & generate, 4 Quizzes & progress, 5 Teacher & Parent, 6 Avatar video
(library, voices, photo avatar with and without consent, video course, polling to completion,
webhook signature), 9 Clean up.

When an endpoint is added or changed, add or update its request in the matching folder,
including at least one negative case. Folder `9. Clean up` stays last.
