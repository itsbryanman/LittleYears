# -*- coding: utf-8 -*-
from django.urls import path

from . import views

app_name = "family"

urlpatterns = [
    path("household/", views.Household.as_view(), name="household"),
    path(
        "household/members/<int:pk>/",
        views.MembershipUpdate.as_view(),
        name="membership-update",
    ),
    path(
        "household/invitations/add/",
        views.InvitationAdd.as_view(),
        name="invitation-add",
    ),
    path(
        "household/invitations/<uuid:pk>/revoke/",
        views.InvitationRevoke.as_view(),
        name="invitation-revoke",
    ),
    path("household/audit/", views.AuditLog.as_view(), name="audit-log"),
    path("invite/<str:token>/", views.Redeem.as_view(), name="redeem"),
    path("preferences/", views.SettingsHome.as_view(), name="settings"),
]
