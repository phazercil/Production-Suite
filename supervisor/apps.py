from django.apps import AppConfig


class SupervisorConfig(AppConfig):
    name = "supervisor"

    def ready(self):
        from hmi import dropouts  # noqa: F401

        from . import build, edit, raci, rejoin, review  # noqa: F401  (registers the history correction and builder commands with the engine)
