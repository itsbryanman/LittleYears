# -*- coding: utf-8 -*-
from django.urls import path

from . import views

app_name = "integrations"

urlpatterns = [
    path("integrations/", views.Status.as_view(), name="status"),
    path("integrations/<slug:slug>/", views.Configure.as_view(), name="configure"),
]
