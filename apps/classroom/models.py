"""班级与师生关系。"""
from django.db import models

from apps.common.models import BaseModel

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
STATUS_CHOICES = [
    (PENDING, "待审核"),
    (APPROVED, "已通过"),
    (REJECTED, "已拒绝"),
]


class ClassRoom(BaseModel):
    """班级。"""
    name = models.CharField("班级名称", max_length=128)
    code = models.CharField("班级编号", max_length=64, unique=True)
    grade = models.CharField("年级", max_length=32, blank=True)
    school = models.ForeignKey(
        "org.School", on_delete=models.CASCADE, related_name="classes", verbose_name="所属学校",
    )
    head_teacher = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="managed_classes", verbose_name="班主任",
    )

    class Meta:
        db_table = "classroom_class"
        verbose_name = "班级"
        verbose_name_plural = "班级"

    def __str__(self):
        return self.name


class ClassStudent(BaseModel):
    """学生加入班级（含审核状态）。

    approved_key： 同一学生最多只能有一条「已通过且未删除」的成员关系。
    MySQL 不支持条件唯一索引，故用一个可空唯一列承载：
        活跃 approved 时写入 student_id，其余状态为 NULL（MySQL 允许多个 NULL）。
    由 save() 自动维护，避免各处写入路径遗漏。
    """
    klass = models.ForeignKey(
        ClassRoom, on_delete=models.CASCADE, related_name="students", verbose_name="班级",
    )
    student = models.ForeignKey(
        "users.User", on_delete=models.CASCADE, related_name="class_memberships", verbose_name="学生",
    )
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default=PENDING)
    approved_key = models.BigIntegerField(
        "活跃班级唯一键", null=True, blank=True, unique=True, editable=False,
        help_text="活跃 approved 时=student_id，其余为 NULL；仅用于唯一性约束",
    )

    class Meta:
        db_table = "classroom_class_student"
        verbose_name = "班级学生"
        unique_together = [("klass", "student")]

    def save(self, *args, **kwargs):
        # 自动维护活跃键：只有「已通过且未删除」才占用唯一键
        self.approved_key = (
            self.student_id if self.status == APPROVED and not self.is_deleted else None
        )
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {"approved_key"}
        super().save(*args, **kwargs)


class ClassTeacher(BaseModel):
    """教师任教班级（含审核状态）。"""
    klass = models.ForeignKey(
        ClassRoom, on_delete=models.CASCADE, related_name="teachers", verbose_name="班级",
    )
    teacher = models.ForeignKey(
        "users.User", on_delete=models.CASCADE, related_name="class_teachings", verbose_name="教师",
    )
    course = models.ForeignKey(
        "questionbank.Course", on_delete=models.SET_NULL, null=True, blank=True, verbose_name="任教学科",
    )
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default=PENDING)

    class Meta:
        db_table = "classroom_class_teacher"
        verbose_name = "班级教师"
        unique_together = [("klass", "teacher", "course")]


class ClassCourse(BaseModel):
    """班级课程：教师把题库课程发布给班级。"""
    class_room = models.ForeignKey(
        ClassRoom, on_delete=models.CASCADE, related_name="courses", verbose_name="班级",
    )
    course = models.ForeignKey(
        "questionbank.Course", on_delete=models.CASCADE, related_name="class_links", verbose_name="课程",
    )
    published_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="published_courses", verbose_name="发布人",
    )

    class Meta:
        db_table = "classroom_class_course"
        verbose_name = "班级课程"
        verbose_name_plural = "班级课程"
        unique_together = [("class_room", "course")]
        ordering = ["-created_at"]
