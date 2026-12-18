"""VeriPilot core: the project loader shared by lint, regress and autofix."""

from core.project import Project, Written, load_project

__all__ = ["Project", "Written", "load_project"]
