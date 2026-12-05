# -*- coding: utf-8 -*-
"""Validated, repeatable tree packages. This module never calls CODESYS."""
import errno
import hashlib
import json
import os
import re
import sys
import unicodedata
import uuid
import xml.etree.ElementTree as ET

from codesys_git.model import TEXT_PARTS, TASK

try:
    string_types = (basestring,)
    text_type = unicode
except NameError:
    string_types = (str,)
    text_type = str

binary_types = (str, bytes) if sys.version_info[0] < 3 else (bytes,)
if sys.platform == "cli":
    from System.IO import DirectoryNotFoundException, File, FileAttributes, FileNotFoundException

FORMAT = "codesys-tree-v1"
DEFAULT_ENVIRONMENT = "CODESYS 3.5 SP21 Patch 4"
META_KEYS = set(["guid", "type_guid", "parent_guid", "name", "storage"])
PROJECT_KEYS = set(["format", "environment", "baseline_sha256", "inventory_sha256"])
PROJECT_SNAPSHOT = ".native/baseline.project"
PROJECT_SNAPSHOT_HASH = "project_snapshot_sha256"
INVENTORY_KEYS = set(["objects", "task_calls", "unserialized_objects"])
RESERVED_FILES = set(["_object.json", "declaration.st", "implementation.st", "task-calls.json"])
ZERO_GUID = "00000000-0000-0000-0000-000000000000"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_bytes(path):
    with open(path, "rb") as stream:
        return stream.read()


def _text(value, label, nonempty=False):
    if not isinstance(value, string_types) or (nonempty and not value):
        raise ValueError(label + ": expected " + ("nonempty " if nonempty else "") + "text")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError(label + ": invalid Unicode text")
    return value


def text_bytes(text):
    _text(text, "ST text")
    if u"\x00" in text:
        raise ValueError("ST text contains NUL")
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Invalid JSON numeric constant: " + value)


def _read_json(path):
    return decode_json(read_bytes(path), path)


def decode_json(raw, path):
    try:
        return json.loads(raw.decode("utf-8-sig"),
                          object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except (ValueError, UnicodeError) as error:
        raise ValueError(u"Read JSON {0}: {1}".format(path, error))


def read_json(path):
    """Read UTF-8 JSON, rejecting duplicate keys and non-JSON constants."""
    return _read_json(path)


def _keys(value, expected, label):
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(label + ": unexpected or missing fields")


def _guid(value, label):
    if not isinstance(value, string_types):
        raise ValueError(label + ": expected GUID text")
    try:
        valid = str(uuid.UUID(value)) == value and value != ZERO_GUID
    except (ValueError, AttributeError):
        valid = False
    if not valid:
        raise ValueError(label + ": invalid canonical GUID: " + value)


def _hash(value, label):
    if not isinstance(value, string_types) or len(value) != 64 or re.match(r"^[0-9a-f]{64}$", value) is None:
        raise ValueError(label + ": invalid SHA-256")


def _metadata(node, label, with_hashes=False):
    _keys(node, META_KEYS | (set(["text_hashes"]) if with_hashes else set()), label)
    _guid(node["guid"], label + " GUID")
    _guid(node["type_guid"], label + " type")
    if node["parent_guid"] is not None:
        _guid(node["parent_guid"], label + " parent")
    _text(node["name"], label + " name", True)
    if node["storage"] not in ("native_plus_text", "native_only"):
        raise ValueError(label + ": unknown storage mode")
    if with_hashes:
        hashes = node["text_hashes"]
        if not isinstance(hashes, dict):
            raise ValueError(label + ": text_hashes must be a mapping")
        expected = TEXT_PARTS.get(node["type_guid"], []) if node["storage"] == "native_plus_text" else []
        if (node["storage"] == "native_plus_text" and not expected) or set(hashes) != set(expected):
            raise ValueError(label + ": unsupported text parts or storage mode")
        for part, value in hashes.items():
            _hash(value, label + "/" + part)


def _collision_key(value):
    # Conservatively handle normalization and case aliases without changing names.
    return unicodedata.normalize("NFC", value).upper()


def _escape_char(char):
    return u"".join(u"%%%02X" % (byte if isinstance(byte, int) else ord(byte))
                    for byte in char.encode("utf-8"))


def path_component(name):
    _text(name, "Object name", True)
    trailing = len(name.rstrip(u". "))
    chars = []
    for index, char in enumerate(name):
        if ord(char) < 32 or ord(char) == 127 or char in u'<>:"/\\|?*%~' or index >= trailing:
            chars.append(_escape_char(char))
        else:
            chars.append(char)
    value = u"".join(chars)
    reserved_device = re.match(u"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\\$|CONOUT\\$)($|\\.)",
                               value, re.I)
    if reserved_device or _collision_key(value) in set(_collision_key(item) for item in RESERVED_FILES):
        value = _escape_char(value[0]) + value[1:]
    if len(value.encode("utf-16-le")) // 2 > 255:
        raise ValueError("Encoded object name exceeds Windows component limit: " + name)
    return value


def object_directories(records):
    if not isinstance(records, (list, tuple)):
        raise ValueError("Object records must be a sequence")
    by_id, siblings, components = {}, {}, {}
    for item in records:
        if not isinstance(item, dict) or not META_KEYS.issubset(item):
            raise ValueError("Object record is missing metadata")
        _metadata(dict((key, item[key]) for key in META_KEYS), "Object")
        key = item["guid"]
        if key in by_id:
            raise ValueError("Duplicate object GUID: " + key)
        by_id[key] = item
        component = path_component(item["name"])
        components[key] = component
        siblings.setdefault((item["parent_guid"], _collision_key(component)), []).append(key)
    resolved = {}

    for starting_key in sorted(by_id):
        chain, visiting = [], set()
        key = starting_key
        while key is not None and key not in resolved:
            if key not in by_id:
                raise ValueError("Missing parent for object: " + starting_key)
            if key in visiting:
                raise ValueError("Cycle in object hierarchy: " + key)
            visiting.add(key)
            chain.append(key)
            key = by_id[key]["parent_guid"]
        for key in reversed(chain):
            parent = by_id[key]["parent_guid"]
            base = "objects" if parent is None else resolved[parent]
            component = components[key]
            if len(siblings[(parent, _collision_key(component))]) > 1:
                component += "~" + key
            if len(component.encode("utf-16-le")) // 2 > 255:
                raise ValueError("Object path component exceeds Windows limit: " + key)
            resolved[key] = base + "/" + component
    return resolved


def _check_ancestors(path):
    current = os.path.abspath(path)
    while True:
        if os.path.islink(current):
            raise ValueError("Linked path is not allowed: " + current)
        if sys.platform == "cli":
            try:
                attributes = File.GetAttributes(current)
            except (FileNotFoundException, DirectoryNotFoundException):
                pass
            else:
                if attributes & FileAttributes.ReparsePoint:
                    raise ValueError("Reparse point is not allowed: " + current)
        elif os.path.lexists(current):
            if getattr(os.lstat(current), "st_file_attributes", 0) & 1024:
                raise ValueError("Reparse point is not allowed: " + current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent


def prospective_path(root, relative):
    _text(relative, "Package path", True)
    if "\\" in relative or relative.startswith("/"):
        raise ValueError("Invalid package path: " + relative)
    parts = relative.split("/")
    for part in parts:
        if (part in ("", ".", "..") or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or part.endswith((".", " ")) or len(part.encode("utf-16-le")) // 2 > 255):
            raise ValueError("Invalid package path: " + relative)
    root = os.path.abspath(root)
    destination = os.path.abspath(os.path.join(root, *parts))
    if len(destination.encode("utf-16-le")) // 2 >= 260:
        raise ValueError("Package path exceeds supported Windows length: " + destination)
    root_prefix = root.rstrip("/\\") + os.sep
    if not os.path.normcase(destination).startswith(os.path.normcase(root_prefix)):
        raise ValueError("Package path escapes root: " + relative)
    return destination


def confined_path(root, relative):
    destination = prospective_path(root, relative)
    _check_ancestors(destination)
    real_prefix = os.path.realpath(root).rstrip("/\\") + os.sep
    if not os.path.normcase(os.path.realpath(destination)).startswith(os.path.normcase(real_prefix)):
        raise ValueError("Package path resolves outside root: " + relative)
    return destination


def package_files(root):
    return _package_snapshot(root)[0]


def _package_snapshot(root, retain=None, keep=None):
    root = os.path.abspath(root)
    _check_ancestors(root)
    if not os.path.isdir(root):
        raise ValueError("Package directory not found: " + root)
    result, directories, aliases = {}, set(), set()
    def raise_walk_error(error):
        raise error

    for directory, dirs, files in os.walk(root, onerror=raise_walk_error):
        for name in dirs + files:
            relative = os.path.relpath(os.path.join(directory, name), root).replace(os.sep, "/")
            alias = _collision_key(relative)
            if alias in aliases:
                raise ValueError("Aliased package paths: " + relative)
            aliases.add(alias)
        for name in dirs:
            relative = os.path.relpath(os.path.join(directory, name), root).replace(os.sep, "/")
            confined_path(root, relative)
            directories.add(relative)
        for name in files:
            relative = os.path.relpath(os.path.join(directory, name), root).replace(os.sep, "/")
            raw = read_bytes(confined_path(root, relative))
            result[relative] = digest(raw)
            if retain is not None and (keep is None or keep(relative)):
                retain[relative] = raw
    return result, directories


def package_matches(root, expected):
    return _package_snapshot(root) == (expected, _expected_directories(expected))


def _native_root(native):
    # IronPython 2.7 has a distinct bytes type while encoded strings and rb reads
    # can still return str, unlike CPython 3 where str is necessarily Unicode.
    if not isinstance(native, binary_types):
        raise ValueError("Native XML must be bytes")
    # Strip interleaved zero bytes only for this rejection test, never for parsing.
    # This detects DTD/entity declarations in UTF-8, UTF-16 and UTF-32 encodings.
    probe = native.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in probe or b"<!ENTITY" in probe:
        raise ValueError("Native XML DTD and entity declarations are not allowed")
    try:
        root = ET.fromstring(native)
    except ET.ParseError as error:
        raise ValueError("Read native XML: " + str(error))
    if root.tag != "ExportFile":
        raise ValueError("Native XML root must be ExportFile")
    return root


def _native_records(native):
    return _native_records_from_root(_native_root(native))


def _native_records_from_root(root):
    result = {}
    for entry in root.findall("./StructuredView/Single/List2[@Name='EntryList']/Single"):
        metadata = entry.findall("Single[@Name='MetaObject']")
        if len(metadata) != 1:
            raise ValueError("Native entry must have exactly one MetaObject")
        values = {}
        for field in ("Guid", "TypeGuid", "ParentGuid", "Name"):
            matches = metadata[0].findall("Single[@Name='" + field + "']")
            if len(matches) != 1 or matches[0].text is None:
                raise ValueError("Native metadata missing or duplicated: " + field)
            values[field] = matches[0].text
        key = values["Guid"]
        _guid(key, "Native object")
        if key in result:
            raise ValueError("Duplicate native GUID: " + key)
        if values["ParentGuid"] != ZERO_GUID:
            _guid(values["ParentGuid"], "Native metadata owner for " + key)
        view_parents = entry.findall("Single[@Name='ParentSVNodeGuid']")
        if len(view_parents) != 1 or view_parents[0].text is None:
            raise ValueError("Native tree parent missing or duplicated: " + key)
        view_parent = view_parents[0].text
        if view_parent != ZERO_GUID:
            _guid(view_parent, "Native tree parent for " + key)
        # MetaObject.ParentGuid describes ownership and may skip organizational
        # folders. ParentSVNodeGuid is the hierarchy observed by get_children().
        result[key] = {"guid": key, "type_guid": values["TypeGuid"],
                       "parent_guid": None if view_parent == ZERO_GUID else view_parent,
                       "name": values["Name"]}
    return result


def _validate_native(native, records):
    actual = _native_records(native)
    expected = dict((item["guid"], item) for item in records)
    if set(actual) != set(expected):
        raise ValueError("Native XML and inventory object GUID sets differ")
    for key, node in actual.items():
        if any(node[field] != expected[key][field] for field in ("type_guid", "parent_guid", "name")):
            raise ValueError("Native XML and inventory metadata differ: " + key)


def _validate_task_calls(task_calls, objects):
    if not isinstance(task_calls, dict):
        raise ValueError("Task calls must be a mapping")
    task_ids = set(key for key, node in objects.items() if node["type_guid"] == TASK)
    if set(task_calls) != task_ids:
        raise ValueError("Task call lists must cover exactly all serialized tasks")
    for key, calls in task_calls.items():
        if not isinstance(calls, list):
            raise ValueError("Task calls must be a list: " + key)
        for call in calls:
            if not isinstance(call, list) or len(call) != 2:
                raise ValueError("Task entry must be [name, comment]: " + key)
            _text(call[0], "Task POU name", True)
            _text(call[1], "Task POU comment")


def _validate_unserialized(items, objects):
    if not isinstance(items, list):
        raise ValueError("Unserialized objects must be a list")
    result = []
    for item in items:
        _keys(item, set(["name", "type_guid", "parent_guid"]), "Unserialized object")
        _text(item["name"], "Unserialized name", True)
        _guid(item["type_guid"], "Unserialized type")
        if item["parent_guid"] is not None and item["parent_guid"] not in objects:
            raise ValueError("Unserialized object parent is not a serialized object: " + item["name"])
        result.append(dict(item))
    return sorted(result, key=lambda item: json_bytes(item))


def _inventory(value):
    _keys(value, INVENTORY_KEYS, "Inventory")
    records = value["objects"]
    if not isinstance(records, list):
        raise ValueError("Inventory objects must be a list")
    for node in records:
        _metadata(node, "Inventory object", with_hashes=True)
    object_directories(records)
    objects = dict((node["guid"], node) for node in records)
    _validate_task_calls(value["task_calls"], objects)
    _validate_unserialized(value["unserialized_objects"], objects)
    return objects


def _expected_directories(files):
    directories = set()
    for relative in files:
        parts = relative.split("/")[:-1]
        for count in range(1, len(parts) + 1):
            directories.add("/".join(parts[:count]))
    return directories


def load_package(root):
    root = os.path.abspath(root)
    payload = {}
    file_hashes, directories = _package_snapshot(root, payload, lambda relative: relative != PROJECT_SNAPSHOT)
    package = _decode_package(root, file_hashes, directories, payload)
    if _package_snapshot(root) != (file_hashes, directories):
        raise ValueError("Package changed while being read: " + root)
    return package


def _decode_package(root, file_hashes, directories, payload):
    def raw_file(relative):
        if relative not in payload:
            raise IOError(errno.ENOENT, "Missing package file", os.path.join(root, relative))
        return payload[relative]

    def parse_json(relative):
        return decode_json(raw_file(relative), os.path.join(root, relative))

    project = parse_json("project.json")
    has_snapshot = isinstance(project, dict) and PROJECT_SNAPSHOT_HASH in project
    _keys(project, PROJECT_KEYS | ({PROJECT_SNAPSHOT_HASH} if has_snapshot else set()), "Project")
    if project["format"] != FORMAT:
        raise ValueError("Unsupported project format: " + str(project["format"]))
    _text(project["environment"], "Project environment", True)
    for field in ("baseline_sha256", "inventory_sha256"):
        _hash(project[field], "Project " + field)
    for field, relative in (("baseline_sha256", ".native/baseline.export"),
                            ("inventory_sha256", ".native/inventory.json")):
        if file_hashes.get(relative) != project[field]:
            raise ValueError("Package hash mismatch: " + relative)
    inventory = parse_json(".native/inventory.json")
    base_objects = _inventory(inventory)
    _validate_native(raw_file(".native/baseline.export"), inventory["objects"])
    objects, metadata_paths = {}, {}
    for relative in sorted(file_hashes):
        if relative.startswith("objects/") and relative.endswith("/_object.json"):
            node = parse_json(relative)
            _metadata(node, relative)
            key = node["guid"]
            if key in objects:
                raise ValueError("Duplicate desired object GUID: " + key)
            objects[key] = node
            metadata_paths[key] = relative
    if set(objects) != set(base_objects):
        raise ValueError("Desired and baseline GUID sets differ; creation/deletion is unsupported")
    paths = object_directories(list(objects.values()))
    expected_files = set(["project.json", ".native/baseline.export", ".native/inventory.json"])
    if has_snapshot:
        _hash(project[PROJECT_SNAPSHOT_HASH], "Project snapshot")
        if file_hashes.get(PROJECT_SNAPSHOT) != project[PROJECT_SNAPSHOT_HASH]:
            raise ValueError("Package hash mismatch: " + PROJECT_SNAPSHOT)
        expected_files.add(PROJECT_SNAPSHOT)
    texts, task_calls = {}, {}
    for key, node in objects.items():
        base = base_objects[key]
        for field in ("type_guid", "storage"):
            if node[field] != base[field]:
                raise ValueError("Immutable object field changed: " + key + "/" + field)
        expected_meta = paths[key] + "/_object.json"
        if metadata_paths[key] != expected_meta:
            raise ValueError("Object path does not match name/parent metadata: " + key)
        expected_files.add(expected_meta)
        texts[key] = {}
        for part in base["text_hashes"]:
            relative = paths[key] + "/" + part + ".st"
            raw = raw_file(relative)
            try:
                content = raw.decode("utf-8-sig")
                texts[key][part] = text_bytes(content).decode("utf-8")
            except (UnicodeError, ValueError) as error:
                raise ValueError(u"Read ST {0}: {1}".format(relative, error))
            expected_files.add(relative)
        if key in inventory["task_calls"]:
            relative = paths[key] + "/task-calls.json"
            calls = parse_json(relative)
            if calls != inventory["task_calls"][key]:
                raise ValueError("Task projection is read-only: " + key)
            task_calls[key] = calls
            expected_files.add(relative)
    if set(file_hashes) != expected_files:
        raise ValueError("Unexpected or missing package files: " + repr(sorted(set(file_hashes) ^ expected_files)))
    if directories != _expected_directories(expected_files):
        raise ValueError("Unexpected or missing package directories")
    return {"root": root, "project": project, "inventory": inventory,
            "base_objects": base_objects, "objects": objects, "texts": texts,
            "task_calls": task_calls, "paths": paths, "file_hashes": file_hashes,
            "fingerprint": digest(json_bytes(file_hashes))}


def write_package(destination, native_bytes, records, texts, task_calls=None,
                  unserialized=None, environment=None, project_snapshot=None):
    destination = os.path.abspath(destination)
    staging = destination + ".partial"
    if os.path.lexists(destination) or os.path.lexists(staging):
        raise ValueError("Package destination already exists: " + destination)
    _check_ancestors(destination)
    if not os.path.isdir(os.path.dirname(destination)):
        raise ValueError("Package parent directory does not exist: " + destination)
    payloads = _build_payload(native_bytes, records, texts, task_calls, unserialized,
                              environment, project_snapshot)
    for relative in payloads:
        prospective_path(destination, relative)
        prospective_path(staging, relative)
    file_hashes, directories = _payload_snapshot(payloads)
    # Decode exactly the bytes we intend to publish. From here on validate the
    # actual files and directories against that snapshot, including after rename.
    package = _decode_package(destination, file_hashes, directories, payloads)
    _write_payload(staging, payloads)
    expected = (file_hashes, directories)
    if _package_snapshot(staging) != expected:
        raise ValueError("Staged package differs from validated payload: " + staging)
    if os.path.lexists(destination):
        raise ValueError("Package destination appeared during export: " + destination)
    _check_ancestors(destination)
    os.rename(staging, destination)
    if _package_snapshot(destination) != expected:
        raise ValueError("Published package differs from validated payload: " + destination)
    return package


def _build_payload(native_bytes, records, texts, task_calls, unserialized,
                   environment, project_snapshot):
    environment = DEFAULT_ENVIRONMENT if environment is None else environment
    _text(environment, "Environment", True)
    paths = object_directories(records)
    if not isinstance(texts, dict) or set(texts) - set(paths):
        raise ValueError("Texts must map known object GUIDs")
    nodes, payloads = [], {}
    for record in sorted(records, key=lambda node: node["guid"]):
        _metadata(record, "Export object")
        node = dict(record)
        parts = texts.get(node["guid"], {})
        if not isinstance(parts, dict):
            raise ValueError("Text parts must be a mapping: " + node["guid"])
        encoded = dict((part, text_bytes(content)) for part, content in parts.items())
        node["text_hashes"] = dict((part, digest(raw)) for part, raw in encoded.items())
        _metadata(node, "Export text object", with_hashes=True)
        nodes.append(node)
        directory = paths[node["guid"]]
        payloads[directory + "/_object.json"] = json_bytes(record)
        for part, raw in encoded.items():
            payloads[directory + "/" + part + ".st"] = raw
    objects = dict((node["guid"], node) for node in nodes)
    task_calls = {} if task_calls is None else task_calls
    _validate_task_calls(task_calls, objects)
    stable = _validate_unserialized([] if unserialized is None else unserialized, objects)
    inventory = {"objects": nodes, "task_calls": task_calls, "unserialized_objects": stable}
    for key, calls in task_calls.items():
        payloads[paths[key] + "/task-calls.json"] = json_bytes(calls)
    payloads[".native/baseline.export"] = native_bytes
    payloads[".native/inventory.json"] = json_bytes(inventory)
    project = {"format": FORMAT, "environment": environment,
        "baseline_sha256": digest(native_bytes),
        "inventory_sha256": digest(payloads[".native/inventory.json"])}
    if project_snapshot is not None:
        if not project_snapshot:
            raise ValueError("Project snapshot is empty")
        payloads[PROJECT_SNAPSHOT] = project_snapshot
        project[PROJECT_SNAPSHOT_HASH] = digest(project_snapshot)
    payloads["project.json"] = json_bytes(project)
    return payloads


def _payload_snapshot(payloads):
    return dict((path, digest(raw)) for path, raw in payloads.items()), _expected_directories(payloads)


def _write_payload(staging, payloads):
    os.mkdir(staging)
    for relative in sorted(payloads):
        path = confined_path(staging, relative)
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            os.makedirs(parent)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o666), "wb") as stream:
            stream.write(payloads[relative])
