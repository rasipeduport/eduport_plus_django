"""
Version 1 of the eight parent message templates is signed **Eduport Plus**
alone (11 Dec 2026): the BDE's name, and the line it stood on, come out of the
stored wording in place -- the text communications.prd_templates now seeds --
so a database seeded before keeps working with the code that no longer knows
{{bde_name}}. Every other word, the rows' ids, versions, provider refs and
notes stay as they are; nothing else is touched.

The rows are append-only (0001_initial: the message_template_versions_no_mutate
trigger refuses every UPDATE), so the trigger is switched off for these updates
and on again, inside this migration's one transaction: if anything fails, all
of it -- the trigger switch included -- is rolled back, and no other session
ever sees the table without its trigger (ALTER TABLE holds the table's lock
until the transaction ends).

A database seeded after this change -- a new one, every test database -- has
no such row (the seeder runs after the migrations) and nothing to do. Undoing
it puts the name back, the wording the earlier code needs.
"""
from django.db import migrations

TABLE = 'message_template_versions'
TRIGGER = 'message_template_versions_no_mutate'
KEYS = (
    'DEMO_ACKNOWLEDGEMENT', 'DEMO_CONFIRMATION_REQUEST', 'DEMO_CONFIRMED', 'DEMO_AFTER_ACTIVITY',
    'DIAGNOSTIC_ACKNOWLEDGEMENT', 'DIAGNOSTIC_CONFIRMATION_REQUEST', 'DIAGNOSTIC_CONFIRMED', 'DIAGNOSTIC_AFTER_ACTIVITY',
)
WITH_NAME = '**{{bde_name}}**\n\n**Eduport Plus**'
WITHOUT_NAME = '**Eduport Plus**'


def _without_name(key, body):
    if body.endswith(WITH_NAME):
        body = body[:-len(WITH_NAME)] + WITHOUT_NAME
    if '{{bde_name}}' in body:
        raise RuntimeError(f'{key} version 1 names the BDE outside its signature; update it by hand first.')
    return body


def _with_name(_key, body):
    if body.endswith(WITHOUT_NAME) and not body.endswith(WITH_NAME):
        body = body[:-len(WITHOUT_NAME)] + WITH_NAME
    return body


def _rewrite(apps, schema_editor, change):
    """Each of the eight templates' version 1 rows through ``change``, written only where it differs."""
    version = apps.get_model('communications', 'MessageTemplateVersion')
    using = schema_editor.connection.alias
    rows = (version.objects.using(using).filter(template__key__in=KEYS, version=1)
            .order_by('template__key').values_list('pk', 'template__key', 'body'))
    changed = {}
    for pk, key, body in rows:
        new_body = change(key, body)
        if new_body != body:
            changed[pk] = new_body
    if not changed:
        return
    # Fail fast rather than queue every reader behind a long wait for the table's lock; and check any deferred
    # constraint now, as ALTER TABLE refuses a table with checks still pending in its transaction.
    schema_editor.execute("SET LOCAL lock_timeout = '10s'")
    schema_editor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    schema_editor.execute(f'ALTER TABLE {TABLE} DISABLE TRIGGER {TRIGGER}')
    for pk, body in changed.items():
        version.objects.using(using).filter(pk=pk).update(body=body)
    schema_editor.execute(f'ALTER TABLE {TABLE} ENABLE TRIGGER {TRIGGER}')


def remove_bde_name(apps, schema_editor):
    _rewrite(apps, schema_editor, _without_name)


def restore_bde_name(apps, schema_editor):
    _rewrite(apps, schema_editor, _with_name)


class Migration(migrations.Migration):
    # One transaction: the trigger can never stay switched off.
    atomic = True

    dependencies = [
        ('communications', '0011_retire_inbound_messages'),
    ]

    operations = [
        migrations.RunPython(remove_bde_name, restore_bde_name),
    ]
