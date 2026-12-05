"""Command dispatch for the installed IronPython host; no CODESYS imports."""
import json
import os
import sys
import unittest


def required(request, key):
    value = request.get(key)
    if not value:
        raise ValueError("Missing command argument: " + key)
    return value


def write_result(path, value, package_root):
    from .tree_package import json_bytes, confined_path
    path = os.path.abspath(path)
    root = os.path.normcase(os.path.abspath(package_root))
    if os.path.normcase(path).startswith(root + os.sep):
        raise ValueError("Plan/report destination must be outside the package: " + path)
    confined_path(os.path.dirname(path), os.path.basename(path))
    if os.path.lexists(path):
        raise ValueError("Report destination already exists: " + path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(json_bytes(value))


def run_request(request):
    action = required(request, "action")
    if action == "test":
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        suite = unittest.TestLoader().discover(os.path.join(root, "tests"), pattern="test_tree*.py", top_level_dir=root)
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
        if not result.wasSuccessful() or not result.testsRun:
            raise RuntimeError("Tree unit tests failed or no tests were discovered")
        return {"tests_passed": result.testsRun, "codesys_started": False}
    if action == "prepareapply":
        from .apply_io import begin_application
        session = begin_application(required(request, "package"), required(request, "plan_file"),
                                    required(request, "output"), request.get("expected_fingerprint"),
                                    request.get("expected_plan_hash"))
        write_result(os.path.join(session["staging"], "session.json"), session, session["package"]["root"])
        return {"status": "prepared_for_ide", "staging": session["staging"],
                "operations": len(session["prepared"]["operations"]), "codesys_started": False}
    if action == "publishapply":
        from .apply_publish import publish_verified_session
        return publish_verified_session(required(request, "session_file"))
    if action == "review":
        from .project_review import review
        return review(required(request, "package"), required(request, "output"))
    if action == "result":
        from .project_result import inspect_result
        return inspect_result(required(request, "package"))
    if action == "prepareexport":
        from .project_export import prepare_export
        return prepare_export(required(request, "package"), required(request, "output"))
    if action == "finishexport":
        from .project_export import finish_export
        return finish_export(required(request, "session_file"))
    from .tree_package import load_package
    from .tree_plan import build_plan, verify_plan
    package = load_package(required(request, "package"))
    if action == "validate":
        result = {"status": "valid_package", "objects": len(package["objects"]),
                  "fingerprint": package["fingerprint"], "codesys_started": False}
    elif action == "plan":
        result = build_plan(package)
    elif action == "verifyplan":
        from .tree_package import read_json
        plan = read_json(required(request, "plan_file"))
        verify_plan(plan, package)
        result = {"status": "plan_current", "fingerprint": package["fingerprint"], "applies_to_codesys": False}
    elif action in ("rename", "move"):
        from .tree_commands import prepare_change
        output = required(request, "output")
        value = required(request, "name" if action == "rename" else "parent_guid")
        return prepare_change(package["root"], output, required(request, "object_guid"), action, value)
    else:
        raise ValueError("Unknown tree command: " + action)
    if request.get("output"):
        write_result(request["output"], result, package["root"])
    return result
