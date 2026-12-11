from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('crm', '0002_crmmessagesettings'),
    ]

    operations = [
        migrations.AddField(
            model_name='lead',
            name='last_contact_at',
            field=models.DateField(blank=True, null=True, verbose_name='Data ostatniego kontaktu'),
        ),
    ]
