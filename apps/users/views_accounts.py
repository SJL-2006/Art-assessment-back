"""账号管理视图：role 参数化的统一 User 管理。

文档核心设计：学生/教师/学校/区县/市级账号共用 User 模型，仅 role 字段不同。
一套 AccountViewSet + role 参数 + filter_by_scope 收敛数据范围覆盖 5 类账号。

接口矩阵（#28-#36）：
    #28 GET  账号列表 → 学校/区县/市州/省级
    #29 POST 创建账号 → 学校/区县/市州/省级
    #30 GET  账号详情 → 学校/区县/市州/省级
    #31 PUT  修改账号 → 学校/区县/市州/省级
    #32 DELETE 删除账号 → 学校/区县/市州/省级
    #33 POST {id}/reset-password/ → 学校/区县/市州/省级
    #34 POST batch-create/ → 学校
    #35 POST batch-import/ → 学校/省级
    #36 GET  {id}/materials/ → 教师/学校
"""
from django.db import IntegrityError
from django.db.models import Q
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.classroom.models import APPROVED, ClassRoom
from apps.common.exceptions import ApiException
from apps.common.permissions import has_role
from apps.common.response import ApiResponse
from apps.common.scopes import filter_by_scope, get_descendant_region_ids
from apps.common.views import BaseViewSet
from apps.org.models import Region
from apps.users.models import User
from apps.users.serializers import (
    AccountManageSerializer,
    BatchCreateAccountSerializer,
    BatchImportAccountSerializer,
    UserSerializer,
    validate_role_creation,
)


class AccountViewSet(BaseViewSet):
    """统一账号管理（role 参数化 User 资源）。"""

    queryset = User.objects.filter(is_active=True)
    serializer_class = AccountManageSerializer
    search_fields = ["username", "real_name", "student_no", "phone"]
    ordering_fields = ["id", "date_joined"]

    # -------------------- 权限 --------------------

    def get_permissions(self):
        if self.action == "materials":
            return [has_role(User.ROLE_TEACHER, User.ROLE_SCHOOL)()]
        if self.action == "batch_import":
            # 教师端「外校学生导入」需要批量导入学生
            return [has_role(User.ROLE_TEACHER, User.ROLE_SCHOOL, User.ROLE_PROVINCE)()]
        if self.action == "batch_create":
            return [has_role(User.ROLE_SCHOOL)()]
        # 教师可查看/操作自己所带班级的学生（范围由 get_queryset 收敛）
        if self.action in ("list", "retrieve", "reset_password"):
            return [has_role(
                User.ROLE_TEACHER, User.ROLE_SCHOOL, User.ROLE_DISTRICT,
                User.ROLE_CITY, User.ROLE_PROVINCE,
            )()]
        return [has_role(User.ROLE_SCHOOL, User.ROLE_DISTRICT, User.ROLE_CITY, User.ROLE_PROVINCE)()]

    # -------------------- User 软删除用 is_active --------------------

    def perform_destroy(self, instance):
        """User 模型无 is_deleted 字段，用 is_active=False 做软删。"""
        instance.is_active = False
        instance.save(update_fields=["is_active"])

    # -------------------- 数据隔离 --------------------

    def get_queryset(self):
        qs = super().get_queryset()
        # 按 role 过滤
        role = self.request.query_params.get("role")
        if role:
            qs = qs.filter(role=role)
        # 按账号/学籍号过滤
        keyword = self.request.query_params.get("keyword")
        if keyword:
            qs = qs.filter(
                Q(username__icontains=keyword)
                | Q(student_no__icontains=keyword)
                | Q(real_name__icontains=keyword)
            )
        # 按是否市直属过滤（市直属学校账号：role=school 且所属学校 is_directly_affiliated）
        directly = self.request.query_params.get("directly_affiliated")
        if directly is not None:
            qs = qs.filter(school__is_directly_affiliated=directly in ("1", "true", "True"))
        # 按行政区过滤：region / district / city 任传其一，自动展开为该区划及下级
        region_param = (
            self.request.query_params.get("region")
            or self.request.query_params.get("district")
            or self.request.query_params.get("city")
        )
        if region_param:
            try:
                region = Region.objects.filter(pk=region_param, is_deleted=False).first()
            except (ValueError, TypeError):
                region = None
            if region is None:
                return qs.none()
            region_ids = get_descendant_region_ids(region)
            qs = qs.filter(
                Q(region_id__in=region_ids) | Q(school__region_id__in=region_ids),
            ).distinct()
        # 教师：仅自己所带班级（班主任 / 已通过科任）中审核通过的学生
        if self.request.user.role == User.ROLE_TEACHER:
            classes = ClassRoom.objects.filter(
                Q(head_teacher=self.request.user)
                | Q(
                    teachers__teacher=self.request.user,
                    teachers__status=APPROVED,
                    teachers__is_deleted=False,
                ),
                is_deleted=False,
            )
            return qs.filter(
                role=User.ROLE_STUDENT,
                class_memberships__klass__in=classes,
                class_memberships__status=APPROVED,
                class_memberships__is_deleted=False,
            ).distinct()
        # 按 scope 收敛
        qs = filter_by_scope(qs, self.request.user, school_field="school", region_field="region")
        return qs

    # -------------------- #33 重置密码 --------------------

    @action(detail=True, methods=["post"], url_path="reset-password")
    def reset_password(self, request, pk=None):
        """后台重置指定账号密码。"""
        user = self.get_object()
        new_password = request.data.get("new_password", "123456")
        user.set_password(new_password)
        user.save()
        return ApiResponse({"new_password": new_password}, message="密码已重置")

    # -------------------- #34 批量创建 --------------------

    @action(detail=False, methods=["post"], url_path="batch-create")
    def batch_create(self, request):
        """批量创建账号（按前缀 + 序号生成）。"""
        ser = BatchCreateAccountSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        school = data.get("school")
        region = data.get("region")
        count = data["count"]
        prefix = data["prefix"]
        role = data["role"]
        # 防越权：学校端只能批量创建教师 / 学生
        validate_role_creation(request.user, role)
        default_pwd = data.get("default_password", "123456")
        real_names = data.get("real_names") or []

        created = []
        for i in range(1, count + 1):
            username = f"{prefix}{i:03d}"
            real_name = real_names[i - 1] if i - 1 < len(real_names) else ""
            defaults = {
                "role": role,
                "school": school,
                "region": region,
                "real_name": real_name,
            }
            # 教职工账号：生成的 username 同时作为职工编号（学生不设）
            if role != User.ROLE_STUDENT:
                defaults["staff_no"] = username
            user, new = User.objects.get_or_create(username=username, defaults=defaults)
            if new:
                user.set_password(default_pwd)
                user.save()
                created.append(username)

        return ApiResponse(
            {"created": len(created), "usernames": created[:20]},
            message=f"批量创建完成，成功 {len(created)} 个",
        )

    # -------------------- #35 批量导入 --------------------

    @action(detail=False, methods=["post"], url_path="batch-import")
    def batch_import(self, request):
        """批量导入账号（接 Excel/CSV 解析后的 items 数组）。"""
        ser = BatchImportAccountSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        role = ser.validated_data["role"]
        # 防越权：批量导入仅限创建学生账号（外校学生导入）
        validate_role_creation(request.user, role)
        items = ser.validated_data["items"]

        created = 0
        skipped = 0
        errors = []
        results = []
        for idx, item in enumerate(items):
            username = (item.get("username") or "").strip()
            real_name = item.get("real_name") or ""
            if not username:
                # 缺账号：计入 errors（失败），不计入 skipped
                errors.append({"index": idx, "username": "", "reason": "缺少账号"})
                results.append({
                    "index": idx,
                    "username": "",
                    "real_name": real_name,
                    "status": "error",
                    "reason": "缺少账号",
                })
                continue
            if User.objects.filter(username=username, is_active=True).exists():
                skipped += 1
                results.append({
                    "index": idx,
                    "username": username,
                    "real_name": real_name,
                    "status": "skipped",
                    "reason": "账号已存在",
                })
                continue
            try:
                user = User.objects.create(
                    username=username,
                    role=role,
                    real_name=real_name,
                    phone=item.get("phone", ""),
                    student_no=item.get("student_no", ""),
                    staff_no=item.get("staff_no", ""),
                    school_id=item.get("school"),
                    region_id=item.get("region"),
                )
                password = item.get("password", "123456")
                user.set_password(password)
                user.save()
            except IntegrityError:
                # 单条创建失败不中断整批，记为 error
                errors.append({
                    "index": idx, "username": username,
                    "reason": "创建失败：账号可能已存在",
                })
                results.append({
                    "index": idx,
                    "username": username,
                    "real_name": real_name,
                    "status": "error",
                    "reason": "创建失败：账号可能已存在",
                })
                continue
            created += 1
            results.append({
                "index": idx,
                "username": username,
                "real_name": real_name,
                "status": "created",
                "reason": "",
            })

        return ApiResponse(
            {"created": created, "skipped": skipped, "errors": errors, "results": results},
            message=f"导入完成：成功 {created} 个，跳过 {skipped} 个，失败 {len(errors)} 个",
        )

    # -------------------- #36 下载身份材料 --------------------

    @action(detail=True, methods=["get"], url_path="materials")
    def materials(self, request, pk=None):
        """查询学生身份材料（学籍号、学校、班级等汇总信息）。"""
        user = self.get_object()
        if user.role != User.ROLE_STUDENT:
            raise ApiException("仅学生有身份材料")

        # 查已通过的班级
        from apps.classroom.models import ClassStudent, APPROVED
        classes = ClassStudent.objects.filter(
            student=user, status=APPROVED, is_deleted=False,
        ).select_related("klass", "klass__school")

        class_list = [
            {
                "class_id": cs.klass.id,
                "class_name": cs.klass.name,
                "class_code": cs.klass.code,
                "school_name": cs.klass.school.name if cs.klass.school else "",
            }
            for cs in classes
        ]

        data = {
            "user_id": user.id,
            "username": user.username,
            "real_name": user.real_name,
            "student_no": user.student_no,
            "phone": user.phone,
            "school": user.school.name if user.school else "",
            "region": user.region.name if user.region else "",
            "classes": class_list,
        }
        return ApiResponse(data)
