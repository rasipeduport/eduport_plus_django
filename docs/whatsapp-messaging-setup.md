# WhatsApp parent messaging — setup, go-live and operations

Eduport Plus sends parents WhatsApp messages about their child's Demo or Diagnostic
(acknowledgement, confirmed details, after-class message) through
**Meta's WhatsApp Cloud API**. The code is complete; what is left is Meta's side (an account,
a number, approved templates) and putting its values in the environment. Nothing in this
repository was ever run against Meta's real servers — every Meta call in the tests is a mock —
so the first live test below is the one real proof, and you should do it before enabling every number.

Use the [outgoing-only handover](whatsapp-outgoing-only-setup.md) for the exact template bodies, Lead request, and restricted-test environment examples.

## 1. How it works

```
booking made ─► outbox event ─► planner writes tasks + messages ─► dispatcher (every minute)
                                                                      │  sends one approved TEMPLATE per message
                                                                      ▼
parent's WhatsApp ◄───────────────────────── Meta Cloud API ◄── worker (Celery)

Meta status callback ── Sent · Delivered · Read · Failed ─► /api/communications/webhooks/whatsapp/ (backend)
```

* **Automated templates.** WhatsApp uses an
  *approved template*. The six automated messages (Demo and Diagnostic × acknowledgement, confirmed,
  after-activity) must be approved by Meta. Their wording comes from the PRD.
* **Which process needs what.** The **worker** sends (needs the token and phone-number id); the
  **backend** receives the webhook (needs the app secret and verify token). All read the same `.env`.
  The Hub shows a Meta-accepted message as Queued until Meta reports a later status.
* **Safe by default.** Out of the box nothing is sent: sending is off, the provider is `none`, and only
  allow-listed numbers can ever receive a message. A wrong or missing value never stops the app — it only holds
  sending back and says why (`manage.py check`, `manage.py whatsapp_check`).
* **Manual confirmation request.** The Hub opens WhatsApp with the request prefilled. The BDE sends it,
  marks it as sent in the Hub, and separately records the parent's confirmation outcome.

## 2. Values you must provide

| Variable | Required to send? | Secret | Where it comes from (§3) |
|---|---|---|---|
| `COMMUNICATIONS_WHATSAPP_PROVIDER` | yes — set to `meta` | no | you |
| `COMMUNICATIONS_SENDING_ENABLED` | yes — `True` when you are ready | no | you |
| `COMMUNICATIONS_META_ACCESS_TOKEN` | yes | **yes** | Meta system user token |
| `COMMUNICATIONS_META_PHONE_NUMBER_ID` | yes | no | WhatsApp Manager → API Setup |
| `COMMUNICATIONS_META_APP_SECRET` | for signed delivery status callbacks | **yes** | Meta app → Settings → Basic |
| `COMMUNICATIONS_META_VERIFY_TOKEN` | for callback URL verification | **yes** | a random string you generate |
| `COMMUNICATIONS_META_WABA_ID` | only for `whatsapp_templates`/`whatsapp_check` template checks | no | WhatsApp Manager → API Setup |
| `COMMUNICATIONS_RECIPIENT_ALLOWLIST` | for the first live test | no | your own number(s), `+971…` |
| `COMMUNICATIONS_ALLOW_ALL_RECIPIENTS` | keep `False` for an allow-list-only rollout | no | you |
| `COMMUNICATIONS_META_API_VERSION` | no (default `v25.0`) | no | bump when Meta retires a version |
| `COMMUNICATIONS_META_TEMPLATE_LANGUAGE` | no (default `en`) | no | the language the templates are approved in |
| `COMMUNICATIONS_META_PARAMETER_FORMAT` | no (default `named`) | no | `named` or `positional` |
| `COMMUNICATIONS_PROVIDER_TIMEOUT` | no (default `10`) | no | seconds, 1–60 |
| `COMMUNICATIONS_FALLBACK_SENDER_NAME` / `_PHONE` | only if leads can have no BDE | no | central contact signing those messages |

Every one is documented in `backend/.env.example`. Put them in the platform's secret store
(Dokploy → service → Environment); **never** in a tracked file. The compose files already pass `.env`
to backend, worker and beat. (The DEV compose file hard-codes `COMMUNICATIONS_SENDING_ENABLED=False` and
`COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False` on purpose, so DEV can never message a real parent; test live
sending from production-like config.)

## 3. Getting each credential from Meta

Screen names change now and then; the ids and permissions below do not.

1. **Business + WhatsApp Business Account (WABA).** In Meta Business Suite create or open your *Business
   portfolio*, then *Business settings → Accounts → WhatsApp accounts → Add*. Verify the business
   (*Business settings → Security centre → Business verification*): without it your daily volume stays small.
2. **A phone number.** One that is not currently registered in a personal WhatsApp/WhatsApp Business app
   (or migrate it). Add it to the WABA and verify it by the SMS/voice code. Approve its *display name*.
3. **A Meta app.** At developers.facebook.com → *My apps → Create app → Business* type, add the **WhatsApp**
   product and attach it to your Business portfolio. Set the app to **Live** mode (Development mode only delivers
   webhooks for test numbers).
4. **`COMMUNICATIONS_META_PHONE_NUMBER_ID` and `COMMUNICATIONS_META_WABA_ID`.** App dashboard → *WhatsApp → API
   Setup*: under "Send and receive messages", *From* shows the number; **Phone number ID** and **WhatsApp Business
   Account ID** are listed there. Both are long digit strings. The phone-number ID is **not** the phone number.
5. **`COMMUNICATIONS_META_ACCESS_TOKEN` (permanent).** The token on the API Setup page expires in 24 hours —
   fine for a quick check, not for production. Instead: *Business settings → Users → System users → Add* (role
   *Admin*) → *Add assets*: give it **full control** of your app **and** of the WhatsApp account → *Generate new
   token* → pick the app → tick **`whatsapp_business_messaging`** and **`whatsapp_business_management`** →
   expiry **Never** → copy it once. Treat it like a password.
6. **`COMMUNICATIONS_META_APP_SECRET`.** App dashboard → *App settings → Basic → App secret → Show*.
7. **`COMMUNICATIONS_META_VERIFY_TOKEN`.** Invent one:
   `python -c "import secrets; print(secrets.token_urlsafe(32))"`. You will type the same string into Meta in §4.

## 4. Connect the webhook

Do this **after** the backend is deployed with the app secret and verify token set (Meta checks the URL
immediately, and refuses to save it otherwise).

1. App dashboard → *WhatsApp → Configuration → Webhook → Edit*.
2. **Callback URL:** `https://<your API host>/api/communications/webhooks/whatsapp/`
   **Verify token:** the string from §3.7 → *Verify and save*.
3. In *Webhook fields → Manage*, select **`messages`** to receive delivery statuses. Meta uses this
   field for both delivery status and incoming message callbacks. Eduport processes only
   `value.statuses[]` and ignores `value.messages[]`.
   [Meta's messages webhook reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages)
4. If nothing arrives later, subscribe the app to the account once:
   `curl -X POST "https://graph.facebook.com/v25.0/<WABA_ID>/subscribed_apps" -H "Authorization: Bearer <token>"`.

Meta's subscription check carries the verify token in the URL's query string. The app never logs it, and gunicorn's access
log is set (Dockerfile and both compose files) to the request *path only*; a reverse proxy in front (Traefik) may still log
full URLs — if that matters, replace the verify token after Meta has verified the URL (it is only used for that one check).

Meta signs every callback; the backend rejects any request whose signature (HMAC-SHA256 of the raw body
with the app secret) does not match, and answers only a correct verify token. Meta retries a failed
callback for up to seven days; repeats are recognised and ignored.

## 5. Templates — one-time approval

Meta must approve the six automated templates. The commands generate the exact text from the latest template versions.

```bash
docker compose exec backend python manage.py whatsapp_templates            # view the six automated templates
docker compose exec backend python manage.py whatsapp_templates --json      # exact create-template JSON
docker compose exec backend python manage.py whatsapp_templates --status    # where each stands at Meta
docker compose exec backend python manage.py whatsapp_templates --submit    # submit the ones Meta lacks
```

* The six defaults are `demo_acknowledgement`, `demo_confirmed`, `demo_after_activity`,
  `diagnostic_acknowledgement`, `diagnostic_confirmed`, and `diagnostic_after_activity`.
  Language defaults to `en` and category to **UTILITY**.
  A reworded version 2 uses `<name>_v2`, or set `provider_refs["meta"]` on that version (name, language, parameters).
* `--submit` is the **only** command that writes to Meta's side (it creates templates for review). It never
  messages anyone and skips templates that already exist. Its request format follows Meta's documentation but,
  like everything here, was never run against Meta: if Meta rejects one, the command prints Meta's reason — you
  can also paste the text from the plain listing into *WhatsApp Manager → Message templates → Create*, using
  the same names and `{{parameter}}` names.
* **The time zone.** Our templates say `{{demo_time}} IST`, and the system swaps in the student's own zone
  ("5:00 PM UAE"). An approved template is fixed text, so the *time parameter itself* carries the zone, and the
  submitted body has no " IST" after it. The text a parent reads is character-for-character what the Hub shows.
* Review takes minutes to days. Meta may re-categorise a template (e.g. the after-activity one that mentions a
  counsellor calling for feedback) as Marketing; a template that is paused or rejected is reported by
  `whatsapp_check`, and messages for it are retried and then fail with Meta's reason rather than being lost silently.

## 6. Turn it on and verify

```bash
# 1. Set the variables (§2) with  COMMUNICATIONS_WHATSAPP_PROVIDER=meta,  COMMUNICATIONS_SENDING_ENABLED=False,
#    COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False and COMMUNICATIONS_RECIPIENT_ALLOWLIST=+<your own number>.
# 2. Redeploy backend, worker AND beat (all three read the same env).
# 3. Check:
docker compose exec backend python manage.py whatsapp_check
```

`whatsapp_check` prints every setting (secrets as "set"/"NOT SET"), whether the safety gate is open, then — calling
Meta read-only — the sending number's name and quality rating and each template's approval status, and finally
the current backlog (messages by status, stuck sends, kept statuses, outbox). Online readiness requires a WABA ID
and approval for all six templates. `--offline` checks the local setup without verifying Meta approvals.

**First live test.** After all six templates show Approved and the callback is configured,
enable sending with the test allow-list still in place.

1. Make a Demo booking on the marketing site using **your own** phone number (the allow-list is the guard:
   any other number is blocked as `RECIPIENT_NOT_ALLOWED`).
2. Within about a minute the Hub's booking → Communication → *Messages* shows the acknowledgement go
   *Pending → Sending → Sent → Delivered → Read* and your phone receives it. That is the real end-to-end proof
   of token, number id, template, parameters, and the webhook.
3. In the Hub, record the parent's answer and assign a tutor with a Meet link. Verify the *confirmed* message arrives.

**Turning sending on releases the backlog.** Messages are planned and kept Pending while sending is off. The moment it
is on (and the recipient allowed), everything still inside its window goes out, up to 100 a minute: acknowledgements and
confirmed messages for upcoming classes booked days ago included. That is intended (those parents still need them), but
it is why the allow-list test comes first and why you should not enable sending against a database holding test bookings
with real-looking numbers. Messages past their window are never sent: an acknowledgement or confirmed message stops at the
class start, an after-class message 24 hours after the class was completed.

To switch sending off at once: set `COMMUNICATIONS_SENDING_ENABLED=False` and restart the worker.
Unsent messages stay safely Pending/Waiting and go out later if still in time.

## 7. Operations

* **Watch** worker logs (`WhatsApp dispatch:` and `WhatsApp (Meta) refused …`),
  `manage.py whatsapp_check`, and the Hub's message states.
* **Meta refusals.** Transient (rate limit, outage, network down before connecting) → retried after 1, 5, 15
  minutes. *Operator-fixable* — expired/invalid token (190), missing permission (200–299, 10, 3), wrong phone-number
  id (100/33), template not approved or paused (132001/132015), billing (131042), account restricted (368, 131031)
  → also retried 3 times and logged at ERROR; fix the cause, then recover with the command below.
  Everything else (`131026` not a WhatsApp number, `132000` parameter mismatch …) is final and shown on the message.
* **An unclear outcome is never resent.** A read timeout or dropped connection may have reached Meta, which has no
  idempotency key: the message is marked *Outcome unknown* and left for a person to check in WhatsApp. This is
  deliberate: a duplicate to a parent is worse than a missed message that a BDE can see.
* **Recover refused messages** after fixing the cause:
  `manage.py communication_messages` (list), `… --requeue-failed` (dry run), `… --requeue-failed --apply`.
  It only touches messages Meta *refused* and that are still in time; never unknown outcomes, delivery failures,
  invalid numbers or ones whose booking no longer wants them. It contacts no one and sends nothing: it only puts the
  message back in the queue, and the normal dispatcher sends it if sending is on and the recipient is allowed.
  * **Five tries at most.** The sender gives up after 4 tries by itself. Re-queueing grants **one** more (a 5th), so a
    message whose four tries all failed on, say, an expired token can be rescued once the token is fixed. If Meta refuses
    that 5th try too, the message is failed for good and can never be put back again.
  * **Every re-queue is recorded** in the Activity Log as `communication.message_requeued_manually`: message id and
    template, status before and after, Meta's last failure code, the time, and who. Never a credential, a phone number
    or message text. If the record cannot be written, the message is not put back.
  * **Who.** Add `--apply --by you@example.com` to name yourself. That is a *declared* identity, not an authenticated one:
    the command only checks that the email belongs to an active account. Without `--by` the record carries the server
    shell's user name and host only. Who can re-queue anything is whoever can run commands in the backend container.
* **Rotate the token:** generate a new system-user token, set it, restart the worker. Rotate the app secret by
  setting the new one and redeploying the backend. Keep the verify token in step with Meta's webhook page.
* **Retire an API version:** set `COMMUNICATIONS_META_API_VERSION` (e.g. `v26.0`) and restart; run `whatsapp_check`.
  The default `v25.0` is a settled release (Feb 2026); Meta's pages already show newer versions (v26.0 from July 2026,
  and v27.0 appears in its examples) — check developers.facebook.com → Graph API → Changelog for what is current and
  when `v25.0` retires, and bump the variable before then.
* **Outbox / Celery:** `manage.py communication_events` shows the booking-change queue; worker and beat must both
  run (exactly one beat). `docker compose logs worker beat`.

## 8. Known limits (decisions for you, not bugs)

* **Opt-in.** WhatsApp policy expects the parent to have agreed to be messaged. The booking forms live in the
  marketing repository and were not changed; confirm their consent wording covers WhatsApp.
* **Historical storage.** Migration `communications.0011_retire_inbound_messages` removes the old reply
  model from Django and detaches its outgoing-message foreign key. It preserves the table and any rows.
  Rolling back the migration requires any referenced outgoing-message IDs to still exist.
* **A confirmed message that already went is not re-sent if the tutor or Meet link changes afterwards.** Only unsent
  messages follow the booking. If an Admin reassigns the tutor (or a tutor's permanent Meet link changes) after the parent
  got the confirmed message, the parent still has the old tutor and link and nothing flags it: the BDE has to tell them.
* **The after-class message goes when the tutor completes the class** (submits the report), not at a fixed time after it.
  A report submitted the next morning sends the message then (within 24 hours of completion; after that it expires and the
  step shows Missed). The wording says "today's"; nudge tutors to submit the report the same day.
* **One sending number.** Every message is sent from the business number; the BDE's name and mobile appear as text in
  the message, as the PRD wording specifies.
* **Not verified live:** actual delivery, Meta's acceptance of the template-submission request format, and the exact
  menu names in §3 (Meta renames them). The first live test in §6 settles the first; `whatsapp_templates --submit`
  reports Meta's answer for the second.
* **Messaging tier / quality.** New numbers have daily limits that grow with quality and verification; a spike of
  blocked/reported messages lowers quality and can pause templates (`131048`, `132015`).
