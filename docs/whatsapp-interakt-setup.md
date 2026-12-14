# Sending parent WhatsApp messages through Interakt

Eduport Plus can send its six automated parent messages through Interakt instead of Meta's WhatsApp Cloud API. Interakt is used only to send messages. No Interakt inbox, CRM, contacts, campaigns or webhooks are used.

**Status:** the code and its automated tests are in place. Nothing has been sent through Interakt yet. The sending number, the API access and the six templates are **not confirmed** on the Interakt side. Sending stays off until the prerequisites below are met.

> **Unverified until a restricted real API call or Interakt's confirmation:** the authentication format. Interakt's pages say `Authorization: Basic <API Key>`, but they never say whether the Secret Key shown in Developer Settings is used exactly as shown or must be encoded first. The code sends it exactly as shown. The settings check only catches paste mistakes. A wrong key or format shows up as HTTP 401 or 403 on the first call: each message then fails once as `CREDENTIALS_REJECTED` and nothing is retried.

The Meta provider is unchanged and can still be selected. Only one provider is active at a time, chosen by `COMMUNICATIONS_WHATSAPP_PROVIDER`.

## How it works

Nothing about when or whether a message is sent changes. The booking triggers, the planner, the Celery jobs, the retry rules, the duplicate protection, the safety gate and the message history are shared by every provider. Interakt only replaces the last step: the HTTP call that hands one message to WhatsApp.

1. A booking change records an event. The planner turns it into tasks and messages, exactly as before.
2. Every minute the dispatcher picks up due messages and claims each one under database locks.
3. The safety gate checks the sending switch, the provider settings and the recipient allow-list.
4. The Interakt provider builds one request from the stored message and calls Interakt.
5. The answer is recorded as one attempt. The message becomes Sent, is retried later, is Failed, or is marked "outcome unknown" for review.

| Piece | File |
|---|---|
| Interakt provider | [providers/interakt.py](../backend/communications/providers/interakt.py) |
| Provider selection | [providers/\_\_init\_\_.py](../backend/communications/providers/__init__.py) |
| Settings | [config/settings.py](../backend/config/settings.py) |
| Tests | [tests_interakt.py](../backend/communications/tests_interakt.py) |

## The Interakt API contract used

Sources:

- Interakt Public APIs Postman collection, "Send Template APIs": https://documenter.getpostman.com/view/14760594/2sA2r7zibM
- How to send WhatsApp templates using APIs: https://www.interakt.shop/resource-center/how-to-send-whatsapp-templates-using-apis-webhooks/
- Interakt APIs and webhooks overview: https://www.interakt.shop/resource-center/interakt-apis-and-webhooks-an-overview/
- Interakt webhooks: https://www.interakt.shop/resource-center/interakts-webhooks/

| Item | What the code sends or expects | Source |
|---|---|---|
| Endpoint | `POST https://api.interakt.ai/v1/public/message/` | Postman collection, how-to article |
| Authentication | `Authorization: Basic <API key>`. The key is the Secret Key from Interakt Developer Settings, sent exactly as shown there. **Unverified**: see the note at the top. | How-to article: "The header key-pair will look like 'Authorization: Basic <API Key>'". Neither source says whether the key is already encoded. |
| Content type | `Content-Type: application/json` | How-to article |
| Recipient | `fullPhoneNumber`: country code and number, digits only, no "+", for example `919999999999`. The split `countryCode` and `phoneNumber` form is not used. | Postman: "You can pass either fullPhoneNumber OR countryCode + phoneNumber. Both are NOT allowed" |
| Message type | `"type": "Template"` | Postman, how-to article |
| Template | `template.name` is the template's Interakt **code name**. `template.languageCode` must match the language it was created in. | Postman: "Make sure that the template was created in Interakt. The template name to be used is the code name of the template." |
| Variables | `template.bodyValues`: a list of strings. The first fills `{{1}}`, the second `{{2}}`, and so on. | Postman, how-to article. Named variables are not documented. |
| Reference | `callbackData`: our message id, at most 512 characters. | Postman: "optional string field with max length 512" |
| Accepted | `201` with `{"result": true, "message": "Message created successfully", "id": "<uuid>"}` | Postman saved responses, how-to article |
| Rate limited | `429` with `{"result": false, "message": "Rate limit exceeded for this resource"}` | Postman saved response |
| Rate limits | Depend on the account's plan. Interakt's docs list 300 requests per minute for Growth, 600 for Advanced and a configurable limit for Enterprise, and no public API on Starter. Eduport's Developer Settings page reportedly shows 600 requests per minute. **The code assumes no limit.** | Overview article, Postman |
| Delivery status | Not in the send response; only available through webhooks. | Overview article |

Not documented by Interakt, and so handled conservatively:

- The status codes for a wrong API key, an unknown template or wrong variables. The code treats 401 and 403 as rejected credentials and any other 4xx as a definite refusal.
- Any idempotency key. A call that may have reached Interakt is therefore never repeated automatically.

How the rate limit is respected without hardcoding it:

- The dispatcher hands over at most 100 messages a minute, for every provider. That is below every limit Interakt documents for plans with API access.
- A 429 answer is retried after 1, 5 and 15 minutes. Interakt's sample 429 carries `Retry-After: 20`, which these delays exceed.
- If the account's real limit ever turns out lower, the 429 handling still applies; only `DISPATCH_BATCH` in `communications/tasks.py` would need lowering.

The example request the provider sends:

```json
{
  "fullPhoneNumber": "971501234567",
  "callbackData": "0b7c2f7e-3c1d-4a8e-9a55-2f6c7d1e9b10",
  "type": "Template",
  "template": {
    "name": "<approved code name>",
    "languageCode": "en",
    "bodyValues": ["Tue, 4 Nov 2026", "7:30 PM IST", "Anil"]
  }
}
```

## What each answer means

| Interakt's answer | Result in Eduport Plus | Retried automatically |
|---|---|---|
| 2xx with `result` true and an `id` | **Sent**. The Interakt id is stored. Never shown as Delivered or Read. | No |
| 429 | Refused for now, code `HTTP_429` | Yes, after 1, 5 and 15 minutes, 4 tries in all, inside the sending window |
| 401 or 403 | **Failed** at once, code `CREDENTIALS_REJECTED`, logged as a configuration failure. Fix the key, then re-queue with `manage.py communication_messages --requeue-failed --apply`. | No. Every retry would be refused the same way. |
| No connection made at all | Refused for now, code `NETWORK_ERROR` | Yes, same schedule |
| Any other 4xx, except 408 | **Failed**, code `HTTP_<status>`. The BDE can still send it by hand. | No |
| Read timeout, dropped connection, 408, any 5xx, a redirect, a 2xx without `result` true and an id, an unreadable answer | **Needs review**, outcome unknown | No, never. Interakt may already have the message. |

Settings that are missing or malformed hold every message back as Pending. Nothing is lost and nothing is sent.

Stored error texts and log lines never contain the API key, the parent's number or the message wording. They hold the HTTP status and a fixed reason only.

## Environment variables

Set them for the backend, the Celery worker and beat, from the platform's secret store. Never put a real key in a tracked file.

```dotenv
# Select Interakt. Keep sending off until the restricted live test.
COMMUNICATIONS_WHATSAPP_PROVIDER=interakt
COMMUNICATIONS_SENDING_ENABLED=False

# Secret Key from Interakt > Settings > Developer Settings, exactly as shown, without "Basic ".
COMMUNICATIONS_INTERAKT_API_KEY=

# The language the six templates were approved in. Default: en
COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE=en

# The approved Interakt code name of each automated template. No defaults: all six are required.
COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_ACKNOWLEDGEMENT=
COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_CONFIRMED=
COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_AFTER_ACTIVITY=
COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_ACKNOWLEDGEMENT=
COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_CONFIRMED=
COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_AFTER_ACTIVITY=

# Shared with every provider: who may receive messages, and the call timeout.
COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False
COMMUNICATIONS_RECIPIENT_ALLOWLIST=+<TEST_RECIPIENT_1>,+<TEST_RECIPIENT_2>
COMMUNICATIONS_PROVIDER_TIMEOUT=10
```

The code name is the part of the template's Interakt URL between `template/` and `/view`.

The DEV stack can never send: its compose file forces `COMMUNICATIONS_SENDING_ENABLED=False` and `COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False`.

## Template mapping

Each automated template must exist in Interakt with numbered variables, in the order below, and be approved by Meta as **Utility**. The language is `en` unless `COMMUNICATIONS_INTERAKT_TEMPLATE_LANGUAGE` says otherwise.

The time value already carries the student's zone, for example `5:00 PM IST` or `5:00 PM UAE`. So the Interakt template must **not** write "IST" after the time variable.

| Internal template | Interakt code name setting | Interakt code name | Variables in order | Status |
|---|---|---|---|---|
| `demo_acknowledgement` | `COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_ACKNOWLEDGEMENT` | `demo_acknowledgement` | `{{1}}` demo date, `{{2}}` demo time with zone | Approved; edit it to the text below |
| `demo_confirmed` | `COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_CONFIRMED` | `demo_confirmed` | `{{1}}` tutor name, `{{2}}` demo date, `{{3}}` demo time with zone, `{{4}}` Meet link, `{{5}}` BDE phone | Approved; edit it to the text below |
| `demo_after_activity` | `COMMUNICATIONS_INTERAKT_TEMPLATE_DEMO_AFTER_ACTIVITY` | `demo_after_activity` | none | Approved; edit it to the text below |
| `diagnostic_acknowledgement` | `COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_ACKNOWLEDGEMENT` | `diagnostic_acknowledgement` | `{{1}}` test date, `{{2}}` test time with zone | Approved; edit it to the text below |
| `diagnostic_confirmed` | `COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_CONFIRMED` | `diagnostic_confirmed` | `{{1}}` test date, `{{2}}` test time with zone, `{{3}}` Meet link, `{{4}}` BDE phone | Approved; edit it to the text below |
| `diagnostic_after_activity` | `COMMUNICATIONS_INTERAKT_TEMPLATE_DIAGNOSTIC_AFTER_ACTIVITY` | `diagnostic_after_activity` | none | Approved; edit it to the text below |
| `demo_confirmation_request` | none | not used | none | Sent by the BDE from their own WhatsApp. Never sent through Interakt. |
| `diagnostic_confirmation_request` | none | not used | none | Sent by the BDE from their own WhatsApp. Never sent through Interakt. |

Where each value comes from:

- **Date and time:** the booked slot's start on the student's clock, for example `Tue, 4 Nov 2026` and `7:30 PM IST`.
- **BDE phone:** the lead owner's mobile number, in the two confirmed messages only. A lead with no BDE uses `COMMUNICATIONS_FALLBACK_SENDER_PHONE`.
- **No name:** every message is signed *Eduport Plus*. No message carries the BDE's name, so `COMMUNICATIONS_FALLBACK_SENDER_NAME` is no longer used.
- **Tutor name and Meet link:** the assigned tutor and the booking's stored Google Meet link.

Each value is sent as one line of plain text. WhatsApp formatting characters inside a value are replaced with look-alikes, so a name can never switch on bold.

The order is the order in which each variable first appears in our wording. If the wording ever gets a new version, its Interakt template must be named in that version's `provider_refs["interakt"]`, for example `{"name": "demo_acknowledgement_v2"}`. A later version without one is refused rather than sent through the template approved for the old wording.

### Template text to create in Interakt

These bodies are generated from the code's wording. Keep the single asterisks, which are WhatsApp bold, the blank lines, the punctuation and the emojis exactly as shown. The two after-activity templates have no variables, so their call sends no `bodyValues`.

The six templates were first approved with an older text that ended with the BDE's name. Edit each approved template in Interakt to the text below, under the same name. Interakt allows one edit per template every 24 hours, and an edited template goes back to Meta for review.

Keep sending off while you switch. The approved text and the backend's wording must have the same number of variables. Until both are changed, every call has the wrong number of values.

#### demo_acknowledgement

```text
Hi Sir/Ma'am,

We’ve received your request for Eduport Plus 1 on 1 Demo class on *{{1}} at {{2}}*. We will share the teacher details and class link with you shortly.

If you have any questions regarding the demo, please feel free to reach out to me.

Excited to begin your child’s learning journey with Eduport Plus!

*Eduport Plus*
```

#### demo_confirmed

```text
✅ *Demo Confirmed!*

Hi Sir/Ma'am,

Thank you for confirming your child’s Eduport Plus 1 on 1 Demo class. Here are the session details:

👩‍🏫 Tutor: {{1}}

📅 Date: {{2}}

⏰ Time: {{3}}

💻 Join the class: {{4}}

💡 Tip: Join from a desktop or tablet, and keep a pen and notebook handy ✏️

If you need any assistance, please feel free to contact me at {{5}}.

*Eduport Plus*
```

#### demo_after_activity

```text
Hi Sir/Ma'am,

Thank you for attending today’s Eduport Plus 1 on 1 demo session. We hope the class gave you a clear understanding of how our personalized 1-on-1 learning can support your child’s progress.

Our Academic Counsellor will be reaching out to you soon to collect your feedback and guide you on the next steps.

*Eduport Plus*
```

#### diagnostic_acknowledgement

```text
Hi Sir/Ma'am,

We’ve received your request for Eduport Plus Diagnostic Test scheduled on *{{1}} at {{2}}*.

We will share the test details and access link with you shortly.

If you have any questions regarding the diagnostic test, please feel free to reach out to me.

Looking forward to assessing your child’s learning level with Eduport Plus!

*Eduport Plus*
```

#### diagnostic_confirmed

```text
✅ *Diagnostic Test Confirmed!*

Hi Sir/Ma’am,

Thank you for confirming your child’s Eduport Plus Diagnostic Test. Here are the test details:

📝 Test: Diagnostic Assessment

📅 Date: {{1}}

⏰ Time: {{2}}

💻 Access the test: {{3}}

💡 Tip: Please ensure a stable internet connection and keep a pen and notebook handy ✏️

If you need any assistance, please feel free to contact me at {{4}}.

*Eduport Plus*
```

#### diagnostic_after_activity

```text
Hi Sir/Ma'am,

Thank you for participating in today’s Eduport Plus Diagnostic Test. We appreciate the time and effort taken to complete the assessment.

After carefully reviewing the diagnostic test results, our academic team will get back to you with detailed insights into your child’s performance along with the recommended next steps.

Our Academic Counsellor will be reaching out to you shortly to guide you further and address any questions you may have.

*Eduport Plus*
```

## Learn login details (Invitations page)

The Invitations page sends a student's Learn login details on WhatsApp through the same provider, safety switch and allow-list as the booking messages (`invitations.whatsapp`). An administrator sends them from a row's **Send WhatsApp**. Three automatic triggers can also send them: invitation created at enrollment, temporary password regenerated, and password reset.

Two templates are used. Their Interakt code names are set by default; the setting overrides a name. Neither is required for booking messages. If Interakt has not approved a template under its name, Interakt refuses the send and only that message fails. If a setting is set to an empty value, only its messages are refused, with `TEMPLATE_NOT_APPROVED`, and the Send WhatsApp preview names the setting.

| Internal template | Interakt code name (setting) | Variables in order | Used for |
|---|---|---|---|
| `STUDENT_INVITATION` | `student_invitation` (`COMMUNICATIONS_INTERAKT_TEMPLATE_STUDENT_INVITATION`) | `{{1}}` username, `{{2}}` password, `{{3}}` Learn URL | Send WhatsApp on a pending account; the Invitation created and Temporary password regenerated triggers |
| `STUDENT_PASSWORD_RESET` | `student_password_reset` (`COMMUNICATIONS_INTERAKT_TEMPLATE_STUDENT_PASSWORD_RESET`) | `{{1}}` student name, `{{2}}` username, `{{3}}` temporary password, `{{4}}` Learn URL | Send WhatsApp on an activated account after a reset; the Password reset trigger |

The values go in the order the placeholders appear in the stored wording (Django admin > *Invitation WhatsApp templates*). Version 1 of each is the text below.

Where each value comes from:

- **Student name:** the student record.
- **Learn URL:** the backend's `LEARN_URL` setting.
- **Username and temporary password:** the account's sealed temporary credentials, read at send time through the same decryption the Reveal Password action uses. The password is never stored with the message, never logged and never shown in the preview, which masks it.

The Learn URL, username and password are sent exactly as they are. No formatting characters are replaced, so a password containing `_` or `*` still works. A value with whitespace is refused rather than sent altered.

**Editing the wording.** The templates and the triggers are configured in Django admin under *Invitations*. The wording can use `{{student_name}}`, `{{student_code}}`, `{{username}}`, `{{temporary_password}}` and `{{learn_url}}`, and it is checked when saved. Saving new wording raises the template's version. The new version must name its Interakt template in `provider_refs`, for example `{"interakt": {"name": "student_invitation_v2"}}`, or it is refused, the same rule as the booking templates.

**Triggers** are all off until an administrator switches them on in Django admin. "Invitation created" only sends for an enrollment, never for a legacy import. Each event sends at most once for each issued password, so a retried event does not send twice. A message queued for a password that has since been replaced, or for an account that has since been activated, is cancelled rather than sent. The Celery beat task `invitations.tasks.dispatch_invitation_messages` runs every minute. It sends queued messages and retries refused ones after 1, 5 and 15 minutes, 4 attempts in all. An `OUTCOME_UNKNOWN` message is never sent again automatically.

**Before enabling: Meta's rules.** The message contains a password. Confirm with Interakt that Meta approves a Utility template carrying login credentials. Meta may require the Authentication category or refuse it.

### Template text to create in Interakt

#### student_invitation

```text
🎉 *Welcome to Eduport Plus – One-on-One Tuition!*

We’re excited to have you on board! Your personalised learning journey starts here.

Your Eduport Plus student account has been created successfully. Please find your login details below:

🔐 *Your Login Credentials*

👤 Username: {{1}}
🔑 Password: {{2}}

🌐 *Login Here:* {{3}}

You can access your learning resources and other academic materials through your student portal.

If you need any assistance logging in, please contact your mentor.

Wishing you a successful learning journey!

*Eduport Plus*
*We Make Your Child MathPro!* 📚
```

#### student_password_reset

```text
🎉 *Eduport Plus – Password Reset*

Hi {{1}},

Your Eduport Plus student account password has been reset successfully.

Please find your updated login credentials below:

🔐 *Your Updated Login Credentials*

👤 Username: {{2}}
🔑 Temporary Password: {{3}}

🌐 *Login Here:* {{4}}

Please log in using your updated credentials and change your temporary password when prompted.

You can continue accessing your learning resources and academic materials through your student portal.

If you need any assistance logging in, please contact your mentor.

Wishing you a successful learning journey!

*Eduport Plus*
*We Make Your Child MathPro!* 📚
```

## Prerequisites before any live send

None of these can be checked from the code. Each needs the Interakt account owner.

1. **The sending number on Interakt.** Confirm in writing with Interakt how the existing Eduport WhatsApp number is connected: shared from our own WhatsApp account, migrated, or connected through Coexistence if it is used in the WhatsApp Business App. Meta's current account model shares numbers between partners instead of migrating them. Interakt's help pages still describe the older migration flow. If the number is used on a phone today, a normal API onboarding can remove it from the WhatsApp app.
2. **API access.** Interakt's docs say public APIs are not available on the Starter plan, and webhooks need Growth or Advanced. Confirm the account's plan and its rate limit in Developer Settings.
3. **The Secret Key**, entered directly into the platform's secret store. Never share it in chat or commit it. Its exact format after `Basic` is unverified: the first restricted live call settles it, or Interakt confirms it.
4. **Six approved templates** in Interakt, created from the text above, category Utility, language `en`. Supply the six code names. For the Invitations page, also `student_invitation` and `student_password_reset`, created from the Learn login details text above; their names are already set. Templates approved in another WhatsApp account are not shared with Interakt's account and have to be created again.
5. **Test recipients:** two phone numbers whose owners agree to receive test messages, for the allow-list.
6. **Approval for a restricted live test.**

## Checking and testing

Automated tests mock every Interakt call; nothing is ever sent:

```bash
docker compose run --rm --no-deps -T -e MEDIA_ROOT=/tmp/test-media -v "$PWD/backend:/app" \
  --entrypoint python backend manage.py test communications
```

Readiness check, which never calls Interakt and never sends:

```bash
python manage.py whatsapp_check --offline
```

With `COMMUNICATIONS_WHATSAPP_PROVIDER=interakt`, it names every missing or malformed Interakt setting and exits with an error until all are set. Its online checks are Meta-only.

Restricted live test, once the prerequisites are met:

1. Set the variables above with `COMMUNICATIONS_SENDING_ENABLED=False`. Run `whatsapp_check --offline` until it reports no problem. That only proves the settings are complete, not that Interakt accepts the key.
2. Check the backlog it prints. Switching sending on releases every due message whose sending window is still open, to allowed numbers only.
3. Set `COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False`, the two test numbers in `COMMUNICATIONS_RECIPIENT_ALLOWLIST`, and `COMMUNICATIONS_SENDING_ENABLED=True`.
4. Book one Demo and one Diagnostic for the test numbers. Walk each through acknowledgement, confirmation, and completion.
5. Confirm that each of the six messages arrives on the test phones, and that the Hub shows **Sent** with the Interakt id. The first accepted call is also the proof that the authentication format is right. If the first call fails with `CREDENTIALS_REJECTED`, stop and confirm the key format with Interakt before trying again.
6. Open sending to all parents only after that passes.

To roll back, set `COMMUNICATIONS_WHATSAPP_PROVIDER` back to `none` or `meta`. No data changes are needed.

## Re-queueing failed messages

`manage.py communication_messages` lists failed messages and, with `--requeue-failed --apply`, puts back the ones a retry can mend. Its wording is provider-neutral. For Interakt that means:

| Code | Re-queueable |
|---|---|
| `CREDENTIALS_REJECTED` | Yes, once the key or the account's API access is fixed |
| `HTTP_429`, `NETWORK_ERROR`, `NOT_CONFIGURED`, `TEMPLATE_MAPPING` | Yes |
| Any other `HTTP_4xx` | No: Interakt refused the message itself. The BDE can still send it by hand. |
| `OUTCOME_UNKNOWN` | No: check Interakt first |

Meta's rules are unchanged. Its token errors are still retried by the sender, and an empty HTTP 401 or 403 from Meta is still final.

## Known limits

- **The Hub label.** The Hub shows Interakt sends as plain **Sent**. Its "Accepted by Meta" tick is only for Meta sends.
- **No online check.** `manage.py whatsapp_templates` and the online part of `whatsapp_check` talk to Meta only. Interakt templates are managed in the Interakt dashboard.

## Optional later: delivery-status webhooks

Not built. Sending does not need them. Interakt documents:

- **Events** for API sends: `message_api_sent`, `message_api_delivered`, `message_api_read`, `message_api_failed` and `message_api_clicked`. They go to one webhook URL and secret set in Developer Settings.
- **Signature:** an `Interakt-Signature` header holds `sha256=` followed by the hex HMAC-SHA256 of the raw body, keyed with the shared secret.
- **Endpoint requirements:** HTTPS, and a `200 OK` within 3 seconds.
- **Matching:** `data.message.id` equals the id returned by the send call, and `callbackData` is echoed back.

Building it would need:

- A signed public endpoint, its route, and a secret setting.
- Matching each event to the stored Interakt id, and moving messages forward only.
- A Hub change, because the Hub currently shows Delivered and Read as Sent.
- Probably access-matrix entries for the new endpoint.

It would reverse the deliberate outgoing-only decision, so it is a product call. Interakt does not document its webhook retry policy.

## Questions for Interakt

1. How exactly is our existing number onboarded under Meta's current account model, and is there any downtime?
2. Who owns the WhatsApp account Interakt sends from, and must all six templates be created again?
3. Which status codes and bodies come back for a wrong key, an unknown template, a wrong number of variables and an invalid number?
4. Is the Developer Settings Secret Key used exactly as shown after `Basic`, or must it be encoded first? Until this is confirmed, the first restricted live call is the test.
5. What is the account's rate limit? Developer Settings reportedly shows 600 requests per minute.
6. Is there any idempotency or duplicate protection for the send API?
7. What is the webhook retry policy, if webhooks are added later?
