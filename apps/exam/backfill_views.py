"""测评补录台账接口（B01-B12）。

统一前缀：/api/exam/backfills/
状态机：pending（待教师核实）→ verified（待学校入账）→ approved（已入账）
        pending / verified 可被驳回；pending 可被学生撤回。
"""
import csv
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.views import APIView

from apps.classroom.models import APPROVED, ClassStudent
from apps.common.exceptions import ApiException
from apps.common.response import ApiResponse
from apps.exam import services
from apps.exam.models import AnswerSheet, BackfillEvent, BackfillRequest, PerformanceScore
from apps.exam.student_views import _teacher_class_ids, _teacher_student_ids
from apps.questionbank.models import Course
from apps.users.models import User

SUBJECT_LABELS = {"music": "音乐", "art": "美术"}
STATUS_LABELS = dict(BackfillRequest.STATUS_CHOICES)
SOURCE_LABELS = {
    BackfillRequest.SOURCE_STUDENT: "学生申请",
    BackfillRequest.SOURCE_TEACHER: "教师补录",
    BackfillRequest.SOURCE_SCHOOL: "学校补录",
    BackfillRequest.SOURCE_DISTRICT: "区县补录",
    BackfillRequest.SOURCE_CITY: "市州补录",
    BackfillRequest.SOURCE_PROVINCE: "省级补录",
}
DIRECT_ACTION_LABELS = {
    BackfillRequest.SOURCE_TEACHER: "教师直接补录",
    BackfillRequest.SOURCE_SCHOOL: "学校直接补录",
    BackfillRequest.SOURCE_DISTRICT: "区县直接补录",
    BackfillRequest.SOURCE_CITY: "市州直接补录",
    BackfillRequest.SOURCE_PROVINCE: "省级直接补录",
}
REASONS = ["缺考未参加", "设备故障未提交", "生病请假", "跨校转学补测", "其他原因"]

READ_ROLES = {
    User.ROLE_STUDENT, User.ROLE_TEACHER, User.ROLE_SCHOOL,
    User.ROLE_DISTRICT, User.ROLE_CITY, User.ROLE_PROVINCE,
}
ADMIN_ROLES = {User.ROLE_SCHOOL, User.ROLE_DISTRICT, User.ROLE_CITY, User.ROLE_PROVINCE}


# --------------------------------------------------------------------------
# 公共辅助
# --------------------------------------------------------------------------
def _name(user):
    if user is None:
        return ""
    return user.real_name or user.username


def _fmt(dt):
    if dt is None:
        return ""
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime("%Y-%m-%d %H:%M")


def _ensure_role(user, roles):
    if user.is_superuser:
        return
    if user.role not in roles:
        raise ApiException("当前角色无权执行该操作", "forbidden_role", 403)


def _parse_score(value):
    if value in (None, ""):
        raise ApiException("请填写成绩", "score_required", 422)
    try:
        score = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ApiException("成绩格式不正确", "invalid_params", 400)
    if score < 0 or score > 100:
        raise ApiException("成绩需在 0-100 之间", "score_out_of_range", 422)
    return score.quantize(Decimal("0.1"))


def _parse_date(value):
    parsed = parse_date(str(value or "").strip())
    if parsed is None:
        raise ApiException("测评日期格式应为 YYYY-MM-DD", "invalid_params", 400)
    return parsed


def _required_text(data, key, message, max_length=None):
    value = str(data.get(key) or "").strip()
    if not value:
        raise ApiException(message, "invalid_params", 400)
    if max_length and len(value) > max_length:
        raise ApiException(f"{message}，最长 {max_length} 个字符", "invalid_params", 400)
    return value


def _validate_subject(value):
    subject = str(value or "").strip()
    if subject not in SUBJECT_LABELS:
        raise ApiException("学科仅支持 music / art", "invalid_params", 400)
    return subject


def _course_for_subject(subject):
    course = Course.objects.filter(code=subject).first()
    if course is None:
        course = Course.objects.filter(name=SUBJECT_LABELS.get(subject, "")).first()
    return course


def _write_score(record, scorer):
    """复用现有成绩写入：新增一条平时表现评分记录。"""
    return PerformanceScore.objects.create(
        student=record.student,
        klass=record.klass,
        course=_course_for_subject(record.subject),
        scorer=scorer,
        score=record.score,
        comment=f"测评补录：{record.paper_name}"[:255],
    )


def _add_event(record, action, actor, note=""):
    return BackfillEvent.objects.create(
        backfill=record,
        action=action,
        actor=actor,
        actor_role=getattr(actor, "role", "") or "",
        note=(note or "")[:255],
    )


def _next_code():
    """生成补录编号：按当日已有最大序号 +1，避免 count() 因软删/删除导致编号撞车。

    注：极端并发下仍可能撞唯一约束，调用方以 transaction 包裹，冲突会整体回滚。
    """
    prefix = f"BF-{timezone.localdate().strftime('%Y%m%d')}-"
    last = (
        BackfillRequest.objects.filter(code__startswith=prefix)
        .order_by("-code")
        .values_list("code", flat=True)
        .first()
    )
    seq = 1
    if last:
        try:
            seq = int(last[len(prefix):]) + 1
        except ValueError:
            seq = BackfillRequest.objects.filter(code__startswith=prefix).count() + 1
    return f"{prefix}{seq:03d}"


def _serialize(record, with_timeline=False):
    data = {
        "id": record.id,
        "code": record.code,
        "status": record.status,
        "status_label": STATUS_LABELS.get(record.status, record.status),
        "source_role": record.source_role,
        "source_label": SOURCE_LABELS.get(record.source_role, record.source_role),
        "current_node": _current_node_label(record.status),
        "paper_id": record.paper_id,
        "sheet_id": record.sheet_id,
        "expires_at": _fmt(record.expires_at) if record.expires_at else None,
        "sheet_url": f"/answer/{record.sheet_id}" if record.sheet_id else None,
        "student": {
            "id": record.student_id,
            "name": _name(record.student),
            "student_no": record.student_no or (record.student.student_no or ""),
        },
        "school": (
            {"id": record.school_id, "name": record.school.name} if record.school_id else None
        ),
        "klass": (
            {"id": record.klass_id, "name": record.klass.name} if record.klass_id else None
        ),
        "subject": record.subject,
        "subject_label": SUBJECT_LABELS.get(record.subject, record.subject),
        "paper_name": record.paper_name,
        "exam_date": record.exam_date.strftime("%Y-%m-%d") if record.exam_date else "",
        "score": float(record.score) if record.score is not None else None,
        "reason": record.reason,
        "detail": record.detail,
        "reject_reason": record.reject_reason,
        "score_record_id": record.score_record_id,
        "created_at": _fmt(record.created_at),
        "updated_at": _fmt(record.updated_at),
        "approved_at": _fmt(record.approved_at) if record.approved_at else None,
    }
    if with_timeline:
        data["timeline"] = [
            {
                "action": event.action,
                "actor": _name(event.actor),
                "actor_role": event.actor_role,
                "note": event.note,
                "at": _fmt(event.created_at),
            }
            for event in record.events.select_related("actor").order_by("created_at", "id")
        ]
    return data


def _current_node_label(status):
    """根据状态返回当前卡点在哪个审核节点。"""
    mapping = {
        BackfillRequest.STATUS_AWAITING_EXAM: "学生/监考老师答题",
        BackfillRequest.STATUS_AWAITING_TEACHER_VERIFY: "监考老师核实",
        BackfillRequest.STATUS_SCHOOL_APPROVE: "学校管理员",
        BackfillRequest.STATUS_DISTRICT_APPROVE: "区县管理员",
        BackfillRequest.STATUS_CITY_APPROVE: "市州管理员",
        BackfillRequest.STATUS_PENDING: "待教师核实",
        BackfillRequest.STATUS_VERIFIED: "待学校入账",
        BackfillRequest.STATUS_APPROVED: "已入账",
        BackfillRequest.STATUS_REJECTED: "已驳回",
        BackfillRequest.STATUS_CANCELLED: "已撤回",
        BackfillRequest.STATUS_EXPIRED: "答题已过期",
    }
    return mapping.get(status, status)


def _scoped_qs(user):
    """按角色自动收敛补录记录范围。"""
    qs = BackfillRequest.objects.filter(is_deleted=False).select_related(
        "student", "school", "klass",
    )
    if user.is_superuser or user.role == User.ROLE_PROVINCE:
        return qs
    if user.role == User.ROLE_STUDENT:
        return qs.filter(student=user)
    if user.role == User.ROLE_TEACHER:
        class_ids = _teacher_class_ids(user)
        student_ids = _teacher_student_ids(user)
        if not class_ids and not student_ids:
            return qs.none()
        return qs.filter(Q(klass_id__in=class_ids) | Q(student_id__in=student_ids)).distinct()
    if user.role == User.ROLE_SCHOOL:
        return qs.filter(school_id=user.school_id)
    if user.role == User.ROLE_DISTRICT:
        return qs.filter(school__region_id=user.region_id)
    if user.role == User.ROLE_CITY:
        return qs.filter(school__region_id__in=services.visible_region_ids(user))
    return qs.none()


def _load_record(user, pk):
    record = BackfillRequest.objects.filter(pk=pk, is_deleted=False).select_related(
        "student", "school", "klass",
    ).first()
    if record is None:
        raise ApiException("补录记录不存在", "not_found", 404)
    if not _scoped_qs(user).filter(pk=pk).exists():
        raise ApiException("记录不在当前账号数据范围内", "forbidden_scope", 403)
    return record


def _teacher_can_handle(user, record):
    if user.is_superuser:
        return True
    if user.role != User.ROLE_TEACHER:
        return False
    if record.klass_id and record.klass_id in _teacher_class_ids(user):
        return True
    return record.student_id in set(_teacher_student_ids(user))


def _school_can_handle(user, record):
    if user.is_superuser:
        return True
    return (
        user.role == User.ROLE_SCHOOL
        and user.school_id is not None
        and record.school_id == user.school_id
    )


def _district_can_handle(user, record):
    if user.is_superuser:
        return True
    return (
        user.role == User.ROLE_DISTRICT
        and user.region_id is not None
        and record.school_id is not None
        and record.school.region_id == user.region_id
    )


def _city_can_handle(user, record):
    if user.is_superuser:
        return True
    if user.role != User.ROLE_CITY or user.region_id is None or record.school_id is None:
        return False
    return record.school.region_id in services.visible_region_ids(user)


def _resolve_approve_transition(current_status, user):
    """返回 (next_status, required_role, require_score_for_final) 或 None。"""
    from apps.users.models import User as U

    TRANSITIONS = {
        # 新多级状态机
        BackfillRequest.STATUS_AWAITING_TEACHER_VERIFY: (
            BackfillRequest.STATUS_SCHOOL_APPROVE, U.ROLE_SCHOOL, False,
        ),
        BackfillRequest.STATUS_SCHOOL_APPROVE: (
            BackfillRequest.STATUS_DISTRICT_APPROVE, U.ROLE_DISTRICT, False,
        ),
        BackfillRequest.STATUS_DISTRICT_APPROVE: (
            BackfillRequest.STATUS_CITY_APPROVE, U.ROLE_CITY, False,
        ),
        BackfillRequest.STATUS_CITY_APPROVE: (
            BackfillRequest.STATUS_APPROVED, U.ROLE_PROVINCE, True,
        ),
        # 旧两级状态机兼容：verified → approved（学校直接入账）
        BackfillRequest.STATUS_VERIFIED: (
            BackfillRequest.STATUS_APPROVED, U.ROLE_SCHOOL, True,
        ),
    }
    return TRANSITIONS.get(current_status)


def _resolve_klass(student, klass_id=None):
    qs = ClassStudent.objects.filter(
        student=student, status=APPROVED, is_deleted=False,
    ).select_related("klass")
    if klass_id:
        row = qs.filter(klass_id=klass_id).first()
        if row is None:
            raise ApiException("班级不存在或学生不在该班级", "invalid_params", 400)
        return row.klass
    row = qs.first()
    return row.klass if row else None


def _scope_info(user):
    if user.is_superuser:
        return {"role": "superuser", "name": "全部"}
    name = ""
    if user.role in (User.ROLE_STUDENT, User.ROLE_TEACHER):
        name = _name(user)
    elif user.role == User.ROLE_SCHOOL:
        name = user.school.name if user.school_id else ""
    elif user.role in (User.ROLE_DISTRICT, User.ROLE_CITY):
        name = user.region.name if user.region_id else ""
    elif user.role == User.ROLE_PROVINCE:
        name = "省级"
    return {"role": user.role, "name": name}


def _apply_filters(qs, request):
    params = request.query_params

    status = str(params.get("status") or "").strip()
    if status:
        statuses = [item.strip() for item in status.split(",") if item.strip()]
        if statuses:
            qs = qs.filter(status__in=statuses)

    subject = str(params.get("subject") or "").strip()
    if subject:
        qs = qs.filter(subject=subject)

    school = str(params.get("school") or "").strip()
    if school.isdigit():
        qs = qs.filter(school_id=int(school))

    klass = str(params.get("klass") or "").strip()
    if klass.isdigit():
        qs = qs.filter(klass_id=int(klass))

    student = str(params.get("student") or "").strip()
    if student.isdigit():
        qs = qs.filter(student_id=int(student))

    keyword = str(params.get("keyword") or "").strip()
    if keyword:
        qs = qs.filter(
            Q(student__real_name__icontains=keyword)
            | Q(student__student_no__icontains=keyword)
            | Q(student__username__icontains=keyword)
            | Q(student_no__icontains=keyword)
            | Q(paper_name__icontains=keyword)
            | Q(code__icontains=keyword)
        )

    date_from = parse_date(str(params.get("date_from") or "").strip())
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    date_to = parse_date(str(params.get("date_to") or "").strip())
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    ordering = str(params.get("ordering") or "-created_at").strip()
    if ordering.lstrip("-") not in ("created_at", "exam_date"):
        ordering = "-created_at"
    return qs.order_by(ordering, "-id")


# --------------------------------------------------------------------------
# B01 / B04  列表与提交申请
# --------------------------------------------------------------------------
class BackfillListCreateView(APIView):
    """GET /api/exam/backfills/ 列表；POST /api/exam/backfills/ 提交补录申请。

    创建权限（文档 P0-1）：
      学生  → 只能为本人提交（无需 student_id）
      老师/学校/区县/市州/省 → 必须传 student_id，且学生需在当前账号数据范围内
    """

    def get(self, request):
        user = request.user
        _ensure_role(user, READ_ROLES)
        qs = _apply_filters(_scoped_qs(user), request)
        total = qs.count()

        try:
            page = max(int(request.query_params.get("page", 1)), 1)
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = int(request.query_params.get("page_size", 20))
        except (TypeError, ValueError):
            page_size = 20
        page_size = min(max(page_size, 1), 100)

        start = (page - 1) * page_size
        rows = [_serialize(item) for item in qs[start:start + page_size]]
        return ApiResponse(data={"list": rows, "total": total, "page": page, "page_size": page_size})

    def post(self, request):
        user = request.user
        _ensure_role(user, READ_ROLES)

        data = request.data

        # 目标学生：学生本人，或管理员/老师代学生发起
        if user.role == User.ROLE_STUDENT:
            student = user
            source_role = BackfillRequest.SOURCE_STUDENT
        else:
            student_id = str(data.get("student_id") or "").strip()
            if not student_id.isdigit():
                raise ApiException("请选择学生", "invalid_params", 400)
            student = User.objects.filter(
                id=int(student_id), role=User.ROLE_STUDENT, is_active=True,
            ).first()
            if student is None:
                raise ApiException("学生不存在", "not_found", 404)
            if user.role == User.ROLE_TEACHER:
                if student.id not in set(_teacher_student_ids(user)):
                    raise ApiException("该学生不在您的教学范围内", "forbidden_scope", 403)
            elif not (user.is_superuser or user.role == User.ROLE_PROVINCE):
                if not services.scoped_students(user).filter(id=student.id).exists():
                    raise ApiException("该学生不在您的数据范围内", "forbidden_scope", 403)
            source_role = user.role if user.role in SOURCE_LABELS else BackfillRequest.SOURCE_PROVINCE

        subject = _validate_subject(data.get("subject"))
        paper_name = _required_text(data, "paper_name", "请填写测评名称", 128)
        exam_date = _parse_date(data.get("exam_date"))
        reason = _required_text(data, "reason", "请填写补录原因", 64)
        detail = str(data.get("detail") or "").strip()
        klass_id = data.get("klass_id")
        klass = _resolve_klass(student, int(klass_id) if str(klass_id or "").isdigit() else None)

        duplicate = BackfillRequest.objects.filter(
            student=student,
            paper_name=paper_name,
            exam_date=exam_date,
            is_deleted=False,
        ).exclude(
            status__in=[BackfillRequest.STATUS_REJECTED, BackfillRequest.STATUS_CANCELLED],
        ).exists()
        if duplicate:
            raise ApiException("该测评的补录申请已存在", "duplicate_application", 409)

        with transaction.atomic():
            record = BackfillRequest.objects.create(
                code=_next_code(),
                status=BackfillRequest.STATUS_PENDING,
                source_role=source_role,
                student=student,
                student_no=(student.student_no or "")[:32],
                school=student.school or (user.school if user.role == User.ROLE_SCHOOL else None),
                klass=klass,
                subject=subject,
                paper_name=paper_name,
                exam_date=exam_date,
                reason=reason,
                detail=detail,
                created_by=user,
            )
            _add_event(
                record,
                "学生提交补录申请" if user.role == User.ROLE_STUDENT else "管理员提交补录申请",
                user,
                detail,
            )

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message="提交成功", status=201)


# --------------------------------------------------------------------------
# B02 / B12  统计与可选项
# --------------------------------------------------------------------------
class BackfillStatsView(APIView):
    """GET /api/exam/backfills/stats/ 流转计数与 KPI。"""

    def get(self, request):
        user = request.user
        _ensure_role(user, READ_ROLES)
        qs = _scoped_qs(user)

        counts = {row["status"]: row["c"] for row in qs.values("status").annotate(c=Count("id"))}
        data = {
            "scope": _scope_info(user),
            "total": sum(counts.values()),
            # 新多级状态
            "awaiting_exam": counts.get(BackfillRequest.STATUS_AWAITING_EXAM, 0),
            "awaiting_teacher_verify": counts.get(BackfillRequest.STATUS_AWAITING_TEACHER_VERIFY, 0),
            "school_approve": counts.get(BackfillRequest.STATUS_SCHOOL_APPROVE, 0),
            "district_approve": counts.get(BackfillRequest.STATUS_DISTRICT_APPROVE, 0),
            "city_approve": counts.get(BackfillRequest.STATUS_CITY_APPROVE, 0),
            "expired": counts.get(BackfillRequest.STATUS_EXPIRED, 0),
            # 旧两级状态（兼容）
            "pending": counts.get(BackfillRequest.STATUS_PENDING, 0),
            "verified": counts.get(BackfillRequest.STATUS_VERIFIED, 0),
            "approved": counts.get(BackfillRequest.STATUS_APPROVED, 0),
            "rejected": counts.get(BackfillRequest.STATUS_REJECTED, 0),
            "cancelled": counts.get(BackfillRequest.STATUS_CANCELLED, 0),
            # KPI
            "students": qs.values("student_id").distinct().count(),
            "schools": qs.exclude(school__isnull=True).values("school_id").distinct().count(),
        }
        return ApiResponse(data=data)


class BackfillOptionsView(APIView):
    """GET /api/exam/backfills/options/ 补录原因、最近测评名称 + scope 内已发布试卷。"""

    def get(self, request):
        from apps.exam.models import Paper, PaperPublish

        user = request.user
        _ensure_role(user, READ_ROLES)

        sheets = AnswerSheet.objects.filter(is_submitted=True, is_deleted=False)
        if user.role == User.ROLE_STUDENT:
            sheets = sheets.filter(student=user)
        elif user.role == User.ROLE_TEACHER:
            student_ids = _teacher_student_ids(user)
            if not student_ids:
                return ApiResponse(data={"reasons": REASONS, "recent_titles": [], "published_papers": []})
            sheets = sheets.filter(student_id__in=student_ids)
        elif not (user.is_superuser or user.role == User.ROLE_PROVINCE):
            student_ids = list(
                services.scoped_students(user).values_list("id", flat=True)[:5000]
            )
            if not student_ids:
                return ApiResponse(data={"reasons": REASONS, "recent_titles": [], "published_papers": []})
            sheets = sheets.filter(student_id__in=student_ids)

        titles = []
        for title in sheets.order_by("-submitted_at", "-id").values_list("paper__title", flat=True)[:200]:
            if title and title not in titles:
                titles.append(title)
            if len(titles) >= 10:
                break

        # scope 内已发布试卷（给前端 launch-exam 的 paperId 下拉用）
        now = timezone.now()
        paper_qs = Paper.objects.filter(
            is_deleted=False,
            publishes__status=PaperPublish.STATUS_PUBLISHED,
            publishes__start_at__lte=now,
        ).distinct()

        # 按角色收敛可见范围
        if not (user.is_superuser or user.role == User.ROLE_PROVINCE):
            if user.role == User.ROLE_SCHOOL and user.school_id:
                paper_qs = paper_qs.filter(publishes__target_school_id=user.school_id)
            elif user.role == User.ROLE_DISTRICT and user.region_id:
                paper_qs = paper_qs.filter(publishes__target_region_id=user.region_id)
            elif user.role == User.ROLE_CITY:
                visible_ids = services.visible_region_ids(user) if hasattr(services, 'visible_region_ids') else []
                if visible_ids:
                    paper_qs = paper_qs.filter(publishes__target_region_id__in=visible_ids)
            # teacher / student 看全部已发布（自己参加过的）
            pass

        published_papers = [
            {
                "id": p.id,
                "title": p.title,
                "subject": p.subject,
                "subject_label": SUBJECT_LABELS.get(p.subject, p.subject),
                "ptype": p.ptype,
                "grade": p.grade or "",
                "total_score": float(p.total_score or 0),
            }
            for p in paper_qs.order_by("-created_at")[:50]
        ]

        return ApiResponse(data={
            "reasons": REASONS,
            "recent_titles": titles,
            "published_papers": published_papers,
        })


# --------------------------------------------------------------------------
# B03  详情
# --------------------------------------------------------------------------
class BackfillDetailView(APIView):
    """GET /api/exam/backfills/{id}/ 补录详情（含 timeline）。"""

    def get(self, request, pk):
        _ensure_role(request.user, READ_ROLES)
        record = _load_record(request.user, pk)
        return ApiResponse(data=_serialize(record, with_timeline=True))


# --------------------------------------------------------------------------
# B05  教师核实并录入成绩
# --------------------------------------------------------------------------
class BackfillVerifyView(APIView):
    """POST /api/exam/backfills/{id}/verify/"""

    def post(self, request, pk):
        user = request.user
        _ensure_role(user, {User.ROLE_TEACHER})
        record = _load_record(user, pk)
        if not _teacher_can_handle(user, record):
            raise ApiException("该记录所属班级不在您的教学范围内", "forbidden_scope", 403)

        score = _parse_score(request.data.get("score"))
        note = str(request.data.get("note") or "").strip()

        with transaction.atomic():
            record = BackfillRequest.objects.select_for_update().get(pk=record.pk)
            if record.status != BackfillRequest.STATUS_PENDING:
                raise ApiException("当前状态不允许该操作", "invalid_status", 409)
            record.score = score
            record.status = BackfillRequest.STATUS_VERIFIED
            record.verified_by = user
            record.verified_at = timezone.now()
            record.save(update_fields=[
                "score", "status", "verified_by", "verified_at", "updated_at",
            ])
            event_note = f"成绩 {score} 分" + (f"；{note}" if note else "")
            _add_event(record, "教师核实并录入成绩", user, event_note)

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message="核实成功")


# --------------------------------------------------------------------------
# B06  入账前修改成绩
# --------------------------------------------------------------------------
class BackfillScoreView(APIView):
    """PATCH /api/exam/backfills/{id}/score/"""

    def patch(self, request, pk):
        user = request.user
        _ensure_role(user, {User.ROLE_TEACHER, User.ROLE_SCHOOL})
        record = _load_record(user, pk)

        if user.role == User.ROLE_TEACHER:
            if not _teacher_can_handle(user, record):
                raise ApiException("该记录所属班级不在您的教学范围内", "forbidden_scope", 403)
            action = "教师修改成绩"
        else:
            if not _school_can_handle(user, record):
                raise ApiException("该记录不属于本校", "forbidden_scope", 403)
            action = "学校修改成绩"

        score = _parse_score(request.data.get("score"))
        note = str(request.data.get("note") or "").strip()

        with transaction.atomic():
            record = BackfillRequest.objects.select_for_update().get(pk=record.pk)
            if record.status != BackfillRequest.STATUS_VERIFIED:
                raise ApiException("当前状态不允许该操作", "invalid_status", 409)
            record.score = score
            record.save(update_fields=["score", "updated_at"])
            event_note = f"成绩调整为 {score} 分" + (f"；{note}" if note else "")
            _add_event(record, action, user, event_note)

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message="修改成功")


# --------------------------------------------------------------------------
# B07  学校确认入账
# --------------------------------------------------------------------------
class BackfillApproveView(APIView):
    """POST /api/exam/backfills/{id}/approve/ — 多级审核流转。

    根据当前状态 + 操作人角色决定下一级：
      awaiting_teacher_verify → school（学校管理员 approve）
      school_approve          → district（区县管理员 approve）
      district_approve        → city（市州管理员 approve）
      city_approve            → approved（省级 approve，成绩正式入账）

    旧状态 pending/verified 也兼容，按老逻辑流转到 approved。
    """

    def post(self, request, pk):
        user = request.user
        record = _load_record(user, pk)
        note = str(request.data.get("note") or "").strip()

        try:
            with transaction.atomic():
                record = BackfillRequest.objects.select_for_update().select_related(
                    "student", "school", "klass",
                ).get(pk=record.pk)

                # 终态拦截
                if record.status in (BackfillRequest.STATUS_APPROVED, BackfillRequest.STATUS_REJECTED,
                                     BackfillRequest.STATUS_CANCELLED, BackfillRequest.STATUS_EXPIRED):
                    raise ApiException("该记录已终态，无法操作", "invalid_status", 409)

                # ===== 新状态机：按当前状态决定谁能 approve + 下一步 =====
                transition = _resolve_approve_transition(record.status, user)
                if not transition:
                    raise ApiException(
                        f"当前状态为「{STATUS_LABELS.get(record.status, record.status)}」，"
                        f"需由 {_current_node_label(record.status)} 处理",
                        "invalid_status", 409,
                    )
                next_status, required_role, require_score_for_final = transition

                if user.role != required_role:
                    role_labels = {
                        User.ROLE_SCHOOL: "学校管理员",
                        User.ROLE_DISTRICT: "区县管理员",
                        User.ROLE_CITY: "市州管理员",
                        User.ROLE_PROVINCE: "省级管理员",
                    }
                    raise ApiException(
                        f"此步需 {role_labels.get(required_role, required_role)} 操作",
                        "forbidden_role", 403,
                    )

                # 区县及以上必须通过监考老师核实关卡
                if record.status == BackfillRequest.STATUS_AWAITING_TEACHER_VERIFY and user.role == User.ROLE_SCHOOL:
                    if not _school_can_handle(user, record):
                        raise ApiException("该记录不属于本校", "forbidden_scope", 403)

                # 权限 scope 校验（区县/市州/省级分别收敛）
                if user.role == User.ROLE_DISTRICT and not _district_can_handle(user, record):
                    raise ApiException("该记录不属于本区县", "forbidden_scope", 403)
                if user.role == User.ROLE_CITY and not _city_can_handle(user, record):
                    raise ApiException("该记录不属于本市州", "forbidden_scope", 403)

                record.status = next_status

                # 到 approved（终态）时写入成绩
                if next_status == BackfillRequest.STATUS_APPROVED:
                    if record.score is None:
                        raise ApiException("成绩未自动生成，无法入账", "score_required", 422)
                    score_record = _write_score(record, user)
                    record.score_record_id = score_record.id
                    record.approved_by = user
                    record.approved_at = timezone.now()
                    _add_event(record, "省级最终入账", user,
                               note or f"成绩 {record.score} 分已正式入账")
                else:
                    # 中间节点只改状态 + 记日志，不写成绩
                    _add_event(
                        record,
                        f"{_current_node_label(record.status)}通过",
                        user,
                        note or f"流转到 {_current_node_label(next_status)}",
                    )

                record.save(update_fields=[
                    "status", "approved_by", "approved_at",
                    "score_record_id", "updated_at",
                ])
        except ApiException:
            raise
        except Exception:
            raise ApiException("审核流转失败，事务已回滚", "transition_failed", 502)

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message=f"已流转到「{_current_node_label(record.status)}」")


# --------------------------------------------------------------------------
# B08  驳回
# --------------------------------------------------------------------------
class BackfillRejectView(APIView):
    """POST /api/exam/backfills/{id}/reject/ — 任何一级审核人都可驳回。

    权限：
      监考老师  → 仅能 reject awaiting_teacher_verify（核实阶段驳回）
      学校管理员 → 可 reject 本校所有非终态记录
      区县/市州 → 可 reject scope 内的非终态记录
      省级     → 可 reject 所有非终态记录
    """

    def post(self, request, pk):
        user = request.user
        _ensure_role(user, {User.ROLE_TEACHER} | ADMIN_ROLES)
        record = _load_record(user, pk)

        # 终态拦截
        if record.status in (BackfillRequest.STATUS_APPROVED, BackfillRequest.STATUS_REJECTED,
                             BackfillRequest.STATUS_CANCELLED, BackfillRequest.STATUS_EXPIRED):
            raise ApiException("该记录已终态，无法驳回", "invalid_status", 409)

        if user.role == User.ROLE_TEACHER:
            if not _teacher_can_handle(user, record):
                raise ApiException("该记录所属班级不在您的教学范围内", "forbidden_scope", 403)
            # 教师只能在核实阶段驳回
            allowed = {
                BackfillRequest.STATUS_AWAITING_TEACHER_VERIFY,
                BackfillRequest.STATUS_PENDING,
            }
            if record.status not in allowed:
                raise ApiException("教师只能在核实阶段驳回", "invalid_status", 409)
        else:
            # 管理员 scope 校验
            if user.role == User.ROLE_SCHOOL and not _school_can_handle(user, record):
                raise ApiException("该记录不属于本校", "forbidden_scope", 403)
            if user.role == User.ROLE_DISTRICT and not _district_can_handle(user, record):
                raise ApiException("该记录不属于本区县", "forbidden_scope", 403)
            if user.role == User.ROLE_CITY and not _city_can_handle(user, record):
                raise ApiException("该记录不属于本市州", "forbidden_scope", 403)
            # 管理员可驳回所有非终态
            pass

        reason = _required_text(request.data, "reason", "请填写驳回原因", 255)

        with transaction.atomic():
            record = BackfillRequest.objects.select_for_update().get(pk=record.pk)
            record.status = BackfillRequest.STATUS_REJECTED
            record.reject_reason = reason
            record.rejected_by = user
            record.rejected_at = timezone.now()
            record.save(update_fields=[
                "status", "reject_reason", "rejected_by", "rejected_at", "updated_at",
            ])
            _add_event(record, f"{_scope_info(user)['role']}驳回", user, reason)

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message="已驳回")


# --------------------------------------------------------------------------
# B09  学生撤回
# --------------------------------------------------------------------------
class BackfillWithdrawView(APIView):
    """POST /api/exam/backfills/{id}/withdraw/ — 发起人撤回。

    学生只能撤回本人的申请；管理员/老师只能撤回自己发起的记录。
    仅在尚未进入审核链（pending / awaiting_exam）时可撤回。
    """

    def post(self, request, pk):
        user = request.user
        _ensure_role(user, READ_ROLES)
        record = _load_record(user, pk)

        if user.role == User.ROLE_STUDENT:
            if record.student_id != user.id:
                raise ApiException("只能撤回本人申请", "forbidden_scope", 403)
        elif not (user.is_superuser or record.created_by_id == user.id):
            raise ApiException("只能撤回自己发起的补录", "forbidden_scope", 403)

        withdrawable = {
            BackfillRequest.STATUS_PENDING,
            BackfillRequest.STATUS_AWAITING_EXAM,
        }

        with transaction.atomic():
            record = BackfillRequest.objects.select_for_update().get(pk=record.pk)
            if record.status not in withdrawable:
                raise ApiException("当前状态不允许撤回", "invalid_status", 409)
            record.status = BackfillRequest.STATUS_CANCELLED
            record.save(update_fields=["status", "updated_at"])
            _add_event(record, "撤回补录申请", user, "发起人撤回补录申请")

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message="已撤回")


# --------------------------------------------------------------------------
# B10  教师 / 管理端直接补录
# --------------------------------------------------------------------------
class BackfillDirectView(APIView):
    """POST /api/exam/backfills/direct/"""

    def post(self, request):
        user = request.user
        _ensure_role(user, {User.ROLE_TEACHER} | ADMIN_ROLES)

        data = request.data
        student_id = str(data.get("student_id") or "").strip()
        if not student_id.isdigit():
            raise ApiException("请选择学生", "invalid_params", 400)
        student = User.objects.filter(id=int(student_id), role=User.ROLE_STUDENT).first()
        if student is None:
            raise ApiException("学生不存在", "not_found", 404)

        if user.role == User.ROLE_TEACHER:
            if student.id not in set(_teacher_student_ids(user)):
                raise ApiException("该学生不在您的教学范围内", "forbidden_scope", 403)
        elif not (user.is_superuser or user.role == User.ROLE_PROVINCE):
            if not services.scoped_students(user).filter(id=student.id).exists():
                raise ApiException("该学生不在您的数据范围内", "forbidden_scope", 403)

        subject = _validate_subject(data.get("subject"))
        paper_name = _required_text(data, "paper_name", "请填写测评名称", 128)
        exam_date = _parse_date(data.get("exam_date"))
        reason = _required_text(data, "reason", "请填写补录原因", 64)
        detail = str(data.get("detail") or "").strip()
        score = _parse_score(data.get("score"))

        klass_id = data.get("klass_id")
        klass = _resolve_klass(student, int(klass_id) if str(klass_id or "").isdigit() else None)

        # 去重：同一学生同一测评仅允许一条未驳回/未撤回的补录记录
        duplicate = BackfillRequest.objects.filter(
            student=student, paper_name=paper_name, exam_date=exam_date, is_deleted=False,
        ).exclude(
            status__in=[BackfillRequest.STATUS_REJECTED, BackfillRequest.STATUS_CANCELLED],
        ).exists()
        if duplicate:
            raise ApiException("该学生的该测评补录已存在", "duplicate_application", 409)

        source_role = user.role if user.role in DIRECT_ACTION_LABELS else BackfillRequest.SOURCE_PROVINCE
        action = DIRECT_ACTION_LABELS.get(source_role, "直接补录")
        immediate = user.role in ADMIN_ROLES or user.is_superuser
        event_note = f"成绩 {score} 分" + (f"；{detail}" if detail else "")

        try:
            with transaction.atomic():
                record = BackfillRequest.objects.create(
                    code=_next_code(),
                    status=BackfillRequest.STATUS_APPROVED if immediate else BackfillRequest.STATUS_VERIFIED,
                    source_role=source_role,
                    student=student,
                    student_no=(student.student_no or "")[:32],
                    school=student.school or (user.school if user.role == User.ROLE_SCHOOL else None),
                    klass=klass,
                    subject=subject,
                    paper_name=paper_name,
                    exam_date=exam_date,
                    score=score,
                    reason=reason,
                    detail=detail,
                    created_by=user,
                    verified_by=user,
                    verified_at=timezone.now(),
                )
                if immediate:
                    score_record = _write_score(record, user)
                    record.score_record_id = score_record.id
                    record.status = BackfillRequest.STATUS_APPROVED
                    record.approved_by = user
                    record.approved_at = timezone.now()
                    record.save(update_fields=[
                        "score_record_id", "status", "approved_by", "approved_at", "updated_at",
                    ])
                _add_event(record, action, user, event_note)
        except ApiException:
            raise
        except Exception:
            raise ApiException("成绩写入失败，事务已回滚", "score_write_failed", 502)

        record = BackfillRequest.objects.select_related("student", "school", "klass").get(pk=record.pk)
        return ApiResponse(data=_serialize(record), message="补录成功")


# --------------------------------------------------------------------------
# B11  CSV 导出
# --------------------------------------------------------------------------
class BackfillExportView(APIView):
    """GET /api/exam/backfills/export/"""

    def get(self, request):
        user = request.user
        _ensure_role(user, {User.ROLE_TEACHER} | ADMIN_ROLES)
        qs = _apply_filters(_scoped_qs(user), request).select_related(
            "student", "school", "klass", "created_by",
        )

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")
        response["Content-Disposition"] = (
            f'attachment; filename="backfills_{timezone.localdate().strftime("%Y%m%d")}.csv"'
        )
        writer = csv.writer(response)
        writer.writerow([
            "申请编号", "学生", "学籍号", "学校", "班级", "学科", "测评名称",
            "补录成绩", "测评日期", "补录原因", "来源", "提交人", "提交时间", "状态",
        ])
        for record in qs.iterator():
            writer.writerow([
                record.code,
                _name(record.student),
                record.student_no or (record.student.student_no or ""),
                record.school.name if record.school_id else "",
                record.klass.name if record.klass_id else "",
                SUBJECT_LABELS.get(record.subject, record.subject),
                record.paper_name,
                f"{record.score}" if record.score is not None else "",
                record.exam_date.strftime("%Y-%m-%d") if record.exam_date else "",
                record.reason,
                SOURCE_LABELS.get(record.source_role, record.source_role),
                _name(record.created_by),
                _fmt(record.created_at),
                STATUS_LABELS.get(record.status, record.status),
            ])
        return response


# --------------------------------------------------------------------------
# P0-1  发起补录答题（新增）
# --------------------------------------------------------------------------
class BackfillLaunchExamView(APIView):
    """POST /api/exam/backfills/launch-exam/

    发起补录答题会话：
      1. 支持传 paper_id 或 publish_id（发布记录），校验试卷已发布
      2. 校验该学生在该 paper 下没有已完成的答卷
      3. 创建 Backfill（status=awaiting_exam, source_role=backfill）
      4. 创建 AnswerSheet，source='backfill'
      5. 设置 7 天过期时间
      6. 返回 backfill_id + sheet_id
    """

    def post(self, request):
        user = request.user
        _ensure_role(user, {
            User.ROLE_TEACHER, User.ROLE_SCHOOL, User.ROLE_DISTRICT,
            User.ROLE_CITY, User.ROLE_PROVINCE,
        })

        data = request.data
        student_id = str(data.get("student_id") or "").strip()
        paper_id = str(data.get("paper_id") or "").strip()
        publish_id = str(data.get("publish_id") or "").strip()
        exam_date = data.get("exam_date")
        reason = str(data.get("reason") or "").strip()
        detail = str(data.get("detail") or "").strip()

        if not student_id.isdigit():
            raise ApiException("student_id 必填", "missing_param", 400)
        if not (paper_id.isdigit() or publish_id.isdigit()):
            raise ApiException("paper_id 或 publish_id 至少传一个", "missing_param", 400)
        if not reason:
            raise ApiException("补录原因必填", "missing_param", 400)

        from apps.exam.models import Paper, PaperPublish

        # 1. 校验试卷已发布（优先 publish_id，其次 paper_id）
        publish = None
        if publish_id.isdigit():
            publish = PaperPublish.objects.select_related("paper").filter(
                pk=int(publish_id), is_deleted=False,
            ).first()
            if publish is None:
                raise ApiException("发布记录不存在", "publish_not_found", 404)
            if publish.status != PaperPublish.STATUS_PUBLISHED:
                raise ApiException("该发布已撤回，不能发起补录", "publish_recalled", 400)
            paper = publish.paper
        else:
            paper = Paper.objects.filter(pk=int(paper_id), is_deleted=False).first()
            if paper is None:
                raise ApiException("试卷不存在", "paper_not_found", 404)
        if paper.status != Paper.STATUS_PUBLISHED:
            raise ApiException("只能对已发布的试卷发起补录", "paper_not_published", 400)

        # 2. 校验学生存在
        student = User.objects.filter(
            pk=int(student_id), role=User.ROLE_STUDENT, is_active=True,
        ).first()
        if student is None:
            raise ApiException("学生不存在", "student_not_found", 404)

        # 3. 校验该学生在该 paper 下没有已提交的答卷
        dup = AnswerSheet.objects.filter(
            paper_id=paper.id, student_id=student.id,
            is_submitted=True,
            is_deleted=False,
        ).first()
        if dup:
            raise ApiException("该学生已完成此试卷，不能重复补录", "duplicate_submission", 409)

        # 4. 权限：按角色收敛到学生范围
        if user.role == User.ROLE_TEACHER:
            if student.id not in set(_teacher_student_ids(user)):
                raise ApiException("该学生不在您的教学范围内", "forbidden_scope", 403)
        elif user.role == User.ROLE_SCHOOL:
            if student.school_id != user.school_id:
                raise ApiException("该学生不属于本校", "forbidden_scope", 403)
        elif user.role == User.ROLE_DISTRICT:
            if not (student.school_id and student.school.region_id == user.region_id):
                raise ApiException("该学生不属于本区县", "forbidden_scope", 403)
        elif user.role == User.ROLE_CITY:
            if not (student.school_id and student.school.region_id in services.visible_region_ids(user)):
                raise ApiException("该学生不属于本市州", "forbidden_scope", 403)

        # 5. 发布范围校验：学生必须落在该次发布的范围内
        if publish is not None and not _publish_covers_student(publish, student):
            raise ApiException("该学生不在本次发布范围内", "out_of_publish_scope", 403)

        # 6. 班级 + 学校 + 日期快照
        klass_id = None
        school_id = student.school_id
        klass = ClassStudent.objects.filter(
            student=student, status=APPROVED, is_deleted=False,
        ).select_related("klass").first()
        if klass:
            klass_id = klass.klass_id

        # 7. 创建 Backfill + AnswerSheet（同一事务）
        EXAM_TTL_DAYS = 7
        try:
            with transaction.atomic():
                record = BackfillRequest.objects.create(
                    code=_next_code(),
                    status=BackfillRequest.STATUS_AWAITING_EXAM,
                    source_role=BackfillRequest.SOURCE_BACKFILL_EXAM,
                    paper=paper,
                    student=student,
                    student_no=student.student_no or "",
                    school_id=school_id,
                    klass_id=klass_id,
                    subject=paper.subject,
                    paper_name=paper.title,
                    exam_date=_parse_date(exam_date) if exam_date else timezone.now().date(),
                    reason=reason,
                    detail=detail,
                    created_by=user,
                    expires_at=timezone.now() + timezone.timedelta(days=EXAM_TTL_DAYS),
                )

                sheet = AnswerSheet.objects.create(
                    paper=paper,
                    student=student,
                    publish=publish,
                    source="backfill",
                    started_at=timezone.now(),
                )
                record.sheet = sheet
                record.save(update_fields=["sheet", "updated_at"])

                _add_event(
                    record,
                    "发起补录答题",
                    user,
                    note=f"试卷「{paper.title}」| 过期 {record.expires_at.strftime('%Y-%m-%d')}",
                )
        except ApiException:
            raise
        except Exception as exc:
            raise ApiException(f"创建补录失败：{exc}", "create_failed", 502)

        return ApiResponse(data={
            "backfill_id": record.id,
            "sheet_id": sheet.id,
            "paper_id": paper.id,
            "publish_id": publish.id if publish else None,
            "paper_name": paper.title,
            "paper_subject": paper.subject,
            "expires_at": timezone.localtime(record.expires_at).isoformat(),
            "sheet_url": f"/answer/{sheet.id}",
        }, message="补录答题已发起，请通知学生进入答题")


def _publish_covers_student(publish, student):
    """判断学生是否落在发布范围内（学校/班级/行政区）。"""
    from apps.exam.models import PaperPublish

    if publish.scope_type == PaperPublish.SCOPE_SCHOOL:
        return publish.target_school_id is None or publish.target_school_id == student.school_id
    if publish.scope_type == PaperPublish.SCOPE_CLASS:
        if publish.target_class_id is None:
            return True
        return ClassStudent.objects.filter(
            student=student, klass_id=publish.target_class_id,
            status=APPROVED, is_deleted=False,
        ).exists()
    if publish.scope_type == PaperPublish.SCOPE_REGION:
        if publish.target_region_id is None or student.school_id is None:
            return True
        # 学生学校所在区域等于目标区域，或是其下级区域
        region = student.school.region
        while region is not None:
            if region.id == publish.target_region_id:
                return True
            region = region.parent
        return False
    # 年级等其他范围不做严格校验
    return True


# --------------------------------------------------------------------------
# P0-1b  学生提交答卷 → Backfill 自动流转 + 自动判分
#        学生答卷提交成功后调用此接口；若该 sheet 关联 backfill 则自动流转
# --------------------------------------------------------------------------
def _on_student_submit_sheet(sheet, auto_score_result):
    """AnswerSheet 提交成功后调此函数，自动关联的 Backfill 流转。

    放在这里是为了让 exam/views.py 的 submit 逻辑 import 它。
    auto_score_result: {"total": float, "max": float} 或 None
    """
    backfill = BackfillRequest.objects.filter(sheet_id=sheet.id).first()
    if not backfill:
        return
    if backfill.status != BackfillRequest.STATUS_AWAITING_EXAM:
        return

    with transaction.atomic():
        backfill = BackfillRequest.objects.select_for_update().get(pk=backfill.pk)
        # 写入自动判分
        if auto_score_result is not None:
            backfill.score = auto_score_result.get("total")
        backfill.status = BackfillRequest.STATUS_AWAITING_TEACHER_VERIFY
        backfill.save(update_fields=["score", "status", "updated_at"])
        _add_event(
            backfill,
            "学生提交答卷",
            None,
            note=f"系统自动判分 {backfill.score} 分" if backfill.score is not None else "学生已提交",
        )
