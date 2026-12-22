from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('projects', '0030_complaint_installer_work_paid'),
    ]

    operations = [
        migrations.AlterField(
            model_name='defectiveproduct',
            name='opening_type',
            field=models.TextField(blank=True, verbose_name='Открывание'),
        ),
    ]
