"""Entry point for the dedicated CODESYS process started by apply.ps1."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from codesys_git.codesys_apply import apply_session

apply_session(os.environ["CODESYS_GIT_APPLY_SESSION"])
