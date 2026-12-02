from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0009_chapter_status"),
    ]

    operations = [
        migrations.CreateModel(
            name="Resource",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_deleted", models.BooleanField(default=False, verbose_name="是否已删除")),
                ("deleted_at", models.DateTimeField(blank=True, null=True, verbose_name="删除时间")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("file", models.FileField(upload_to="question_resources/%Y/%m/", verbose_name="文件")),
                ("filename", models.CharField(blank=True, default="", max_length=255, verbose_name="原始文件名")),
                ("rtype", models.CharField(choices=[("image", "图片"), ("audio", "音频"), ("video", "视频"), ("file", "文档")], default="image", max_length=16, verbose_name="资源类型")),
                ("subject", models.CharField(blank=True, default="", max_length=32, verbose_name="学科标签")),
                ("size", models.BigIntegerField(default=0, verbose_name="文件大小(bytes)")),
                ("uploaded_by", models.CharField(blank=True, default="", max_length=64, verbose_name="上传人")),
            ],
            options={
                "db_table": "questionbank_resource",
                "ordering": ["-created_at", "-id"],
                "verbose_name": "资源",
                "verbose_name_plural": "资源",
            },
        ),
        migrations.AddField(
            model_name="question",
            name="resources",
            field=models.ManyToManyField(blank=True, related_name="questions", to="questionbank.resource", verbose_name="关联资源"),
        ),
        migrations.AlterField(
            model_name="questionresource",
            name="question",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=models.deletion.CASCADE,
                related_name="legacy_resources",
                to="questionbank.question",
                verbose_name="所属试题（旧版）",
            ),
        ),
    ]
