from django.urls import path

from . import views

app_name = 'localsync'

urlpatterns = [
    path('ping/', views.ping, name='ping'),
    path('lookups/', views.lookups, name='lookups'),
    path('sync/', views.sync, name='sync'),
    path('version/', views.version, name='version'),
    path('snapshot/', views.snapshot, name='snapshot'),
    path('media/', views.media, name='media'),
]
