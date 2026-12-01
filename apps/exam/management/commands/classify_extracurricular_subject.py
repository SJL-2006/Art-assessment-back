"""给历史课外材料补录学科（subject 为空的老数据）。

用法示例：
    # 预览（不落库）
    python manage.py classify_extracurricular_subject --subject art --ids 5,6 --dry-run

    # 按材料 ID 补录
    python manage.py classify_extracurricular_subject --subject art --ids 5,6

    # 按学生补录其全部无学科材料
    python manage.py classify_extracurricular_subject --subject music --student-ids 3

    # 把所有无学科材料统一归到某学科（谨慎使用）
    python manage.py classify_extracurricular_subject --subject art --all-empty
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.exam.models import ExtracurricularUpload


class Command(BaseCommand):
    help = "给 subject 为空的历史课外材料补录学科（art / music）"

    def add_arguments(self, parser):
        parser.add_argument("--subject", required=True, choices=["art", "music"], help="要补录的学科")
        parser.add_argument("--ids", default="", help="材料 ID，逗号分隔，如 1,2")
        parser.add_argument("--student-ids", default="", help="学生 ID，逗号分隔，补录其全部无学科材料")
        parser.add_argument("--all-empty", action="store_true", help="补录全部无学科材料")
        parser.add_argument("--dry-run", action="store_true", help="仅预览，不落库")

    @staticmethod
    def _parse_ids(raw):
        return [int(item) for item in str(raw or "").replace("，", ",").split(",") if item.strip().isdigit()]

    def handle(self, *args, **options):
        subject = options["subject"]
        ids = self._parse_ids(options["ids"])
        student_ids = self._parse_ids(options["student_ids"])
        all_empty = options["all_empty"]
        dry_run = options["dry_run"]

        if not ids and not student_ids and not all_empty:
            raise CommandError("请指定 --ids、--student-ids 或 --all-empty 之一")

        qs = ExtracurricularUpload.objects.filter(is_deleted=False, subject="")
        if ids:
            qs = qs.filter(id__in=ids)
        if student_ids:
            qs = qs.filter(student_id__in=student_ids)

        targets = list(qs.order_by("id"))
        if not targets:
            self.stdout.write(self.style.WARNING("没有需要补录学科的材料"))
            return

        for item in targets:
            self.stdout.write(
                f"  #{item.id} 学生 {item.student_id} 「{item.title}」 status={item.status}"
            )

        if dry_run:
            self.stdout.write(self.style.SUCCESS(f"[DRY] 将补录 {len(targets)} 条为 {subject}（未落库）"))
            return

        updated = qs.update(subject=subject, updated_at=timezone.now())
        self.stdout.write(self.style.SUCCESS(f"已补录 {updated} 条材料学科为 {subject}"))
