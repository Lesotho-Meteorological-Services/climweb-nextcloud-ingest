from django.apps import AppConfig


class NextcloudIngestConfig(AppConfig):
    name = "climweb_nextcloud_ingest"
    verbose_name = "Nextcloud Ingest"

    def ready(self):
        from climweb.base.registries import plugin_registry

        from .plugins import NextcloudIngestPlugin

        plugin_registry.register(NextcloudIngestPlugin())
