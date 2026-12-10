from django.urls import path

from .views import ProductDocumentIngestView

urlpatterns = [
    path("products/", ProductDocumentIngestView.as_view(), name="nextcloud_ingest_products"),
]
