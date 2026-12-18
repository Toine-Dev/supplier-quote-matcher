# n8n workflows

Three workflows, exported from n8n 2.49.5 (decision 020):

| File | Workflow | What it does |
|---|---|---|
| `workflows/quote-intake.json` | Quote intake | Polls Gmail every minute for emails with a PDF attachment, except mail labelled `triage` and mail the demo account sends itself (decision 021), skips emails it has already seen, sends the first PDF to the API (`POST http://api:8000/quotes`), writes one row per quote and one row per line to the Google Sheet, and sends one review email per quote that has lines a person must check. A document the API refuses produces an email with the API's reason. |
| `workflows/quote-review.json` | Quote review | The page the review email links to. It reads the quote's waiting lines from the sheet, shows one drop-down per line (the API's candidates, then "None of these"), and writes the decisions back to the sheet. |
| `workflows/error-alerts.json` | Error alerts | Sends an email when either of the other two workflows fails. |

These files are exports. Change a workflow in the n8n editor, then export it again
over the file; don't edit the JSON by hand. Exports carry credential references
(id and name) but no credential values, and no pinned data.

## Before you start

- The stack is running: `docker compose up -d --build` from the repo root. n8n is at
  <http://localhost:5678>, and it reaches the API at `http://api:8000`.
- A Google account for the demo mailbox and the sheet, and a Google Cloud OAuth client
  for n8n (see n8n's Google OAuth2 credential docs). The redirect URL is
  `http://localhost:5678/rest/oauth2-credential/callback`.

## 1. Create the Google Sheet

Create a spreadsheet named **Quote results** with two tabs. Row 1 of each tab holds
these headers, exactly, in this order:

**`quotes`** (one row per quote)

```
message_id	received_at	from	quote_number	supplier	quote_date	lines	auto	human	unconvertible
```

**`lines`** (one row per quote line)

```
message_id	quote_number	supplier	line_no	description	reference	quantity	unit_price	line_total	outcome	product_code	product_name	path	margin	decided_by	decided_at	line_key	reason	candidates
```

The headers are tab-separated, so you can paste each block into cell A1.

Keep the spreadsheet private (**Share → General access → Restricted**). It holds
supplier prices and the Gmail message ids the review links use.

`outcome` takes one of five values: `approved automatically`, `awaiting review`,
`approved by a person` (the reviewer chose candidate 1), `corrected` (candidate 2
or 3), `no match`. `line_key` is `<message_id>:<line_no>`; the review workflow
uses it to find the row to update.

## 2. Create the credentials

In n8n, **Credentials → Add credential**:

| Type | Used by | Notes |
|---|---|---|
| Gmail OAuth2 | all three workflows | Sign in with the demo mailbox. |
| Google Sheets OAuth2 | Quote intake, Quote review | Same Google account. |
| Header Auth | Quote intake (*Gate the quote*) | **Name:** `X-API-Key`. **Value:** the `API_KEY` from `.env`. |

If the OAuth app is in **Testing** mode, Google tokens expire 7 days after you sign
in. When they do, the Gmail trigger and the Sheets nodes fail; open each Google
credential and sign in again.

## 3. Import the workflows

For each file, starting with `error-alerts.json`: **Workflows → Create workflow →
⋯ → Import from File**. Then, in each imported workflow:

1. **Credentials.** Open every node that uses one and select the credential you
   created (the exported ids belong to another n8n instance).
2. **Sheet.** In every Google Sheets node (*Log the quote*, *Write auto lines*,
   *Queue person lines*, *Get waiting lines*, *Record decisions*), select your
   **Quote results** spreadsheet and the right tab (`quotes` for *Log the quote*,
   `lines` for the others).
3. **Recipient.** In every Gmail send node (*Ask for review*, *Report refused
   quote*, *Send alert*), set **To** to the address that should receive
   review requests and alerts.
4. Save.

## 4. Set the error workflow

In **Quote intake** and **Quote review**: **⋯ → Settings → Error workflow →
Error alerts**, then save. Do this even if a value already shows: the exported
setting names a workflow id from another instance, and if it points nowhere,
failures go unreported.

## 5. Shared demo inbox

The demo inbox is shared with a second workflow, an inbox-triage demo. Mail for it goes
to `toinedev.demo+triage@gmail.com`, and a Gmail filter labels it `triage`. Quote intake
searches `has:attachment filename:pdf -label:triage -from:me`, so it never reads triage
mail or mail the demo account sends (decision 021). In Gmail, signed in as the demo
account:

1. **Label.** **Settings → Labels → Create new label:** `triage`.
2. **Filter.** **Settings → Filters and Blocked Addresses → Create a new filter.**
   **To:** `toinedev.demo+triage@gmail.com` → **Create filter**, then tick **Apply the
   label: `triage`** and **Never send it to Spam** → **Create filter**.

Things to know:

- **Send test quotes from another address.** The search drops mail the demo account
  sends itself (`-from:me`), so a quote sent from the demo account is never processed.
- **Cc counts as To.** A quote sent to the plain address with the +triage address in
  Cc gets the `triage` label too. It is not lost: the triage workflow gets it instead
  of Quote intake.
- **Labelling an older email by hand does nothing.** The trigger only asks Gmail for
  mail newer than its last check.

## 6. Publish

Publish in this order: **Quote review** and **Error alerts** first, then **Quote
intake** last. Intake sends emails that link to the review form, so the form must
already be live, and alerts must be live before anything can fail.

With API_ALLOW_PAID=false (the default), any PDF not already in the extraction cache
is refused with a cost estimate, and you receive the refusal email. Set
API_ALLOW_PAID=true in .env to process new documents (this spends OpenAI credits).

## Reviewing a quote

The review email links to

```
http://localhost:5678/form/quote-review?message_id=<Gmail message id>
```

The first page has only a **Start review** button (it carries `message_id` as a
hidden field). The second page lists the waiting lines; submitting it writes the
decisions to the `lines` tab. Opening the link again after the review shows
"Nothing left to review".

The link works only on the machine running n8n. See decision 020 for this and the
other known limits.
