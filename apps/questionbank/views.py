"""题库：课程、章节、试题及其嵌套资源与审核接口。"""
from django.db.models import Case, Count, IntegerField, Prefetch, Q, Value, When
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.classroom.models import APPROVED, ClassTeacher
from apps.common.exceptions import ApiException
from apps.common.permissions import has_role
from apps.common.response import ApiResponse, ErrorCode
from apps.common.views import BaseViewSet
from apps.questionbank.models import (
    Chapter, Course, Question, QuestionResource, QuestionResourceLink,
    QuestionReview, Resource,
)
from apps.questionbank.serializers import (
    ChapterSerializer,
    CourseSerializer,
    QuestionResourceSerializer,
    QuestionReviewSerializer,
    QuestionSerializer,
    ResourceSerializer,
    ReviewRequestSerializer,
)
from apps.users.models import User

# 各管理端在手动组卷时需要浏览题库，故对课程/章节/试题开放只读权限
MANAGEMENT_ROLES = (
    User.ROLE_SCHOOL,
    User.ROLE_DISTRICT,
    User.ROLE_CITY,
    User.ROLE_PROVINCE,
)
CATALOG_READ_ROLES = (User.ROLE_STUDENT, User.ROLE_TEACHER, User.ROLE_QB_ADMIN) + MANAGEMENT_ROLES
QUESTION_READ_ROLES = (User.ROLE_TEACHER, User.ROLE_QB_ADMIN) + MANAGEMENT_ROLES


class CourseViewSet(BaseViewSet):
    """课程 CRUD。"""
    queryset = Course.objects.all()
    serializer_class = CourseSerializer
    search_fields = ["name", "code"]
    ordering_fields = ["id"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [has_role(*CATALOG_READ_ROLES)()]
        return [has_role(User.ROLE_QB_ADMIN)()]

    def get_queryset(self):
        qs = super().get_queryset()
        # 教师只看自己任教的学科（按已审核的 ClassTeacher.course 收敛）；管理端不受限
        user = self.request.user
        if user.role == User.ROLE_TEACHER:
            course_ids = ClassTeacher.objects.filter(
                teacher=user, status=APPROVED, is_deleted=False,
            ).exclude(course_id=None).values_list("course_id", flat=True)
            if course_ids:
                qs = qs.filter(id__in=course_ids)
        return qs


class ChapterViewSet(BaseViewSet):
    """章节 CRUD。"""
    queryset = Chapter.objects.all()
    serializer_class = ChapterSerializer
    search_fields = ["name"]
    ordering_fields = ["sort", "id"]
    ordering = ["sort", "id"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [has_role(*CATALOG_READ_ROLES)()]
        return [has_role(User.ROLE_QB_ADMIN)()]

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        course = params.get("course")
        parent = params.get("parent")
        parent_isnull = params.get("parent__isnull")
        status = params.get("status")
        if course:
            qs = qs.filter(course_id=course)
        # 支持两种参数格式：?parent=5 或 ?parent__isnull=true
        if parent is not None and parent != "":
            qs = qs.filter(parent_id=parent)
        elif parent_isnull is not None:
            qs = qs.filter(parent__isnull=parent_isnull.lower() in ("true", "1", "yes"))
        if status:
            qs = qs.filter(status=status)
        return qs

    def perform_destroy(self, instance):
        """删除章节时同时删除下属小节（软删）。"""
        Chapter.objects.filter(parent=instance).update(
            is_deleted=True, deleted_at=timezone.now(),
        )
        super().perform_destroy(instance)


class QuestionViewSet(BaseViewSet):
    """试题 CRUD 及 M2M 资源关联/上传接口。"""
    queryset = (
        Question.objects.select_related("course", "chapter")
        .prefetch_related("resources")
        .order_by("-created_at")
    )
    serializer_class = QuestionSerializer
    search_fields = ["stem"]
    ordering_fields = ["id", "created_at", "updated_at", "difficulty", "score"]
    ordering = ["-created_at"]

    def get_permissions(self):
        if self.action in ("review_question", "list_reviews"):
            return [has_role(User.ROLE_QB_ADMIN)()]
        if self.action in ("list", "retrieve", "stats"):
            return [has_role(*QUESTION_READ_ROLES)()]
        # 教师与各管理端都可提交试题改动，但非题库管理员需走审核
        return [has_role(User.ROLE_TEACHER, User.ROLE_QB_ADMIN, *MANAGEMENT_ROLES)()]

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        filters = {
            "course": "course_id",
            "chapter": "chapter_id",
            "qtype": "qtype",
            "difficulty": "difficulty",
            "grade": "grade",
            "status": "status",
        }
        for param, field in filters.items():
            value = params.get(param)
            if value:
                qs = qs.filter(**{field: value})
        # 「我的题目」：creator=me 返回当前登录账号创建的题（也兼容直接传用户 ID）
        creator = params.get("creator")
        if creator:
            if creator == "me":
                qs = qs.filter(creator=self.request.user)
            elif str(creator).isdigit():
                qs = qs.filter(creator_id=int(creator))
        # 「创建人」分类筛选：管理员（题库管理员/省级）或教师
        creator_role = params.get("creator_role")
        if creator_role in ("管理员", "admin", "qb_admin"):
            qs = qs.filter(creator__role__in=(User.ROLE_QB_ADMIN, User.ROLE_PROVINCE))
        elif creator_role in ("教师", "teacher"):
            qs = qs.filter(creator__role=User.ROLE_TEACHER)
        # 学科筛选（音乐/美术）：按课程代码过滤
        subject = params.get("subject")
        if subject:
            code = "art" if subject in ("art", "美术") else "music"
            qs = qs.filter(course__code=code)
        return qs

    def _is_qb_admin(self):
        return self.request.user.role == User.ROLE_QB_ADMIN

    def perform_create(self, serializer):
        """新增试题：题库管理员直接 approved，其他端进 pending 待审核。"""
        status = Question.STATUS_APPROVED if self._is_qb_admin() else Question.STATUS_PENDING
        serializer.save(creator=self.request.user, status=status)

    def perform_update(self, serializer):
        """修改试题：题库管理员直接 approved，其他端改后统一进 pending。"""
        status = Question.STATUS_APPROVED if self._is_qb_admin() else Question.STATUS_PENDING
        serializer.save(status=status)

    def perform_destroy(self, instance):
        """删除试题：只有题库管理员能直接删。其他端走审核流，禁止直接删。"""
        if not self._is_qb_admin():
            raise ApiException(
                "非题库管理员不能直接删除试题，请联系管理员审核。",
                code=ErrorCode.PERMISSION_DENIED,
                status=403,
            )
        super().perform_destroy(instance)

    # ========================================================================
    # M2M 关联接口（新方案：资源库共享）
    # ========================================================================

    @extend_schema(responses={200: ResourceSerializer(many=True)})
    @action(detail=True, methods=["get"], url_path="resources")
    def list_resources(self, request, pk=None):
        """GET 列出试题已关联的资源（M2M through 表带 option_key）。"""
        question = self.get_object()
        # 通过 through 表查询，把 option_key 带到 serializer
        links = (
            QuestionResourceLink.objects.select_related("resource")
            .filter(question=question, resource__is_deleted=False)
            .order_by("option_key", "created_at")
        )
        data = []
        for link in links:
            s = ResourceSerializer(link.resource).data
            s["option_key"] = link.option_key
            data.append(s)
        return Response(data)

    @extend_schema(responses={200: ResourceSerializer})
    @action(detail=True, methods=["post"], url_path="link-resource")
    def link_resource(self, request, pk=None):
        """POST 关联一个已有资源到本题（通过 through 表，可带 option_key）。"""
        question = self.get_object()
        resource_id = request.data.get("resource_id")
        option_key = request.data.get("option_key", "")
        if not resource_id:
            raise ApiException("缺少 resource_id 参数", code=ErrorCode.BAD_REQUEST, status=400)
        try:
            resource = Resource.objects.get(pk=resource_id)
        except Resource.DoesNotExist:
            raise ApiException("资源不存在", code=ErrorCode.NOT_FOUND, status=404)
        QuestionResourceLink.objects.get_or_create(
            question=question, resource=resource, option_key=option_key or "",
        )
        return Response({"ok": True, "linked_count": question.resources.count()})

    @extend_schema(responses={200: None})
    @action(detail=True, methods=["post"], url_path="unlink-resource")
    def unlink_resource(self, request, pk=None):
        """POST 取消关联（通过 through 表，可带 option_key 精确解除）。"""
        question = self.get_object()
        resource_id = request.data.get("resource_id")
        option_key = request.data.get("option_key", None)
        if not resource_id:
            raise ApiException("缺少 resource_id 参数", code=ErrorCode.BAD_REQUEST, status=400)
        qs = QuestionResourceLink.objects.filter(question=question, resource_id=resource_id)
        if option_key is not None:
            qs = qs.filter(option_key=option_key)
        qs.delete()
        return Response({"ok": True, "linked_count": question.resources.count()})

    @extend_schema(responses={200: None})
    @action(detail=True, methods=["delete"], url_path=r"resources/(?P<rid>[^/.]+)")
    def delete_resource(self, request, pk=None, rid=None):
        """DELETE 解除所有 through 关联（兼容旧前端路径）。"""
        question = self.get_object()
        QuestionResourceLink.objects.filter(question=question, resource_id=rid).delete()
        return Response({"ok": True})

    # ========================================================================
    # 上传新资源（自动创建 Resource 记录 + 通过 through 表关联）
    # ========================================================================

    @extend_schema(responses={201: ResourceSerializer})
    @action(
        detail=True, methods=["post"], url_path="upload-resource",
        parser_classes=[MultiPartParser, FormParser],
    )
    def upload_resource(self, request, pk=None):
        """POST 上传一个新资源文件并自动关联到本题（支持 option_key 指定挂载位置）。"""
        question = self.get_object()
        file_obj = request.FILES.get("file")
        rtype = request.data.get("rtype", Resource.RTYPE_IMAGE)
        option_key = request.data.get("option_key", "")
        if not file_obj:
            raise ApiException("请提供 file 字段", code=ErrorCode.BAD_REQUEST, status=400)

        resource = Resource.objects.create(
            file=file_obj,
            rtype=rtype,
            subject=getattr(question.course, "name", "") or "",
            size=file_obj.size or 0,
            uploaded_by=getattr(request.user, "username", "") or "",
        )
        # 自动入库 + 自动关联（through 表）
        QuestionResourceLink.objects.create(
            question=question, resource=resource, option_key=option_key or "",
        )
        return Response(ResourceSerializer(resource).data, status=201)

    @extend_schema(
        request=ReviewRequestSerializer,
        responses={200: QuestionReviewSerializer},
    )
    @action(detail=True, methods=["post"], url_path="review")
    def review_question(self, request, pk=None):
        """审核试题（通过/驳回）。"""
        question = self.get_object()
        serializer = ReviewRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = serializer.validated_data["result"]
        comment = serializer.validated_data.get("comment", "")

        question.status = (
            Question.STATUS_APPROVED
            if result == QuestionReview.RESULT_APPROVED
            else Question.STATUS_REJECTED
        )
        question.reviewer = request.user
        question.save(update_fields=["status", "reviewer"])

        review = QuestionReview.objects.create(
            question=question,
            reviewer=request.user,
            result=result,
            comment=comment,
        )
        return ApiResponse(QuestionReviewSerializer(review).data, message="审核完成")

    @extend_schema(
        responses={200: QuestionReviewSerializer(many=True)},
    )
    @action(detail=True, methods=["get"], url_path="reviews")
    def list_reviews(self, request, pk=None):
        """查询试题审核记录。"""
        question = self.get_object()
        reviews = question.reviews.all()
        return ApiResponse(QuestionReviewSerializer(reviews, many=True).data)

    @extend_schema(responses={200: None})
    @action(detail=False, methods=["get"], url_path="stats")
    def stats(self, request):
        """题库统计：总题数、审核状态数量、学科/题型分布与最近审核记录。

        供三处前端使用（原有两个同名 stats 方法导致后定义的覆盖前者，现将字段合并）：
        - 题库管理员「试题库首页」：total/approved/pending/rejected/by_course/by_type/recent_reviews
        - 教师「试题库」：total/by_course
        - 题库管理员「试题审核」页角标：pending/approved/rejected/recent_reviews
        """
        qs = Question.objects.filter(is_deleted=False)

        total = qs.count()
        pending = qs.filter(status=Question.STATUS_PENDING).count()
        approved = qs.filter(status=Question.STATUS_APPROVED).count()
        rejected = qs.filter(status=Question.STATUS_REJECTED).count()

        by_type = {
            row["qtype"]: row["count"]
            for row in qs.values("qtype").annotate(count=Count("id"))
        }

        courses = (
            Course.objects.filter(is_deleted=False)
            .annotate(count=Count("questions", filter=Q(questions__is_deleted=False)))
            .order_by("id")
        )
        by_course = [
            {"id": c.id, "code": c.code, "name": c.name, "count": c.count}
            for c in courses
        ]

        recent_reviews = []
        for review in (
            QuestionReview.objects.select_related("question", "reviewer")
            .filter(is_deleted=False)
            .order_by("-created_at")[:10]
        ):
            recent_reviews.append({
                "id": review.id,
                "result": review.result,
                "comment": review.comment or "",
                "question": review.question.stem[:50] if review.question else "",
                "reviewer": review.reviewer.username if review.reviewer else "",
                "time": review.created_at.isoformat() if review.created_at else "",
            })

        return ApiResponse(data={
            "total": total,
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
            "by_course": by_course,
            "by_type": by_type,
            "recent_reviews": recent_reviews,
        })


# 试题资源独立管理：列表/详情对教师、题库管理员、省级开放；写操作仅题库管理员、省级
RESOURCE_READ_ROLES = (User.ROLE_TEACHER, User.ROLE_QB_ADMIN, User.ROLE_PROVINCE)
RESOURCE_WRITE_ROLES = (User.ROLE_QB_ADMIN, User.ROLE_PROVINCE)


class ResourceViewSet(BaseViewSet):
    """资源库独立管理（M2M 共享资源，一条资源可关联多道题）。

    前端契约：
    - POST /resources/ 上传资源（multipart/form-data，file 必填，rtype/subject 可选）
    - PATCH /resources/{id}/ 修改 rtype/subject 等字段
    - GET 列表支持 rtype / subject / question 过滤
    - 返回 question_ids（M2M 反向）和 linked_count（被多少题引用）
    - 删除资源时同时解除所有 M2M 关联 + 删磁盘文件
    """

    queryset = (
        Resource.objects.prefetch_related("questions")
        .annotate(linked_count=Count("questions", distinct=True))
        .order_by("-created_at", "-id")
    )
    serializer_class = ResourceSerializer
    search_fields = ["filename", "subject"]
    ordering_fields = ["created_at", "id", "linked_count"]
    ordering = ["-created_at", "-id"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [has_role(*RESOURCE_READ_ROLES)()]
        return [has_role(*RESOURCE_WRITE_ROLES)()]

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        rtype = params.get("rtype")
        subject = params.get("subject")
        question = params.get("question")
        if rtype:
            qs = qs.filter(rtype=rtype)
        if subject:
            qs = qs.filter(subject=subject)
        if question:
            qs = qs.filter(questions__id=question)
        return qs

    def create(self, request, *args, **kwargs):
        """上传资源（独立入库到资源库，subject 必填用于分类）。

        前端契约：
        - file 必填
        - subject 必填：值为「音乐」或「美术」
        - rtype 可选（image/audio/video/file）
        """
        file_obj = request.FILES.get("file")
        subject = request.data.get("subject", "").strip()
        if not file_obj:
            raise ApiException("请提供 file 字段", code=ErrorCode.BAD_REQUEST, status=400)
        if subject not in ("音乐", "美术"):
            raise ApiException(
                "subject 必须是「音乐」或「美术」",
                code=ErrorCode.BAD_REQUEST, status=400,
            )
        rtype = request.data.get("rtype", Resource.RTYPE_IMAGE)
        uploaded_by = getattr(request.user, "username", "") or ""

        instance = Resource.objects.create(
            file=file_obj,
            rtype=rtype,
            subject=subject,
            uploaded_by=uploaded_by,
        )
        return Response(ResourceSerializer(instance).data, status=201)

    def perform_destroy(self, instance):
        """软删 DB 记录 + 删磁盘文件（M2M 关联自动级联解除）。"""
        if instance.file:
            try:
                instance.file.delete(save=False)
            except Exception:
                pass
        super().perform_destroy(instance)


# ============================================================================
# 旧版 QuestionResource（FK 方案，已废弃，保留兼容）
# 新代码请用 Resource + M2M
# ============================================================================
class QuestionResourceViewSet(BaseViewSet):
    """【已废弃】旧版 FK 试题资源管理，保留兼容。"""

    queryset = QuestionResource.objects.all()
    serializer_class = QuestionResourceSerializer
    search_fields = []
    ordering_fields = ["id"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [has_role(*RESOURCE_READ_ROLES)()]
        return [has_role(*RESOURCE_WRITE_ROLES)()]

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        question = params.get("question")
        rtype = params.get("rtype")
        if question:
            qs = qs.filter(question_id=question)
        if rtype:
            qs = qs.filter(rtype=rtype)
        return qs

    def perform_destroy(self, instance):
        """软删 DB 记录 + 同时删除磁盘文件。"""
        if instance.file:
            try:
                instance.file.delete(save=False)
            except Exception:
                pass
        super().perform_destroy(instance)


class QuestionTypeOptionsView(APIView):
    """GET /api/questionbank/question-types/ 题型字典（组卷/题库下拉使用，仅选择题与判断题）。"""

    permission_classes = [has_role(*QUESTION_READ_ROLES)]

    def get(self, request):
        return ApiResponse(
            data=[{"value": code, "label": label} for code, label in Question.TYPE_CHOICES]
        )
