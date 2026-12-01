"""seed_question_resources：把现有演示资源关联到题库试题（幂等、可重复执行）。

资源文件来自前端 public/resources：
- 3 个音频 → 音乐题目
- 3 张图片 → 美术题目

用法：
    python manage.py seed_question_resources --dry-run
    python manage.py seed_question_resources
    python manage.py seed_question_resources --source-dir /www/wwwroot/art-front/resources
    python manage.py seed_question_resources --reset --yes
"""
import shutil
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from apps.questionbank.models import Question, QuestionResource

# (文件名, 资源类型, 学科)
RESOURCES = [
    ("音乐欣赏.mp3", QuestionResource.RESOURCE_AUDIO, "music"),
    ("乐器介绍.mp3", QuestionResource.RESOURCE_AUDIO, "music"),
    ("节拍训练.mp3", QuestionResource.RESOURCE_AUDIO, "music"),
    ("梵高-圣雷米风景.jpg", QuestionResource.RESOURCE_IMAGE, "art"),
    ("花鸟图-明代.jpg", QuestionResource.RESOURCE_IMAGE, "art"),
    ("水月观音图.jpg", QuestionResource.RESOURCE_IMAGE, "art"),
]


class Command(BaseCommand):
    help = "为演示环境生成试题资源：把前端 resources 下的音频/图片关联到音乐/美术题目。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-dir",
            type=str,
            default=None,
            help="资源文件目录，默认自动查找前端 public/resources 或服务器 /www/wwwroot/art-front/resources",
        )
        parser.add_argument("--dry-run", action="store_true", help="只打印将要执行的操作，不写库")
        parser.add_argument("--reset", action="store_true", help="删除本命令生成的资源记录（必须同时 --yes）")
        parser.add_argument("--yes", action="store_true", help="确认执行 --reset")

    def _source_dir(self, explicit):
        base = Path(settings.BASE_DIR)
        candidates = []
        if explicit:
            candidates.append(Path(explicit))
        candidates.extend([
            base.parent / "ART-front" / "frontend" / "public" / "resources",
            Path("/www/wwwroot/art-front/resources"),
            base / "resources",
        ])
        for path in candidates:
            if path.is_dir():
                return path
        raise CommandError(
            "未找到资源目录，请用 --source-dir 指定。已尝试："
            + "、".join(str(p) for p in candidates)
        )

    def _questions(self, subject):
        """按学科取题目：兼容课程 code=music/art 与中文课程名。"""
        qs = Question.objects.filter(is_deleted=False, chapter__isnull=False)
        if subject == "music":
            qs = qs.filter(
                Q(chapter__course__code__startswith="music")
                | Q(chapter__course__name__contains="音乐")
            )
        else:
            qs = qs.filter(
                Q(chapter__course__code__startswith="art")
                | Q(chapter__course__name__contains="美术")
            )
        return list(qs.order_by("id")[:50])

    def _existing(self, filename):
        return QuestionResource.objects.filter(
            is_deleted=False, file__endswith=filename
        ).first()

    def _demo_qs(self):
        cond = Q()
        for filename, _rtype, _subject in RESOURCES:
            cond |= Q(file__endswith=filename)
        return QuestionResource.objects.filter(cond)

    def handle(self, *args, **options):
        source = self._source_dir(options["source_dir"])
        dry_run = options["dry_run"]
        reset = options["reset"]

        if reset:
            qs = self._demo_qs()
            count = qs.count()
            self.stdout.write(self.style.WARNING(f"即将删除演示资源记录：{count} 条"))
            if not options["yes"]:
                raise CommandError("--reset 必须同时传 --yes 确认")
            if not dry_run:
                qs.update(is_deleted=True, deleted_at=timezone.now())
                self.stdout.write(self.style.SUCCESS("演示资源记录已逻辑删除，继续生成……"))

        self.stdout.write(self.style.SUCCESS(f"资源目录：{source}" + ("（--dry-run，未写库）" if dry_run else "")))

        created = skipped = missing = 0
        for index, (filename, rtype, subject) in enumerate(RESOURCES):
            src = source / filename
            if not src.exists():
                missing += 1
                self.stdout.write(self.style.WARNING(f"  跳过（文件不存在）：{filename}"))
                continue

            if self._existing(filename):
                skipped += 1
                self.stdout.write(f"  已存在：{filename}")
                continue

            questions = self._questions(subject)
            if not questions:
                missing += 1
                self.stdout.write(self.style.WARNING(f"  跳过（没有{subject}题目）：{filename}"))
                continue
            question = questions[index % len(questions)]

            rel_path = f"question/{datetime.now():%Y/%m}/{filename}"
            dest = Path(settings.MEDIA_ROOT) / rel_path

            if dry_run:
                self.stdout.write(
                    f"  [dry-run] {filename} → {question.id}（{question.stem[:20]}）"
                )
                created += 1
                continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copyfile(src, dest)
            QuestionResource.objects.create(
                question=question,
                rtype=rtype,
                file=rel_path,
                option_key="",
            )
            created += 1
            self.stdout.write(f"  已创建：{filename} → 题目 #{question.id}")

        self.stdout.write(self.style.SUCCESS(
            f"完成：新增 {created} 条，已存在 {skipped} 条，跳过 {missing} 条"
        ))
