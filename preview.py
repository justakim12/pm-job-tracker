"""Render the working tree against saved job data without fetching or sending."""
import argparse
import datetime as dt
import json
import subprocess
import webbrowser

import tracker

SAMPLE = "e2495c2eee584adfbfb75738ff358546b98689c9"
OUTPUT = tracker.ROOT / "preview-output"


def snapshot(path, latest):
    if latest:
        return (tracker.ROOT / path).read_bytes()
    return subprocess.check_output(["git", "show", SAMPLE + ":" + path], cwd=tracker.ROOT)


def build(latest=False):
    data = json.loads(snapshot("data/jobs.json", latest))
    meta = json.loads(snapshot("docs/email.json", latest))
    if data["date"] != meta["date"]:
        raise ValueError("Job data and email metadata are from different days.")
    instant = dt.datetime.fromisoformat(meta["generated"].replace("Z", "+00:00"))
    companies = data["companies"]
    descriptions = {}
    for company in companies:
        key = company["key"]
        raw = snapshot(f"docs/desc/{key}.json", latest)
        descriptions[key] = json.loads(raw)
        for job in company["jobs"]:
            job["focus"] = tracker.focus_of(job)
    subject, body = tracker.render_email(
        companies, data["date"], "tracker.html",
        instant.astimezone(dt.timezone(dt.timedelta(hours=9))),
        saved_descriptions=descriptions)
    page = tracker.render_page(companies, data["date"], snapshot_time=instant.astimezone(dt.timezone.utc),
                               embedded_descriptions=descriptions)
    email = f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PM email preview</title>
<body style="background:#f1f5f9;margin:0;padding:24px 12px">
<main style="max-width:660px;margin:auto;padding:28px;background:white;border-radius:14px;font:15px Arial;color:#182942">
<small style="color:#52677b">EMAIL PREVIEW · SAVED SNAPSHOT · {data['date']}</small>
<h1 style="font-size:20px;border-bottom:1px solid #ddd;padding-bottom:20px">{tracker.e(subject)}</h1>
{body}</main></body>"""
    OUTPUT.mkdir(exist_ok=True)
    for filename, content in [("tracker.html", page), ("email.html", email)]:
        (OUTPUT / filename).write_text(content, encoding="utf-8")
    print(subject)
    print(OUTPUT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latest", action="store_true", help="Use local data instead of Dec 24, 2026")
    parser.add_argument("--open", action="store_true", help="Open both files in your browser")
    args = parser.parse_args()
    build(args.latest)
    if args.open:
        for filename in ("tracker.html", "email.html"):
            webbrowser.open_new_tab((OUTPUT / filename).as_uri())
