# -*- coding: utf-8 -*-
"""Describe desired tree changes; never invoke CODESYS or apply operations."""
from __future__ import unicode_literals

import copy
import re
import unicodedata

from codesys_git.model import APPLICATION, DUT, FOLDER, GVL, POU, TEXT_PARTS
from codesys_git.tree_package import (digest, json_bytes, load_package,
                                     object_directories, text_bytes)


FORMAT = "codesys-tree-plan-v1"
MOVABLE_TYPES = frozenset((FOLDER, POU, DUT, GVL))
APPLICATION_SYMBOL_TYPES = frozenset((POU, DUT, GVL))
# Match full marker runs at column one, including custom sizes >= 7.
CONFLICT_MARKER = re.compile(r"^(?:<{7,}|\|{7,}|={7,}|>{7,})(?:[ \t]|$)")


def _name_key(name):
    # Conservative matching is intentional: a filesystem suffix does not make
    # two conflicting CODESYS symbols safe to rename or move.
    return unicodedata.normalize("NFC", name).upper()


def _package(value):
    package = value if isinstance(value, dict) else load_package(value)
    required = ("root", "base_objects", "objects", "texts", "paths",
                "file_hashes", "fingerprint")
    if any(field not in package for field in required):
        raise ValueError("Build plan: missing validated package fields")
    if package["fingerprint"] != digest(json_bytes(package["file_hashes"])):
        raise ValueError("Build plan: inconsistent input fingerprint")
    old, new = package["base_objects"], package["objects"]
    if set(old) != set(new):
        raise ValueError("Build plan: object creation or deletion is unsupported")
    for key in sorted(old):
        for field in ("guid", "type_guid", "storage"):
            if old[key][field] != new[key][field]:
                raise ValueError("Build plan: immutable field changed for {0}: {1}".format(key, field))
    return package


def _ancestors(records, key):
    seen = set()
    while key is not None:
        if key in seen or key not in records:
            raise ValueError("Build plan: cyclic or missing ancestor: " + key)
        seen.add(key)
        yield records[key]
        key = records[key]["parent_guid"]


def _application(records, key):
    for item in _ancestors(records, key):
        if item["type_guid"] == APPLICATION:
            return item["guid"]
    return None


def _symbol_scope(records, key):
    item = records[key]
    if item["type_guid"] in APPLICATION_SYMBOL_TYPES:
        app = _application(records, key)
        return "application:" + app if app is not None else "pool"
    for owner in _ancestors(records, item["parent_guid"]):
        if owner["type_guid"] != FOLDER:
            return "owner:" + owner["guid"]
    return "pool"


def _name_groups(records, symbols):
    result = {}
    for key in sorted(records):
        item = records[key]
        if symbols:
            if item["type_guid"] not in TEXT_PARTS:
                continue
            scope = _symbol_scope(records, key)
        else:
            scope = item["parent_guid"]
        group = (scope, _name_key(item["name"]))
        result.setdefault(group, set()).add(key)
    return result


def _descendants(records, parent):
    return sorted(key for key in records if key != parent and
                  any(item["guid"] == parent for item in _ancestors(records, key)))


def _issue(issues, code, key, message, severity="blocking"):
    issues.append({"code": code, "guid": key, "message": message, "severity": severity})


def _rename_issues(old, new, key, issues):
    before, after = old[key], new[key]
    if _name_key(before["name"]) == _name_key(after["name"]):
        _issue(issues, "case_or_normalization_only_rename", key,
               "Rename changes only case or Unicode normalization; not supported in this stage.")
    if after["type_guid"] == FOLDER:
        if _application(old, key) is None or _application(new, key) is None:
            _issue(issues, "folder_outside_application", key,
                   "Folder renaming is limited to folders within an Application.")
    elif after["type_guid"] in TEXT_PARTS and after["storage"] == "native_plus_text":
        _issue(issues, "references_not_checked", key,
               "Code rename needs verified reference resolution and declaration updates; no replacements were inferred.")
    else:
        _issue(issues, "unsupported_rename_type", key,
               "Renaming this native-only object/type is not supported.")


def _move_issues(old, new, key, issues):
    item = new[key]
    if item["type_guid"] not in MOVABLE_TYPES or (
            item["type_guid"] != FOLDER and item["storage"] != "native_plus_text"):
        _issue(issues, "unsupported_move_type", key,
               "Only ordinary folders and textual POU/DUT/GVL can be moved; members keep their owner.")
    parent = new.get(item["parent_guid"])
    if parent is None or parent["type_guid"] not in (APPLICATION, FOLDER):
        _issue(issues, "unsupported_move_parent", key,
               "The destination must be an ordinary folder or its Application.")
    before_app, after_app = _application(old, key), _application(new, key)
    if before_app is None or before_app != after_app:
        _issue(issues, "cross_application_move", key,
               "A move must remain within the same Application.")
    for child in _descendants(new, key):
        descendant = new[child]
        if descendant["type_guid"] != FOLDER and not (
                descendant["type_guid"] in TEXT_PARTS and descendant["storage"] == "native_plus_text"):
            _issue(issues, "unsupported_moved_descendant", child,
                   "Moving this subtree would also relocate an unverified native-only object.")
    _issue(issues, "inherited_properties_not_checked", key,
           "Effective build participation and inherited properties must be checked in CODESYS before application.",
           severity="review")


def _collision_issues(old, new, changed, issues):
    for symbols, code in ((True, "symbol_collision"), (False, "sibling_name_collision")):
        before_groups, after_groups = _name_groups(old, symbols), _name_groups(new, symbols)
        for group in sorted(after_groups, key=lambda item: (item[0] or "", item[1])):
            keys = after_groups[group]
            if len(keys) > 1 and keys != before_groups.get(group, set()):
                for key in sorted(keys):
                    _issue(issues, code, key,
                           "Desired name collides in its CODESYS scope with: " + ", ".join(sorted(keys - set([key]))))
        # Even a collision-free final tree can require untested temporary names.
        for key in sorted(changed):
            item = new[key]
            if symbols:
                if item["type_guid"] not in TEXT_PARTS:
                    continue
                group = (_symbol_scope(new, key), _name_key(item["name"]))
            else:
                group = (item["parent_guid"], _name_key(item["name"]))
            occupied = before_groups.get(group, set()) - set([key])
            departed = occupied - after_groups.get(group, set())
            if departed:
                _issue(issues, "occupied_source_name", key,
                       "Destination name was occupied in the baseline; swaps/chained temporary renames are unsupported: " +
                       ", ".join(sorted(departed)))


def build_plan(package_or_path):
    """Return deterministic structural/hash differences, not an executable plan.

    A dictionary is an already validated snapshot from load_package. Final
    texts are included, but baseline text bodies are not available offline;
    no full before/after text diff or semantic reference analysis is claimed.
    """
    package = _package(package_or_path)
    old, new = package["base_objects"], package["objects"]
    metadata_fields = ("guid", "type_guid", "parent_guid", "name", "storage")
    old_paths = object_directories([dict((field, item[field]) for field in metadata_fields)
                                    for item in old.values()])
    new_paths = object_directories(list(new.values()))
    if new_paths != package["paths"]:
        raise ValueError("Build plan: desired paths disagree with object metadata")
    operations, issues, path_changes, changed = [], [], [], set()
    reference_targets = []
    for key in sorted(old):
        before, after = old[key], new[key]
        common = {"guid": key, "type_guid": after["type_guid"],
                  "before_path": old_paths[key], "after_path": new_paths[key]}
        if before["name"] != after["name"]:
            operation = dict(common, operation="rename", before=before["name"], after=after["name"],
                             affected_descendants=_descendants(old, key))
            operations.append(operation)
            changed.add(key)
            _rename_issues(old, new, key, issues)
            if after["type_guid"] in TEXT_PARTS:
                reference_targets.append(key)
        if before["parent_guid"] != after["parent_guid"]:
            operation = dict(common, operation="move", before=before["parent_guid"], after=after["parent_guid"],
                             affected_descendants=_descendants(old, key))
            operations.append(operation)
            changed.add(key)
            _move_issues(old, new, key, issues)
        if old_paths[key] != new_paths[key]:
            path_changes.append({"guid": key, "before": old_paths[key], "after": new_paths[key]})
        expected_parts = before["text_hashes"]
        current_parts = package["texts"].get(key, {})
        if set(expected_parts) != set(current_parts):
            raise ValueError("Build plan: text parts changed for object: " + key)
        for part in sorted(expected_parts):
            content = current_parts[part]
            normalized = text_bytes(content)
            current_hash = digest(normalized)
            if current_hash != expected_parts[part]:
                if part in ("declaration", "implementation"):
                    for line_number, line in enumerate(normalized.decode("utf-8").split("\n"), 1):
                        if CONFLICT_MARKER.match(line):
                            _issue(issues, "unresolved_conflict_marker", key,
                                   "{0}/{1}.st, line {2}: unresolved merge conflict marker"
                                   .format(new_paths[key], part, line_number))
                            break
                operations.append(dict(common, operation="edit_text", part=part,
                                       before_sha256=expected_parts[part], after_sha256=current_hash,
                                       after_text=content))
    _collision_issues(old, new, changed, issues)
    # Deduplicate equal findings from overlapping scope checks without dropping
    # distinct collision reports or changing the user's records.
    unique = dict((json_bytes(issue), issue) for issue in issues)
    issues = sorted(unique.values(), key=lambda item: (item["guid"], item["code"], item["message"]))
    order = {"rename": 0, "move": 1, "edit_text": 2}
    operations.sort(key=lambda item: (item["guid"], order[item["operation"]], item.get("part", "")))
    blocked = any(issue["severity"] == "blocking" for issue in issues)
    return {
        "format": FORMAT,
        "input_fingerprint": package["fingerprint"],
        "input_files": copy.deepcopy(package["file_hashes"]),
        "status": "blocked" if blocked else ("review_required" if operations else "no_changes"),
        "applies_to_codesys": False,
        "reference_analysis": {"status": "not_checked", "rename_targets": sorted(reference_targets)},
        "text_comparison": "baseline_hashes_and_final_texts_only",
        "operations": operations,
        "path_changes": path_changes,
        "issues": issues,
    }


def verify_plan(plan, package_or_path):
    """Reject stale input or any edited plan fields; read the actual files again."""
    root = package_or_path.get("root") if isinstance(package_or_path, dict) else package_or_path
    if not root:
        raise ValueError("Verify plan: missing package root")
    actual = build_plan(load_package(root))
    if not isinstance(plan, dict) or plan != actual:
        raise ValueError("Verify plan: stale package or modified plan; rebuild and review it")
    return True
