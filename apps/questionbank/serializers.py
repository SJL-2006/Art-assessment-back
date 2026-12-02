import os

from rest_framework import serializers

from apps.questionbank.models import Chapter, Course, Question, QuestionResource, QuestionReview, Resource


class CourseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Course
        fields = "__all__"


class ChapterSerializer(serializers.ModelSerializer):
    children_count = serializers.SerializerMethodField(help_text="直接子小节数量")

    class Meta:
        model = Chapter
        fields = "__all__"

    def get_children_count(self, obj) -> int:
        return obj.children.filter(is_deleted=False).count()


class ResourceSerializer(serializers.ModelSerializer):
    """资源库资源（M2M 关联试题，一条资源可被多道题共享）。

    前端契约：
    - file 返回可访问 URL（完整路径）
    - question_ids 返回关联的试题 ID 列表（M2M 反向）
    - linked_count 返回被多少道题引用
    """

    file = serializers.SerializerMethodField()
    question_ids = serializers.SerializerMethodField()
    linked_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Resource
        fields = [
            "id", "file", "filename", "rtype", "subject",
            "size", "uploaded_by", "created_at", "updated_at",
            "question_ids", "linked_count",
        ]

    def get_file(self, obj) -> str:
        if not obj.file:
            return ""
        return obj.file.url

    def get_question_ids(self, obj) -> list:
        return list(
            obj.questions.filter(is_deleted=False).values_list("id", flat=True)
        )


class QuestionResourceSerializer(serializers.ModelSerializer):
    """试题资源：file 必填、rtype 由模型 choices 校验。

    嵌套路由（questions/{pk}/resources/）创建时由 save(question=question) 注入；
    独立路由（resources/）创建时从请求体读取 question。

    前端契约：返回 filename（原始文件名）、file（可访问 URL）、size（人性化大小）。
    """

    filename = serializers.SerializerMethodField()
    file = serializers.SerializerMethodField()
    size = serializers.SerializerMethodField()

    class Meta:
        model = QuestionResource
        fields = "__all__"

    def get_filename(self, obj) -> str:
        # 优先用数据库存的 filename 列（已在模型 save 时自动填充）
        if getattr(obj, "filename", None):
            return obj.filename
        # 老数据兼容：从文件路径推断
        if obj.file:
            return os.path.basename(obj.file.name)
        return ""

    def get_file(self, obj) -> str:
        if not obj.file:
            return ""
        return obj.file.url

    def get_size(self, obj) -> str:
        """人性化文件大小：1.2 MB / 512 B。"""
        if not obj.file:
            return ""
        try:
            s = obj.file.size
        except (OSError, IOError):
            return ""
        for unit in ["B", "KB", "MB", "GB"]:
            if s < 1024:
                if unit == "B":
                    return f"{s} B"
                return f"{s:.1f} {unit}"
            s /= 1024
        return f"{s:.1f} TB"


class QuestionSerializer(serializers.ModelSerializer):
    # M2M 关联资源（新方案，多题共享资源库）
    resources = ResourceSerializer(many=True, read_only=True)
    course_name = serializers.CharField(source="course.name", read_only=True)
    chapter_name = serializers.CharField(source="chapter.name", read_only=True)
    creator_name = serializers.SerializerMethodField()
    creator_role = serializers.SerializerMethodField()
    score = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, allow_null=True,
        help_text="可选。组卷时由教师为每道题赋分，此字段可留空。",
    )

    class Meta:
        model = Question
        fields = "__all__"

    def get_creator_name(self, obj) -> str:
        """创建人展示名：优先真实姓名，其次用户名。"""
        if not obj.creator:
            return ""
        return obj.creator.real_name or obj.creator.username

    def get_creator_role(self, obj) -> str:
        """创建人分类：管理员 / 教师（「创建人」筛选使用）。"""
        role = getattr(obj.creator, "role", "") if obj.creator else ""
        if role in ("qb_admin", "province"):
            return "管理员"
        if role == "teacher":
            return "教师"
        return ""


class QuestionReviewSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuestionReview
        fields = "__all__"


class ReviewRequestSerializer(serializers.Serializer):
    """审核请求体，仅接收 result 与 comment。"""

    result = serializers.ChoiceField(choices=QuestionReview.RESULT_CHOICES)
    comment = serializers.CharField(required=False, allow_blank=True, default="")
