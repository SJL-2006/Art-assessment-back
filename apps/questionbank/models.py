"""题库：课程、章节、试题、试题资源、试题审核。"""
import os

from django.db import models

from apps.common.models import BaseModel


class Course(BaseModel):
    """课程（音乐 / 美术）。"""
    name = models.CharField("课程名称", max_length=64, unique=True)
    code = models.CharField("课程代码", max_length=32, blank=True)
    description = models.TextField("描述", blank=True)

    class Meta:
        db_table = "qb_course"
        verbose_name = "课程"
        verbose_name_plural = "课程"

    def __str__(self):
        return self.name


class Chapter(BaseModel):
    """章节（可多级）。"""
    STATUS_NOT_STARTED = "未开始"
    STATUS_EDITING = "编辑中"
    STATUS_PUBLISHED = "已发布"
    STATUS_CHOICES = [
        (STATUS_NOT_STARTED, "未开始"),
        (STATUS_EDITING, "编辑中"),
        (STATUS_PUBLISHED, "已发布"),
    ]

    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="chapters", verbose_name="所属课程",
    )
    name = models.CharField("章节名称", max_length=128)
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True,
        related_name="children", verbose_name="上级章节",
    )
    sort = models.IntegerField("排序", default=0)
    status = models.CharField(
        "状态", max_length=10, choices=STATUS_CHOICES, default=STATUS_NOT_STARTED,
    )

    class Meta:
        db_table = "qb_chapter"
        verbose_name = "章节"
        verbose_name_plural = "章节"

    def __str__(self):
        return self.name


class Question(BaseModel):
    """试题。"""
    TYPE_CHOICES = [
        ("single", "单选题"),
        ("multiple", "多选题"),
        ("judge", "判断题"),
    ]
    DIFFICULTY_CHOICES = [
        ("easy", "简单"),
        ("medium", "中等"),
        ("hard", "困难"),
    ]
    STATUS_DRAFT = "draft"
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "草稿"),
        (STATUS_PENDING, "待审核"),
        (STATUS_APPROVED, "已通过"),
        (STATUS_REJECTED, "已驳回"),
    ]

    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="questions", verbose_name="学科",
    )
    chapter = models.ForeignKey(
        Chapter, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="questions", verbose_name="章节",
    )
    qtype = models.CharField("题型", max_length=16, choices=TYPE_CHOICES)
    difficulty = models.CharField("难度", max_length=16, choices=DIFFICULTY_CHOICES, default="medium")
    grade = models.CharField("适用年级", max_length=32, blank=True)
    stem = models.TextField("题干")
    options = models.JSONField("选项", default=list, blank=True)  # [{"key": "A", "text": "..."}]
    answer = models.TextField("参考答案", blank=True)
    analysis = models.TextField("解析", blank=True)
    score = models.DecimalField(
        "题目参考分值", max_digits=5, decimal_places=2,
        null=True, blank=True, default=None,
        help_text="创建题目时可不填，组卷时由教师赋分。若组卷时教师未指定，将使用此值或默认 1 分。",
    )
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    creator = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_questions", verbose_name="创建人",
    )
    reviewer = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reviewed_questions", verbose_name="审核人",
    )
    resources = models.ManyToManyField(
        "Resource", related_name="questions", blank=True, verbose_name="关联资源",
        through="QuestionResourceLink", through_fields=("question", "resource"),
    )

    class Meta:
        db_table = "qb_question"
        verbose_name = "试题"
        verbose_name_plural = "试题"
        ordering = ["-id"]

    def __str__(self):
        return self.stem[:30]


class QuestionResource(BaseModel):
    """试题资源（音频/图片/视频）。【旧版 FK 模型，保留兼容，新代码用 Resource 模型 + M2M】"""
    RESOURCE_AUDIO = "audio"
    RESOURCE_IMAGE = "image"
    RESOURCE_VIDEO = "video"
    TYPE_CHOICES = [
        (RESOURCE_AUDIO, "音频"),
        (RESOURCE_IMAGE, "图片"),
        (RESOURCE_VIDEO, "视频"),
    ]

    question = models.ForeignKey(
        Question, on_delete=models.CASCADE, related_name="legacy_resources",
        null=True, blank=True, verbose_name="所属试题（旧版）",
    )
    rtype = models.CharField("资源类型", max_length=16, choices=TYPE_CHOICES)
    file = models.FileField("文件", upload_to="question/%Y/%m/")
    filename = models.CharField(
        "原始文件名", max_length=255, blank=True, default="",
        help_text="上传时自动从 file.name 推断",
    )
    option_key = models.CharField(
        "对应选项", max_length=8, blank=True, default="",
        help_text="为空表示整题资源；A/B/C/D 表示挂在该选项上",
    )

    class Meta:
        db_table = "qb_question_resource"
        verbose_name = "试题资源"
        verbose_name_plural = "试题资源"

    def save(self, *args, **kwargs):
        """自动填充 filename（首次保存时从 file.name 推断）。"""
        if self.file and not self.filename:
            self.filename = os.path.basename(self.file.name)
        super().save(*args, **kwargs)


class Resource(BaseModel):
    """
    资源库（图片/音频/视频/文档）。

    独立资源表，与试题通过 M2M 关联：
    - 一条资源 → 多道题共享
    - 一道题 → 多条资源

    Question.resources 是 M2M forward accessor。
    Resource.questions 是 M2M reverse accessor。
    """
    RTYPE_IMAGE = "image"
    RTYPE_AUDIO = "audio"
    RTYPE_VIDEO = "video"
    RTYPE_FILE = "file"
    RTYPE_CHOICES = [
        (RTYPE_IMAGE, "图片"),
        (RTYPE_AUDIO, "音频"),
        (RTYPE_VIDEO, "视频"),
        (RTYPE_FILE, "文档"),
    ]

    file = models.FileField("文件", upload_to="question_resources/%Y/%m/")
    filename = models.CharField("原始文件名", max_length=255, blank=True, default="")
    rtype = models.CharField("资源类型", max_length=16, choices=RTYPE_CHOICES, default=RTYPE_IMAGE)
    subject = models.CharField("学科标签", max_length=32, blank=True, default="")
    size = models.BigIntegerField("文件大小(bytes)", default=0)
    uploaded_by = models.CharField("上传人", max_length=64, blank=True, default="")

    class Meta:
        db_table = "questionbank_resource"
        ordering = ["-created_at", "-id"]
        verbose_name = "资源"
        verbose_name_plural = "资源"

    def __str__(self):
        return self.filename or str(self.file) or f"Resource#{self.pk}"

    def save(self, *args, **kwargs):
        """自动填充 filename 和 size。"""
        if self.file:
            if not self.filename:
                self.filename = os.path.basename(self.file.name)
            try:
                if not self.size:
                    self.size = self.file.size
            except (OSError, IOError):
                pass
        super().save(*args, **kwargs)


class QuestionResourceLink(BaseModel):
    """试题 ↔ 资源 M2M 中间表（支持挂载到题干或某个选项）。

    - question_id + resource_id + option_key 唯一
    - option_key 为空表示整题级别的资源；A/B/C/D 表示挂在对应选项上
    - 任何一端软删自动级联解除关联
    """

    question = models.ForeignKey(
        Question, on_delete=models.CASCADE, related_name="resource_links", verbose_name="试题",
    )
    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, related_name="question_links", verbose_name="资源",
    )
    option_key = models.CharField(
        "挂载位置", max_length=8, blank=True, default="",
        help_text="空=题干；A/B/C/D=对应选项",
    )

    class Meta:
        db_table = "qb_question_resource_link"
        unique_together = [("question", "resource", "option_key")]
        verbose_name = "试题资源关联"
        verbose_name_plural = "试题资源关联"

    def __str__(self):
        parts = [f"Q#{self.question_id}", f"R#{self.resource_id}"]
        if self.option_key:
            parts.append(self.option_key)
        return "/".join(parts)


class QuestionReview(BaseModel):
    """试题审核记录。"""
    RESULT_APPROVED = "approved"
    RESULT_REJECTED = "rejected"
    RESULT_CHOICES = [
        (RESULT_APPROVED, "通过"),
        (RESULT_REJECTED, "驳回"),
    ]

    question = models.ForeignKey(
        Question, on_delete=models.CASCADE, related_name="reviews", verbose_name="试题",
    )
    reviewer = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True, verbose_name="审核人",
    )
    result = models.CharField("审核结果", max_length=16, choices=RESULT_CHOICES)
    comment = models.TextField("审核意见", blank=True)

    class Meta:
        db_table = "qb_question_review"
        verbose_name = "试题审核"
        verbose_name_plural = "试题审核"
