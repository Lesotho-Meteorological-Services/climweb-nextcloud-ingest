from django.urls import include, path

from climweb.base.registries import Plugin


class NextcloudIngestPlugin(Plugin):
    type = "climweb_nextcloud_ingest"

    def get_urls(self):
        from . import urls

        return [path("api/nextcloud-ingest/", include(urls))]
