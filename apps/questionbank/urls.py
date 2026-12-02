from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.questionbank import views

router = DefaultRouter()
router.register("courses", views.CourseViewSet, basename="course")
router.register("chapters", views.ChapterViewSet, basename="chapter")
router.register("questions", views.QuestionViewSet, basename="question")
router.register("resources", views.ResourceViewSet, basename="resource")

urlpatterns = [
    # 题型字典（组卷/题库下拉使用）
    path("question-types/", views.QuestionTypeOptionsView.as_view(), name="question-types"),
]
urlpatterns += router.urls
