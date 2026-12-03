# -*- coding: utf-8 -*-
from django.urls import path

from . import views

app_name = "trackers"

urlpatterns = [
    path("trackers/", views.TrackerList.as_view(), name="list"),
    path("trackers/new/", views.TrackerEdit.as_view(), name="add"),
    path("trackers/<slug:slug>/", views.TrackerDetail.as_view(), name="detail"),
    path("trackers/<slug:slug>/edit/", views.TrackerEdit.as_view(), name="edit"),
    path("trackers/<slug:slug>/log/", views.EntryEdit.as_view(), name="entry-add"),
    path(
        "trackers/entries/<uuid:pk>/edit/",
        views.EntryEdit.as_view(),
        name="entry-update",
    ),
    path(
        "trackers/entries/<uuid:pk>/delete/",
        views.EntryDelete.as_view(),
        name="entry-delete",
    ),
    path(
        "trackers/entries/<uuid:pk>/attachment/",
        views.EntryAttachment.as_view(),
        name="entry-attachment",
    ),
]
