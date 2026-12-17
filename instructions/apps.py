from django.apps import AppConfig


class InstructionsConfig(AppConfig):
    name = "instructions"
    verbose_name = "Work instructions"

    def ready(self):
        from . import cmds, skills, troubleshoot  # noqa: F401  (registers the work-instruction, skills and troubleshooting commands)
