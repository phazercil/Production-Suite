from django.apps import AppConfig


class MaintenanceConfig(AppConfig):
    name = "maintenance"

    def ready(self):
        from . import actions, cmms, types  # noqa: F401  (register the request, inventory, work-order and equipment type commands)
