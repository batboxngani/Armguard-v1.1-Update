from django.urls import include, path, re_path

from armguard.urls import urlpatterns as _server_urls

from .views import media_file

urlpatterns = [
    path('local/', include('armguard.offline.urls')),
    re_path(r'^media/(?P<path>.*)$', media_file, name='offline-media'),
    *_server_urls,
]
handler404 = 'django.views.defaults.page_not_found'
handler500 = 'django.views.defaults.server_error'
