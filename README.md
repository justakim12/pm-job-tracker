# PM Job Tracker

Each day this checks the careers sites of Google, OpenAI, Anthropic, Disney, Netflix,
Microsoft and Apple for **Product Manager, Technical PM and Program Manager**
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
| `.github/workflows/daily.yml` | Runs the tracker daily at 17:00 UTC (2:00 AM Korea) |
| `apps_script/SendPmJobsEmail.gs` | Google Apps Script that emails the digest daily |
| `docs/email.json` | The digest the Apps Script sends |

## Setup

- **Page**: GitHub Pages serves `/docs` from `main` at https://justakim12.github.io/pm-job-tracker/
- **Schedule**: `.github/workflows/daily.yml` runs at 17:00 UTC (2:00 AM Korea) and commits the refreshed page.
- **Email**: the run also writes `docs/email.json`. The Google Apps Script in `apps_script/SendPmJobsEmail.gs`
  fetches it daily between 8 and 9 AM Korea time and sends it from your Gmail, with the page attached.
  Each message shows when the tracker saved the job snapshot, to the second in Korea time. Copy the script into the existing Apps Script project and save it. An existing 8–9 AM trigger can stay in place.
- Optional SMTP alternative: set the `GMAIL_USER`, `GMAIL_APP_PASSWORD` and `EMAIL_TO` repo secrets.

## Notes

- **Microsoft** rate-limits heavily (about one request every 30 s), so each run reads only its newest postings,
  and its tab builds up over successive runs.
- A company's first successful run records a baseline, so NEW badges start appearing from the next day.
- To change which titles match, edit `TITLE_INCLUDE` / `TITLE_EXCLUDE` in `tracker.py`.
- To change the run time, edit the `cron` line in the workflow (it uses UTC).
- Run it locally with `python3 tracker.py --no-email`.
