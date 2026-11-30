# Eduport Plus outgoing-only WhatsApp setup

This guide uses the seeded version 1 templates and default Django settings. The six automated bodies below come directly from the backend's Meta submission builder. The copy-ready request includes all six specifications. Live template approvals, account access, and webhook setup are **not verified with Meta**.

The backend uses the latest template version in its database. A later version defaults to a `_vN` name and can override the Meta name, language, parameter format, or parameter order. Compare the target environment's `python manage.py whatsapp_templates --json` output with the version 1 specification before submitting or approving templates. [Seeded wording](../backend/communications/prd_templates.py) · [Submission builder](../backend/communications/providers/meta_templates.py) · [Template commands](../backend/communications/management/commands/whatsapp_templates.py)

## Copy-ready message to the Lead

Hi,

Could you help set up outgoing WhatsApp messaging for Eduport Plus? We need the production sending account, six approved templates, and signed delivery-status callbacks before we can run a restricted live test.

### WhatsApp Business details and access

- Share the production WhatsApp Business Account ID (WABA ID), the Phone Number ID, and the registered WhatsApp business phone number with its country code. Please confirm that the number belongs to that WABA.
- Identify the Meta app connected to the WABA and confirm who can configure its WhatsApp webhook.
- Provide a permanent System User Access Token with `whatsapp_business_messaging` and `whatsapp_business_management` and access to the specified app and WABA. Please share the token through our approved secure channel.
- Share the Meta App Secret through the same secure channel. Eduport uses it only to verify webhook signatures. We will generate the webhook verify token and coordinate the matching value securely.

### Delivery-status webhook

Please configure and verify the Meta app's WhatsApp callback URL and confirm the app is subscribed to the production WABA with the `messages` field enabled.

```text
https://<production-api-domain>/api/communications/webhooks/whatsapp/
```

Meta uses the shared `messages` field for outgoing status callbacks and incoming messages. Eduport processes only `value.statuses[]` for Sent, Delivered, Read, and Failed, and ignores `value.messages[]`. Please confirm we can verify a signed status callback during the restricted live test. [Meta messages webhook reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages) · [Meta webhook setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview)

### Six automated templates

Please create or verify the six entries below in WhatsApp Manager. For each one, confirm the exact name and locale, Meta-assigned category, current approval status, and the approved body and components. If an existing approved version differs, please send its full body, component details, and parameter mapping and samples so we can reconcile it before testing.

**All six templates must be `APPROVED` before the automated live test.** The two BDE confirmation requests are sent manually from WhatsApp and require no Meta template submission.

Preserve the single asterisks for WhatsApp bold, the blank lines, punctuation, and emojis in the text blocks. The submitted body uses named parameters and has one `BODY` component with samples. Both meeting links are text values inside the body. Header, footer, and button components are absent. The time value already includes the student's zone label, so copy the body with the time placeholder as shown. The values in the tables are examples from the submission builder.

#### `demo_acknowledgement`

Language `en` · Category `UTILITY` · Parameters `named` · Component `BODY` only

```text
Hi Sir/Ma'am,

We’ve received your request for Eduport Plus 1 on 1 Demo class on *{{demo_date}} at {{demo_time}}*. We will share the teacher details and class link with you shortly.

If you have any questions regarding the demo, please feel free to reach out to me.

Excited to begin your child’s learning journey with Eduport Plus!

*{{bde_name}}*

*Eduport Plus*
```

| Order | Variable | Source at send time | Sample |
|---|---|---|---|
| 1 | `{{demo_date}}` | Demo slot start date in the student’s time zone | `Mon, 9 Nov 2026` |
| 2 | `{{demo_time}}` | Demo slot start time and zone label | `5:00 PM IST` |
| 3 | `{{bde_name}}` | Lead owner’s full name or central contact name | `Rahul` |

#### `demo_confirmed`

Language `en` · Category `UTILITY` · Parameters `named` · Component `BODY` only

```text
✅ *Demo Confirmed!*

Hi Sir/Ma'am,

Thank you for confirming your child’s Eduport Plus 1 on 1 Demo class. Here are the session details:

👩‍🏫 Tutor: {{tutor_name}}

📅 Date: {{demo_date}}

⏰ Time: {{demo_time}}

💻 Join the class: {{meeting_link}}

💡 Tip: Join from a desktop or tablet, and keep a pen and notebook handy ✏️

If you need any assistance, please feel free to contact me at {{bde_phone}}.

*{{bde_name}}*

*Eduport Plus*
```

| Order | Variable | Source at send time | Sample |
|---|---|---|---|
| 1 | `{{tutor_name}}` | Assigned tutor’s full name | `Anita` |
| 2 | `{{demo_date}}` | Demo slot start date in the student’s time zone | `Mon, 9 Nov 2026` |
| 3 | `{{demo_time}}` | Demo slot start time and zone label | `5:00 PM IST` |
| 4 | `{{meeting_link}}` | The booking’s stored tutor Google Meet link | `https://meet.google.com/abc-defg-hij` |
| 5 | `{{bde_phone}}` | Lead owner’s mobile number or central contact phone | `+919876543210` |
| 6 | `{{bde_name}}` | Lead owner’s full name or central contact name | `Rahul` |

#### `demo_after_activity`

Language `en` · Category `UTILITY` · Parameters `named` · Component `BODY` only

```text
Hi Sir/Ma'am,

Thank you for attending today’s Eduport Plus 1 on 1 demo session. We hope the class gave you a clear understanding of how our personalized 1-on-1 learning can support your child’s progress.

Our Academic Counsellor will be reaching out to you soon to collect your feedback and guide you on the next steps.

*{{bde_name}}*

*Eduport Plus*
```

| Order | Variable | Source at send time | Sample |
|---|---|---|---|
| 1 | `{{bde_name}}` | Lead owner’s full name or central contact name | `Rahul` |

#### `diagnostic_acknowledgement`

Language `en` · Category `UTILITY` · Parameters `named` · Component `BODY` only

```text
Hi Sir/Ma'am,

We’ve received your request for Eduport Plus Diagnostic Test scheduled on *{{diagnostic_date}} at {{diagnostic_time}}*.

We will share the test details and access link with you shortly.

If you have any questions regarding the diagnostic test, please feel free to reach out to me.

Looking forward to assessing your child’s learning level with Eduport Plus!

*{{bde_name}}*

*Eduport Plus*
```

| Order | Variable | Source at send time | Sample |
|---|---|---|---|
| 1 | `{{diagnostic_date}}` | Diagnostic slot start date in the student’s time zone | `Mon, 9 Nov 2026` |
| 2 | `{{diagnostic_time}}` | Diagnostic slot start time and zone label | `5:00 PM IST` |
| 3 | `{{bde_name}}` | Lead owner’s full name or central contact name | `Rahul` |

#### `diagnostic_confirmed`

Language `en` · Category `UTILITY` · Parameters `named` · Component `BODY` only

```text
✅ *Diagnostic Test Confirmed!*

Hi Sir/Ma’am,

Thank you for confirming your child’s Eduport Plus Diagnostic Test. Here are the test details:

📝 Test: Diagnostic Assessment

📅 Date: {{diagnostic_date}}

⏰ Time: {{diagnostic_time}}

💻 Access the test: {{meeting_link}}

💡 Tip: Please ensure a stable internet connection and keep a pen and notebook handy ✏️

If you need any assistance, please feel free to contact me at {{bde_phone}}.

*{{bde_name}}*

*Eduport Plus*
```

| Order | Variable | Source at send time | Sample |
|---|---|---|---|
| 1 | `{{diagnostic_date}}` | Diagnostic slot start date in the student’s time zone | `Mon, 9 Nov 2026` |
| 2 | `{{diagnostic_time}}` | Diagnostic slot start time and zone label | `5:00 PM IST` |
| 3 | `{{meeting_link}}` | The booking’s stored tutor Google Meet link | `https://meet.google.com/abc-defg-hij` |
| 4 | `{{bde_phone}}` | Lead owner’s mobile number or central contact phone | `+919876543210` |
| 5 | `{{bde_name}}` | Lead owner’s full name or central contact name | `Rahul` |

#### `diagnostic_after_activity`

Language `en` · Category `UTILITY` · Parameters `named` · Component `BODY` only

```text
Hi Sir/Ma'am,

Thank you for participating in today’s Eduport Plus Diagnostic Test. We appreciate the time and effort taken to complete the assessment.

After carefully reviewing the diagnostic test results, our academic team will get back to you with detailed insights into your child’s performance along with the recommended next steps.

Our Academic Counsellor will be reaching out to you shortly to guide you further and address any questions you may have.

*{{bde_name}}*

*Eduport Plus*
```

| Order | Variable | Source at send time | Sample |
|---|---|---|---|
| 1 | `{{bde_name}}` | Lead owner’s full name or central contact name | `Rahul` |

Thanks. Once these items are confirmed, we’ll verify the mappings with sending disabled and then run an allow-listed live test.

## Template details to verify before approval

- The stored source uses double asterisks for bold and writes `IST` after the time placeholders. The Meta body builder emits single asterisks and removes that fixed `IST` suffix. At sending time the time parameter includes the student’s zone label, with IST as the fallback. The six text blocks above show the exact submitted body, including this transformation. [Body format and values](../backend/communications/providers/meta_templates.py)
- The Diagnostic confirmed template uses `{{meeting_link}}` for the tutor’s Google Meet URL. The source notes that the PRD called it `{{diagnostic_link}}`. The backend requires a tutor for both confirmed messages. The Diagnostic body labels the assessment and omits the tutor’s name. [Seeded templates](../backend/communications/prd_templates.py) · [Send conditions](../backend/communications/rendering.py)
- Both after-activity bodies say “today’s”. A report submitted on a later day can trigger that same wording at the time of the report. The copy about counselor outreach and reviewed results is retained as written. The WhatsApp send is triggered by the first submitted report. [Completion event](../backend/reports/services.py) · [After-activity scheduling](../backend/communications/planner.py)
- `UTILITY` is the category requested by the backend. Meta determines the assigned category. The online readiness check matches the template name, language, and `APPROVED` status. Compare the approved body, parameter mapping, components, and category in WhatsApp Manager as a separate step. [Readiness command](../backend/communications/management/commands/whatsapp_check.py) · [Meta lookup](../backend/communications/meta_ops.py)

## Manual BDE confirmation requests

These are local Hub text templates. Hub renders the preview and opens the BDE’s WhatsApp with prefilled text. The BDE presses Send in WhatsApp and can then mark it sent in Hub. The record has no Meta delivery tracking. The examples below show the local WhatsApp format before substituting values. The renderer replaces `IST` with the lead’s zone label when applicable. [Hub confirmation dialog](../frontend/hub/src/components/communications/confirmation-request-dialog.jsx) · [Manual record service](../backend/communications/services.py)

### `demo_confirmation_request`

Variables in order are `{{demo_date}}`, `{{demo_time}}`, `{{bde_name}}`.

```text
Hi Sir/Ma'am,

Your child’s Eduport Plus 1 on 1 Demo class is scheduled for *{{demo_date}} at {{demo_time}} IST*, and we are awaiting your confirmation.

We kindly request you to confirm by this evening. If we do not receive your confirmation, we may need to release the slot for another student.

*{{bde_name}}*

*Eduport Plus*
```

### `diagnostic_confirmation_request`

Variables in order are `{{diagnostic_date}}`, `{{diagnostic_time}}`, `{{bde_name}}`.

```text
Hi Sir/Ma'am,

Your child’s Eduport Plus Diagnostic Test is scheduled for *{{diagnostic_date}} at {{diagnostic_time}} IST*, and we are awaiting your confirmation.

We kindly request you to confirm by this evening. If we do not receive your confirmation, we may need to release the slot for another student.

*{{bde_name}}*

*Eduport Plus*
```

## Environment variables

The settings below are read by Django. Set credentials in the deployment's approved secret store. The registered business phone number is useful for verifying the account. The sender uses the Phone Number ID. [Django settings](../backend/config/settings.py) · [Meta configuration reader](../backend/communications/providers/meta_api.py) · [Send safeguards](../backend/communications/safety.py)

### A. Outgoing sending and recipient safety

| Variable | When needed | Default | Who provides it and what it does |
|---|---|---|---|
| `COMMUNICATIONS_WHATSAPP_PROVIDER` | Set to `meta` for Cloud API sending and the Meta check in `whatsapp_check` | `none` | Eduport selects the provider. |
| `COMMUNICATIONS_SENDING_ENABLED` | Set to `True` only for an authorized live test or rollout | `False` | Eduport controls whether the dispatcher can hand off messages. |
| `COMMUNICATIONS_META_ACCESS_TOKEN` | Required for Cloud API sending and online template commands | Empty | Lead provides the System User token securely. |
| `COMMUNICATIONS_META_PHONE_NUMBER_ID` | Required for Cloud API sending and validated by the online template commands | Empty | Lead provides the numeric ID of the registered sending number. |
| `COMMUNICATIONS_ALLOW_ALL_RECIPIENTS` | Optional as a setting. Keep `False` for the restricted test. | `False` | Eduport controls whether the allow-list is bypassed. |
| `COMMUNICATIONS_RECIPIENT_ALLOWLIST` | At least one allowed number is needed to send while unrestricted sending is disabled | Empty list | Eduport supplies approved test recipients as comma-separated full international numbers, each with a leading `+`. An empty list allows zero recipients in this mode. |

### B. Online template checks and management

| Variable | When needed | Default | Who provides it and what it does |
|---|---|---|---|
| `COMMUNICATIONS_META_WABA_ID` | Required for online approval checks and remote status or submission via `whatsapp_templates` | Empty | Lead supplies the numeric WABA ID. The dispatcher sends through the Phone Number ID. |

### C. Delivery-status webhook

| Variable | When needed | Default | Who provides it and what it does |
|---|---|---|---|
| `COMMUNICATIONS_META_APP_SECRET` | Required to verify signed status callback POSTs | Empty | Lead supplies the Meta app secret securely. The backend verifies the raw body against `X-Hub-Signature-256` using HMAC-SHA256. |
| `COMMUNICATIONS_META_VERIFY_TOKEN` | Required for Meta's callback URL verification GET | Empty | Eduport generates a random string and configures the same value in Django and the Meta app. |

Django starts with these WhatsApp settings empty. Missing webhook credentials affect webhook handling. Sending is independently governed by the provider, the sending switch, and recipient safety checks. [Settings and gates](../backend/communications/safety.py) · [Webhook verification](../backend/communications/webhooks.py)

### Optional settings and fallback contacts

| Variable | Default | Who configures it and what it does |
|---|---|---|
| `COMMUNICATIONS_META_API_VERSION` | `v25.0` | Eduport chooses the Graph API version used for sends and online template operations. |
| `COMMUNICATIONS_META_TEMPLATE_LANGUAGE` | `en` | Eduport matches the approved locale when a template version has no language override. Used for sending and template operations. |
| `COMMUNICATIONS_META_PARAMETER_FORMAT` | `named` | Eduport matches the approved body format. `named` and `positional` are supported. Used for sending and template operations. |
| `COMMUNICATIONS_PROVIDER_TIMEOUT` | `10` seconds | Eduport may set a whole number from 1 to 60. This bounds the outgoing provider call. |
| `COMMUNICATIONS_FALLBACK_SENDER_NAME` | Empty | Eduport supplies the central contact name for leads with no owner BDE. Required for the seeded acknowledgements, confirmed, after-activity and manual request text in that case. |
| `COMMUNICATIONS_FALLBACK_SENDER_PHONE` | Empty | Eduport supplies the central contact phone for leads with no owner BDE. Required by the confirmed-message gate and any template that uses `{{bde_phone}}`. |

The fallback fields apply when there is no owner BDE. For an owned lead, the booking uses the owner's contact details and waits if a required value is blank. `COMMUNICATIONS_OUTBOX_INLINE` is a test setting fixed to `False` in Django settings with no environment reader. [Contact resolution and requirements](../backend/communications/rendering.py) · [Django settings](../backend/config/settings.py)

### Production before credentials

```dotenv
# Keep automated sending closed while preparing Meta.
COMMUNICATIONS_WHATSAPP_PROVIDER=none
COMMUNICATIONS_SENDING_ENABLED=False
COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False
COMMUNICATIONS_RECIPIENT_ALLOWLIST=

# Lead supplies these through the approved secure channel.
COMMUNICATIONS_META_ACCESS_TOKEN=
COMMUNICATIONS_META_PHONE_NUMBER_ID=
COMMUNICATIONS_META_WABA_ID=
COMMUNICATIONS_META_APP_SECRET=

# Generate and coordinate with the Meta app when setting up the callback.
COMMUNICATIONS_META_VERIFY_TOKEN=

# Defaults and optional central contact for leads with no owner BDE.
COMMUNICATIONS_META_API_VERSION=v25.0
COMMUNICATIONS_META_TEMPLATE_LANGUAGE=en
COMMUNICATIONS_META_PARAMETER_FORMAT=named
COMMUNICATIONS_PROVIDER_TIMEOUT=10
COMMUNICATIONS_FALLBACK_SENDER_NAME=
COMMUNICATIONS_FALLBACK_SENDER_PHONE=
```

### Restricted live test

Replace every angle-bracket value before use. Populate the fallback fields if testing unowned leads. Otherwise leave them empty or use the approved central contact. Only enable sending after the readiness and webhook checks below.

```dotenv
COMMUNICATIONS_WHATSAPP_PROVIDER=meta
COMMUNICATIONS_SENDING_ENABLED=True
COMMUNICATIONS_ALLOW_ALL_RECIPIENTS=False
COMMUNICATIONS_RECIPIENT_ALLOWLIST=+<TEST_RECIPIENT_1_DIGITS>,+<TEST_RECIPIENT_2_DIGITS>

COMMUNICATIONS_META_ACCESS_TOKEN=<SYSTEM_USER_ACCESS_TOKEN>
COMMUNICATIONS_META_PHONE_NUMBER_ID=<PHONE_NUMBER_ID>
COMMUNICATIONS_META_WABA_ID=<WABA_ID>
COMMUNICATIONS_META_APP_SECRET=<META_APP_SECRET>
COMMUNICATIONS_META_VERIFY_TOKEN=<GENERATED_VERIFY_TOKEN>

COMMUNICATIONS_META_API_VERSION=v25.0
COMMUNICATIONS_META_TEMPLATE_LANGUAGE=en
COMMUNICATIONS_META_PARAMETER_FORMAT=named
COMMUNICATIONS_PROVIDER_TIMEOUT=10
COMMUNICATIONS_FALLBACK_SENDER_NAME=
COMMUNICATIONS_FALLBACK_SENDER_PHONE=
```

## Rollout and verification checklist

1. Apply the regular release migration, including `communications.0011_retire_inbound_messages`. It detaches the archived reply table’s outgoing-message foreign key and removes its Django model from migration state. It retains the table and all rows. Restoring that foreign key on rollback requires the referenced outgoing-message IDs to still exist. [Migration](../backend/communications/migrations/0011_retire_inbound_messages.py)
2. Set `COMMUNICATIONS_WHATSAPP_PROVIDER=meta` and the credentials in the appropriate environment while keeping `COMMUNICATIONS_SENDING_ENABLED=False` and unrestricted sending disabled. Update the environment for the backend, worker, and beat through the regular release process.
3. Set the callback URL and matching verify token in the Meta app, enable its `messages` webhook field, and subscribe the app to the production WABA. Confirm the URL challenge before enabling sending. Verify the first signed status callback during the restricted test. The app secret validates the POST, and the verify token authenticates the GET challenge.
4. Inspect `python manage.py whatsapp_templates --json` locally. Run `python manage.py whatsapp_templates --status` or online `python manage.py whatsapp_check` once authorized with credentials. The check requires six approved name and language matches. `--offline` makes no Meta calls. The optional `whatsapp_templates --submit` writes missing automated entries to the WABA. It skips existing entries with a reported status, even if pending or rejected. Only submit with explicit approval from the account owner.
5. Verify the allow-list and check the backlog before enabling the restricted test. Due allow-listed messages can dispatch when sending resumes if their windows are still open. Once checks pass, authorize a test booking under each type and verify the acknowledgement, BDE manual request, confirmed message, and after-activity message. Leave unrestricted sending disabled throughout the test.
6. Confirm the Hub shows Meta acceptance as **Queued** with a provider message ID. Check the signed **Sent**, **Delivered**, and **Read** callbacks as Meta reports them. Use the isolated callback tests to verify **Failed** and that a mixed payload records the status while ignoring the reply. Confirm the Hub exposes outgoing history and manual confirmation actions.
7. Confirm retry and recipient safeguards. Definite retryable refusals can retry after 1, 5, and 15 minutes inside the sending window. A delivery failure after acceptance and a send with an unknown outcome are ineligible for automatic resend. Confirm off-list recipients never reach the provider.
8. Run the Django communications tests, Django migration drift check, and the Hub booking and access tests. Keep local test results separate from the live Meta checks and record any baseline failures when comparing the branch.

Automated tests exercise the Meta sender, template commands, and status callbacks with mocks. A passing local check does not establish a production subscription, template approval, or live delivery. [Django message and template tests](../backend/communications/tests_meta_commands.py) · [Webhook tests](../backend/communications/tests_webhooks.py) · [Hub booking tests](../frontend/hub/tests/bookings/run.mjs) · [Operations guide](whatsapp-messaging-setup.md)
