"""Prepare an offline export from a dedicated copy and verify its output."""
from __future__ import print_function

import os
import traceback

from .apply_io import _checked_absolute, _contains, _write_new, new_directory_path
from .tree_package import confined_path, digest, json_bytes, load_package, read_bytes, read_json
from .tree_plan import build_plan

MARKER = b"CODESYS_TREE_EXPORT_FINISHED"


def prepare_export(project_path, output):
    source = _checked_absolute(project_path)
    if not source.lower().endswith(".project") or not os.path.isfile(source):
        raise ValueError("Export requires an existing .project file: " + source)
    destination = new_directory_path(output)
    stage = new_directory_path(destination + ".partial")
    if _contains(destination, source) or _contains(stage, source):
        raise ValueError("Export destination must be separate from the source project")
    # Opening a project can create name-based IDE sidecars. Keep them away
    # from both the original project and the exported tree.
    for relative in ("copy/source.project", "copy/source_project.precompilecache",
                     "tree.partial/project.json", "native.export", "session.json",
                     "export.json", "launch.json", "stdout.log", "stderr.log"):
        confined_path(stage, relative)
    raw = read_bytes(source)
    if not raw:
        raise ValueError("Export source project is empty: " + source)
    session = {"source": source, "sha256": digest(raw), "staging": stage,
               "destination": destination}
    os.mkdir(stage)
    os.mkdir(confined_path(stage, "copy"))
    _write_new(confined_path(stage, "copy/source.project"), raw)
    _write_new(confined_path(stage, "session.json"), json_bytes(session))
    _check_project_bytes(stage, session)
    return {"status": "prepared_for_export", "staging": stage}


def _check_project_bytes(stage, session):
    for path in (_checked_absolute(session["source"]), confined_path(stage, "copy/source.project")):
        if digest(read_bytes(path)) != session["sha256"]:
            raise ValueError("Project bytes changed during export: " + path)


def _load_session(session_path):
    session_path = _checked_absolute(session_path)
    session = read_json(session_path)
    stage = session["staging"]
    if (stage != session["destination"] + ".partial" or
            session_path != confined_path(stage, "session.json")):
        raise ValueError("Invalid export session location")
    return stage, session


def export_session(session_path):
    from System import Environment
    from System.Diagnostics import Process
    from scriptengine import projects
    from .apply_contract import TRANSIENT_TYPES, needs_project_snapshot
    from .codesys_apply import check_diagnostics, clear_messages, messages
    from .codesys_export import export_tree, scan

    stage, session = _load_session(session_path)
    report = {"status": "failed", "full_restoration_proven": False}
    try:
        version = str(Process.GetCurrentProcess().MainModule.FileVersionInfo.FileVersion)
        if version != "3.5.21.40" or "--profile=CODESYS V3.5 SP21 Patch 4" not in list(Environment.GetCommandLineArgs()):
            raise ValueError("Export requires CODESYS V3.5 SP21 Patch 4 (3.5.21.40)")
        if list(projects.all):
            raise ValueError("Export requires a dedicated CODESYS instance with no open project")
        _check_project_bytes(stage, session)
        report["startup_messages"] = messages()
        check_diagnostics(report["startup_messages"])
        clear_messages()
        project = projects.open(confined_path(stage, "copy/source.project"))
        if project is None:
            raise ValueError("CODESYS did not open the export copy")
        try:
            report["open_messages"] = messages()
            check_diagnostics(report["open_messages"])
            clear_messages()
            observation = scan(project)
            records = observation[0]
            snapshot = (read_bytes(confined_path(stage, "copy/source.project"))
                        if needs_project_snapshot(record for record in records
                                                  if record["type_guid"] not in TRANSIENT_TYPES) else None)
            tree, diagnostics = export_tree(project, confined_path(stage, "tree"),
                                            confined_path(stage, "native.export"), snapshot, observation)
            report["export_messages"] = messages()
            check_diagnostics(report["export_messages"])
            report["diagnostics"] = diagnostics
        finally:
            project.close()
        _check_project_bytes(stage, session)
        if build_plan(tree)["status"] != "no_changes":
            raise ValueError("Export tree is not a fresh baseline")
        report.update(status="exported_pending_checks", project_sha256=session["sha256"],
                      runtime_version=version, tree_fingerprint=tree["fingerprint"])
    except Exception:
        report["exception"] = traceback.format_exc()
        report["failure_messages"] = messages()
        raise
    finally:
        _write_new(confined_path(stage, "export.json"), json_bytes(report))
    print(MARKER.decode("ascii"))


def finish_export(session_path):
    stage, session = _load_session(session_path)
    destination = new_directory_path(session["destination"])
    launch = read_json(confined_path(stage, "launch.json"))
    report = read_json(confined_path(stage, "export.json"))
    if (launch.get("status") != "process_finished" or type(launch.get("exit_code")) is not int or
            launch["exit_code"] != 0 or launch.get("version") != "3.5.21.40" or
            launch.get("profile") != "CODESYS V3.5 SP21 Patch 4" or
            report.get("status") != "exported_pending_checks" or
            report.get("runtime_version") != launch["version"] or
            report.get("project_sha256") != session["sha256"] or
            MARKER not in read_bytes(confined_path(stage, "stdout.log")).splitlines()):
        raise ValueError("Export requires a successful dedicated CODESYS run: " + stage)
    tree = load_package(confined_path(stage, "tree"))
    if (tree["fingerprint"] != report.get("tree_fingerprint") or
            tree["project"]["baseline_sha256"] != digest(read_bytes(confined_path(stage, "native.export"))) or
            build_plan(tree)["status"] != "no_changes"):
        raise ValueError("Export tree differs from the checked IDE export: " + stage)
    _check_project_bytes(stage, session)
    os.rename(stage, destination)
    return {"status": "exported", "tree": confined_path(destination, "tree"),
            "report": confined_path(destination, "export.json"), "tree_fingerprint": tree["fingerprint"],
            "api_objects_absent_from_xml": report["diagnostics"]["unserialized_objects"],
            "source_and_copy_unchanged": True, "full_restoration_proven": False}
