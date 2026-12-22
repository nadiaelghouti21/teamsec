from django.urls import path

from adapter import views


urlpatterns = [
    path("api/sync", views.sync),
    path("api/data", views.data),
    path("api/profiling", views.profiling),
]
