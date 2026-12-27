/**
 * Daily PM job email, sent from your own Gmail by Google Apps Script.
 * GitHub Actions is scheduled for 2:00 AM Korea time; this script mails it.
 *
 * Setup (once):
 *   1. https://script.google.com → New project → paste this file → Save.
 *   2. Choose "sendPmJobsEmail" in the toolbar and click Run (approve the permissions).
 *   3. Choose "createDailyTrigger" and click Run once. That schedules the email daily, 8-9 AM.
 */
const PAGE_URL = 'https://justakim12.github.io/pm-job-tracker/';
const SEND_TO = 'kyungil.david@gmail.com';

function sendPmJobsEmail() {
  const bust = '?t=' + Date.now();
  const meta = JSON.parse(UrlFetchApp.fetch(PAGE_URL + 'email.json' + bust).getContentText());
  const page = UrlFetchApp.fetch(PAGE_URL + bust).getBlob()
      .setName('pm-jobs-' + meta.date + '.html').setContentType('text/html');

  const today = Utilities.formatDate(new Date(), 'Asia/Seoul', 'yyyy-MM-dd');
  let subject = meta.subject;
  let html = meta.html;
  if (meta.date !== today) {
    subject += ' (not updated today)';
    html = '<p style="color:#991b1b">Today’s digest was unavailable at send time. ' +
           'The counts below are from the previous report. ' +
           '<a href="https://github.com/justakim12/pm-job-tracker/actions">Check GitHub Actions</a>.</p>' + html;
  }
  MailApp.sendEmail({to: SEND_TO, subject: subject, htmlBody: html, attachments: [page]});
}

function createDailyTrigger() {
  ScriptApp.getProjectTriggers()
      .filter(t => t.getHandlerFunction() === 'sendPmJobsEmail')
      .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('sendPmJobsEmail').timeBased()
      .everyDays(1).atHour(8).inTimezone('Asia/Seoul').create();
}
