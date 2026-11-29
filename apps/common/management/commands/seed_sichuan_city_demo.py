"""seed_sichuan_city_demo：为除成都外的 20 个市州补完整演示数据链路。

用法示例：
    python manage.py seed_sichuan_city_demo --dry-run
    python manage.py seed_sichuan_city_demo --cities 自贡市
    python manage.py seed_sichuan_city_demo --cities 510300,绵阳市
    python manage.py seed_sichuan_city_demo --limit 2
    python manage.py seed_sichuan_city_demo
    python manage.py seed_sichuan_city_demo --reset --yes

只写数据（区县/学校/班级/师生/管理端账号/演示试卷/发布/答卷），
不改前端、不改模型（不需要迁移）、不影响成都市现有数据。
"""
import random
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.classroom.models import APPROVED, ClassRoom, ClassStudent, ClassTeacher
from apps.common.management.commands.seed_chengdu_data import (
    GRADE_NO, _class_display_name, _gen_adult_names, _gen_student_names,
)
from apps.common.seed_data.sichuan_city_demo import CITY_DISTRICTS, CITY_ORDER, SCHOOL_SPECS
from apps.exam.models import AnswerSheet, Paper, PaperPublish
from apps.org.management.commands.seed_sichuan_cities import SICHUAN_CITIES
from apps.org.models import Region, School
from apps.questionbank.models import Course
from apps.users.models import User

CITY_NAME = {code: name for code, name in SICHUAN_CITIES}
CITY_INDEX = {code: i + 1 for i, code in enumerate(CITY_ORDER)}

SUBJECTS = (("music", "音乐"), ("art", "美术"))


def _demo_score(rng):
    """按 30%/50%/20% 概率分布 85-98 / 70-84 / 60-69 分。"""
    r = rng.random()
    if r < 0.3:
        return rng.randint(85, 98)
    if r < 0.8:
        return rng.randint(70, 84)
    return rng.randint(60, 69)


class Command(BaseCommand):
    help = "为除成都外的 20 个市州补完整演示数据链路（区县/学校/班级/师生/账号/试卷/答卷）。"

    def add_arguments(self, parser):
        parser.add_argument("--cities", type=str, default=None, help="只处理指定市州（code 或名称，逗号分隔）")
        parser.add_argument("--limit", type=int, default=None, help="只处理前 N 个市州（联调用）")
        parser.add_argument("--students-per-class", type=int, default=30, help="每班人数，默认 30，范围 20-45")
        parser.add_argument("--participation-rate", type=float, default=None,
                            help="学生参与率（0.5-1.0）；不传时每班在 0.7-0.9 间确定性浮动（平均约 0.8）")
        parser.add_argument("--skip-exams", action="store_true", help="只生成组织/师生/账号，不生成试卷和答卷")
        parser.add_argument("--password", type=str, default="123456", help="统一初始密码，默认 123456")
        parser.add_argument("--dry-run", action="store_true", help="只统计并打印预估数量，不写库")
        parser.add_argument("--reset", action="store_true", help="删除本命令生成的演示数据后重建（必须同时传 --yes）")
        parser.add_argument("--yes", action="store_true", help="确认执行 --reset")

    # ---------------- 范围 / 统计 ----------------

    def _resolve_scope(self, cities_arg, limit):
        name_to_code = {name: code for code, name in SICHUAN_CITIES}
        code_set = set(CITY_ORDER)
        allowed = set(CITY_ORDER)
        if cities_arg:
            allowed = set()
            for token in (t.strip() for t in cities_arg.split(",") if t.strip()):
                if token in name_to_code:
                    allowed.add(name_to_code[token])
                elif token in code_set:
                    allowed.add(token)
                else:
                    raise CommandError(f"未知市州：{token}")
        scope = [c for c in CITY_ORDER if c in allowed]
        if limit:
            scope = scope[:limit]
        return scope

    def _school_codes(self, scope):
        codes = []
        for city_code in scope:
            for district_code, _ in CITY_DISTRICTS[city_code]:
                codes += [f"{district_code}001", f"{district_code}002"]
        return codes

    def _planned_student_nos(self, scope, spc):
        nos = set()
        for city_code in scope:
            ci = CITY_INDEX[city_code]
            for di, (district_code, _) in enumerate(CITY_DISTRICTS[city_code], start=1):
                for si in (1, 2):
                    for k in (1, 2):
                        for seat in range(1, spc + 1):
                            nos.add(f"9{ci:02d}{di}{si}{k:02d}{seat:02d}")
        return nos

    def _check_student_no_conflicts(self, planned_nos, school_codes):
        """一次性查出所有以 9 开头的学号，与本命令计划学号求交集（属于本命令学校的除外）。"""
        existing = dict(
            User.objects.filter(student_no__startswith="9").values_list("student_no", "school__code")
        )
        demo_codes = set(school_codes)
        conflicts = sorted(no for no, code in existing.items() if no in planned_nos and code not in demo_codes)
        if conflicts:
            raise CommandError(
                f"学号冲突 {len(conflicts)} 个（已存在以 9 开头且非本命令生成的学号），请检查后重试"
            )

    def _estimate(self, scope, spc, rate_arg, skip_exams):
        districts = len(scope) * 2
        schools = districts * 2
        classes = schools * 2
        students = classes * spc
        teachers = schools * 6
        avg_rate = rate_arg if rate_arg is not None else 0.8
        sheets = int(round(students * avg_rate * 2)) if not skip_exams else 0
        papers = schools * 4 if not skip_exams else 0
        return {
            "districts": districts, "schools": schools, "classes": classes,
            "students": students, "teachers": teachers,
            "school_admins": schools, "district_admins": districts * 2,
            "city_accounts": len(scope) * 2, "papers": papers, "publishes": papers,
            "sheets": sheets,
        }

    # ---------------- 组织 / 课程 ----------------

    def _ensure_org(self):
        province, _ = Region.objects.update_or_create(
            code="510000",
            defaults={"name": "四川省", "level": Region.LEVEL_PROVINCE, "parent": None,
                      "is_deleted": False, "deleted_at": None},
        )
        for code, name in SICHUAN_CITIES:
            Region.objects.update_or_create(
                code=code,
                defaults={"name": name, "level": Region.LEVEL_CITY, "parent": province,
                          "is_deleted": False, "deleted_at": None},
            )
        music_course, _ = Course.objects.get_or_create(name="音乐", defaults={"code": "music"})
        art_course, _ = Course.objects.get_or_create(name="美术", defaults={"code": "art"})
        return {"music": music_course, "art": art_course}

    def _ensure_district(self, city, code, name):
        district, _ = Region.objects.update_or_create(
            code=code,
            defaults={"name": name, "level": Region.LEVEL_DISTRICT, "parent": city,
                      "is_deleted": False, "deleted_at": None},
        )
        return district

    def _ensure_school_admin(self, school, district, password_hash):
        rng = random.Random(f"{school.code}-admin")
        real_name = _gen_adult_names(rng, 1)[0]
        return User.objects.update_or_create(
            username=f"sch_{school.code}",
            defaults={
                "role": User.ROLE_SCHOOL, "school": school, "region": district,
                "real_name": real_name, "password": password_hash, "is_active": True,
                "is_staff": False, "is_superuser": False, "student_no": "", "staff_no": "",
            },
        )[0]

    # ---------------- 单所学校 ----------------

    def _ensure_paper_publish(self, school, school_admin, grade, subject_code, subject_name, now):
        title = f"【演示】{school.name}{grade}2026年秋季艺术素质测评（{subject_name}）"[:128]
        paper, _ = Paper.objects.update_or_create(
            title=title,
            defaults={
                "ptype": Paper.TYPE_FORMAL, "subject": subject_code,
                "level": Paper.LEVEL_SCHOOL, "grade": grade,
                "duration": 45, "total_score": Decimal("100"),
                "status": Paper.STATUS_PUBLISHED, "creator": school_admin,
            },
        )
        publish = PaperPublish.objects.filter(paper=paper, target_school=school).first()
        if publish is None:
            publish = PaperPublish.objects.create(
                paper=paper, scope_type=PaperPublish.SCOPE_SCHOOL, grade=grade,
                target_school=school, status=PaperPublish.STATUS_PUBLISHED,
                start_at=now - timedelta(days=45), end_at=now - timedelta(days=15),
            )
        return paper, publish

    def _gen_exams(self, school, school_admin, class_entries, now, rate_arg):
        """为一所学校的每个班级（年级）生成音乐/美术两科试卷、发布与已提交答卷。"""
        sheets_count = 0
        for ce in class_entries:
            klass_id = ce["klass_id"]
            student_ids = list(
                ClassStudent.objects.filter(klass_id=klass_id, status=APPROVED, is_deleted=False)
                .order_by("student__username")
                .values_list("student_id", flat=True)
            )
            if not student_ids:
                continue
            rng_rate = random.Random(ce["code"])
            rate = rate_arg if rate_arg is not None else rng_rate.uniform(0.7, 0.9)
            n = max(1, min(len(student_ids), int(round(len(student_ids) * rate))))
            participant_ids = student_ids[:n]
            for subject_code, subject_name in SUBJECTS:
                paper, publish = self._ensure_paper_publish(
                    school, school_admin, ce["grade"], subject_code, subject_name, now,
                )
                rng_score = random.Random(f"{ce['code']}-{subject_code}-score")
                sheets = [
                    AnswerSheet(
                        paper=paper, student_id=sid, publish=publish,
                        started_at=now - timedelta(days=30),
                        submitted_at=now - timedelta(days=29),
                        is_submitted=True, total_score=Decimal(_demo_score(rng_score)),
                    )
                    for sid in participant_ids
                ]
                AnswerSheet.objects.bulk_create(sheets, batch_size=500, ignore_conflicts=True)
                sheets_count += len(sheets)
        return sheets_count

    def _process_school(self, city_code, ci, district_code, district_name, di, school_index,
                        school_spec, district, music_course, art_course, password_hash, spc, now):
        """处理一所学校：建校、建教师、建班级、建学生，返回统计（或 None 跳过）。"""
        school_code = f"{district_code}{school_index:03d}"
        school_name = f"{CITY_NAME[city_code]}{district_name}{school_spec['suffix']}"
        school, _ = School.objects.update_or_create(
            code=school_code,
            defaults={
                "name": school_name, "region": district, "address": "", "contact": "",
                "phone": "", "is_directly_affiliated": False,
            },
        )
        school_admin = self._ensure_school_admin(school, district, password_hash)

        grades = school_spec["grades"]
        class_entries = [
            {
                "grade": grade, "code": f"{school_code}-{GRADE_NO[grade]:02d}01",
                "name": _class_display_name(grade, 1),
            }
            for grade in grades
        ]

        reused = ClassRoom.objects.filter(school=school, is_deleted=False).exists()
        if not reused:
            rng_teacher = random.Random(f"{school_code}-teacher")
            teacher_names = _gen_adult_names(rng_teacher, 6)
            music_names = teacher_names[0:2]
            art_names = teacher_names[2:4]
            head_names = teacher_names[4:6]

            def build_teacher(real_name, teacher_type, teacher_subject, seq):
                staff_no = f"8{ci:02d}{di}{school_index}{seq:03d}"
                return User(
                    username=staff_no, role=User.ROLE_TEACHER, real_name=real_name,
                    staff_no=staff_no, student_no="", school=school, region=district,
                    teacher_type=teacher_type, teacher_subject=teacher_subject,
                    password=password_hash, is_active=True, is_staff=False, is_superuser=False,
                    date_joined=now,
                )

            music_users = [build_teacher(n, User.TEACHER_TYPE_SUBJECT, "music", s) for s, n in enumerate(music_names, start=1)]
            art_users = [build_teacher(n, User.TEACHER_TYPE_SUBJECT, "art", s) for s, n in enumerate(art_names, start=3)]
            head_users = [
                build_teacher(n, User.TEACHER_TYPE_HEAD, "music" if i % 2 == 0 else "art", s)
                for i, (s, n) in enumerate(zip((5, 6), head_names))
            ]
            teacher_objs = music_users + art_users + head_users
            User.objects.bulk_create(teacher_objs, batch_size=500)
            staff_nos = [u.username for u in teacher_objs]
            teacher_id_map = {u.username: u.id for u in User.objects.filter(username__in=staff_nos)}

            class_objs = [
                ClassRoom(
                    name=ce["name"], code=ce["code"], grade=ce["grade"], school=school,
                    head_teacher_id=teacher_id_map[head_users[i].username],
                )
                for i, ce in enumerate(class_entries)
            ]
            ClassRoom.objects.bulk_create(class_objs, batch_size=500)
            klass_id_map = {
                c.code: c.id for c in ClassRoom.objects.filter(
                    code__in=[ce["code"] for ce in class_entries]
                )
            }
            for ce in class_entries:
                ce["klass_id"] = klass_id_map[ce["code"]]

            ct_objs = []
            for i, ce in enumerate(class_entries):
                ct_objs.append(ClassTeacher(
                    klass_id=ce["klass_id"], teacher_id=teacher_id_map[music_users[i % 2].username],
                    course=music_course, status=APPROVED,
                ))
                ct_objs.append(ClassTeacher(
                    klass_id=ce["klass_id"], teacher_id=teacher_id_map[art_users[i % 2].username],
                    course=art_course, status=APPROVED,
                ))
            ClassTeacher.objects.bulk_create(ct_objs, batch_size=500, ignore_conflicts=True)

            student_count = 0
            for k, ce in enumerate(class_entries, start=1):
                rng = random.Random(f"{ce['code']}-students")
                names = _gen_student_names(rng, spc)
                stu_objs = [
                    User(
                        username=f"9{ci:02d}{di}{school_index}{k:02d}{seat:02d}",
                        role=User.ROLE_STUDENT, real_name=names[seat - 1],
                        student_no=f"9{ci:02d}{di}{school_index}{k:02d}{seat:02d}",
                        staff_no="", school=school, region=district,
                        password=password_hash, is_active=True, is_staff=False, is_superuser=False,
                        date_joined=now,
                    )
                    for seat in range(1, spc + 1)
                ]
                User.objects.bulk_create(stu_objs, batch_size=500)
                stu_nos = [o.username for o in stu_objs]
                stu_id_map = {u.username: u.id for u in User.objects.filter(username__in=stu_nos)}
                ClassStudent.objects.bulk_create(
                    [ClassStudent(klass_id=ce["klass_id"], student_id=stu_id_map[n], status=APPROVED)
                     for n in stu_nos],
                    batch_size=500,
                    ignore_conflicts=True,
                )
                student_count += spc
        else:
            for ce in class_entries:
                klass = ClassRoom.objects.filter(code=ce["code"]).first()
                ce["klass_id"] = klass.id if klass else None

        return {
            "school": school, "school_admin": school_admin, "class_entries": class_entries,
            "reused": reused, "class_count": len(class_entries),
            "student_count": 0 if reused else len(class_entries) * spc,
            "teacher_count": 0 if reused else 6,
        }

    # ---------------- 管理端账号（市州/区县） ----------------

    def _ensure_city_district_accounts(self, scope, password_hash):
        for city_code in scope:
            city = Region.objects.get(code=city_code)
            rng_city = random.Random(f"edu-{city_code}-city-admin")
            names = _gen_adult_names(rng_city, 2)
            for i in range(2):
                User.objects.update_or_create(
                    username=f"edu_{city_code}_{i + 1:02d}",
                    defaults={
                        "role": User.ROLE_CITY, "region": city, "school": None,
                        "real_name": names[i], "password": password_hash, "is_active": True,
                        "is_staff": False, "is_superuser": False, "student_no": "", "staff_no": "",
                    },
                )
            for district_code, district_name in CITY_DISTRICTS[city_code]:
                district = Region.objects.get(code=district_code)
                rng_district = random.Random(f"edu-{district_code}-admin")
                dnames = _gen_adult_names(rng_district, 2)
                for i in range(2):
                    User.objects.update_or_create(
                        username=f"edu_{district_code}_{i + 1:02d}",
                        defaults={
                            "role": User.ROLE_DISTRICT, "region": district, "school": None,
                            "real_name": dnames[i], "password": password_hash, "is_active": True,
                            "is_staff": False, "is_superuser": False, "student_no": "", "staff_no": "",
                        },
                    )

    # ---------------- reset ----------------

    def _reset_scope_ids(self, scope):
        district_codes = [code for city in scope for code, _ in CITY_DISTRICTS[city]]
        district_ids = list(
            Region.objects.filter(code__in=district_codes, level=Region.LEVEL_DISTRICT)
            .values_list("id", flat=True)
        )
        school_codes = [c for dc in district_codes for c in (f"{dc}001", f"{dc}002")]
        school_ids = list(School.objects.filter(code__in=school_codes).values_list("id", flat=True))
        return district_codes, district_ids, school_codes, school_ids

    def _print_reset_preview(self, scope):
        district_codes, district_ids, school_codes, school_ids = self._reset_scope_ids(scope)
        school_count = len(school_ids)
        class_count = ClassRoom.objects.filter(school_id__in=school_ids).count()
        user_count = User.objects.filter(school_id__in=school_ids).count()
        paper_count = Paper.objects.filter(
            title__startswith="【演示】", creator__school_id__in=school_ids
        ).count()
        district_admin_count = User.objects.filter(
            username__in=[f"edu_{c}_01" for c in district_codes] + [f"edu_{c}_02" for c in district_codes]
        ).count()
        self.stdout.write(self.style.WARNING(
            f"即将删除：学校 {school_count} 所、班级 {class_count} 个、"
            f"师生/学校管理员账号 {user_count} 个、区县管理员 {district_admin_count} 个、"
            f"演示试卷 {paper_count} 份（及其发布/答卷）"
        ))

    def _do_reset(self, scope):
        district_codes, district_ids, school_codes, school_ids = self._reset_scope_ids(scope)
        # 试卷（级联删除发布记录 / 答卷）
        Paper.objects.filter(title__startswith="【演示】", creator__school_id__in=school_ids).delete()
        # 师生 + 学校管理员（学校级联关系随之清理）
        User.objects.filter(school_id__in=school_ids).delete()
        # 区县管理员（市州账号不删，可能由 seed_sichuan_cities 早已创建）
        User.objects.filter(
            username__in=[f"edu_{c}_01" for c in district_codes] + [f"edu_{c}_02" for c in district_codes]
        ).delete()
        # 学校（级联删除班级 / ClassStudent / ClassTeacher）
        School.objects.filter(id__in=school_ids).delete()
        # 区县
        Region.objects.filter(id__in=district_ids).delete()

    # ---------------- 主流程 ----------------

    def handle(self, *args, **options):
        cities_arg = options["cities"]
        limit = options["limit"]
        spc = options["students_per_class"]
        rate_arg = options["participation_rate"]
        skip_exams = options["skip_exams"]
        password = options["password"]
        dry_run = options["dry_run"]
        reset = options["reset"]
        yes = options["yes"]

        if not (20 <= spc <= 45):
            raise CommandError("--students-per-class 取值范围为 20-45")
        if rate_arg is not None and not (0.5 <= rate_arg <= 1.0):
            raise CommandError("--participation-rate 取值范围为 0.5-1.0")

        scope = self._resolve_scope(cities_arg, limit)
        if not scope:
            raise CommandError("没有匹配的市州")

        est = self._estimate(scope, spc, rate_arg, skip_exams)

        if dry_run:
            self.stdout.write(self.style.SUCCESS("== dry-run（不写库） =="))
            self.stdout.write(f"  市州：{len(scope)} 个")
            self.stdout.write(f"  区县：{est['districts']} 个")
            self.stdout.write(f"  学校：{est['schools']} 所")
            self.stdout.write(f"  班级：{est['classes']} 个（每校 2 年级各 1 班）")
            self.stdout.write(f"  学生：{est['students']} 人（每班 {spc} 人）")
            self.stdout.write(f"  教师：{est['teachers']} 人（每校 4 名音乐/美术 + 2 名班主任）")
            self.stdout.write(f"  学校账号：{est['school_admins']} 个")
            self.stdout.write(f"  区县账号：{est['district_admins']} 个")
            self.stdout.write(f"  市州账号：{est['city_accounts']} 个")
            if skip_exams:
                self.stdout.write("  试卷/发布/答卷：跳过（--skip-exams）")
            else:
                self.stdout.write(f"  演示试卷：{est['papers']} 份（80 校 × 2 年级 × 2 学科）")
                self.stdout.write(f"  发布记录：{est['publishes']} 条")
                self.stdout.write(f"  已提交答卷：约 {est['sheets']} 份")
            return

        password_hash = make_password(password)
        now = timezone.now()

        if reset:
            if not yes:
                self._print_reset_preview(scope)
                raise CommandError("--reset 必须同时传 --yes 确认（上面列出了将被删除的数量）")
            self.stdout.write(self.style.WARNING("开始清理本命令此前生成的数据……"))
            self._do_reset(scope)

        courses = self._ensure_org()
        music_course, art_course = courses["music"], courses["art"]

        self._check_student_no_conflicts(self._planned_student_nos(scope, spc), self._school_codes(scope))

        stats = {"schools": 0, "reused": 0, "classes": 0, "students": 0, "teachers": 0, "sheets": 0}
        total_schools = est["schools"]
        processed = 0
        for city_code in scope:
            ci = CITY_INDEX[city_code]
            city = Region.objects.get(code=city_code)
            for di, (district_code, district_name) in enumerate(CITY_DISTRICTS[city_code], start=1):
                district = self._ensure_district(city, district_code, district_name)
                for school_index, school_spec in enumerate(SCHOOL_SPECS, start=1):
                    with transaction.atomic():
                        result = self._process_school(
                            city_code, ci, district_code, district_name, di, school_index,
                            school_spec, district, music_course, art_course,
                            password_hash, spc, now,
                        )
                    stats["schools"] += 1
                    if result["reused"]:
                        stats["reused"] += 1
                    else:
                        stats["classes"] += result["class_count"]
                        stats["students"] += result["student_count"]
                        stats["teachers"] += result["teacher_count"]
                    if not skip_exams:
                        stats["sheets"] += self._gen_exams(
                            result["school"], result["school_admin"],
                            result["class_entries"], now, rate_arg,
                        )
                    processed += 1
                    if processed % 5 == 0:
                        self.stdout.write(f"  已处理 {processed}/{total_schools} 所学校……")

        self._ensure_city_district_accounts(scope, password_hash)

        self.stdout.write(self.style.SUCCESS("== 完成 =="))
        self.stdout.write(f"  市州：{len(scope)} 个")
        self.stdout.write(f"  学校：{stats['schools']} 所（复用 {stats['reused']}）")
        self.stdout.write(f"  班级：{stats['classes']} 个")
        self.stdout.write(f"  学生：{stats['students']} 人")
        self.stdout.write(f"  教师：{stats['teachers']} 人")
        self.stdout.write(f"  已提交答卷：{stats['sheets']} 份")
        self.stdout.write(f"  全部账号密码：{password}")

        # 示例账号（取范围内第一个市州的第一个区县的第一所学校）
        first_city = scope[0]
        first_district_code, first_district_name = CITY_DISTRICTS[first_city][0]
        first_school_code = f"{first_district_code}001"
        self.stdout.write("== 示例账号 ==")
        self.stdout.write(f"  市州：edu_{first_city}_01 / {password}（{CITY_NAME[first_city]}）")
        self.stdout.write(f"  区县：edu_{first_district_code}_01 / {password}（{first_district_name}）")
        self.stdout.write(f"  学校：sch_{first_school_code} / {password}（{CITY_NAME[first_city]}{first_district_name}实验小学）")
