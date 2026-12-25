from django.urls import path, re_path

from fuelroute.views import MapView, RouteView

urlpatterns = [
    path("", MapView.as_view(), name="map"),
    path("api/route/", RouteView.as_view(), name="route"),
    re_path(r"^api/route$", RouteView.as_view()),  # POST cannot follow a slash redirect
]
handler404 = "fuelroute.views.not_found"
