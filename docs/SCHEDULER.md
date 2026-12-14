# Starting the workflows from outside GitHub

GitHub's own scheduler hasn't started any workflow in this repo (STATUS, Known issues 17).
A free cron service, [cron-job.org](https://cron-job.org), calls GitHub's API instead; that does
the same as pressing **Run workflow**.

## 1. Create the GitHub token

GitHub → your picture → Settings → Developer settings → Personal access tokens →
**Fine-grained tokens** → Generate new token.

- **Name:** `insider-radar-cron`
- **Expiration:** the polls stop when it expires, so put the date in your calendar.
- **Repository access:** Only select repositories → `insider-radar`
- **Repository permissions:** Actions → **Read and write**. Nothing else (GitHub adds Metadata:
  Read-only by itself).

Copy the token. It goes only into cron-job.org: not into the repo, `.env` or a chat.

## 2. Create two jobs on cron-job.org

Create an account, then two cron jobs:

| | Poll | Nightly |
|---|---|---|
| Title | `insider-radar poll` | `insider-radar nightly` |
| URL | `https://api.github.com/repos/adamfb-0/insider-radar/actions/workflows/poll.yml/dispatches` | `https://api.github.com/repos/adamfb-0/insider-radar/actions/workflows/nightly.yml/dispatches` |
| Schedule (custom) | `3,18,33,48 6-22 * * 1-5` | `5 7 * * *` |
| Time zone | `America/New_York` | `Europe/Stockholm` |

The same for both:

- **Request method:** POST
- **Headers:**
  - `Authorization`: `Bearer <token>`
  - `Accept`: `application/vnd.github+json`
  - `Content-Type`: `application/json`
- **Request body:** `{"ref":"main"}`
- **Notifications:** on for failed runs and for when the job gets disabled (cron-job.org disables
  a job after more than 25 failures).

## 3. Test

Use the test run on each job. A 2xx answer means GitHub accepted it, and a new run shows up under
the repo's Actions tab. The test run can fail cron-job.org's bot check ("couldn't verify your test
run request"), as it does in the Claude app's browser pane. Then check the token from your own
terminal instead; it asks for the token without showing it and adds `Bearer ` itself:

```bash
read -rs "T?Token: "; echo; curl -sS -o /dev/null -w "%{http_code}\n" -X POST -H "Authorization: Bearer $T" -H "Accept: application/vnd.github+json" -H "Content-Type: application/json" -d '{"ref":"main"}' https://api.github.com/repos/adamfb-0/insider-radar/actions/workflows/poll.yml/dispatches; unset T
```

In cron-job.org itself the header value is the whole `Bearer github_pat_...`. GitHub shows a token
only once; if it's lost, **Regenerate token** and paste the new one into both jobs.

| Answer | Usual cause |
|---|---|
| 401 | Token mistyped or expired, or `Bearer ` is missing |
| 403 | The token lacks Actions: Read and write |
| 404 | Wrong URL, or the token doesn't cover this repo |
| 422 | Wrong request body |

## Notes

- If GitHub's scheduler starts working too, every poll runs twice and goes over the 2,000 free
  minutes. Once these jobs work, remove the `schedule:` blocks from `poll.yml` and `nightly.yml`.
- cron-job.org only sees whether GitHub accepted the call, not whether the run succeeded. Failed
  runs are reported by the workflows themselves, in Telegram.
