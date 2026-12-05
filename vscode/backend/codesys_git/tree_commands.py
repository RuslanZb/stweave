"""Prepare external tree drafts; never rename or move a CODESYS object."""
import copy
import os

from .tree_package import (load_package, object_directories, confined_path,
                           read_bytes, json_bytes, digest, package_files)
from .tree_plan import build_plan


def prepare_change(source, destination, guid, operation, value):
    package = load_package(source)
    if guid not in package["objects"]:
        raise ValueError("Unknown object GUID for " + operation + ": " + guid)
    desired = copy.deepcopy(package["objects"])
    if operation == "rename":
        desired[guid]["name"] = value
    elif operation == "move":
        if value not in desired:
            raise ValueError("Unknown destination parent GUID: " + value)
        desired[guid]["parent_guid"] = value
    else:
        raise ValueError("Unknown draft operation: " + operation)
    paths = object_directories(list(desired.values()))
    destination = os.path.abspath(destination)
    staging = destination + ".partial"
    source_root = os.path.normcase(os.path.abspath(package["root"]))
    output_root = os.path.normcase(destination)
    if (output_root == source_root or output_root.startswith(source_root + os.sep)
            or source_root.startswith(output_root + os.sep)):
        raise ValueError("Draft destination must be separate from the source package")
    for target in (destination, staging):
        confined_path(os.path.dirname(target), os.path.basename(target))
        if os.path.lexists(target):
            raise ValueError("Draft destination already exists: " + target)

    payload = {}
    for relative, expected_hash in package["file_hashes"].items():
        raw = read_bytes(confined_path(package["root"], relative))
        if digest(raw) != expected_hash:
            raise ValueError("Source changed while preparing draft: " + relative)
        payload[relative] = raw
    output = dict((path, raw) for path, raw in payload.items()
                  if path == "project.json" or path.startswith(".native/"))
    for key in sorted(desired):
        old_path, new_path = package["paths"][key], paths[key]
        output[new_path + "/_object.json"] = json_bytes(desired[key])
        for part in package["texts"].get(key, {}):
            output[new_path + "/" + part + ".st"] = payload[old_path + "/" + part + ".st"]
        if key in package["task_calls"]:
            output[new_path + "/task-calls.json"] = payload[old_path + "/task-calls.json"]
    # Check all target paths before even creating the unfinished directory.
    for relative in output:
        confined_path(staging, relative)
    os.mkdir(staging)
    for relative in sorted(output):
        path = confined_path(staging, relative)
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            os.makedirs(parent)
        with open(path, "wb") as stream:
            stream.write(output[relative])
    staged = load_package(staging)
    plan = build_plan(staged)
    if package_files(package["root"]) != package["file_hashes"]:
        raise ValueError("Source changed before draft publication")
    if os.path.lexists(destination):
        raise ValueError("Draft destination appeared during preparation: " + destination)
    os.rename(staging, destination)
    return {"status": "draft_created", "destination": destination,
            "source_unchanged": True, "applies_to_codesys": False, "plan": plan}
