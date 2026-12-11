# User acceptance testing (UAT)

Acceptance scenarios from the PersonaLearn Server Plan (section 9.4), run **in the real
frontend** against this server. Record every run in the results log at the bottom.

## How to run a round

1. Server: stand-in providers (`STORAGE_BACKEND=local`, `AI_PROVIDER=fake`,
   `EMAIL_BACKEND=console`, `VIDEO_PROVIDER=fake`), then
   `python -m uvicorn app.main:app --reload`.
2. Frontend: `npm run dev` in `personalearna-frontend` (http://localhost:5173).
3. Keep the server terminal visible: verification codes and reset links print there.
4. Keep MongoDB Compass open on the `personalearn` database to check the stored data.
5. Work through the scenarios, mark each step Pass/Fail, and add a row to the log.

### Automated rounds (Playwright)

The frontend repo has an end-to-end suite that runs these scenarios in a real browser
against a real server (`e2e/` in `personalearna-frontend`):

```bash
cd personalearna-frontend
PYTHON=~/.venvs/personalearn-server/bin/python3 npm run e2e
```

It starts its own server (port 8001, database `personalearn_e2e`, which is dropped first)
and Vite (port 5174), reads codes and reset links from the server's console output, and
writes `e2e/.artifacts/results.json`. Record each automated round as "Playwright" below; a
person should still spot-check the look and feel by hand.

Useful test data: `postman/fixtures/sample-syllabus.pdf` (valid), any `.txt`/`.png`
(wrong type), a file over 25 MB (too large), and a scanned PDF with no text layer.

---

## Milestone 1: student learning loop

### S1: Sign up and verify email

| # | Step | Expected |
|---|---|---|
| 1 | Sign up as a student with a new email and a password like `Sunflower42` | Taken to Verify Email; a 6-digit code appears in the server terminal |
| 2 | Enter a wrong code | "Invalid code" message; you stay on the page |
| 3 | Press **Resend** twice quickly | First works; second asks you to wait (60 s cooldown) |
| 4 | Enter the newest code | Logged in and taken to the app |
| 5 | Try to sign up again with the same email | "Email already in use" |
| 6 | Compass: `users` | One document; `email.verified: true`; a `password_hash`, no plain password |

### S2: Log in, unverified login, password reset

| # | Step | Expected |
|---|---|---|
| 1 | Log out, log in with the right password | Logged in |
| 2 | Log in with a wrong password | Generic "email or password is wrong" (doesn't say which) |
| 3 | Sign up a second account, don't verify, log in | Sent to Verify Email |
| 4 | **Forgot password** with your email, then with an unknown email | Same message both times; reset link printed in the server terminal only for yours |
| 5 | Open the reset link, set a new password, log in with it | Works; old password no longer works |
| 6 | Open the same reset link again | "Link expired or already used" |

### S3: Upload a curriculum

| # | Step | Expected |
|---|---|---|
| 1 | Upload `sample-syllabus.pdf` with a title | Appears at the top of **Uploads** |
| 2 | Upload a `.docx` | Accepted; shows as a Word file |
| 3 | Upload a `.txt` or image | Clear "unsupported file type" message; nothing added |
| 4 | Upload a file over 25 MB | "File too large" message |
| 5 | **View PDF** on the upload | PDF opens in a new tab |
| 6 | Wait 5+ minutes, reuse that tab's URL | Link expired |
| 7 | Compass: `curricula` | Has `extracted_text`, `file.key` is random (not your filename) |

### S4: Personalize and generate a course

| # | Step | Expected |
|---|---|---|
| 1 | Open an upload → **Personalize** → pick style, pace, **Text**, add a note | A "building your course" state shows for a few seconds |
| 2 | Wait | Course overview: title, summary, objectives, modules and lessons |
| 3 | Repeat on another upload with **Video** or **Mixed** | Avatar step shown before generating; course builds |
| 4 | Repeat with **Audio** | No avatar step |
| 5 | Personalize an upload that already has a course | Told it's already personalized; taken to the course |
| 6 | Personalize with `#fail` in the extra notes (fake AI only) | Failed state with a "try again" option; retrying with new answers builds the course |
| 7 | Upload a scanned PDF (no text) and personalize it | Clear message that the file has no readable text |
| 8 | Compass: `user_curricula` | One per material; `generation_status: "ready"`; quizzes have `correct_index` |

### S5: Read a lesson, take a quiz, see progress

| # | Step | Expected |
|---|---|---|
| 1 | From the overview, open lesson 1 | Lesson text shows; reading progress bar moves |
| 2 | **Next lesson** across a module boundary | Goes to the next module's first lesson |
| 3 | **Take the Quiz**, choose a wrong answer | Marked wrong; the correct answer is **not** shown; "tries left" shown |
| 4 | Ask the tutor about the wrong answer | A hint that doesn't give the answer away |
| 5 | Choose the right answer | Marked correct; answer and explanation shown; lesson marked complete when all its questions are right |
| 6 | On another question, choose wrong 3 times | The answer is revealed so you can move on; the question still isn't passed |
| 7 | Mark a lesson complete without the quiz | Lesson shows a tick; progress goes up |
| 8 | Back to the overview, then refresh | Progress %, ticks and quiz scores are the same after the refresh |
| 9 | Finish every lesson | Course shows 100% and completed |
| 10 | Compass | `quiz_attempts` has one row per answer; `user_curricula` shows `attempts`/`passed` on each quiz |

### S6: Delete and refresh

| # | Step | Expected |
|---|---|---|
| 1 | Refresh the browser on the Curriculum Detail, Overview and Lesson pages | Each page reloads with its data (no blank page) |
| 2 | Delete an upload that has a course | It disappears from Uploads; its course link now says not found |
| 3 | Compass | The `curricula` document and its `user_curricula` are gone; the file is gone from `uploads/` |

---

## Milestone 3: teachers and parents

Use three browsers or profiles (or private windows): teacher, student, parent.

### T1–T4: Teacher class

| # | Step | Expected |
|---|---|---|
| T1 | Sign up as a **Teacher**, open **Invite Students** | An 8-character class code |
| T2 | As a student: **Join a Class**, type the code (any case, spaces are fine) → **Find Class** → **Join** | "This is {teacher}'s class", then "You're in!". A wrong code says it doesn't match |
| T3 | Teacher: **Upload Material** → title → **Continue** → the student is ticked → **Assign & Create Curriculum** | Back on the dashboard: "0 of 1 assigned completed". The student's Uploads shows it with "Assigned by {teacher}" and no delete button |
| T4 | Student personalizes it (add a private note) and completes a lesson. Teacher opens the student | Shows the material, "In progress" and a %. Never the student's style, pace, notes, or their own uploads |
| T5 | Teacher: **Remove from class** | Student disappears from the roster; the material leaves the student's Uploads |
| T6 | Compass: `class_links`, `curricula.assigned_to` | One link per teacher/student; the student's id in `assigned_to` |

### P1–P4: Parent and child

| # | Step | Expected |
|---|---|---|
| P1 | Sign up as a **Parent** → **Add Child** (name + colour) | Child's page opens; no email or password asked |
| P2 | **Upload Material** on the child's page | Listed on the child's page as "Not personalized yet" |
| P3 | **Learn as {child}** → open the material → personalize → read a lesson → **Mark complete** | Banner "Learning as {child}" on every page (also after a refresh); the Uploads title is "{child}'s lessons" |
| P4 | **Back to parent view** | The child's page shows a % complete; the dashboard card shows "0 of 1 completed" (until the course is finished) |
| P5 | Delete the child's profile | Their courses and quiz history are gone (Compass: `user_curricula`, `quiz_attempts`); your upload stays |

## Milestone 4: avatar video

Run with `VIDEO_PROVIDER=fake`: six sample avatars, and every video is a short sample clip,
ready after `FAKE_VIDEO_DELAY_SECONDS`. Put `#failvideo` in the material's title to make its
videos fail.

| ID | Steps | Expected |
|---|---|---|
| V1 | Personalize a material with **Video** → **Pick a character** → search, pick one → **Continue** | Back on the course: "Making your videos… n%", then "Your videos are ready · Taught by {name}" |
| V2 | Personalize with **Mixed** → **Upload a photo** → choose a JPEG/PNG, name, voice → **Use this photo** without ticking consent, then with it | Without consent: "Please confirm you have permission…" and nothing is uploaded. With it: the course says "Taught by {name}"; the avatar is listed under "Your avatars" in the library and can be deleted |
| V3 | Open a lesson of a ready video course; then repeat with a material titled with `#failvideo` | The video plays above the lesson text. For the failing one: the course banner says the videos couldn't be made, the lesson shows why, and **Try again** queues it again |
| V4 | Personalize with **Video** → **Skip for now** | The course works as text; the course page and each lesson offer **Choose avatar** |

---|---|---|
| V1 | Personalize a material with **Video**, then pick a library avatar | `GET /heygen/video/{ucId}/status` goes `processing` → `completed` within ~5 s per lesson |
| V2 | Upload a photo avatar, first without ticking consent, then with it | Without consent: "You must confirm consent". With it: the avatar appears under "Your avatars" |
| V3 | Open a lesson of the video course | The video plays; a lesson with `#failvideo` shows a failed state with a retry |

## Milestone 5: hardening

| ID | Steps | Expected |
|---|---|---|
| H1 | Personalize more courses than `MAX_COURSE_GENERATIONS_PER_DAY` (set it to 2 to try) | The third shows "You've built 2 courses in the last 24 hours…"; another account is unaffected |
| H2 | `JOB_BACKEND=redis` + `REDIS_URL`, run the API and `arq app.worker.WorkerSettings`; personalize a course, then restart the API while it builds | The course still finishes (the worker builds it); a worker restart mid-build marks it failed and **Try again** works |
| H3 | `docker compose up --build`, then S1–S4 against http://localhost:8000 | Same results as without Docker |
| H4 | `curl -i /health` | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy`; plus `Strict-Transport-Security` in production |
| H5 | Run the Postman collection unattended (see postman/README.md) | All requests pass with no manual code copying |

---

## Results log

Add one row per scenario per round. Result: Pass, Fail, or Partial (explain in notes).

| Date | Tester | Build / branch | Mode | Scenario | Result | Notes |
|---|---|---|---|---|---|---|
| 2026-12-10 | Playwright | server `feat/quizzes-progress`, frontend `feat/e2e-uat` | Frontend (automated) | S1 | Pass | Resend cooldown shortened to 5 s in the e2e server |
| 2026-12-10 | Playwright | same | Frontend (automated) | S2 | Pass | |
| 2026-12-10 | Playwright | same | Frontend (automated) | S3 | Pass | Link expiry checked with `FILE_LINK_TTL_SECONDS=30`; headless Chromium downloads the PDF rather than showing it |
| 2026-12-10 | Playwright | same | Frontend (automated) | S4 | Pass | All 4 media preferences, plus a forced failure (`#fail`) |
| 2026-12-10 | Playwright | same | Frontend (automated) | S5 | Pass | Wrong answer → tutor hint → correct; lesson completed; progress > 0 % |
| 2026-12-10 | Playwright | same | Frontend (automated) | S6 | Pass | Refresh on detail, overview and lesson pages; delete with confirm |
| 2026-12-10 | Playwright | server `feat/teacher-parent`, frontend `feat/teacher-parent` | Frontend (automated) | S1–S6 | Pass | Rerun after the Milestone 3 changes |
| 2026-12-10 | Playwright | same | Frontend (automated) | T1–T4 | Pass | Two browser sessions; checks the teacher never sees the student's preferences or notes |
| 2026-12-10 | Playwright | same | Frontend (automated) | P1–P4 | Pass | Child mode survives a refresh; the parent's own library stays separate |
| 2026-12-11 | Playwright | server `feat/avatar-video`, frontend `feat/avatar-video` | Frontend (automated) | S1–S6, T1–T4, P1–P4 | Pass | Rerun after the Milestone 4 changes (S4 now goes through the avatar step) |
| 2026-12-11 | Playwright | same | Frontend (automated) | V1 | Pass | Search filters the library; progress banner reaches "ready" |
| 2026-12-11 | Playwright | same | Frontend (automated) | V2 | Pass | Consent enforced in the page and on the server (API test); delete from "Your avatars" |
| 2026-12-11 | Playwright | same | Frontend (automated) | V3 | Pass | The sample clip loads from the server (`readyState > 0`); failed state and retry |
| 2026-12-11 | Playwright | same | Frontend (automated) | V4 | Pass | Covered by S4 (Video and Mixed skip the avatar step) |
| 2026-12-11 | Playwright | server `feat/hardening`, frontend `feat/hardening` | Frontend (automated) | S1–S6, T1–T4, P1–P4, V1–V4 | Pass | 12/12 after the job-queue refactor (in-process backend) |
| 2026-12-11 | API tests | server `feat/hardening` | API | H1 | Pass | `test_daily_course_limit`, `test_daily_video_limit_and_unlimited` |
| 2026-12-11 | API tests | same | API | H2 | Partial | Queue and worker tested with fakeredis; a live Redis run waits for the Upstash account |
| 2026-12-11 | — | same | Docker | H3 | Not run | No Docker on the dev machine; CI builds and smoke-tests the image |
| 2026-12-11 | API tests + Newman | same | API | H4 | Pass | Headers checked in tests and in the Postman health request |
| 2026-12-11 | Newman | same | API | H5 | Pass | 86 requests, 146 assertions, no manual steps |
