from django.apps import AppConfig


class MaintenanceConfig(AppConfig):
    name = "maintenance"

    def ready(self):
        from . import actions, assetsettings, cmms, errorlog, procedures, types  # noqa: F401  (register the maintenance commands)
