# -*- coding: utf-8 -*-
from django.urls import path

from . import history, today, views

app_name = "dashboard"

urlpatterns = [
    path("today/", today.Today.as_view(), name="today"),
    path("today/log/", today.QuickLog.as_view(), name="quick-log"),
    path("today/undo/", today.Undo.as_view(), name="undo"),
    path("history/", history.History.as_view(), name="history"),
    path("dashboard/", views.Dashboard.as_view(), name="dashboard"),
    path(
        "children/<str:slug>/dashboard/",
        views.ChildDashboard.as_view(),
        name="dashboard-child",
    ),
]
