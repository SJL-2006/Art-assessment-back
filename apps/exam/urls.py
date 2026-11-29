"""exam 模块路由。

B 域：papers / paper-questions / publishes（views.py）
C 域：作答、判分评分、成绩、学生结果、统计、证书
     （answer_views / score_views / student_views / stats_views / certificate_views）
补丁：practice（B）、fun-contents（C）、cert-uploads（C）
"""
import logging

from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.exam import (
    answer_views,
    backfill_views,
    certificate_views,
    practice_views,
    score_views,
    stats_views,
    student_views,
    views,
)

log = logging.getLogger(__name__)

router = DefaultRouter()
# ---- B 域 ----
router.register("papers", views.PaperViewSet, basename="paper")
router.register("paper-questions", views.PaperQuestionViewSet, basename="paper_question")
router.register("publishes", views.PaperPublishViewSet, basename="publish")
# ---- C 域 ----
router.register("answer-sheets", answer_views.AnswerSheetViewSet, basename="answer_sheet")
router.register("my-assessments", answer_views.MyAssessmentViewSet, basename="my_assessment")
router.register("my-scores", student_views.MyScoresViewSet, basename="my_score")
router.register("certificates", certificate_views.CertificateViewSet, basename="certificate")
router.register("extracurricular", student_views.ExtracurricularViewSet, basename="extracurricular")
# 保留答题记录的 AI 评分入口
router.register("answers", views.AnswerViewSet, basename="answer")
# ---- 学生练习测评 ----
router.register("practice", practice_views.PracticeViewSet, basename="practice")

# ---- 补丁路由：B/C 视图类就绪后自动注册，未就绪时跳过不阻塞启动 ----
try:
    router.register("fun-contents", views.FunContentViewSet, basename="fun_content")
except AttributeError:
    log.warning("exam.views.FunContentViewSet 尚未实现，fun-contents 路由未注册")

try:
    router.register("cert-uploads", student_views.StudentCertificateViewSet, basename="cert_upload")
except AttributeError:
    log.warning("exam.student_views.StudentCertificateViewSet 尚未实现，cert-uploads 路由未注册")

urlpatterns = [
    # 年级字典（测评发布等下拉使用）
    path("grades/", views.GradeOptionsView.as_view(), name="grade_options"),
    # 判分与评分
    path("scores/template/", score_views.ScoreTemplateView.as_view(), name="score_template"),
    path("scores/import/", score_views.ScoreImportView.as_view(), name="score_import"),
    path("scores/supplement/", score_views.ScoreSupplementView.as_view(), name="score_supplement"),
    # 教师/学校查看学生数据
    path(
        "students/<int:student_id>/extracurricular/",
        score_views.StudentExtracurricularView.as_view(),
        name="student_extracurricular",
    ),
    path("students/<int:student_id>/scores/", score_views.StudentScoresView.as_view(), name="student_scores"),
    path(
        "students/<int:student_id>/scores/daily/",
        score_views.StudentDailyScoreView.as_view(),
        name="student_daily_score",
    ),
    path(
        "students/<int:student_id>/scores/export/",
        score_views.StudentScoresExportView.as_view(),
        name="student_scores_export",
    ),
    path(
        "students/<int:student_id>/certificates/",
        certificate_views.StudentCertificateView.as_view(),
        name="student_certificates",
    ),
    path(
        "students/<int:student_id>/certificates/export/",
        certificate_views.StudentCertificateExportView.as_view(),
        name="student_certificates_export",
    ),
    # 学生成长曲线
    path("my-growth/", student_views.MyGrowthView.as_view(), name="my_growth"),
    # 学生查看班级测评信息
    path(
        "my-class/assessments/",
        student_views.MyClassAssessmentView.as_view(),
        name="my_class_assessments",
    ),
    # 测评补录台账（B01-B12）
    path("backfills/", backfill_views.BackfillListCreateView.as_view(), name="backfill_list"),
    path("backfills/launch-exam/", backfill_views.BackfillLaunchExamView.as_view(), name="backfill_launch_exam"),
    path("backfills/stats/", backfill_views.BackfillStatsView.as_view(), name="backfill_stats"),
    path("backfills/options/", backfill_views.BackfillOptionsView.as_view(), name="backfill_options"),
    path("backfills/export/", backfill_views.BackfillExportView.as_view(), name="backfill_export"),
    path("backfills/direct/", backfill_views.BackfillDirectView.as_view(), name="backfill_direct"),
    path("backfills/<int:pk>/", backfill_views.BackfillDetailView.as_view(), name="backfill_detail"),
    path(
        "backfills/<int:pk>/verify/",
        backfill_views.BackfillVerifyView.as_view(),
        name="backfill_verify",
    ),
    path(
        "backfills/<int:pk>/score/",
        backfill_views.BackfillScoreView.as_view(),
        name="backfill_score",
    ),
    path(
        "backfills/<int:pk>/approve/",
        backfill_views.BackfillApproveView.as_view(),
        name="backfill_approve",
    ),
    path(
        "backfills/<int:pk>/reject/",
        backfill_views.BackfillRejectView.as_view(),
        name="backfill_reject",
    ),
    path(
        "backfills/<int:pk>/withdraw/",
        backfill_views.BackfillWithdrawView.as_view(),
        name="backfill_withdraw",
    ),
    # 数据统计
    path("stats/assessment/", stats_views.StatsAssessmentView.as_view(), name="stats_assessment"),
    path(
        "stats/assessment/export/",
        stats_views.StatsAssessmentExportView.as_view(),
        name="stats_assessment_export",
    ),
    path(
        "stats/participation/export/",
        stats_views.ParticipationExportView.as_view(),
        name="stats_participation_export",
    ),
    # 教师视角：答卷列表 / 详情 / 打分
    path(
        "teacher/answer-sheets/",
        score_views.TeacherAnswerSheetListView.as_view(),
        name="teacher_answer_sheet_list",
    ),
    path(
        "teacher/answer-sheets/<int:sheet_id>/",
        score_views.TeacherAnswerSheetDetailView.as_view(),
        name="teacher_answer_sheet_detail",
    ),
    path(
        "teacher/answer-sheets/<int:sheet_id>/score/",
        score_views.TeacherAnswerSheetScoreView.as_view(),
        name="teacher_answer_sheet_score",
    ),
    # 教师视角：课外材料审核（按教师任教学科隔离）
    path(
        "extracurricular/review/",
        score_views.ExtracurricularReviewListView.as_view(),
        name="extracurricular_review_list",
    ),
    path(
        "extracurricular/<int:pk>/review/",
        score_views.ExtracurricularReviewItemView.as_view(),
        name="extracurricular_review",
    ),
    # 教师视角：课外材料审核（旧版接口，保留兼容）
    path(
        "teacher/extracurricular/",
        score_views.TeacherExtracurricularListView.as_view(),
        name="teacher_extracurricular_list",
    ),
    path(
        "teacher/extracurricular/<int:pk>/review/",
        score_views.TeacherExtracurricularReviewView.as_view(),
        name="teacher_extracurricular_review",
    ),
] + router.urls
