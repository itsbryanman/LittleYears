# -*- coding: utf-8 -*-
from django.urls import path

from . import views

app_name = "events"

urlpatterns = [
    path("sw.js", views.service_worker, name="service-worker"),
    path("offline/", views.offline, name="offline"),
    path("sync/review/", views.ReviewOffline.as_view(), name="review"),
]
