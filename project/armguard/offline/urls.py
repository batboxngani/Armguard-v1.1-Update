from django.urls import path

from . import views

app_name = 'offline'
urlpatterns = [
    path('', views.status, name='status'),
    path('setup/', views.setup, name='setup'),
    path('sync/', views.sync_now, name='sync'),
    path('alive/', views.alive, name='alive'),
    path('quit/', views.quit_app, name='quit'),
]
