# -*- coding: utf-8 -*-
from django.urls import path

from . import views

app_name = "care"

urlpatterns = [
    path("care/", views.CareHome.as_view(), name="home"),
    path("care/tasks/", views.TaskList.as_view(), name="tasks"),
    path("care/tasks/add/", views.TaskEdit.as_view(), name="task-add"),
    path("care/tasks/<int:pk>/", views.TaskEdit.as_view(), name="task-update"),
    path(
        "care/tasks/<int:pk>/complete/",
        views.TaskComplete.as_view(),
        name="task-complete",
    ),
    path("care/routines/", views.RoutineList.as_view(), name="routines"),
    path("care/routines/add/", views.RoutineEdit.as_view(), name="routine-add"),
    path(
        "care/routines/<int:pk>/edit/",
        views.RoutineEdit.as_view(),
        name="routine-update",
    ),
    path("care/routines/<int:pk>/", views.RoutineRunView.as_view(), name="routine-run"),
    path("care/automations/", views.RuleList.as_view(), name="rules"),
    path("care/automations/add/", views.RuleEdit.as_view(), name="rule-add"),
    path("care/automations/<int:pk>/", views.RuleDetail.as_view(), name="rule-detail"),
    path(
        "care/automations/<int:pk>/edit/", views.RuleEdit.as_view(), name="rule-update"
    ),
    path("care/handovers/", views.HandoverList.as_view(), name="handovers"),
    path("care/handovers/new/", views.HandoverCreate.as_view(), name="handover-add"),
    path(
        "care/handovers/<int:pk>/",
        views.HandoverDetail.as_view(),
        name="handover-detail",
    ),
    path("care/inbox/", views.Inbox.as_view(), name="inbox"),
]
