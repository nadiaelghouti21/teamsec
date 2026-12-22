from django.urls import path

from adapter import views


urlpatterns = [
    path("", views.index),
    path("ui", views.index),
    path("api/sync", views.sync),
    path("api/data", views.data),
    path("api/profiling", views.profiling),
]
