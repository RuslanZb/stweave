# -*- coding: utf-8 -*-
"""Read-only project adapter for the tree format on SP21 Patch 4."""
import os
import xml.etree.ElementTree as ET

from scriptengine import NativeExportReporter
from .model import TEXT_PARTS, TASK
from .tree_package import write_package, read_bytes


class ExportReporter(NativeExportReporter):
    def __init__(self):
        self.events = []

    def skipped(self, type_name, serializable_value_name):
        self.events.append({"kind": "skipped", "type": unicode(type_name),
                            "member": unicode(serializable_value_name)})

    def warn(self, message):
        self.events.append({"kind": "warning", "message": unicode(message)})

    def cancel(self, message):
        self.events.append({"kind": "cancel", "message": unicode(message)})


def scan(project, roots=None):
    records, objects, observations = [], {}, []

    def visit(children, parent_guid):
        for position, obj in enumerate(children):
            guid = str(obj.guid)
            if guid in objects:
                raise ValueError("Repeated object in CODESYS tree: " + guid)
            records.append({"guid": guid, "type_guid": str(obj.type),
                            "name": unicode(obj.get_name()), "parent_guid": parent_guid})
            objects[guid] = obj
            observations.append({"guid": guid, "enumeration_index": position, "api_index": int(obj.index)})
            visit(obj.get_children(False), guid)
    visit(project.get_children(False) if roots is None else roots, None)
    return records, objects, observations


def task_calls(obj):
    pous = obj.pous
    return [[unicode(name), unicode(comment or "")] for name, comment in
            (pous[index] for index in range(len(pous)))]


def read_st(obj, type_guid):
    parts = TEXT_PARTS.get(type_guid, [])
    if parts and all(bool(getattr(obj, "has_textual_" + part)) for part in parts):
        return dict((part, unicode(getattr(obj, "textual_" + part).text)) for part in parts)
    return {}


def write_observed_tree(destination, native_bytes, records, texts, calls, stable_transients,
                        observations, project_snapshot):
    package = write_package(destination, native_bytes, records, texts, calls, stable_transients,
                            project_snapshot=project_snapshot)
    return package, {"api_objects": len(observations), "serialized_objects": len(records),
                     "observations": observations, "unserialized_objects": stable_transients,
                     "native_only": [r["guid"] for r in records if r["storage"] == "native_only"]}


def export_tree(project, destination, native_path, project_snapshot=None, observation=None):
    if os.path.lexists(native_path):
        raise ValueError("Native export destination already exists: " + native_path)
    roots = project.get_children(False)
    reporter = ExportReporter()
    # Keep the traversal order independent of the list handed to the exporter.
    project.export_native(list(roots), native_path, recursive=True, reporter=reporter)
    if reporter.events:
        raise RuntimeError("Native export reported incomplete data: " + repr(reporter.events))
    native_bytes = read_bytes(native_path)
    entries = ET.fromstring(native_bytes).findall("./StructuredView/Single/List2[@Name='EntryList']/Single")
    serialized = set(entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text for entry in entries)
    if len(serialized) != len(entries):
        raise ValueError("Duplicate GUID in native export")
    records, objects, observations = scan(project, roots) if observation is None else observation
    if serialized - set(objects):
        raise ValueError("Native export contains objects absent from API")
    texts, calls, stable_transients, persisted = {}, {}, [], []
    for record in records:
        guid = record["guid"]
        if guid not in serialized:
            stable_transients.append(dict((field, record[field]) for field in ("name", "type_guid", "parent_guid")))
            continue
        obj = objects[guid]
        text = read_st(obj, record["type_guid"])
        if text:
            texts[guid] = text
        persisted.append(dict(record, storage="native_plus_text" if guid in texts else "native_only"))
        if record["type_guid"] == TASK:
            calls[guid] = task_calls(obj)
    return write_observed_tree(destination, native_bytes, persisted, texts, calls, stable_transients,
                               observations, project_snapshot)
