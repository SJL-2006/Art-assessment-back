"""组织架构视图（行政区 Region + 学校 School）。

权限矩阵（对照接口文档）：
    Region：GET 学校/区县/市州/省级可查；POST/PUT 市州/省级可写；DELETE 仅省级
    School：区县/市州/省级 CRUD 全部
数据隔离：非省级角色自动通过 filter_by_scope 收敛查询范围。
"""
from rest_framework import permissions

from apps.common.permissions import has_role
from apps.common.scopes import filter_by_scope, get_descendant_region_ids
from apps.common.views import BaseViewSet
from apps.org.models import Region, School
from apps.org.serializers import RegionSerializer, SchoolSerializer
from apps.users.models import User


class RegionViewSet(BaseViewSet):
    """行政区 CRUD。

    #7 GET  列表 → 学校/区县/市州/省级
    #8 POST 新增 → 市州/省级
    #9 GET  详情 → 学校/区县/市州/省级
    #10 PUT 修改 → 市州/省级
    #11 DELETE 删除 → 仅省级
    """

    queryset = Region.objects.all()
    serializer_class = RegionSerializer
    search_fields = ["name", "code"]
    ordering_fields = ["id", "level"]

    def get_permissions(self):
        # 读操作：学校/区县/市州/省级都可
        if self.action in ("list", "retrieve"):
            return [has_role(User.ROLE_SCHOOL, User.ROLE_DISTRICT, User.ROLE_CITY, User.ROLE_PROVINCE)()]
        # 写操作：POST/PUT 市州/省级；DELETE 仅省级
        if self.action == "destroy":
            return [has_role(User.ROLE_PROVINCE)()]
        return [has_role(User.ROLE_CITY, User.ROLE_PROVINCE)()]

    def get_queryset(self):
        qs = super().get_queryset()
        # 按 level 查询参数过滤
        level = self.request.query_params.get("level")
        if level:
            qs = qs.filter(level=level)
        # 按当前用户 scope 收敛：省级看全部，其余角色看自己辖区及下级
        # 注意：Region 模型自身就是行政区，不能用 filter_by_scope 的 region/school 字段收敛
        user = self.request.user
        if user.is_superuser or user.role in (User.ROLE_PROVINCE, User.ROLE_QB_ADMIN):
            return qs
        if user.region_id is None:
            return qs.none()
        return qs.filter(id__in=get_descendant_region_ids(user.region))


class SchoolViewSet(BaseViewSet):
    """学校 CRUD。

    #12-16 区县/市州/省级 CRUD 全部。
    """

    queryset = School.objects.all()
    serializer_class = SchoolSerializer
    search_fields = ["name", "code"]
    ordering_fields = ["id"]

    def get_permissions(self):
        # 教师读学校列表：学生导入时需选择归属学校
        # 学校管理员读：控制台展示本校详情
        if self.action in ("list", "retrieve"):
            return [has_role(
                User.ROLE_TEACHER, User.ROLE_SCHOOL, User.ROLE_DISTRICT,
                User.ROLE_CITY, User.ROLE_PROVINCE,
            )()]
        return [has_role(User.ROLE_DISTRICT, User.ROLE_CITY, User.ROLE_PROVINCE)()]

    def get_queryset(self):
        qs = super().get_queryset()
        # 按 region 查询参数过滤
        region = self.request.query_params.get("region")
        if region:
            qs = qs.filter(region_id=region)
        # 按是否市直属过滤
        directly = self.request.query_params.get("directly_affiliated")
        if directly is not None:
            qs = qs.filter(is_directly_affiliated=directly in ("1", "true", "True"))
        # 学校管理员只能看本校
        user = self.request.user
        if not user.is_superuser and getattr(user, "role", None) == User.ROLE_SCHOOL:
            return qs.filter(id=user.school_id) if user.school_id else qs.none()
        # 按当前用户 scope 收敛
        qs = filter_by_scope(qs, user, region_field="region", school_field=None)
        return qs
