# -*- coding: utf-8 -*-
"""Freeze application input and publish an independently verified result.

No CODESYS API is called here. The caller must finish semantic validation before
publication. A failed run keeps its .partial directory for inspection. Windows
directory rename rejects an existing destination; this is not a durability or
hostile-concurrent-writer guarantee.
"""
import os

from .messages import message

from .apply_contract import prepare_application
from .tree_package import (confined_path, decode_json, digest, json_bytes, load_package,
                           package_files, package_matches, prospective_path, read_bytes, string_types)


def _checked_absolute(path):
    path = os.path.abspath(path)
    confined_path(os.path.dirname(path), os.path.basename(path))
    return path


def _contains(parent, child):
    parent, child = os.path.normcase(parent), os.path.normcase(child)
    return parent == child or child.startswith(parent.rstrip("/\\") + os.sep)


def new_directory_path(path):
    path = _checked_absolute(path)
    if os.path.lexists(path):
        raise ValueError("Destination already exists: " + path)
    if not os.path.isdir(os.path.dirname(path)):
        raise ValueError("Destination parent does not exist: " + path)
    return path


def _check_targets(source_root, plan_path, destination, staging):
    if staging != destination + ".partial":
        raise ValueError("Apply session staging does not match destination")
    for target in (destination, staging):
        _checked_absolute(target)
        if _contains(source_root, target) or _contains(target, source_root):
            raise ValueError("Apply destination must be separate from source package: " + target)
        if _contains(target, plan_path):
            raise ValueError("Apply destination contains the source plan: " + target)
    if not os.path.isdir(os.path.dirname(destination)):
        raise ValueError("Apply destination parent does not exist: " + destination)
    if os.path.lexists(destination):
        raise ValueError("Apply destination already exists: " + destination)


def _write_new(path, raw):
    """Never truncate a file that appeared after validation."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
    except (IOError, OSError) as error:
        raise ValueError(u"Write application file {0}: {1}".format(path, error))


def assert_source_unchanged(session):
    """Check the original package and plan, including reparse-point guards."""
    source_root = _checked_absolute(session["source_root"])
    plan_path = _checked_absolute(session["plan_path"])
    if not package_matches(source_root, session["source_file_hashes"]):
        raise ValueError("Apply source package changed: " + source_root)
    if digest(read_bytes(plan_path)) != session["plan_hash"]:
        raise ValueError("Apply source plan changed: " + plan_path)
    return True


def _assert_frozen_unchanged(session):
    staging = session["staging"]
    frozen_root = confined_path(staging, "input")
    if not package_matches(frozen_root, session["source_file_hashes"]):
        raise ValueError("Apply frozen input changed: " + frozen_root)
    frozen_plan = confined_path(staging, "plan.json")
    if digest(read_bytes(frozen_plan)) != session["plan_hash"]:
        raise ValueError("Apply frozen plan changed: " + frozen_plan)


def begin_application(package_path, plan_path, destination, expected_fingerprint=None, expected_plan_hash=None):
    """Validate first, then freeze exact input bytes in destination.partial.

    The returned session contains only JSON-serializable values. No source file
    is modified. Existing output or staging paths always cause a refusal.
    """
    package = load_package(package_path)
    source_root = package["root"]
    plan_path = _checked_absolute(plan_path)
    plan_raw = read_bytes(plan_path)
    plan_hash = digest(plan_raw)
    if ((expected_fingerprint is not None and package["fingerprint"] != expected_fingerprint) or
            (expected_plan_hash is not None and plan_hash != expected_plan_hash)):
        raise ValueError(message("The draft or plan changed. Run Review again.", "Черновик или план изменился. Повторите Review."))
    plan = decode_json(plan_raw, plan_path)
    prepared = prepare_application(package, plan)
    destination = _checked_absolute(destination)
    staging = destination + ".partial"
    _check_targets(source_root, plan_path, destination, staging)
    if os.path.lexists(staging):
        raise ValueError("Apply staging already exists: " + staging)

    # All known paths are checked before the first write. A valid source can
    # be too deep after nesting the repeated export under evidence/.
    for relative in package["file_hashes"]:
        for prefix in ("input/", "tree/", "tree.partial/", "evidence/repeat/",
                       "evidence/repeat.partial/"):
            prospective_path(staging, prefix + relative)
    for relative in ("input", "plan.json", "session.json", "result.project",
                     "tree/project.json", "report.json", "completion.json",
                     "evidence/roundtrip.project", "evidence/final.export",
                     "evidence/repeat.export"):
        confined_path(staging, relative)
    labels = ["00-imported", "01-built", "final-reopened", "roundtrip-reopened"]
    labels.extend("operation-{0:02d}".format(index + 1)
                  for index in range(len(prepared["operations"])))
    for label in labels:
        for extension in (".export", ".json"):
            confined_path(staging, "evidence/" + label + extension)

    payload = {}
    for relative, expected_hash in package["file_hashes"].items():
        raw = read_bytes(confined_path(source_root, relative))
        if digest(raw) != expected_hash:
            raise ValueError("Apply source changed while freezing input: " + relative)
        payload[relative] = raw
    session = {"destination": destination, "staging": staging,
               "source_root": source_root,
               "source_file_hashes": dict(package["file_hashes"]),
               "plan_path": plan_path, "plan_hash": plan_hash,
               "plan": plan, "prepared": prepared}
    assert_source_unchanged(session)
    # Recheck after reading: do not adopt another writer's partial directory.
    _check_targets(source_root, plan_path, destination, staging)
    if os.path.lexists(staging):
        raise ValueError("Apply staging appeared during preparation: " + staging)
    try:
        os.mkdir(staging)
        frozen_root = confined_path(staging, "input")
        os.mkdir(frozen_root)
        for relative in sorted(payload):
            path = confined_path(frozen_root, relative)
            parent = os.path.dirname(path)
            if not os.path.isdir(parent):
                os.makedirs(parent)
            _write_new(path, payload[relative])
        _write_new(confined_path(staging, "plan.json"), plan_raw)
        _assert_frozen_unchanged(session)
        session["package"] = dict(package, root=frozen_root)
        assert_source_unchanged(session)
    except (IOError, OSError) as error:
        raise ValueError(u"Freeze application input in {0}: {1}".format(staging, error))
    return session


def publish_application(session, required_files, verified_files=None):
    """Publish after the caller's semantic checks; return a complete hash map.

    completion.json records verified bytes, not proof of CODESYS equivalence.
    A marker in a .partial directory is never a published result. Publication
    errors preserve the directory, and no inverse CODESYS operations are used.
    """
    destination, staging = session["destination"], session["staging"]
    _check_targets(session["source_root"], session["plan_path"], destination, staging)
    if not isinstance(required_files, (list, tuple)) or not required_files:
        raise ValueError("Publish requires a nonempty sequence of relative file paths")
    if any(not isinstance(path, string_types) for path in required_files):
        raise ValueError("Publish required paths must be text")
    if len(set(required_files)) != len(required_files):
        raise ValueError("Publish required paths must be unique")
    for relative in required_files:
        confined_path(staging, relative)
    completion_path = confined_path(staging, "completion.json")
    if os.path.lexists(completion_path):
        raise ValueError("Apply completion marker already exists: " + completion_path)
    assert_source_unchanged(session)
    _assert_frozen_unchanged(session)
    file_hashes = package_files(staging)
    if verified_files is not None:
        published_output = dict((name, value) for name, value in file_hashes.items()
                                if name == "result.project" or name.startswith("tree/"))
        if published_output != verified_files:
            raise ValueError("Apply output changed before publication: " + staging)
    for relative in required_files:
        if relative not in file_hashes:
            raise ValueError("Publish required output file is missing: " + relative)
    completion = {"format": "codesys-tree-application-v1", "status": "verified",
                  "input_fingerprint": session["package"]["fingerprint"],
                  "plan_sha256": session["plan_hash"], "file_hashes": file_hashes}
    completion_raw = json_bytes(completion)
    _write_new(completion_path, completion_raw)
    expected_files = dict(file_hashes)
    expected_files["completion.json"] = digest(completion_raw)
    if package_files(staging) != expected_files:
        raise ValueError("Apply staging changed before publication: " + staging)
    assert_source_unchanged(session)
    _check_targets(session["source_root"], session["plan_path"], destination, staging)
    try:
        os.rename(staging, destination)
    except (IOError, OSError) as error:
        raise ValueError(u"Publish application {0}: {1}".format(destination, error))
    return {"destination": destination, "files": expected_files,
            "completion_sha256": expected_files["completion.json"]}
