"""手动迁移：M2M 改自定义 through 表。

DB 操作全在 RunSQL 里手动做（建表、拷数据、删旧表）；
state 操作用 SeparateDatabaseAndState 单独告诉 Django 现在有 QuestionResourceLink + M2M 有 through。
"""
import django.db.models.deletion
from django.db import migrations, models


def forward(apps, schema_editor):
    """手动建 through 表 → 从旧 M2M 表拷数据 → 删旧表。"""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='qb_question_resource_link'")
        if cursor.fetchone():
            return  # 已存在

        # 1. 建 through 表
        cursor.execute(
            """
            CREATE TABLE qb_question_resource_link (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at datetime NOT NULL,
                updated_at datetime NOT NULL,
                is_deleted bool NOT NULL,
                deleted_at datetime NULL,
                option_key varchar(8) NOT NULL,
                question_id INTEGER NOT NULL,
                resource_id INTEGER NOT NULL,
                UNIQUE(question_id, resource_id, option_key),
                FOREIGN KEY (question_id) REFERENCES qb_question(id) ON DELETE CASCADE,
                FOREIGN KEY (resource_id) REFERENCES questionbank_resource(id) ON DELETE CASCADE
            )
            """
        )

        # 2. 旧 M2M 表 → 拷数据
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='questionbank_question_resources'")
        old_exists = cursor.fetchone()
        if old_exists:
            cursor.execute(
                """
                INSERT OR IGNORE INTO qb_question_resource_link
                    (question_id, resource_id, option_key, created_at, updated_at, is_deleted, deleted_at)
                SELECT question_id, resource_id, '', datetime('now'), datetime('now'), 0, NULL
                FROM questionbank_question_resources
                """
            )
            cursor.execute("DROP TABLE questionbank_question_resources")


def backward(apps, schema_editor):
    """反向：建旧 M2M 表、拷数据、删 through 表。"""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='qb_question_resource_link'")
        link_exists = cursor.fetchone()
        if not link_exists:
            return

        cursor.execute(
            """
            CREATE TABLE questionbank_question_resources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id INTEGER NOT NULL,
                resource_id INTEGER NOT NULL UNIQUE,
                UNIQUE(question_id, resource_id)
            )
            """
        )
        cursor.execute(
            """
            INSERT OR IGNORE INTO questionbank_question_resources
                (question_id, resource_id)
            SELECT question_id, resource_id FROM qb_question_resource_link
            """
        )
        cursor.execute("DROP TABLE qb_question_resource_link")


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0010_resource_m2m"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            # DB 层：全手动处理
            database_operations=[
                migrations.RunPython(forward, backward),
            ],
            # State 层：告诉 Django 新模型和 M2M through 变化
            state_operations=[
                migrations.CreateModel(
                    name="QuestionResourceLink",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                        ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                        ("is_deleted", models.BooleanField(default=False, verbose_name="是否已删除")),
                        ("deleted_at", models.DateTimeField(blank=True, null=True, verbose_name="删除时间")),
                        ("option_key", models.CharField(blank=True, default="", help_text="空=题干；A/B/C/D=对应选项", max_length=8, verbose_name="挂载位置")),
                        ("question", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="resource_links", to="questionbank.question", verbose_name="试题")),
                        ("resource", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="question_links", to="questionbank.resource", verbose_name="资源")),
                    ],
                    options={
                        "verbose_name": "试题资源关联",
                        "verbose_name_plural": "试题资源关联",
                        "db_table": "qb_question_resource_link",
                        "unique_together": {("question", "resource", "option_key")},
                    },
                ),
                migrations.AlterField(
                    model_name="question",
                    name="resources",
                    field=models.ManyToManyField(
                        blank=True, related_name="questions",
                        through="questionbank.QuestionResourceLink",
                        through_fields=("question", "resource"),
                        to="questionbank.resource", verbose_name="关联资源",
                    ),
                ),
            ],
        ),
    ]
