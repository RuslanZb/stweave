"""Entry point for the dedicated CODESYS process started by project.ps1."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from codesys_git.project_export import export_session

export_session(os.environ["CODESYS_GIT_EXPORT_SESSION"])
