"""手动迁移：M2M 改自定义 through 表（跨数据库兼容版）。

原版本用了 SQLite 专属的 sqlite_master / INSERT OR IGNORE / datetime('now') / AUTOINCREMENT，
MySQL 上会直接报 ProgrammingError。此版本：
- 表存在检测：connection.introspection.table_names()（跨库）
- 建 through 表：按 connection.vendor 分支写正确 DDL
- 数据迁移：全用 cursor，按 vendor 分支写 INSERT / 日期函数
- DROP TABLE：跨库通用
- 完全不依赖 apps.get_model() / ORM —— SeparateDatabaseAndState 的 state 层 CreateModel
  会在 RunPython 之后才应用，forward 时模型还没注册进 apps registry
"""
import django.db.models.deletion
from django.db import migrations, models


def _table_exists(connection, table_name):
    return table_name in connection.introspection.table_names()


def _create_through_table(cursor, vendor):
    """按当前 DB 类型建 qb_question_resource_link 表。"""
    if vendor == "mysql":
        cursor.execute(
            """
            CREATE TABLE qb_question_resource_link (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                created_at datetime(6) NOT NULL,
                updated_at datetime(6) NOT NULL,
                is_deleted bool NOT NULL,
                deleted_at datetime(6) NULL,
                option_key varchar(8) NOT NULL,
                question_id BIGINT NOT NULL,
                resource_id BIGINT NOT NULL,
                UNIQUE KEY qb_question_resource_link_unique (question_id, resource_id, option_key),
                CONSTRAINT qb_question_resource_link_q_fk
                    FOREIGN KEY (question_id) REFERENCES qb_question(id) ON DELETE CASCADE,
                CONSTRAINT qb_question_resource_link_r_fk
                    FOREIGN KEY (resource_id) REFERENCES qb_question_resource(id) ON DELETE CASCADE
            ) DEFAULT CHARACTER SET utf8mb4
            """
        )
    else:
        # SQLite / 其他：用跨库通用的最小 DDL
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
                FOREIGN KEY (resource_id) REFERENCES qb_question_resource(id) ON DELETE CASCADE
            )
            """
        )


def _insert_ignore(sql_fragment, vendor):
    """跨库 INSERT OR IGNORE / INSERT IGNORE / ON CONFLICT DO NOTHING。"""
    if vendor == "mysql":
        return sql_fragment.replace("INSERT OR IGNORE", "INSERT IGNORE")
    # SQLite / PostgreSQL：INSERT OR IGNORE 在 SQLite 上可直接用；PG 用 INSERT ... ON CONFLICT DO NOTHING
    if vendor == "sqlite":
        return sql_fragment
    # PostgreSQL fallback
    if "INSERT OR IGNORE" in sql_fragment and "SELECT" in sql_fragment:
        head, tail = sql_fragment.split("SELECT", 1)
        return (
            head.replace("INSERT OR IGNORE", "INSERT")
            + "SELECT" + tail
            + " ON CONFLICT DO NOTHING"
        )
    return sql_fragment


def _now_sql(vendor):
    """跨库当前时间函数。"""
    return {
        "mysql": "CURRENT_TIMESTAMP(6)",
        "sqlite": "datetime('now')",
        "postgresql": "CURRENT_TIMESTAMP",
    }.get(vendor, "CURRENT_TIMESTAMP")


def forward(apps, schema_editor):
    """手动建 through 表 → 从旧 M2M 表拷数据 → 删旧表。"""
    from django.db import connection

    with connection.cursor() as cursor:
        # 1. 建 through 表
        if not _table_exists(connection, "qb_question_resource_link"):
            _create_through_table(cursor, connection.vendor)

        # 2. 旧 M2M 表 → 拷数据
        # 旧表名在不同 DB 版本/命名策略下可能是 questionbank_question_resources 或 qb_question_resources
        old_table = None
        for name in ("questionbank_question_resources", "qb_question_resources"):
            if _table_exists(connection, name):
                old_table = name
                break

        if old_table is None:
            return

        now = _now_sql(connection.vendor)
        insert_sql = (
            f"""
            INSERT OR IGNORE INTO qb_question_resource_link
                (question_id, resource_id, option_key, created_at, updated_at, is_deleted, deleted_at)
            SELECT question_id, resource_id, '', {now}, {now}, 0, NULL
            FROM {old_table}
            """
        )
        cursor.execute(_insert_ignore(insert_sql, connection.vendor))
        cursor.execute(f"DROP TABLE {old_table}")


def backward(apps, schema_editor):
    """反向：建旧 M2M 表、拷数据、删 through 表。"""
    from django.db import connection

    if not _table_exists(connection, "qb_question_resource_link"):
        return

    old_table = (
        "qb_question_resources"
        if connection.vendor == "mysql"
        else "questionbank_question_resources"
    )
    with connection.cursor() as cursor:
        if not _table_exists(connection, old_table):
            if connection.vendor == "mysql":
                cursor.execute(
                    f"""
                    CREATE TABLE {old_table} (
                        id BIGINT AUTO_INCREMENT PRIMARY KEY,
                        question_id BIGINT NOT NULL,
                        resource_id BIGINT NOT NULL UNIQUE,
                        UNIQUE(question_id, resource_id)
                    ) DEFAULT CHARACTER SET utf8mb4
                    """
                )
            else:
                cursor.execute(
                    f"""
                    CREATE TABLE {old_table} (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        question_id INTEGER NOT NULL,
                        resource_id INTEGER NOT NULL UNIQUE,
                        UNIQUE(question_id, resource_id)
                    )
                    """
                )

        cursor.execute(
            f"INSERT INTO {old_table} (question_id, resource_id) "
            f"SELECT question_id, resource_id FROM qb_question_resource_link"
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
                        ("is_deleted", models.BooleanField(default=False, verbose_name="是否删除")),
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
