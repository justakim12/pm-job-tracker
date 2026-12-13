# PM Job Tracker

Each day this checks the careers sites of Google, OpenAI, Anthropic, Disney, Netflix,
Microsoft, Apple and Tesla for **Product Manager, Technical PM and Program Manager**
openings in the US (internships excluded). It then:

- marks jobs that weren't seen on the previous run as **NEW**
- publishes `docs/index.html`, a page with a tab per company, through GitHub Pages
- emails a digest of the new openings

## Files

| Path | What it is |
|---|---|
| `tracker.py` | The whole program (standard-library Python only) |
| `data/seen.json` | Every job ID seen and when it first appeared; this is how NEW is detected |
| `data/jobs.json` | Latest snapshot of all matching jobs |
| `docs/index.html` | The generated page |
| `.github/workflows/daily.yml` | Runs the tracker daily at 23:35 UTC (about 9 AM Korea time once it finishes) |

## Setup

1. Create a **public** GitHub repository (GitHub Pages is free only for public repos) and push this folder to it.
2. **Gmail app password**: in the Google account you want to send from, turn on 2-Step Verification,
   then open https://myaccount.google.com/apppasswords and create a password.
3. In the repo, open **Settings → Secrets and variables → Actions** and add these three repository secrets:
   - `GMAIL_USER`: the sending Gmail address
   - `GMAIL_APP_PASSWORD`: the 16-character app password
   - `EMAIL_TO`: where to send the digest (separate several addresses with commas)
4. **Settings → Pages**: under Source choose *Deploy from a branch*, then pick branch `main` and folder `/docs`.
5. **Actions** tab: open "Daily PM job check" and click **Run workflow** to test it.

## Notes

- **Microsoft** rate-limits heavily (about one request every 30 s), so each run reads only its newest postings,
  and its tab builds up over successive runs.
- **Tesla** blocks automated requests, so its tab usually shows a link to Tesla's own search page.
- A company's first successful run records a baseline, so NEW badges start appearing from the next day.
- To change which titles match, edit `TITLE_INCLUDE` / `TITLE_EXCLUDE` in `tracker.py`.
- To change the run time, edit the `cron` line in the workflow (it uses UTC).
- Run it locally with `python3 tracker.py --no-email`.
