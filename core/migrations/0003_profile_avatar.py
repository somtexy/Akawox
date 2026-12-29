from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [("core", "0002_fintech_wallet_rotation")]
    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="avatar",
            field=models.ImageField(blank=True, null=True, upload_to="avatars/"),
        ),
    ]
