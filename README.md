# personalearn-server

Backend API for PersonaLearn (FastAPI + MongoDB/Beanie). It turns uploaded curricula into
personalized courses and connects to AI, storage, email and avatar-video providers. Each
provider has a local stand-in, so the server runs with **only MongoDB** during development.

## Setup

Needs **Python 3.12 or newer** (3.13 recommended).

### Windows

```bash
cd personalearn-server
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
cp .env.example .env
```

Activate it (optional when you call `.venv/Scripts/python` directly):
PowerShell `.venv\Scripts\Activate.ps1`, Git Bash `source .venv/Scripts/activate`.

### macOS

macOS ships Python 3.9, which is too old, so use [uv](https://docs.astral.sh/uv/) to get 3.13.
Keep the virtual environment **outside OneDrive** (thousands of small files shouldn't sync):

```bash
python3 -m pip install --user uv                  # once; installs to ~/Library/Python/3.9/bin
export PATH="$HOME/Library/Python/3.9/bin:$PATH"  # add this line to ~/.zshrc to keep it
uv venv --python 3.13 ~/.venvs/personalearn-server
cd personalearn-server
VIRTUAL_ENV=~/.venvs/personalearn-server uv pip install -e ".[dev]"
cp .env.example .env
source ~/.venvs/personalearn-server/bin/activate  # in each new terminal
```

In VS Code: **Python: Select Interpreter** → **Enter interpreter path…** →
`~/.venvs/personalearn-server/bin/python`.

### Then edit `.env`

- `MONGO_URI`: your MongoDB Atlas connection string, or `mongodb://localhost:27017`.
  The name must be exactly `MONGO_URI`. Comments start with `#` (not `//`).
  For Atlas, add your computer's IP under **Security → Network Access** first.
- `JWT_SECRET`: your own random value. Generate one with
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
  Each developer uses their own; never share or commit it.

## Run

With the virtual environment activated (Windows without activating: prefix with
`.venv/Scripts/`):

```bash
python -m uvicorn app.main:app --reload
```

- Health check: http://localhost:8000/health
- Interactive API docs (Swagger): http://localhost:8000/docs. To call protected endpoints,
  click **Authorize** and paste the `accessToken` from `/users/login` or `/users/verify-email`.

With `EMAIL_BACKEND=console`, emails such as verification codes and reset links are
**printed in the server terminal** instead of being sent.

### Background jobs (course generation, videos)

By default (`JOB_BACKEND=inprocess`) jobs run inside the API process: nothing else to start.
In production use Redis and a separate worker, so jobs survive restarts and deploys:

```bash
# .env: JOB_BACKEND=redis and REDIS_URL=redis://... (Upstash: rediss://default:<password>@<host>:6379)
python -m uvicorn app.main:app          # the API queues jobs
arq app.worker.WorkerSettings           # the worker runs them (one worker)
```

Jobs are deduplicated by name and id, so a double-click never builds a course twice. When
the worker starts it marks generations cut off by a crash as failed (the learner presses
**Try again**) and resumes polling for videos still being made.

### Run everything with Docker

```bash
cp .env.example .env        # set JWT_SECRET (any 64 random characters)
docker compose up --build   # MongoDB, Redis, the API on :8000 and the worker
```

## Try it in Swagger

1. Start the server, then open http://localhost:8000 (it redirects to `/docs`).
2. `POST /users/signup` → **Try it out** → **Execute**. The example body is valid as is.
3. Look in the **server terminal** for the box `DEV EMAIL (not actually sent)` and copy the
   6-digit code. Codes expire after 10 minutes; `POST /users/resend-verification-code`
   sends a new one (once a minute).
4. `POST /users/verify-email` with that email and code → copy `accessToken` from the response.
5. Click **Authorize** (top right), paste the token, then try `GET /users/me` and the
   `curriculum` endpoints. Access tokens last 15 minutes; log in again or use
   `/auth/refresh` when it expires.

## Endpoints

| Method | Path                                                 | Purpose                                                                                                                                                                                                                                                                            |
| ------ | ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| GET    | `/health`                                          | Service + database status                                                                                                                                                                                                                                                          |
| POST   | `/users/signup`                                    | Create account (student/parent/teacher); emails a 6-digit code                                                                                                                                                                                                                     |
| POST   | `/users/verify-email`                              | Confirm code → login tokens                                                                                                                                                                                                                                                       |
| POST   | `/users/resend-verification-code`                  | New code (60 s cooldown)                                                                                                                                                                                                                                                           |
| POST   | `/users/login`                                     | Email + password → tokens (403 `EMAIL_NOT_VERIFIED` if unverified)                                                                                                                                                                                                              |
| GET    | `/users/me`                                        | Current user (needs `Authorization: Bearer <accessToken>`)                                                                                                                                                                                                                       |
| POST   | `/auth/refresh`                                    | New token pair; the old refresh token stops working                                                                                                                                                                                                                                |
| POST   | `/auth/logout`                                     | Revoke a refresh token                                                                                                                                                                                                                                                             |
| POST   | `/auth/forgot-password`                            | Email a reset link (same answer whether or not the account exists)                                                                                                                                                                                                                 |
| POST   | `/auth/reset-password`                             | Set a new password with the link's token                                                                                                                                                                                                                                           |
| POST   | `/curriculum/create`                               | Upload a PDF, Word `.docx` or `.doc` (multipart: `title`, `description`, `file`; max 25 MB). Teachers may add `assignedTo` (student ids in their class); parents may add `childId`                                                                                                                                                                              |
| GET    | `/curriculum`                                      | Your library, newest first: your uploads plus material assigned to you (`assignedByTeacherName`, `isOwner: false`)                                                                                                                                                                                                                                                         |
| GET    | `/curriculum/{id}`                                 | One material from your library (404 otherwise)                                                                                                                                                                                                                                                 |
| GET    | `/curriculum/{id}/file`                            | Short-lived link to the original file (5 minutes). PDFs open in the browser; Word files download. `/curriculum/{id}/pdf` is an alias                                                                                                                                             |
| DELETE | `/curriculum/{id}`                                 | Delete an upload, its file and every course built from it (403 `NOT_OWNER` for material shared with you)                                                                                                                                                                                                                                                      |
| GET    | `/files/download?token=…`                         | Serves the file from that link (no login header needed)                                                                                                                                                                                                                            |
| POST   | `/curriculum/{id}/enroll`                          | Personalize: `learningStyle`, `learningPace`, `mediaPreference` (+ optional `avatarId`, `voiceId`, `additionalPreferences`). Returns **202** with `generationStatus: "queued"`; the course is built in the background. Enrolling again after a failure retries |
| GET    | `/curriculum/{id}/user-curriculum`                 | Your personalized course. Poll every 2-3 s until `generationStatus` is `ready` or `failed` (then `generationError` says why)                                                                                                                                               |
| GET    | `/user-curricula/{ucId}/lessons/{module}/{lesson}` | One lesson (numbers start at 1) with `previous`/`next` positions. 409 `COURSE_NOT_READY` while generating                                                                                                                                                                    |
| POST   | `/curriculum/{ucId}/attempt`                       | Answer a quiz question: `moduleNumber`, `lessonNumber`, `quizIndex`, `selectedIndex` (0-3). Returns whether it's right, the lesson's state and course progress                                                                                                             |
| POST   | `/curriculum/{ucId}/explain`                       | Ask the tutor about your answer (answer the question first, or 409 `ANSWER_FIRST`). Hints only until the answer is revealed                                                                                                                                                      |
| POST   | `/user-curricula/{ucId}/lessons/{m}/{l}/complete`  | Mark a lesson done (safe to repeat). Returns progress and the `next` lesson                                                                                                                                                                                                      |
| GET    | `/progress/{ucId}`                                 | Progress summary: % done, lessons completed, average quiz score, where to resume                                                                                                                                                                                                   |

**Milestone 3: teachers and parents**

| Method | Path | What it does |
|---|---|---|
| GET    | `/classes/lookup?code=`                    | Students: whose class a code belongs to (teacher's name only) |
| POST   | `/users/join-class`                        | Students: join with `classCode` (409 `ALREADY_JOINED`) |
| GET    | `/users/classes`                           | Students: classes you've joined |
| DELETE | `/users/classes/{teacherId}`               | Students: leave a class |
| GET    | `/curriculum/teacher/students`             | Teachers: roster with `totalAssigned` / `completedCount` |
| GET    | `/curriculum/teacher/students/{studentId}` | Teachers: one student's progress on your material. Never their preferences or own uploads |
| DELETE | `/curriculum/teacher/students/{studentId}` | Teachers: remove a student (your material is unassigned from them) |
| POST   | `/curriculum/{id}/assign`                  | Teachers: share your material with `studentIds` in your class (safe to repeat) |
| GET/POST | `/parent/children`                       | Parents: list / add child profiles (`name`, `avatarColor`; no email or password; max 10) |
| GET/PATCH/DELETE | `/parent/children/{id}`          | Parents: one child; deleting removes their courses and quiz history (your uploads stay) |
| GET    | `/parent/children/{id}/curricula`          | Parents: the material you set for a child, with their progress |

**Child mode.** Parents add `?childId=` to `GET /curriculum`, `GET /curriculum/{id}`,
`/file`, `/enroll` and `/user-curriculum` to act for one of their children (403 for anyone
else's child or for non-parents). Course-id routes (lessons, quizzes, progress) need no
flag: the course belongs to the parent's account.

**Avatar video (Milestone 4).** Courses with a video or mixed preference get one avatar
video per lesson.

| Method | Path | What it does |
|---|---|---|
| GET    | `/heygen/avatars`               | `{library, custom}`: provider avatars (cached 1 h) and your own photo avatars |
| GET    | `/heygen/voices`                | Voices you can pair with a photo avatar |
| POST   | `/heygen/avatars`               | Multipart `name`, `photo` (PNG/JPEG, ≤ `MAX_AVATAR_PHOTO_MB`), `consent=true`, optional `voiceId`. Stores a consent record (who, when, IP, user agent). 422 `CONSENT_REQUIRED` without consent |
| DELETE | `/heygen/avatars/{id}`          | Remove one of your photo avatars |
| POST   | `/heygen/video/{ucId}`          | Body `{avatarId, voiceId?}`. Picks the course avatar and starts (or restarts) the lesson videos. 202 |
| GET    | `/heygen/video/{ucId}/status`   | Course video status plus each lesson's `queued / processing / completed / failed` and URL |
| POST   | `/webhooks/heygen`              | HeyGen callback. Checks the `signature` header (HMAC-SHA256 of the body with `HEYGEN_WEBHOOK_SECRET`), ignores repeats. 404 when no secret is set |

Videos also finish without the webhook: a background job polls every
`VIDEO_POLL_INTERVAL_SECONDS` for up to `VIDEO_POLL_MAX_MINUTES`, and unfinished renders
resume when the server restarts. With `VIDEO_PROVIDER=fake` the library has six sample
avatars and every video is a short sample clip served from `/static`, ready after
`FAKE_VIDEO_DELAY_SECONDS`. Put `#failvideo` in the material's title to see a
failed video. The real provider uses the HeyGen **v3** API (v1/v2 are retired).

Every error response has the shape `{"code": "...", "message": "..."}`.

Quiz answers are checked on the server. A question's correct answer and explanation are
only sent once it is **revealed**: after a right answer, or after `QUIZ_REVEAL_AFTER_ATTEMPTS`
wrong tries (default 3). A lesson's quiz score is the % of questions right on the first try.
A lesson completes when every question is passed (or it's marked complete); course progress
is completed lessons ÷ lessons. Every answer is also stored in `quiz_attempts`. With `AI_PROVIDER=fake` a course is a fixed sample built around the material's
title, ready after a few seconds (`FAKE_AI_DELAY_SECONDS`). Type `#fail` in the extra notes
to see a failed generation.

## Postman and UAT

- `postman/`: a collection with tests for every endpoint, including the negative cases. See
  [postman/README.md](postman/README.md).
- `docs/UAT.md`: acceptance scenarios to run in the real frontend, with a results log.

## Logs

Every request gets one log line with a request ID (also returned as the `X-Request-ID`
header), its status and its duration, plus the user ID when the request is logged in.

- `logs/app.log`: everything (requests, sign-ups, logins, warnings, errors)
- `logs/errors.log`: warnings and errors only. Start here when something goes wrong.

`LOG_FORMAT=json` writes one JSON object per line (time, level, logger, request_id,
message, exception) for log platforms; the Docker image uses it with `LOG_TO_FILE=false`.

Levels: `INFO` = success, `WARNING` = rejected request (bad password, bad code,
rate limit, 4xx), `ERROR` = server failure (5xx, with full traceback). Files rotate at 5 MB
(5 kept). Passwords, codes, tokens and database credentials are never written to the logs.
Emails are masked (`d***@example.com`).

## Tests

With the virtual environment activated:

```bash
python -m pytest              # all tests (unit + API)
python -m pytest --cov=app    # with coverage
python -m pytest -m live      # opt-in: real Atlas connection check
python -m ruff check . && python -m ruff format --check .
```

Database tests use a **separate `personalearn_test` database** (from `TEST_MONGO_URI`, or
`MONGO_URI` if that's unset), wiped after each run. Your real data is never touched. If no
database is reachable, those tests are skipped.

## Security notes

- Passwords: argon2id; 8+ characters including a number.
- Verification codes and reset tokens are stored only as keyed hashes; they expire after
  10 and 30 minutes and work once. Wrong codes lock after 5 attempts.
- Access tokens last 15 minutes. Refresh tokens are rotated, and reusing an old one logs out
  every device.
- Login, forgot-password and resend never reveal whether an email is registered.
- The `admin` role can't be chosen at signup.
- Auth endpoints, uploads and course generation are rate-limited per IP (in memory, so per
  API instance: run one instance, or put a shared limiter in front).
- Daily cost limits per account (rolling 24 h): `MAX_COURSE_GENERATIONS_PER_DAY` (default 20,
  retries count) and `MAX_VIDEO_COURSES_PER_DAY` (default 5). Over the limit: 429
  `DAILY_LIMIT` with `Retry-After`. Children count toward their parent's account.
- Security headers on every response: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a strict
  `Content-Security-Policy` (looser on `/docs`, none on file downloads so PDFs open), and
  `Strict-Transport-Security` when `APP_ENV=production`.
- `TEST_VERIFICATION_CODE` (CI only) is refused unless `APP_ENV` is development/test and
  `EMAIL_BACKEND=console`.
- CI runs `pip-audit` on every pull request.
- Uploaded text is treated as untrusted. Every AI response is validated (4 options, answer
  index in range, size limits from config) and retried once before the course is marked
  failed; learners only ever see a safe failure message.
- Uploads may be PDF, Word `.docx` or Word `.doc`. The type is detected from the file's
  content, not its name. Password-protected, damaged and macro-enabled documents (`.docm`,
  or `.doc` with macros) are refused. Files are stored under random names and only served
  through links that expire after 5 minutes.
- Text extraction: pypdf for PDF; zipfile + defusedxml for `.docx` (blocks malicious XML and
  zip bombs); olefile + a small [MS-DOC] reader for `.doc`. All are permissively licensed
  (no AGPL). Scanned, image-only files upload fine but report `hasText: false`.
- `tests/fixtures/` holds a few small Word-made documents, since genuine `.doc` files can't
  be created in pure Python.

## Deploy

The same Docker image runs the API and the worker. Any container host works (Render, Fly.io,
Railway, a VM); the steps below use Render as the example.

**You need:** a MongoDB Atlas cluster (M10+ for production, or M0 to try it), a Redis
database (Upstash free tier is enough), and the provider accounts (Gemini, Cloudinary,
Resend, HeyGen).

1. **Web service** (the API): Docker, this repository. Health check path `/health`.
   Render sets `PORT` itself.
2. **Background worker**: same repository and Dockerfile, start command
   `arq app.worker.WorkerSettings`. One instance.
3. **Environment** (both services; mark secrets as secret):

   | Variable | Value |
   |---|---|
   | `APP_ENV` | `production` |
   | `JWT_SECRET` | 64 random characters, e.g. `openssl rand -hex 32` |
   | `MONGO_URI`, `MONGO_DB_NAME` | Atlas connection string; `personalearn` |
   | `CORS_ORIGINS`, `FRONTEND_URL` | the frontend's https address |
   | `JOB_BACKEND`, `REDIS_URL` | `redis`; the Upstash `rediss://` URL |
   | `STORAGE_BACKEND` + `CLOUDINARY_*` | `cloudinary` and its keys |
   | `AI_PROVIDER`, `GEMINI_API_KEY`, `GEMINI_MODEL` | `gemini` and its key |
   | `EMAIL_BACKEND`, `RESEND_API_KEY`, `EMAIL_FROM` | `resend`, key, an address on a verified domain |
   | `VIDEO_PROVIDER`, `HEYGEN_API_KEY`, `HEYGEN_WEBHOOK_SECRET` | `heygen` and its keys |

4. **Atlas network access**: allow the host's outbound IPs (or 0.0.0.0/0 with a strong
   password while trying it out).
5. **HeyGen webhook**: add an endpoint `https://<api>/webhooks/heygen` for
   `avatar_video.success` and `avatar_video.fail`, and put its secret in
   `HEYGEN_WEBHOOK_SECRET`. Videos still finish by polling if the webhook is missing.
6. **Frontend**: build with `VITE_API_URL=https://<api>` and host the `dist/` folder on any
   static host (Render static site, Netlify, Vercel). Add its address to `CORS_ORIGINS`.
7. **Check**: `GET /health` says `"database": "ok"`; run the Postman collection against
   the deployed URL (a test account), then the frontend UAT.
