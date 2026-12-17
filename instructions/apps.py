from django.apps import AppConfig


class InstructionsConfig(AppConfig):
    name = "instructions"
    verbose_name = "Work instructions"

    def ready(self):
        from . import cmds, skills  # noqa: F401  (registers the work-instruction and skills commands with the engine)
