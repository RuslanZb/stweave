# -*- coding: utf-8 -*-
"""Offline CODESYS adapter for structural plans or ST edits.

An exception abandons the entire staging directory. Reverse operations are
deliberately not used as rollback: even a failed ScriptObject.move can mutate.
"""
from __future__ import print_function

import copy
import os
import traceback
import xml.etree.ElementTree as ET

from scriptengine import (NativeImportHandler, NativeImportResolve,
                          NativeImportResult, ObjectPermissionKind, projects, system)
from .apply_contract import prepare_application, validate_capture, validate_properties
from .apply_io import _write_new, assert_source_unchanged
from .codesys_export import ExportReporter, export_tree, read_st, scan, task_calls, write_observed_tree
from .model import TASK
from .native_guard import compare_native
from .tree_package import (PROJECT_SNAPSHOT, PROJECT_SNAPSHOT_HASH, confined_path, decode_json, digest,
                           json_bytes, load_package, package_matches, read_bytes, read_json)


class ImportHandler(NativeImportHandler):
    def __init__(self):
        self.events = []

    def conflict(self, name, existingObject, newguid):
        self.events.append({"kind": "conflict", "name": unicode(name)})
        return NativeImportResolve.cancel

    def progress(self, name, pastedObject, exception):
        self.events.append({"kind": "progress", "name": unicode(name),
                            "error": unicode(exception) if exception is not None else None})

    def skipped(self, name):
        self.events.append({"kind": "skipped", "path": [unicode(part) for part in name]})


def write_new(path, value):
    confined_path(os.path.dirname(path), os.path.basename(path))
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(json_bytes(value))


def messages():
    result = []
    for category in system.get_message_categories():
        for message in system.get_message_objects(category):
            result.append({"category": unicode(system.get_message_category_description(category)),
                           "severity": str(message.severity), "text": unicode(message.text)})
    return result


def clear_messages():
    for category in system.get_message_categories():
        system.clear_messages(category)


def check_diagnostics(observed):
    # These four installation errors also occur for an empty local project.
    # They are retained verbatim in the report; no library/compiler error is waived.
    known = set("The file '{0}' is missing in the repository for visual elements.  "
                "The repository with the problem is 'System', the profile ''.".format(name)
                for name in ("inputs", "repositoryinfo", "compileinfo", "System_App.app"))
    for item in observed:
        if item["severity"] not in ("Error", "FatalError", "Warning"):
            continue
        if (item["severity"] == "Error" and item["category"] == "Visualization Element Repository"
                and item["text"] in known):
            continue
        raise ValueError("Unaccepted IDE diagnostic: {0}: {1}".format(item["category"], item["text"]))


def rebuild(project):
    clear_messages()
    application = project.active_application
    if application is None:
        raise ValueError("Apply rebuild: no active application")
    application.rebuild()
    observed = messages()
    result = {"errors": sum(m["severity"] in ("Error", "FatalError") for m in observed),
              "warnings": sum(m["severity"] == "Warning" for m in observed), "messages": observed}
    if result["errors"] or result["warnings"]:
        raise ValueError("Apply rebuild requires zero errors and warnings: " + repr(result))
    return result


def native_export(project, path, roots=None):
    confined_path(os.path.dirname(path), os.path.basename(path))
    if os.path.lexists(path):
        raise ValueError("Native evidence already exists: " + path)
    reporter = ExportReporter()
    # Give the exporter its own list so it cannot change the traversal order.
    objects = project.get_children(False) if roots is None else list(roots)
    project.export_native(objects, path, recursive=True, reporter=reporter)
    if reporter.events:
        raise ValueError("Incomplete native evidence: " + repr(reporter.events))
    return read_bytes(path)


def read_permission_states(permission, groups):
    return dict((name, {"raw": str(permission.get_permission_state(group, False, False)),
                        "effective": str(permission.get_permission_state(group, True, True))})
                for name, group in groups)


def read_build_properties(obj):
    properties = {"effectively_excluded_from_build": bool(obj.effectively_excluded_from_build),
                  "exclusion_from_build_is_inherited": bool(obj.exclusion_from_build_is_inherited)}
    build = obj.build_properties
    properties["has_build_properties"] = build is not None
    if build is not None:
        for name in ("exclude_from_build", "external", "enable_system_call", "compiler_defines", "link_always"):
            valid = bool(getattr(build, name + "_is_valid"))
            properties[name + "_is_valid"] = valid
            if valid:
                value = getattr(build, name)
                properties[name] = unicode(value) if name == "compiler_defines" else bool(value)
    return properties


def capture(project, native, roots=None):
    entries = ET.fromstring(native).findall("./StructuredView/Single/List2[@Name='EntryList']/Single")
    ids = set(entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text for entry in entries)
    records, objects, observations = scan(project, roots)
    if len(ids) != len(entries) or ids - set(objects):
        raise ValueError("Capture: native/API object identities differ")
    result = {"objects": {}, "texts": {}, "task_calls": {}, "properties": {},
              "unserialized": [], "observations": observations}
    management = project.user_management
    groups = [(unicode(group.name), group) for group in management.groups]
    if len(groups) != 2 or set(name for name, group in groups) != set(("Owner", "Everyone")):
        raise ValueError("Capture supports only the measured default user management profile")
    kinds = tuple((name, getattr(ObjectPermissionKind, name))
                  for name in ("View", "Modify", "Remove", "AddRemoveChildren"))
    user_permissions = read_permission_states(management.get_user_management_permission(), groups)
    for node in records:
        key = node["guid"]
        if key not in ids:
            result["unserialized"].append(dict((field, node[field]) for field in ("name", "type_guid", "parent_guid")))
            continue
        obj = objects[key]
        text = read_st(obj, node["type_guid"])
        node["storage"] = "native_plus_text" if text else "native_only"
        result["objects"][key] = node
        result["texts"][key] = text
        properties = read_build_properties(obj)
        properties["permissions"] = dict(
            (name, read_permission_states(management.get_object_permission(obj, kind), groups)) for name, kind in kinds)
        properties["user_management_permissions"] = user_permissions
        result["properties"][key] = properties
        if node["type_guid"] == TASK:
            result["task_calls"][key] = task_calls(obj)
    return result, objects


def import_baseline(path, native_path, report):
    clear_messages()
    project = projects.create(path)
    handler = ImportHandler()
    try:
        outcome = project.import_native(filename=native_path, handler=handler)
        report.update({"result": str(outcome), "events": handler.events, "messages": messages()})
        if outcome != NativeImportResult.ok or any(
                event["kind"] != "progress" or event["error"] is not None for event in handler.events):
            raise ValueError("Apply import incomplete; see import events")
        check_diagnostics(report["messages"])
        return project
    except Exception:
        project.close()
        raise


def open_snapshot(path, package, report):
    raw = read_bytes(confined_path(package["root"], PROJECT_SNAPSHOT))
    expected = package["project"][PROJECT_SNAPSHOT_HASH]
    if digest(raw) != expected or not raw:
        raise ValueError("Apply project snapshot differs from the reviewed package")
    _write_new(path, raw)
    if digest(read_bytes(path)) != expected:
        raise ValueError("Apply copied project snapshot differs from the reviewed package")
    clear_messages()
    project = projects.open(path)
    if project is None:
        raise ValueError("Apply could not open the copied project snapshot")
    try:
        observed = messages()
        check_diagnostics(observed)
        report.update({"result": "opened_snapshot", "sha256": expected, "messages": observed})
        return project
    except Exception:
        project.close()
        raise


def apply_session(session_path, after_operation=None):
    """Apply and verify; publication belongs to the parent after IDE exit.

    after_operation is an in-process test hook for failure injection. The user
    command never accepts a hook or skip-validation setting.
    """
    session = read_json(session_path)
    stage = session["staging"]
    if os.path.normcase(os.path.abspath(session_path)) != os.path.normcase(confined_path(stage, "session.json")):
        raise ValueError("Apply session must be staging/session.json")
    package = load_package(confined_path(stage, "input"))
    plan_path = confined_path(stage, "plan.json")
    plan_raw = read_bytes(plan_path)
    plan = decode_json(plan_raw, plan_path)
    prepared = prepare_application(package, plan)
    use_snapshot = PROJECT_SNAPSHOT_HASH in package["project"]
    if package["file_hashes"] != session["source_file_hashes"] or digest(plan_raw) != session["plan_hash"]:
        raise ValueError("Frozen input/plan changed before IDE application")
    assert_source_unchanged(session)
    evidence = confined_path(stage, "evidence")
    os.mkdir(evidence)
    project = None
    report = {"format": "codesys-tree-apply-report-v1", "status": "running",
              "input_fingerprint": package["fingerprint"], "plan_sha256": session["plan_hash"],
              "operations": prepared["operations"], "checks": [], "builds": [],
              "imports": [], "operation_messages": [], "save_messages": [],
              "full_restoration_proven": False}

    def guard(before, after, label, renames=None, moves=None, phase="operation", edits=None, declarations=None):
        comparison = compare_native(before, after, renames=renames, moves=moves, phase=phase,
                                    edits=edits, declarations=declarations)
        report["checks"].append({"label": label, "native": comparison})
        if use_snapshot and not (edits or declarations or renames or moves) and before != after:
            comparison["accepted"] = False
            comparison["unexplained_differences"].append(
                {"path": "/ExportFile", "reason": "project snapshot requires byte-identical native XML"})
        if not comparison["accepted"]:
            if use_snapshot and label == "baseline build":
                raise ValueError("Native preservation check failed during the baseline build. "
                                 "Build the source project offline, save it, and export it again. "
                                 "See report.json for the native differences.")
            raise ValueError("Native preservation check failed: " + label + "; see report.json")

    def observe(label, expected_package, desired, baseline_properties=None):
        roots = project.get_children(False)
        raw = native_export(project, confined_path(evidence, label + ".export"), roots)
        current, api_objects = capture(project, raw, roots)
        write_new(confined_path(evidence, label + ".json"), current)
        validate_capture(expected_package, current, desired=desired)
        if baseline_properties is not None:
            validate_properties(baseline_properties, current["properties"])
        if use_snapshot:
            positions = dict((item["guid"], (item["enumeration_index"], item["api_index"]))
                             for item in current["observations"] if item["guid"] in current["objects"])
            if not object_positions:
                object_positions.update(positions)
            elif object_positions != positions:
                raise ValueError("Project snapshot serialized object order changed: " + label)
        return raw, current, api_objects

    object_positions = {}
    restore_phase = "operation" if use_snapshot else "restore"

    try:
        from System import Environment
        from System.Diagnostics import Process
        version = str(Process.GetCurrentProcess().MainModule.FileVersionInfo.FileVersion)
        if version != "3.5.21.40" or "--profile=CODESYS V3.5 SP21 Patch 4" not in list(Environment.GetCommandLineArgs()):
            raise ValueError("Apply requires the actual CODESYS V3.5 SP21 Patch 4 process (3.5.21.40)")
        report["runtime_version"] = version
        if projects.primary is not None:
            raise ValueError("Apply must run in its own CODESYS instance with no open primary project")
        report["startup_messages"] = messages()
        check_diagnostics(report["startup_messages"])
        result_path = confined_path(stage, "result.project")
        import_report = {}
        report["imports"].append(import_report)
        if use_snapshot:
            project = open_snapshot(result_path, package, import_report)
        else:
            project = import_baseline(result_path, confined_path(package["root"], ".native/baseline.export"), import_report)
        raw, baseline, api_objects = observe("00-imported", package, False)
        properties = baseline["properties"]
        guard(read_bytes(confined_path(package["root"], ".native/baseline.export")), raw, "baseline restore", phase=restore_phase)
        report["builds"].append({"phase": "baseline", "result": rebuild(project)})
        built, current, api_objects = observe("01-built", package, False, properties)
        guard(raw, built, "baseline build")
        raw = built
        from .st_edit import initial_expected, preflight_edits
        expected_package = initial_expected(package, baseline)
        preflight_edits(raw, current, prepared['operations'])
        for index, operation in enumerate(prepared["operations"]):
            validate_capture(expected_package, current, desired=True)
            key, kind = operation["guid"], operation["operation"]
            field = "name" if kind == "rename" else "parent_guid"
            if kind == 'edit_text':
                part = operation['part']
                preflight_edits(raw, current, [operation])
            elif current["objects"][key][field] != operation["before"]:
                raise ValueError("Apply operation precondition differs: " + key)
            clear_messages()
            if kind == "rename":
                api_objects[key].rename(operation["after"])
            elif kind == "move":
                api_objects[key].move(new_parent=api_objects[operation["after"]])
            elif kind == 'edit_text':
                getattr(api_objects[key], 'textual_' + part).replace(new_text=operation['after_text'])
            else:
                raise ValueError("Unexpected operation during apply: " + kind)
            operation_messages = messages()
            report["operation_messages"].append({"index": index, "guid": key, "messages": operation_messages})
            check_diagnostics(operation_messages)
            if after_operation is not None:
                after_operation(index, project)
            if kind == 'edit_text':
                expected_package['texts'][key][part] = operation['after_text']
            else:
                expected_package["objects"][key][field] = operation["after"]
            label = "operation-{0:02d}".format(index + 1)
            next_raw, current, api_objects = observe(label, expected_package, True, properties)
            guard(raw, next_raw, label, renames={key: operation["after"]} if kind == "rename" else None,
                  moves={key: operation["after"]} if kind == "move" else None,
                  edits={key: operation['after_text']} if kind == 'edit_text' and part == 'implementation' else None,
                  declarations={key: operation['after_text']} if kind == 'edit_text' and part == 'declaration' else None)
            raw = next_raw
        validate_capture(package, current, desired=True)
        report["builds"].append({"phase": "after_operations", "result": rebuild(project)})
        project.save()
        report["save_messages"].append(messages())
        check_diagnostics(report["save_messages"][-1])
        project.close()
        project = None
        clear_messages()
        project = projects.open(result_path)
        report["reopen_messages"] = messages()
        check_diagnostics(report["reopen_messages"])
        report["builds"].append({"phase": "reopened", "result": rebuild(project)})
        final_raw, final_capture, unused = observe("final-reopened", package, True, properties)
        guard(raw, final_raw, "build save reopen")
        snapshot = read_bytes(result_path) if use_snapshot else None
        _write_new(confined_path(evidence, "final.export"), final_raw)
        observations = final_capture["observations"]
        objects = final_capture["objects"]
        records = [objects[row["guid"]] for row in observations if row["guid"] in objects]
        texts = dict((key, final_capture["texts"][key]) for key in objects
                     if objects[key]["storage"] == "native_plus_text")
        final_tree, diagnostics = write_observed_tree(
            confined_path(stage, "tree"), final_raw, records, texts, final_capture["task_calls"],
            final_capture["unserialized"], observations, snapshot)
        repeated, unused = export_tree(project, confined_path(evidence, "repeat"),
                                        confined_path(evidence, "repeat.export"), snapshot)
        if final_tree["file_hashes"] != repeated["file_hashes"]:
            raise ValueError("Final tree export is not byte-repeatable")
        if read_bytes(confined_path(evidence, "final.export")) != final_raw:
            raise ValueError("Final native export differs from checked snapshot")
        report["repeat_export_identical"] = True
        report["export_diagnostics"] = diagnostics
        project.close()
        project = None
        roundtrip_report = {}
        report["imports"].append(roundtrip_report)
        roundtrip_path = confined_path(evidence, "roundtrip.project")
        if use_snapshot:
            project = open_snapshot(roundtrip_path, final_tree, roundtrip_report)
        else:
            project = import_baseline(roundtrip_path, confined_path(stage, "tree/.native/baseline.export"), roundtrip_report)
        report["builds"].append({"phase": "reimported", "result": rebuild(project)})
        project.save()
        report["save_messages"].append(messages())
        check_diagnostics(report["save_messages"][-1])
        project.close()
        project = None
        clear_messages()
        project = projects.open(roundtrip_path)
        report["roundtrip_reopen_messages"] = messages()
        check_diagnostics(report["roundtrip_reopen_messages"])
        report["builds"].append({"phase": "reimported_reopened", "result": rebuild(project)})
        restored_raw, unused, unused_objects = observe("roundtrip-reopened", package, True, properties)
        label = "final project snapshot restore" if use_snapshot else "final tree reimport"
        guard(final_raw, restored_raw, label, phase=restore_phase)
        project.close()
        project = None
        assert_source_unchanged(session)
        report["verified_files"] = {"result.project": digest(read_bytes(result_path))}
        if not package_matches(confined_path(stage, "tree"), final_tree["file_hashes"]):
            raise ValueError("Final tree changed during roundtrip")
        report["verified_files"].update(dict(("tree/" + key, value) for key, value in final_tree["file_hashes"].items()))
        report["status"] = "verified_pending_publication"
    except Exception:
        report["status"] = "failed"
        report["exception"] = traceback.format_exc()
        report["failure_messages"] = messages()
        raise
    finally:
        try:
            if project is not None:
                project.close()
        finally:
            write_new(confined_path(stage, "report.json"), report)
    print("CODESYS_TREE_APPLY_FINISHED")
    return report
