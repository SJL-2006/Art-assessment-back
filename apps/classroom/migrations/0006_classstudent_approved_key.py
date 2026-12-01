"""B09：一人一班约束。

MySQL 不支持条件唯一索引，改用可空唯一列 approved_key：
    活跃 approved（status=approved 且 is_deleted=False）时 = student_id，其余为 NULL。

迁移顺序：先加字段（非唯一）→ 清理历史重复数据并回填 → 再加唯一索引，
避免历史「一人多班」数据导致建唯一索引失败。
"""
from django.db import migrations, models
from django.db.models import Count, F
from django.utils import timezone


def cleanup_and_backfill(apps, schema_editor):
    ClassStudent = apps.get_model("classroom", "ClassStudent")
    now = timezone.now()

    # 1) 一人多班：保留最早入班的一条，其余软删除
    multi = (
        ClassStudent.objects.filter(status="approved", is_deleted=False)
        .values("student_id")
        .annotate(cnt=Count("id"))
        .filter(cnt__gt=1)
    )
    for row in multi:
        qs = ClassStudent.objects.filter(
            student_id=row["student_id"], status="approved", is_deleted=False,
        ).order_by("created_at", "id")
        keep_id = qs.values_list("id", flat=True).first()
        qs.exclude(id=keep_id).update(is_deleted=True, deleted_at=now)

    # 2) 被清出体系的学生（当前 0 个班）：复活最近一班（最近一条 approved 软删记录）
    active_student_ids = set(
        ClassStudent.objects.filter(status="approved", is_deleted=False)
        .values_list("student_id", flat=True)
    )
    deleted = (
        ClassStudent.objects.filter(status="approved", is_deleted=True)
        .exclude(student_id__in=active_student_ids)
        .order_by("student_id", "-created_at", "-id")
    )
    revived = set()
    for cs in deleted:
        if cs.student_id in revived:
            continue
        cs.is_deleted = False
        cs.deleted_at = None
        cs.save(update_fields=["is_deleted", "deleted_at"])
        revived.add(cs.student_id)

    # 3) 回填 approved_key
    ClassStudent.objects.filter(status="approved", is_deleted=False).update(
        approved_key=F("student_id")
    )
    ClassStudent.objects.exclude(status="approved", is_deleted=False).update(
        approved_key=None
    )


class Migration(migrations.Migration):

    dependencies = [
        ("classroom", "0005_classcourse"),
    ]

    operations = [
        migrations.AddField(
            model_name="classstudent",
            name="approved_key",
            field=models.BigIntegerField(
                blank=True,
                editable=False,
                help_text="活跃 approved 时=student_id，其余为 NULL；仅用于唯一性约束",
                null=True,
                verbose_name="活跃班级唯一键",
            ),
        ),
        migrations.RunPython(cleanup_and_backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="classstudent",
            name="approved_key",
            field=models.BigIntegerField(
                blank=True,
                editable=False,
                help_text="活跃 approved 时=student_id，其余为 NULL；仅用于唯一性约束",
                null=True,
                unique=True,
                verbose_name="活跃班级唯一键",
            ),
        ),
    ]
