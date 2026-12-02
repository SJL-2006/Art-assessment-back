from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0007_questionresource_filename"),
    ]

    operations = [
        migrations.AlterField(
            model_name="questionresource",
            name="question",
            field=models.ForeignKey(
                blank=True,
                help_text="允许为空，表示资源库中的独立资源（尚未挂载到任何试题）",
                null=True,
                on_delete=models.deletion.CASCADE,
                related_name="resources",
                to="questionbank.question",
                verbose_name="所属试题",
            ),
        ),
    ]
