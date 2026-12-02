from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0006_alter_question_score"),
    ]

    operations = [
        migrations.AddField(
            model_name="questionresource",
            name="filename",
            field=models.CharField(
                blank=True,
                default="",
                help_text="上传时自动从 file.name 推断",
                max_length=255,
                verbose_name="原始文件名",
            ),
        ),
    ]
