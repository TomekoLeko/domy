from django.db import migrations, models
from django.db.models import F


def backfill_catalog_price(apps, schema_editor):
    OrderItem = apps.get_model('products', 'OrderItem')
    OrderItem.objects.update(catalog_price=F('price'))


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0020_alter_order_payment_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='is_gratis',
            field=models.BooleanField(
                default=False,
                help_text='Każda sztuka w nowym zamówieniu ma cenę rozliczenia 0. Cena katalogowa zostaje w wartości zamówienia.',
                verbose_name='Gratis',
            ),
        ),
        migrations.AddField(
            model_name='cartitem',
            name='is_gratis',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='is_gratis',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='catalog_price',
            field=models.DecimalField(
                decimal_places=2,
                max_digits=10,
                null=True,
                verbose_name='Cena katalogowa',
            ),
        ),
        migrations.RunPython(backfill_catalog_price, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='orderitem',
            name='catalog_price',
            field=models.DecimalField(
                decimal_places=2,
                max_digits=10,
                verbose_name='Cena katalogowa',
            ),
        ),
    ]
