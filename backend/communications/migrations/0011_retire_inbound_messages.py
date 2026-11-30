import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('communications', '0010_inbound_messages'),
    ]

    operations = [
        # Leave archived rows intact and let outgoing messages be cleaned up independently.
        migrations.AlterField(
            model_name='inboundmessage',
            name='in_reply_to',
            field=models.ForeignKey(
                blank=True, db_constraint=False, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='replies', to='communications.message',
            ),
        ),
        # Retire the application model without dropping the table or deleting its data.
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name='InboundMessage')],
        ),
    ]
