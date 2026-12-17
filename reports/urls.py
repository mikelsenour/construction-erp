from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="reports_index"),
    path("dashboard/", views.portfolio, name="reports_portfolio"),
    path("dashboard/<int:project_id>/", views.project_dashboard, name="project_dashboard"),
    path("<slug:slug>/", views.run, name="reports_run"),
]