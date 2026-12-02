"""班级视图。

接口矩阵（对照文档 #17-#27）：
    基础 CRUD：教师/学校
    join/quit/change：学生
    approve_student / approve_teacher：教师
    import_students：教师/学校
"""
import secrets
import string
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, Exists, OuterRef, Q, Value, When
from django.db.models.fields import BooleanField
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action

from apps.classroom.models import (
    PENDING, APPROVED, REJECTED,
    ClassCourse, ClassRoom, ClassStudent, ClassTeacher,
)
from apps.classroom.serializers import (
    ApproveResultSerializer,
    ChangeClassSerializer,
    ClassCourseSerializer,
    ClassRoomSerializer,
    ClassStudentSerializer,
    ClassTeacherSerializer,
    ImportStudentsSerializer,
    JoinClassSerializer,
    PublishCourseSerializer,
)
from apps.common.exceptions import ApiException
from apps.common.permissions import has_role
from apps.common.response import ApiResponse
from apps.common.scopes import filter_by_scope
from apps.common.views import BaseViewSet
from apps.users.models import User

# 班级编号字符集：去掉 0/O、1/I 等易混淆字符
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_class_code(length: int = 6) -> str:
    """生成未被占用的随机班级编号（如 C7Q4XM）。"""
    while True:
        code = "C" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))
        if not ClassRoom.objects.filter(code=code, is_deleted=False).exists():
            return code


def _assert_single_subject(teacher, course):
    """一个教师只能任教一个学科（music/art），防止同一教师同时拥有两类 ClassTeacher 记录。"""
    code = (course.code or "").strip()
    if code not in ("music", "art"):
        return

    if teacher.teacher_subject and teacher.teacher_subject != code:
        raise ApiException(
            f"该教师任教学科为{teacher.get_teacher_subject_display()}，不能同时任教其他学科",
            code=400, status=400,
        )

    exists = ClassTeacher.objects.filter(
        teacher=teacher, is_deleted=False, status=APPROVED,
    ).exclude(course__code=code).exists()
    if exists:
        raise ApiException(
            "该教师已任教另一学科，不能同时任教音乐和美术",
            code=400, status=400,
        )


class ClassRoomViewSet(BaseViewSet):
    """班级 CRUD + 业务操作。

    #17 GET  列表 → 教师/学校（学生通过 join 等 action 间接访问）
    #18 POST 创建 → 教师/学校
    #19 GET  详情 → 学生/教师/学校
    #20 PUT  修改 → 教师/学校
    #21 DELETE 解散 → 教师/学校
    #22 POST {id}/join/ → 学生申请加入
    #23 POST {id}/quit/ → 学生退出班级
    #24 POST {id}/change/ → 学生申请换班
    #25 POST {id}/students/{sid}/approve/ → 教师审核学生申请
    #26 POST {id}/teachers/{tid}/approve/ → 班主任审核科任教师
    #27 POST {id}/students/import/ → 教师/学校批量导入学生
    """

    queryset = ClassRoom.objects.all()
    serializer_class = ClassRoomSerializer
    search_fields = ["name", "code"]
    ordering_fields = ["id"]

    # -------------------- 权限 --------------------

    def get_permissions(self):
        # 详情查看：学生也能看
        if self.action == "retrieve":
            return [permissions.IsAuthenticated()]
        # 学生/教师通用只读 action（查我的班级、搜索班级）
        if self.action in ("my_class", "search", "my_courses"):
            return [permissions.IsAuthenticated()]
        # 班级课程：GET 允许班级成员（在 action 内校验），POST/DELETE 仅教师
        if self.action == "courses":
            if self.request.method == "POST":
                return [has_role(User.ROLE_TEACHER)()]
            return [permissions.IsAuthenticated()]
        if self.action == "unpublish_course":
            return [has_role(User.ROLE_TEACHER)()]
        # 学生专属 action
        if self.action in ("join", "quit", "change"):
            return [has_role(User.ROLE_STUDENT)()]
        # 教师专属 action
        if self.action in ("approve_student", "approve_teacher", "join_teacher"):
            return [has_role(User.ROLE_TEACHER)()]
        # 把学生移出班级：班主任或学校管理员（在 action 内按对象校验）
        if self.action == "remove_student":
            return [has_role(User.ROLE_TEACHER, User.ROLE_SCHOOL)()]
        # 教师/学校都可
        if self.action in ("list", "create", "update", "partial_update", "destroy", "import_students"):
            return [has_role(User.ROLE_TEACHER, User.ROLE_SCHOOL)()]
        # 发布/取消/查某班课程：看对象级权限在 action 内再校验
        if self.action in ("courses", "unpublish_course"):
            return [permissions.IsAuthenticated()]
        # 我的班级课程
        if self.action == "my_courses":
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated()]

    # -------------------- 数据隔离 --------------------

    def get_queryset(self):
        qs = super().get_queryset()
        school = self.request.query_params.get("school")
        if school:
            qs = qs.filter(school_id=school)
        # 教师：只看自己所在班级（班主任 + 科任教师）
        if self.request.user.role == User.ROLE_TEACHER:
            qs = qs.filter(
                Q(head_teacher=self.request.user)
                | Q(teachers__teacher=self.request.user, teachers__status=APPROVED)
            ).distinct()
            # 给每个班级打标：当前用户是 head / 已通过的 subject
            subject_exists = ClassTeacher.objects.filter(
                klass=OuterRef("pk"),
                teacher=self.request.user,
                status=APPROVED,
                is_deleted=False,
            )
            qs = qs.annotate(
                is_my_head=Case(
                    When(head_teacher=self.request.user, then=Value(True)),
                    default=Value(False),
                    output_field=BooleanField(),
                ),
                is_my_subject=Exists(subject_exists),
            )
        # 学校：用 filter_by_scope 收敛到本校
        elif self.request.user.role == User.ROLE_SCHOOL:
            qs = filter_by_scope(qs, self.request.user, school_field="school", region_field=None)
        # 学生：仅能查看本校班级（加入前检索 / 查看详情）
        elif self.request.user.role == User.ROLE_STUDENT:
            qs = qs.filter(school_id=self.request.user.school_id)
        # 列表/详情统一注解已通过审核的学生数
        qs = qs.annotate(student_count=Count(
            "students",
            filter=Q(students__is_deleted=False, students__status=APPROVED),
            distinct=True,
        ))
        return qs

    def perform_create(self, serializer):
        """教师创建班级时自动把自己设为班主任；班级编号为空则随机生成。"""
        data = serializer.validated_data
        user = self.request.user
        extra = {}
        if not (data.get("code") or "").strip():
            extra["code"] = generate_class_code()
        if user.role == User.ROLE_TEACHER and not data.get("head_teacher"):
            extra["head_teacher"] = user
        serializer.save(**extra)

    # -------------------- 工具：绕过过滤取班级 --------------------

    def _get_raw_class(self, pk):
        try:
            klass = ClassRoom.objects.filter(is_deleted=False, pk=pk).first()
        except (ValueError, TypeError):
            klass = None
        if not klass:
            raise ApiException("班级不存在", code=404, status=404)
        return klass

    @staticmethod
    def _is_class_teacher(klass, user) -> bool:
        """是否为该班级的班主任或已审核通过的科任教师。"""
        if klass.head_teacher_id == user.id:
            return True
        return ClassTeacher.objects.filter(
            klass=klass, teacher=user, status=APPROVED, is_deleted=False,
        ).exists()

    @staticmethod
    def _is_class_student(klass, user) -> bool:
        """是否为该班级已审核通过的学生。"""
        return ClassStudent.objects.filter(
            klass=klass, student=user, status=APPROVED, is_deleted=False,
        ).exists()

    def _ensure_membership(self, klass, student):
        """取或恢复班级-学生关系：已软删除/曾被拒绝的行重置为待审核，避免命中 unique_together。"""
        cs = ClassStudent.objects.filter(klass=klass, student=student).first()
        if cs is None:
            return ClassStudent.objects.create(klass=klass, student=student, status=PENDING)
        if cs.is_deleted:
            cs.is_deleted = False
            cs.deleted_at = None
            cs.status = PENDING
            cs.save(update_fields=["is_deleted", "deleted_at", "status", "updated_at"])
        elif cs.status != PENDING:
            cs.status = PENDING
            cs.save(update_fields=["status", "updated_at"])
        return cs

    # -------------------- 学生查询自己的班级 --------------------

    @action(detail=False, methods=["get"], url_path="my")
    def my_class(self, request):
        """学生查询自己已加入（审核通过）的班级列表（过滤已解散的）。"""
        memberships = (
            ClassStudent.objects.filter(
                student=request.user, is_deleted=False, status=APPROVED,
            ).select_related("klass")
        )
        klasses = [m.klass for m in memberships if m.klass and not m.klass.is_deleted]
        qs = ClassRoom.objects.filter(
            pk__in=[k.pk for k in klasses],
        ).annotate(student_count=Count(
            "students", filter=Q(students__is_deleted=False, students__status=APPROVED),
        ))
        return ApiResponse(ClassRoomSerializer(qs, many=True).data)

    # -------------------- 班级搜索（学生加入前查询） --------------------

    @action(detail=False, methods=["get"], url_path="search")
    def search(self, request):
        """按班级编号/名称模糊搜索本校班级（供学生加入前查询），最多返回 20 条。"""
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return ApiResponse([])
        qs = (
            ClassRoom.objects.filter(is_deleted=False, school_id=request.user.school_id)
            .filter(Q(code__icontains=q) | Q(name__icontains=q))
            .annotate(student_count=Count(
                "students", filter=Q(students__is_deleted=False, students__status=APPROVED),
            ))
            .order_by("id")[:20]
        )
        return ApiResponse(ClassRoomSerializer(qs, many=True).data)

    # -------------------- #22 学生申请加入 --------------------

    @action(detail=True, methods=["post"], url_path="join")
    def join(self, request, pk=None):
        klass = self._get_raw_class(pk)
        if klass.school_id != request.user.school_id:
            raise ApiException("只能加入本校班级", code=403, status=403)
        cs = ClassStudent.objects.filter(klass=klass, student=request.user).first()
        if cs and not cs.is_deleted:
            if cs.status == APPROVED:
                raise ApiException("你已是该班级成员")
            if cs.status == PENDING:
                raise ApiException("已有待审核申请，请等待班主任处理")
        # 无记录 / 已软删 / 曾被拒绝：统一「创建或复活为 pending」
        # 学生在其他班已有 approved 时仍允许提交申请，由目标班审核时再拦截
        existed = cs is not None
        try:
            cs = self._ensure_membership(klass, request.user)
        except IntegrityError:
            raise ApiException("申请提交失败，请稍后重试", code=409, status=409)
        msg = "已重新提交申请" if existed else "申请已提交"
        return ApiResponse(ClassStudentSerializer(cs).data, message=msg, status=201)

    # -------------------- 教师申请加入班级（科任教师） --------------------

    @action(detail=True, methods=["post"], url_path="join-teacher")
    def join_teacher(self, request, pk=None):
        klass = self._get_raw_class(pk)
        if klass.head_teacher_id == request.user.id:
            raise ApiException("你已是该班级班主任")
        if klass.school_id != request.user.school_id:
            raise ApiException("只能加入本校班级", code=403, status=403)

        from apps.questionbank.models import Course
        course_id = request.data.get("course")
        if not course_id:
            raise ApiException("请选择任教学科", code=400, status=400)
        course = Course.objects.filter(pk=course_id, is_deleted=False).first()
        if course is None:
            raise ApiException("任教学科不存在", code=400, status=400)

        _assert_single_subject(request.user, course)

        ct = ClassTeacher.objects.filter(klass=klass, teacher=request.user, is_deleted=False).first()
        if ct:
            if ct.status == APPROVED:
                raise ApiException("你已是该班级科任教师")
            if ct.status == PENDING:
                raise ApiException("已有待审核申请，请等待班主任处理")
            ct.status = PENDING
            ct.course = course
            ct.save(update_fields=["status", "course", "updated_at"])
            return ApiResponse(ClassTeacherSerializer(ct).data, message="已重新提交申请")

        # 复活已软删除的同课程关系，避免命中 unique_together(klass, teacher, course)
        soft = ClassTeacher.objects.filter(klass=klass, teacher=request.user, course=course).first()
        if soft is not None:
            soft.is_deleted = False
            soft.deleted_at = None
            soft.status = PENDING
            soft.save(update_fields=["is_deleted", "deleted_at", "status", "updated_at"])
            return ApiResponse(ClassTeacherSerializer(soft).data, message="已重新提交申请")

        ct = ClassTeacher.objects.create(
            klass=klass, teacher=request.user, course=course, status=PENDING,
        )
        return ApiResponse(ClassTeacherSerializer(ct).data, message="科任教师申请已提交", status=201)

    # -------------------- #23 学生退出 --------------------

    @action(detail=True, methods=["post"], url_path="quit")
    def quit(self, request, pk=None):
        klass = self._get_raw_class(pk)
        cs = ClassStudent.objects.filter(klass=klass, student=request.user, is_deleted=False).first()
        if not cs:
            raise ApiException("你不是该班级成员")
        cs.is_deleted = True
        cs.deleted_at = timezone.now()
        cs.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        return ApiResponse(None, message="已退出班级")

    # -------------------- #24 学生换班 --------------------

    @extend_schema(request=ChangeClassSerializer)
    @action(detail=True, methods=["post"], url_path="change")
    def change(self, request, pk=None):
        """换班：无需审核，直接生效。事务内退出原班 + 加入目标班，任一步失败整体回滚。"""
        ser = ChangeClassSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        target_id = ser.validated_data["target_class_id"]

        klass = self._get_raw_class(pk)
        target = ClassRoom.objects.filter(id=target_id, is_deleted=False).first()
        if not target:
            raise ApiException("目标班级不存在")
        if target.school_id != request.user.school_id:
            raise ApiException("只能转入本校班级", code=403, status=403)
        if target.id == klass.id:
            raise ApiException("你已在该班级")

        try:
            with transaction.atomic():
                current = (
                    ClassStudent.objects.select_for_update()
                    .filter(klass=klass, student=request.user, is_deleted=False, status=APPROVED)
                    .first()
                )
                if not current:
                    raise ApiException("你不是该班级成员，无法换班")
                # 先退出原班（释放活跃唯一键）
                current.is_deleted = True
                current.deleted_at = timezone.now()
                current.save(update_fields=["is_deleted", "deleted_at", "updated_at"])

                # 目标班：直接置为 approved（有旧记录则复活）
                cs = (
                    ClassStudent.objects.select_for_update()
                    .filter(klass=target, student=request.user)
                    .first()
                )
                if cs is not None:
                    cs.is_deleted = False
                    cs.deleted_at = None
                    cs.status = APPROVED
                    cs.save(update_fields=["is_deleted", "deleted_at", "status", "updated_at"])
                else:
                    cs = ClassStudent.objects.create(
                        klass=target, student=request.user, status=APPROVED,
                    )
        except IntegrityError:
            raise ApiException("你已在其他班级，无法重复加入", code=409, status=409)

        return ApiResponse(ClassStudentSerializer(cs).data, message="换班成功")

    # -------------------- #25 教师审核学生申请 --------------------

    @extend_schema(request=ApproveResultSerializer)
    @action(detail=True, methods=["post"], url_path=r"students/(?P<sid>[^/.]+)/approve")
    def approve_student(self, request, pk=None, sid=None):
        klass = self._get_raw_class(pk)
        is_head = klass.head_teacher_id == request.user.id
        is_teacher = ClassTeacher.objects.filter(
            klass=klass, teacher=request.user, status=APPROVED, is_deleted=False,
        ).exists()
        if not (is_head or is_teacher):
            raise ApiException("只有该班级的班主任或科任教师能审核", code=403, status=403)
        ser = ApproveResultSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        approved = ser.validated_data["approved"]

        try:
            with transaction.atomic():
                cs = (
                    ClassStudent.objects.select_for_update()
                    .filter(klass=klass, student_id=sid, is_deleted=False)
                    .first()
                )
                if not cs:
                    raise ApiException("未找到该学生的申请记录")
                if cs.status != PENDING:
                    raise ApiException("该申请已处理过")

                if approved:
                    # 一人一班：学生已在其他班级时拒绝，要求走换班流程
                    other = (
                        ClassStudent.objects.select_for_update()
                        .filter(student_id=sid, status=APPROVED, is_deleted=False)
                        .exclude(pk=cs.pk)
                        .select_related("klass")
                        .first()
                    )
                    if other:
                        raise ApiException(
                            f"该生已在「{other.klass.name}」，请走换班流程",
                            code=409, status=409,
                        )

                cs.status = APPROVED if approved else REJECTED
                cs.save(update_fields=["status", "updated_at"])
        except IntegrityError:
            raise ApiException("该生已在其他班级，请走换班流程", code=409, status=409)

        msg = "审核通过" if approved else "已拒绝"
        return ApiResponse(ClassStudentSerializer(cs).data, message=msg)

    # -------------------- 把学生移出班级 --------------------

    @action(detail=True, methods=["post"], url_path=r"students/(?P<sid>[^/.]+)/remove")
    def remove_student(self, request, pk=None, sid=None):
        """把已入班的学生移出班级——班主任或学校管理员（本校），软删除。"""
        klass = self._get_raw_class(pk)
        if request.user.role == User.ROLE_TEACHER:
            if klass.head_teacher_id != request.user.id:
                raise ApiException("只有班主任能把学生移出班级", code=403, status=403)
        elif request.user.role == User.ROLE_SCHOOL:
            if klass.school_id != request.user.school_id:
                raise ApiException("只能操作本校班级", code=403, status=403)
        else:
            raise ApiException("没有操作权限", code=403, status=403)

        cs = ClassStudent.objects.filter(klass=klass, student_id=sid, is_deleted=False).first()
        if not cs:
            raise ApiException("该学生不在此班级中")

        cs.is_deleted = True
        cs.deleted_at = timezone.now()
        cs.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        return ApiResponse(None, message="已将该学生移出班级")

    # -------------------- #26 班主任审核科任教师 --------------------

    @extend_schema(request=ApproveResultSerializer)
    @action(detail=True, methods=["post"], url_path=r"teachers/(?P<tid>[^/.]+)/approve")
    def approve_teacher(self, request, pk=None, tid=None):
        klass = self._get_raw_class(pk)
        if klass.head_teacher_id != request.user.id:
            raise ApiException("只有班主任能审核科任教师", code=403, status=403)

        ser = ApproveResultSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        approved = ser.validated_data["approved"]

        ct = ClassTeacher.objects.filter(klass=klass, teacher_id=tid, is_deleted=False).first()
        if not ct:
            raise ApiException("未找到该教师的申请记录")
        if ct.status != PENDING:
            raise ApiException("该申请已处理过")

        if approved:
            _assert_single_subject(ct.teacher, ct.course)

        ct.status = APPROVED if approved else REJECTED
        ct.save(update_fields=["status", "updated_at"])
        msg = "已通过科任教师申请" if approved else "已拒绝科任教师申请"
        return ApiResponse(ClassTeacherSerializer(ct).data, message=msg)

    # -------------------- #27 批量导入学生 --------------------

    @action(detail=True, methods=["post"], url_path="students/import")
    def import_students(self, request, pk=None):
        klass = self._get_raw_class(pk)
        # 越权保护：教师只能向自己所带班级导入，学校只能向本校班级导入
        if request.user.role == User.ROLE_TEACHER:
            is_head = klass.head_teacher_id == request.user.id
            is_subject = ClassTeacher.objects.filter(
                klass=klass, teacher=request.user, status=APPROVED, is_deleted=False,
            ).exists()
            if not (is_head or is_subject):
                raise ApiException("只能向自己所带班级导入学生", code=403, status=403)
        elif request.user.role == User.ROLE_SCHOOL and klass.school_id != request.user.school_id:
            raise ApiException("只能向本校班级导入学生", code=403, status=403)

        ser = ImportStudentsSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        student_ids = ser.validated_data.get("student_ids") or []
        student_nos = ser.validated_data.get("student_nos") or []
        usernames = ser.validated_data.get("usernames") or []

        if not student_ids and not student_nos and not usernames:
            raise ApiException("student_ids、student_nos、usernames 至少传一个")

        # 三选一：确定本次查找字段，并对提交值做 去空 + 去重 + 保序
        if student_nos:
            lookup_field = "student_no"
            submitted = list(dict.fromkeys(
                str(n).strip() for n in student_nos if str(n).strip()
            ))
        elif usernames:
            lookup_field = "username"
            submitted = list(dict.fromkeys(
                str(u).strip() for u in usernames if str(u).strip()
            ))
        else:
            lookup_field = "id"
            submitted = list(dict.fromkeys(int(i) for i in student_ids))

        # 批量查出匹配的活跃用户，建成 {查找键: user}，避免循环内 N+1
        if lookup_field == "id":
            user_map = {u.id: u for u in User.objects.filter(id__in=submitted, is_active=True)}
        elif lookup_field == "student_no":
            user_map = {
                u.student_no: u
                for u in User.objects.filter(student_no__in=submitted, is_active=True)
                if u.student_no
            }
        else:  # username
            user_map = {
                u.username: u
                for u in User.objects.filter(username__in=submitted, is_active=True)
            }

        # 预取该班级现有的学生关系（含已软删；unique_together 保证每班每生一条）
        membership = {}
        if user_map:
            for cs in ClassStudent.objects.filter(
                klass=klass, student_id__in=[u.id for u in user_map.values()],
            ):
                membership[cs.student_id] = cs

        # 预取学生已在「其他班级」的活跃关系，用于返回 already_in_other_class
        other_class = {}
        if user_map:
            for cs in (
                ClassStudent.objects.filter(
                    student_id__in=[u.id for u in user_map.values()],
                    status=APPROVED, is_deleted=False,
                )
                .exclude(klass=klass)
                .select_related("klass")
            ):
                other_class[cs.student_id] = cs.klass.name

        created = 0
        skipped = 0
        not_found = []
        results = []

        for key in submitted:
            user = user_map.get(key)
            if user is None:
                # 查不到（含账号已停用）：原样回填提交值，name 置空
                not_found.append(str(key))
                results.append({
                    "student_no": str(key),
                    "name": "",
                    "status": "not_found",
                    "reason": "学籍号不存在",
                })
                continue

            # student_no：优先用户实际学籍号，取不到回填提交值
            sno = user.student_no or str(key)
            name = user.real_name or ""

            if user.role != User.ROLE_STUDENT:
                skipped += 1
                results.append({
                    "student_no": sno,
                    "name": name,
                    "status": "not_student",
                    "reason": "非学生账号",
                })
                continue

            cs = membership.get(user.id)
            if cs is not None and not cs.is_deleted:
                # 已在本班（含待审核）→ 跳过
                skipped += 1
                results.append({
                    "student_no": sno,
                    "name": name,
                    "status": "already_in_class",
                    "reason": "已在本班",
                })
                continue

            # 一人一班：已在其他班级时不静默新增，返回班级名
            if user.id in other_class:
                skipped += 1
                results.append({
                    "student_no": sno,
                    "name": name,
                    "status": "already_in_other_class",
                    "reason": f"已在「{other_class[user.id]}」",
                    "class_name": other_class[user.id],
                })
                continue

            try:
                if cs is None:
                    # 无关系 → 新建
                    ClassStudent.objects.create(klass=klass, student=user, status=APPROVED)
                else:
                    # 关系已软删 → 复活，避免命中 unique_together
                    cs.is_deleted = False
                    cs.deleted_at = None
                    cs.status = APPROVED
                    cs.save(update_fields=["is_deleted", "deleted_at", "status", "updated_at"])
            except IntegrityError:
                # 并发下已被其他班占用活跃唯一键
                skipped += 1
                results.append({
                    "student_no": sno,
                    "name": name,
                    "status": "already_in_other_class",
                    "reason": "已在其他班级",
                })
                continue

            created += 1
            results.append({
                "student_no": sno,
                "name": name,
                "status": "added",
                "reason": "",
            })

        total = len(results)
        return ApiResponse(
            {
                "created": created,
                "skipped": skipped,
                "total": total,
                "not_found": not_found,
                "results": results,
            },
            message=(
                f"导入完成：成功 {created} 人，跳过 {skipped} 人，不存在 {len(not_found)} 人"
            ),
        )


    # -------------------- 班级课程：查询 / 发布 --------------------

    @action(detail=True, methods=["get", "post"], url_path="courses")
    def courses(self, request, pk=None):
        """GET 查看班级已发布课程；POST 发布课程到班级。"""
        klass = self._get_raw_class(pk)

        if request.method == "GET":
            if not (
                self._is_class_teacher(klass, request.user)
                or self._is_class_student(klass, request.user)
            ):
                raise ApiException("只有本班成员可查看班级课程", code=403, status=403)
            qs = (
                ClassCourse.objects.filter(class_room=klass, is_deleted=False)
                .select_related("class_room", "course", "published_by")
            )
            data = ClassCourseSerializer(qs, many=True).data
            return ApiResponse({"list": data, "total": len(data)})

        if not self._is_class_teacher(klass, request.user):
            raise ApiException("只有该班级的班主任或科任教师能发布课程", code=403, status=403)

        from apps.questionbank.models import Course
        course_id = request.data.get("course") or request.data.get("course_id")
        if not course_id:
            raise ApiException("请选择要发布的课程", code=400, status=400)
        course = Course.objects.filter(pk=course_id, is_deleted=False).first()
        if course is None:
            raise ApiException("课程不存在", code=400, status=400)

        link = ClassCourse.objects.filter(class_room=klass, course=course).first()
        if link:
            if not link.is_deleted:
                # 幂等：已发布过，直接返回已有对象 200
                return ApiResponse(
                    ClassCourseSerializer(link).data, message="已发布（幂等返回）",
                )
            # 取消发布后重新发布：复用原记录，发布时间按本次发布刷新
            link.is_deleted = False
            link.deleted_at = None
            link.published_by = request.user
            link.created_at = timezone.now()
            link.save(update_fields=[
                "is_deleted", "deleted_at", "published_by", "created_at", "updated_at",
            ])
            return ApiResponse(ClassCourseSerializer(link).data, message="发布成功", status=201)

        link = ClassCourse.objects.create(class_room=klass, course=course, published_by=request.user)
        return ApiResponse(ClassCourseSerializer(link).data, message="发布成功", status=201)

    # -------------------- 取消发布 --------------------

    @action(detail=True, methods=["delete"], url_path=r"courses/(?P<course_id>\d+)")
    def unpublish_course(self, request, pk=None, course_id=None):
        """取消发布：按课程 ID 软删除班级课程关系。"""
        klass = self._get_raw_class(pk)
        if not self._is_class_teacher(klass, request.user):
            raise ApiException("只有该班级的班主任或科任教师能取消发布", code=403, status=403)

        link = ClassCourse.objects.filter(
            class_room=klass, course_id=course_id, is_deleted=False,
        ).first()
        if not link:
            raise ApiException("该班级未发布此课程", code=404, status=404)

        link.is_deleted = True
        link.deleted_at = timezone.now()
        link.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        return ApiResponse(None, message="已取消发布")

    # -------------------- 我的班级课程 --------------------

    @action(detail=False, methods=["get"], url_path="my/courses")
    def my_courses(self, request):
        """学生：所在班级已发布的课程；教师：其任教班级已发布的课程。"""
        user = request.user
        if user.role == User.ROLE_STUDENT:
            class_ids = ClassStudent.objects.filter(
                student=user, status=APPROVED, is_deleted=False,
            ).values_list("klass_id", flat=True)
        elif user.role == User.ROLE_TEACHER:
            head_ids = ClassRoom.objects.filter(
                head_teacher=user, is_deleted=False,
            ).values_list("id", flat=True)
            subject_ids = ClassTeacher.objects.filter(
                teacher=user, status=APPROVED, is_deleted=False,
            ).values_list("klass_id", flat=True)
            class_ids = set(head_ids) | set(subject_ids)
        else:
            raise ApiException("仅教师或学生可查看", code=403, status=403)

        qs = (
            ClassCourse.objects.filter(
                class_room_id__in=class_ids,
                class_room__is_deleted=False,
                is_deleted=False,
            )
            .select_related("class_room", "course", "published_by")
        )
        data = ClassCourseSerializer(qs, many=True).data
        return ApiResponse({"list": data, "total": len(data)})


class ClassStudentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """班级-学生关系只读接口。"""
    queryset = ClassStudent.objects.filter(is_deleted=False)
    serializer_class = ClassStudentSerializer
    permission_classes = [has_role(User.ROLE_TEACHER, User.ROLE_SCHOOL, User.ROLE_STUDENT)]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        # 数据隔离：学生仅看本人、教师仅看所带班级、学校仅看本校
        if user.role == User.ROLE_STUDENT:
            qs = qs.filter(student=user)
        elif user.role == User.ROLE_TEACHER:
            class_ids = ClassRoom.objects.filter(
                Q(head_teacher=user)
                | Q(teachers__teacher=user, teachers__status=APPROVED, teachers__is_deleted=False),
                is_deleted=False,
            ).values_list("id", flat=True)
            qs = qs.filter(klass_id__in=class_ids)
        elif user.role == User.ROLE_SCHOOL:
            qs = qs.filter(klass__school_id=user.school_id)

        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        else:
            qs = qs.filter(status=APPROVED)
        klass = self.request.query_params.get("class")
        if klass:
            qs = qs.filter(klass_id=klass)
        return qs


class ClassTeacherViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """班级-教师关系只读接口。"""
    queryset = ClassTeacher.objects.filter(is_deleted=False)
    serializer_class = ClassTeacherSerializer
    permission_classes = [has_role(User.ROLE_TEACHER, User.ROLE_SCHOOL)]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        # 数据隔离：教师仅看所带班级、学校仅看本校
        if user.role == User.ROLE_TEACHER:
            class_ids = ClassRoom.objects.filter(
                Q(head_teacher=user)
                | Q(teachers__teacher=user, teachers__status=APPROVED, teachers__is_deleted=False),
                is_deleted=False,
            ).values_list("id", flat=True)
            qs = qs.filter(klass_id__in=class_ids)
        elif user.role == User.ROLE_SCHOOL:
            qs = qs.filter(klass__school_id=user.school_id)

        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        else:
            qs = qs.filter(status=APPROVED)
        klass = self.request.query_params.get("class")
        if klass:
            qs = qs.filter(klass_id=klass)
        return qs
