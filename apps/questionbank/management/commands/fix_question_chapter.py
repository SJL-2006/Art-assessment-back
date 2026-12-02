"""修复题库中 chapter 为 null 的试题：按 Question.course + Question.grade 前缀匹配顶层 Chapter。

用法：
    python manage.py fix_question_chapter --dry-run   # 仅列出匹配计划，不改数据
    python manage.py fix_question_chapter --apply     # 实际执行 UPDATE
"""
from django.core.management.base import BaseCommand, CommandError

from apps.questionbank.models import Chapter, Question


def _match_top_chapter(course_id, grade):
    """按课程 + 年级前缀找顶层 Chapter（parent=None），返回第一条。"""
    if not grade:
        return None
    return (
        Chapter.objects.filter(
            course_id=course_id, parent__isnull=True, is_deleted=False,
            name__startswith=grade.strip(),
        )
        .order_by("sort", "id")
        .first()
    )


class Command(BaseCommand):
    help = "按 Question.grade 前缀给 chapter=null 的试题补挂顶层 Chapter"

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument(
            "--dry-run", action="store_true",
            help="仅列出匹配计划，不修改数据",
        )
        group.add_argument(
            "--apply", action="store_true",
            help="实际执行 UPDATE",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        apply = options["apply"]

        questions = (
            Question.objects.filter(chapter__isnull=True, is_deleted=False)
            .select_related("course")
            .order_by("course_id", "grade", "id")
        )
        total = questions.count()
        if total == 0:
            self.stdout.write(self.style.SUCCESS("没有 chapter=null 的题目，无需修复"))
            return

        self.stdout.write(f"共 {total} 道题 chapter=null")

        # 按 (course_id, grade) 分组匹配
        groups = {}
        for q in questions:
            key = (q.course_id, (q.grade or "").strip())
            groups.setdefault(key, []).append(q)

        matched = 0
        skipped_grade_empty = 0
        skipped_no_chapter = 0
        updates = []

        self.stdout.write("\n=== 匹配计划 ===")
        for (course_id, grade), qs in sorted(groups.items()):
            if not grade:
                skipped_grade_empty += len(qs)
                self.stdout.write(f"  [跳过] course={course_id} grade=<空>   {len(qs)} 道")
                continue

            ch = _match_top_chapter(course_id, grade)
            if ch is None:
                skipped_no_chapter += len(qs)
                self.stdout.write(
                    f"  [跳过] course={course_id} grade={grade!r}   {len(qs)} 道 "
                    f"（该课程下没有顶层 Chapter 以 {grade!r} 开头）"
                )
                continue

            matched += len(qs)
            updates.append((ch.id, [q.id for q in qs]))
            self.stdout.write(
                f"  [匹配] course={course_id} grade={grade!r} → Chapter(id={ch.id} name={ch.name!r})   {len(qs)} 道"
            )

        self.stdout.write(
            f"\n汇总：将匹配更新 {matched} 道，跳过 {skipped_grade_empty}（grade 为空）"
            f" + {skipped_no_chapter}（无匹配章节）"
        )

        if dry_run:
            self.stdout.write(self.style.WARNING("\n--dry-run 模式：未做任何修改"))
            return

        # 执行
        for chapter_id, qids in updates:
            affected = Question.objects.filter(id__in=qids).update(chapter_id=chapter_id)
            self.stdout.write(
                self.style.SUCCESS(f"  → 已更新 {affected} 道题 → chapter_id={chapter_id}")
            )

        self.stdout.write(self.style.SUCCESS(f"\n完成：共更新 {matched} 道"))
