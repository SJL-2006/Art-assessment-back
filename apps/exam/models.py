"""测评核心：试卷、发布、答卷、成绩、证书。"""
from django.db import models

from apps.common.models import BaseModel


class Paper(BaseModel):
    """试卷。"""
    TYPE_PRACTICE = "practice"
    TYPE_FORMAL = "formal"
    TYPE_CHOICES = [
        (TYPE_PRACTICE, "练习"),
        (TYPE_FORMAL, "正式测评"),
    ]
    SUBJECT_MUSIC = "music"
    SUBJECT_ART = "art"
    SUBJECT_CHOICES = [
        (SUBJECT_MUSIC, "音乐"),
        (SUBJECT_ART, "美术"),
    ]
    LEVEL_CLASS = "class"
    LEVEL_SCHOOL = "school"
    LEVEL_DISTRICT = "district"
    LEVEL_CITY = "city"
    LEVEL_PROVINCE = "province"
    LEVEL_CHOICES = [
        (LEVEL_CLASS, "班级"),
        (LEVEL_SCHOOL, "学校"),
        (LEVEL_DISTRICT, "区县"),
        (LEVEL_CITY, "市州"),
        (LEVEL_PROVINCE, "省级"),
    ]
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "草稿"),
        (STATUS_PUBLISHED, "已发布"),
        (STATUS_CLOSED, "已结束"),
    ]

    title = models.CharField("试卷标题", max_length=128)
    ptype = models.CharField("类型", max_length=16, choices=TYPE_CHOICES, default=TYPE_PRACTICE)
    subject = models.CharField("学科", max_length=16, choices=SUBJECT_CHOICES)
    level = models.CharField("适用范围", max_length=16, choices=LEVEL_CHOICES, default=LEVEL_CLASS)
    grade = models.CharField("年级", max_length=32, blank=True)
    duration = models.IntegerField("限时(分钟)", default=0)
    total_score = models.DecimalField("总分", max_digits=6, decimal_places=2, default=0)
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    creator = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_papers", verbose_name="创建人",
    )

    class Meta:
        db_table = "exam_paper"
        verbose_name = "试卷"
        verbose_name_plural = "试卷"

    def __str__(self):
        return self.title


class PaperQuestion(BaseModel):
    """试卷-试题关联（含题号与分值）。"""
    paper = models.ForeignKey(
        Paper, on_delete=models.CASCADE, related_name="paper_questions", verbose_name="试卷",
    )
    question = models.ForeignKey(
        "questionbank.Question", on_delete=models.CASCADE,
        related_name="paper_questions", verbose_name="试题",
    )
    sort = models.IntegerField("题号", default=0)
    score = models.DecimalField("分值", max_digits=5, decimal_places=2, default=1)

    class Meta:
        db_table = "exam_paper_question"
        verbose_name = "试卷试题"
        verbose_name_plural = "试卷试题"
        ordering = ["sort"]
        unique_together = [("paper", "question")]


class PaperPublish(BaseModel):
    """试卷发布记录。"""
    SCOPE_CLASS = "class"
    SCOPE_SCHOOL = "school"
    SCOPE_GRADE = "grade"
    SCOPE_REGION = "region"
    SCOPE_CHOICES = [
        (SCOPE_CLASS, "班级"),
        (SCOPE_SCHOOL, "学校"),
        (SCOPE_GRADE, "年级"),
        (SCOPE_REGION, "行政区"),
    ]
    STATUS_PUBLISHED = "published"
    STATUS_RECALLED = "recalled"
    STATUS_CHOICES = [
        (STATUS_PUBLISHED, "已发布"),
        (STATUS_RECALLED, "已撤回"),
    ]

    paper = models.ForeignKey(
        Paper, on_delete=models.CASCADE, related_name="publishes", verbose_name="试卷",
    )
    scope_type = models.CharField("发布范围类型", max_length=16, choices=SCOPE_CHOICES)
    grade = models.CharField("年级", max_length=32, blank=True, default="")
    target_school = models.ForeignKey(
        "org.School", on_delete=models.SET_NULL, null=True, blank=True, verbose_name="目标学校",
    )
    target_class = models.ForeignKey(
        "classroom.ClassRoom", on_delete=models.SET_NULL, null=True, blank=True, verbose_name="目标班级",
    )
    target_region = models.ForeignKey(
        "org.Region", on_delete=models.SET_NULL, null=True, blank=True, verbose_name="目标行政区",
    )
    start_at = models.DateTimeField("开始时间", null=True, blank=True)
    end_at = models.DateTimeField("结束时间", null=True, blank=True)
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default=STATUS_PUBLISHED)

    class Meta:
        db_table = "exam_paper_publish"
        verbose_name = "试卷发布"
        verbose_name_plural = "试卷发布"


class AnswerSheet(BaseModel):
    """答卷。"""
    paper = models.ForeignKey(
        Paper, on_delete=models.CASCADE, related_name="answer_sheets", verbose_name="试卷",
    )
    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE, related_name="answer_sheets", verbose_name="学生",
    )
    publish = models.ForeignKey(
        PaperPublish, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="发布记录",
    )
    started_at = models.DateTimeField("开始作答时间", null=True, blank=True)
    submitted_at = models.DateTimeField("提交时间", null=True, blank=True)
    is_submitted = models.BooleanField("是否已提交", default=False)
    total_score = models.DecimalField("得分", max_digits=6, decimal_places=2, default=0)
    source = models.CharField("来源", max_length=16, blank=True, default="student")

    class Meta:
        db_table = "exam_answer_sheet"
        verbose_name = "答卷"
        verbose_name_plural = "答卷"
        unique_together = [("paper", "student", "publish")]


class Answer(BaseModel):
    """答题明细。"""
    sheet = models.ForeignKey(
        AnswerSheet, on_delete=models.CASCADE, related_name="answers", verbose_name="答卷",
    )
    question = models.ForeignKey(
        "questionbank.Question", on_delete=models.CASCADE,
        related_name="answer_records", verbose_name="试题",
    )
    answer = models.TextField("作答内容", blank=True)
    is_correct = models.BooleanField("是否正确", null=True, blank=True)
    score = models.DecimalField("得分", max_digits=5, decimal_places=2, default=0)

    class Meta:
        db_table = "exam_answer"
        verbose_name = "答题明细"
        verbose_name_plural = "答题明细"
        unique_together = [("sheet", "question")]


class PerformanceScore(BaseModel):
    """平时表现评分（教师对学生日常艺术表现的评分）。"""
    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE,
        related_name="performance_scores", verbose_name="学生",
    )
    klass = models.ForeignKey(
        "classroom.ClassRoom", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="performance_scores", verbose_name="班级",
    )
    course = models.ForeignKey(
        "questionbank.Course", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="performance_scores", verbose_name="学科",
    )
    scorer = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="given_performance_scores", verbose_name="评分教师",
    )
    score = models.DecimalField("评分", max_digits=5, decimal_places=2, default=0)
    comment = models.TextField("评语", blank=True)

    class Meta:
        db_table = "exam_performance_score"
        verbose_name = "平时表现评分"
        verbose_name_plural = "平时表现评分"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.student} - {self.score}"


class ExtracurricularUpload(BaseModel):
    """学生课外自主学习成果（图片）。"""

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "待审核"),
        (STATUS_APPROVED, "已通过"),
        (STATUS_REJECTED, "已驳回"),
    ]

    SUBJECT_ART = "art"
    SUBJECT_MUSIC = "music"
    SUBJECT_CHOICES = [
        (SUBJECT_ART, "美术"),
        (SUBJECT_MUSIC, "音乐"),
    ]

    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE,
        related_name="extracurricular_uploads", verbose_name="学生",
    )
    title = models.CharField("标题", max_length=128)
    subject = models.CharField(
        "学科", max_length=16, choices=SUBJECT_CHOICES, blank=True, default="",
    )
    image = models.FileField("图片", upload_to="extracurricular/%Y/%m/")
    description = models.TextField("说明", blank=True)
    status = models.CharField(
        "审核状态", max_length=16, choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    reviewed_at = models.DateTimeField("审核时间", null=True, blank=True)
    reviewed_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reviewed_extracurricular", verbose_name="审核教师",
    )
    review_note = models.CharField("审核备注", max_length=255, blank=True)
    reject_reason = models.CharField("驳回理由", max_length=200, blank=True, default="")

    class Meta:
        db_table = "exam_extracurricular_upload"
        verbose_name = "课外学习上传"
        verbose_name_plural = "课外学习上传"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class Certificate(BaseModel):
    """证书。"""
    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE, related_name="certificates", verbose_name="学生",
    )
    sheet = models.ForeignKey(
        AnswerSheet, on_delete=models.CASCADE, null=True, blank=True,
        related_name="certificates", verbose_name="关联答卷",
    )
    subject = models.CharField("学科", max_length=16, choices=Paper.SUBJECT_CHOICES)
    title = models.CharField("证书名称", max_length=128)
    file = models.FileField("证书文件", upload_to="certificates/", blank=True)

    class Meta:
        db_table = "exam_certificate"
        verbose_name = "证书"
        verbose_name_plural = "证书"
        unique_together = [("student", "sheet")]

    def __str__(self):
        return self.title


class StudentCertificate(BaseModel):
    """学生证书（学生上传，待教师审核）。"""

    CERT_EXAM = "exam"
    CERT_COMPETITION = "competition"
    CERT_GRADUATION = "graduation"
    CERT_OTHER = "other"
    CERT_TYPE_CHOICES = [
        (CERT_EXAM, "考试证书"),
        (CERT_COMPETITION, "竞赛证书"),
        (CERT_GRADUATION, "毕业证书"),
        (CERT_OTHER, "其他"),
    ]

    SUBJECT_ART = "art"
    SUBJECT_MUSIC = "music"
    SUBJECT_COMPREHENSIVE = "comprehensive"
    SUBJECT_OTHER = "other"
    SUBJECT_CHOICES = [
        (SUBJECT_ART, "美术"),
        (SUBJECT_MUSIC, "音乐"),
        (SUBJECT_COMPREHENSIVE, "综合"),
        (SUBJECT_OTHER, "其他"),
    ]

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "待审核"),
        (STATUS_APPROVED, "已通过"),
        (STATUS_REJECTED, "已驳回"),
    ]

    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE,
        related_name="student_certificates", verbose_name="学生",
    )
    title = models.CharField("证书标题", max_length=128)
    cert_type = models.CharField(
        "证书类型", max_length=16, choices=CERT_TYPE_CHOICES, default=CERT_OTHER,
    )
    subject = models.CharField(
        "学科", max_length=16, choices=SUBJECT_CHOICES, default=SUBJECT_OTHER,
    )
    issuer = models.CharField("颁发机构", max_length=128, blank=True, default="")
    obtained_at = models.DateField("获得日期", null=True, blank=True)
    image = models.ImageField("证书图片", upload_to="cert-uploads/%Y/%m/")
    note = models.TextField("备注", blank=True, default="")
    status = models.CharField(
        "审核状态", max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING,
    )
    reviewer = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reviewed_certificates", verbose_name="审核人",
    )
    review_comment = models.TextField("审核意见", blank=True, default="")
    reviewed_at = models.DateTimeField("审核时间", null=True, blank=True)

    class Meta:
        db_table = "exam_student_certificate"
        verbose_name = "学生证书"
        verbose_name_plural = "学生证书"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class BackfillRequest(BaseModel):
    """测评补录申请 / 记录台账。"""

    STATUS_AWAITING_EXAM = "awaiting_exam"
    STATUS_AWAITING_TEACHER_VERIFY = "awaiting_teacher_verify"
    STATUS_SCHOOL_APPROVE = "school_approve"
    STATUS_DISTRICT_APPROVE = "district_approve"
    STATUS_CITY_APPROVE = "city_approve"
    STATUS_PENDING = "pending"
    STATUS_VERIFIED = "verified"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CANCELLED = "cancelled"
    STATUS_EXPIRED = "expired"
    STATUS_CHOICES = [
        (STATUS_AWAITING_EXAM, "待答题"),
        (STATUS_AWAITING_TEACHER_VERIFY, "待教师核实"),
        (STATUS_SCHOOL_APPROVE, "学校审核中"),
        (STATUS_DISTRICT_APPROVE, "区县审核中"),
        (STATUS_CITY_APPROVE, "市州审核中"),
        (STATUS_PENDING, "待教师核实(旧)"),
        (STATUS_VERIFIED, "待学校入账(旧)"),
        (STATUS_APPROVED, "已入账"),
        (STATUS_REJECTED, "已驳回"),
        (STATUS_CANCELLED, "已撤回"),
        (STATUS_EXPIRED, "答题已过期"),
    ]

    SOURCE_BACKFILL_EXAM = "backfill"
    SOURCE_STUDENT = "student"
    SOURCE_TEACHER = "teacher"
    SOURCE_SCHOOL = "school"
    SOURCE_DISTRICT = "district"
    SOURCE_CITY = "city"
    SOURCE_PROVINCE = "province"
    SOURCE_CHOICES = [
        (SOURCE_BACKFILL_EXAM, "补录答题"),
        (SOURCE_STUDENT, "学生申请"),
        (SOURCE_TEACHER, "教师补录"),
        (SOURCE_SCHOOL, "学校补录"),
        (SOURCE_DISTRICT, "区县补录"),
        (SOURCE_CITY, "市州补录"),
        (SOURCE_PROVINCE, "省级补录"),
    ]

    code = models.CharField("补录编号", max_length=32, unique=True)
    status = models.CharField(
        "状态", max_length=24, choices=STATUS_CHOICES, default=STATUS_PENDING,
    )
    source_role = models.CharField("来源角色", max_length=16, choices=SOURCE_CHOICES)
    paper = models.ForeignKey(
        Paper, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="backfill_requests", verbose_name="关联试卷",
    )
    sheet = models.ForeignKey(
        "AnswerSheet", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="backfill_request", verbose_name="关联答卷(补录答题用)",
    )
    expires_at = models.DateTimeField("答题过期时间", null=True, blank=True)
    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE,
        related_name="backfill_requests", verbose_name="学生",
    )
    student_no = models.CharField("学籍号快照", max_length=32, blank=True, default="")
    school = models.ForeignKey(
        "org.School", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="backfill_requests", verbose_name="所属学校",
    )
    klass = models.ForeignKey(
        "classroom.ClassRoom", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="backfill_requests", verbose_name="所属班级",
    )
    subject = models.CharField("学科", max_length=8, choices=Paper.SUBJECT_CHOICES)
    paper_name = models.CharField("测评名称", max_length=128)
    exam_date = models.DateField("测评日期")
    score = models.DecimalField(
        "补录成绩", max_digits=5, decimal_places=1, null=True, blank=True,
    )
    reason = models.CharField("补录原因", max_length=64)
    detail = models.TextField("情况说明", blank=True, default="")
    reject_reason = models.CharField("驳回原因", max_length=255, blank=True, default="")
    created_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_backfill_requests", verbose_name="发起人",
    )
    verified_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="verified_backfill_requests", verbose_name="核实人",
    )
    verified_at = models.DateTimeField("核实时间", null=True, blank=True)
    approved_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approved_backfill_requests", verbose_name="入账人",
    )
    approved_at = models.DateTimeField("入账时间", null=True, blank=True)
    rejected_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="rejected_backfill_requests", verbose_name="驳回人",
    )
    rejected_at = models.DateTimeField("驳回时间", null=True, blank=True)
    score_record_id = models.BigIntegerField("成绩记录ID", null=True, blank=True)

    class Meta:
        db_table = "exam_backfill_request"
        verbose_name = "测评补录记录"
        verbose_name_plural = "测评补录记录"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["school"]),
            models.Index(fields=["klass"]),
            models.Index(fields=["student"]),
            models.Index(fields=["created_at"]),
            models.Index(fields=["school", "status"]),
            models.Index(fields=["klass", "status"]),
        ]

    def __str__(self):
        return f"{self.code} {self.paper_name}"


class BackfillEvent(models.Model):
    """测评补录流转日志（对应前端 timeline）。"""

    backfill = models.ForeignKey(
        BackfillRequest, on_delete=models.CASCADE,
        related_name="events", verbose_name="补录记录",
    )
    action = models.CharField("动作", max_length=64)
    actor = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="backfill_events", verbose_name="操作人",
    )
    actor_role = models.CharField("操作角色", max_length=16)
    note = models.CharField("备注", max_length=255, blank=True, default="")
    created_at = models.DateTimeField("发生时间", auto_now_add=True)

    class Meta:
        db_table = "exam_backfill_event"
        verbose_name = "测评补录日志"
        verbose_name_plural = "测评补录日志"
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.backfill_id} {self.action}"


class FunContent(BaseModel):
    """趣味课堂内容（省级发布，学生可见）。"""

    SUBJECT_ART = "art"
    SUBJECT_MUSIC = "music"
    SUBJECT_GENERAL = "general"
    SUBJECT_CHOICES = [
        (SUBJECT_ART, "美术"),
        (SUBJECT_MUSIC, "音乐"),
        (SUBJECT_GENERAL, "综合"),
    ]

    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "草稿"),
        (STATUS_PUBLISHED, "已发布"),
    ]

    title = models.CharField("标题", max_length=128)
    subject = models.CharField(
        "学科", max_length=16, choices=SUBJECT_CHOICES, default=SUBJECT_GENERAL,
    )
    category = models.CharField("分类", max_length=64, blank=True, default="")
    summary = models.CharField("摘要", max_length=255, blank=True, default="")
    content = models.TextField("正文", blank=True, default="")
    fun_fact = models.TextField("趣味小知识", blank=True, default="")
    emoji = models.CharField("表情图标", max_length=16, blank=True, default="")
    color = models.CharField("主题色", max_length=16, blank=True, default="")
    read_minutes = models.IntegerField("阅读时长(分钟)", default=3)
    status = models.CharField(
        "状态", max_length=16, choices=STATUS_CHOICES, default=STATUS_DRAFT,
    )
    creator = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_fun_contents", verbose_name="创建人",
    )
    school = models.ForeignKey(
        "org.School", on_delete=models.SET_NULL, null=True, blank=True,
        verbose_name="目标学校",
    )
    target_class = models.ForeignKey(
        "classroom.ClassRoom", on_delete=models.SET_NULL, null=True, blank=True,
        verbose_name="目标班级",
    )
    published_at = models.DateTimeField("发布时间", null=True, blank=True)

    class Meta:
        db_table = "exam_fun_content"
        verbose_name = "趣味课堂内容"
        verbose_name_plural = "趣味课堂内容"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title
