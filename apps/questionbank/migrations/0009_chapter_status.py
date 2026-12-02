from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0008_alter_questionresource_question"),
    ]

    operations = [
        migrations.AddField(
            model_name="chapter",
            name="status",
            field=models.CharField(
                choices=[("未开始", "未开始"), ("编辑中", "编辑中"), ("已发布", "已发布")],
                default="未开始",
                max_length=10,
                verbose_name="状态",
            ),
        ),
    ]
