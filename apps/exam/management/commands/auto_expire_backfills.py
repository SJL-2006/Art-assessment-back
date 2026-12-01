"""定时自动过期超 7 天未完成补录答题的 backfill 记录。

用法：python manage.py auto_expire_backfills
建议每天凌晨执行一次（Linux cron / Windows 任务计划）。
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.exam.models import BackfillRequest


class Command(BaseCommand):
    help = "自动过期超期未完成的补录答题（awaiting_exam 超 7 天 → expired）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=7,
            help="过期天数，默认 7 天",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="仅预览不落库",
        )

    def handle(self, *args, **options):
        days = options["days"]
        dry_run = options["dry_run"]
        cutoff = timezone.now() - timezone.timedelta(days=days)

        candidates = BackfillRequest.objects.filter(
            status=BackfillRequest.STATUS_AWAITING_EXAM,
            expires_at__lt=timezone.now(),
            is_deleted=False,
        ).order_by("expires_at")

        # 如果 expires_at 没设置的老记录（理论上不会有），用 created_at 兜底
        fallback = BackfillRequest.objects.filter(
            status=BackfillRequest.STATUS_AWAITING_EXAM,
            expires_at__isnull=True,
            created_at__lt=cutoff,
            is_deleted=False,
        ).order_by("created_at")

        ids = list(candidates.values_list("id", flat=True)) + list(fallback.values_list("id", flat=True))
        ids = list(dict.fromkeys(ids))  # 去重保序

        if not ids:
            self.stdout.write(self.style.SUCCESS("没有需要过期的补录记录"))
            return

        self.stdout.write(f"发现 {len(ids)} 条超期记录")
        if dry_run:
            for rid in ids:
                self.stdout.write(f"  [DRY]  backfill #{rid} → expired")
            self.stdout.write(self.style.SUCCESS(f"[DRY] 将过期 {len(ids)} 条（未落库）"))
            return

        # 批量 + 逐个事件记录
        expired_count = 0
        from apps.exam.backfill_views import _add_event

        with transaction.atomic():
            records = list(BackfillRequest.objects.filter(pk__in=ids).select_for_update())
            for rec in records:
                rec.status = BackfillRequest.STATUS_EXPIRED
                rec.save(update_fields=["status", "updated_at"])
                _add_event(rec, "补录答题自动过期", None, note=f"超期 {days} 天未完成")
                expired_count += 1

        self.stdout.write(self.style.SUCCESS(f"已过期 {expired_count} 条补录记录"))
