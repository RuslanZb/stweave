# -*- coding: utf-8 -*-
"""Admit only independently exported ST PROGRAM implementations to a merge draft."""
from __future__ import unicode_literals

from codesys_git.messages import message

import copy

from codesys_git.apply_contract import PROFILE_ENVIRONMENT, _validate_profile
from codesys_git.native_guard import _parse, compare_native
from codesys_git.st_edit import DECLARATION, IMPLEMENTATION, require_pou, require_target
from codesys_git.tree_package import PROJECT_SNAPSHOT, digest, json_bytes, text_bytes
from codesys_git.tree_plan import CONFLICT_MARKER


PACKAGE_METADATA = frozenset((".native/baseline.export", PROJECT_SNAPSHOT,
                              ".native/inventory.json", "project.json"))
EXACT_IMPLEMENTATION = "exact planned ST implementation"
ALLOWED_NATIVE_REASONS = frozenset((EXACT_IMPLEMENTATION,
                                    "measured ST UniqueIdGenerator refresh",
                                    "measured ST Timestamp refresh"))


def _label(package, key):
    return "{0} [{1}]".format(package["paths"].get(key, key), key)


def _validate_export_projections(package):
    """A self-consistent package hash alone does not link API projections to XML."""
    if package["project"]["environment"] != PROFILE_ENVIRONMENT:
        raise ValueError(message("project.json: required environment ", "project.json: требуется среда ") + PROFILE_ENVIRONMENT)
    if package["file_hashes"].get(PROJECT_SNAPSHOT) in (None, digest(b"")):
        raise ValueError(PROJECT_SNAPSHOT + message(": missing or invalid nonempty .project snapshot.", ": отсутствует целостный непустой снимок .project."))
    _validate_profile(package)
    for relative, value in (("project.json", package["project"]),
                            (".native/inventory.json", package["inventory"])):
        if package["file_hashes"][relative] != digest(json_bytes(value)):
            raise ValueError(relative + message(": bytes differ from the native export format.", ": байты отличаются от формата штатного экспорта."))
    _, _, entries, _ = _parse(package["native_xml"])
    for key in sorted(entries):
        entry = entries[key]
        for part, field in (("declaration", DECLARATION), ("implementation", IMPLEMENTATION)):
            nodes = entry.findall(field)
            text = package["texts"][key].get(part)
            # Some native-only objects carry editor text outside the API
            # projection. The full native comparison covers those fields.
            if text is None:
                continue
            relative = package["paths"][key] + "/" + part + ".st"
            if (len(nodes) != 1 or len(nodes[0]) or
                    text_bytes(nodes[0].text or "") != text_bytes(text)):
                raise ValueError(relative + message(": ST projection differs from native XML.", ": проекция ST расходится с native XML."))
            if package["file_hashes"][relative] != digest(text_bytes(text)):
                raise ValueError(relative + message(": ST bytes differ from the native export format.", ": байты ST отличаются от формата штатного экспорта."))
            for number, line in enumerate(text.split("\n"), 1):
                if CONFLICT_MARKER.match(line):
                    raise ValueError(message("{0}:{1}: unresolved merge marker.", "{0}:{1}: маркер неразрешённого слияния.").format(relative, number))
        if key in package["task_calls"]:
            listings = entry.findall("Single[@Name='Object']/List[@Name='PouList']")
            if len(listings) != 1:
                raise ValueError(_label(package, key) + message(": unknown task call format in native XML.", ": неизвестный формат вызовов задачи в native XML."))
            calls = [[item.findtext("Single[@Name='Name']") or "",
                      item.findtext("Single[@Name='Comment']") or ""] for item in listings[0]]
            if calls != package["task_calls"][key]:
                raise ValueError(_label(package, key) + message(": task order and call projection differ from native XML.", ": проекция порядка и вызовов задачи расходится с native XML."))


def _changed_implementations(base, branch):
    changed = []
    keys = sorted(set(base["objects"]) | set(branch["objects"]))
    for key in keys:
        if key not in branch["objects"]:
            raise ValueError(_label(base, key) + message(": object removed.", ": объект удалён."))
        label = _label(branch, key)
        if key not in base["objects"]:
            raise ValueError(label + message(": object added.", ": объект добавлен."))
        if base["objects"][key] != branch["objects"][key] or base["paths"][key] != branch["paths"][key]:
            raise ValueError(label + message(": object properties or path changed. Ancestor: ", ": изменены свойства или путь объекта. Предок: ") + _label(base, key))
        if base["task_calls"].get(key) != branch["task_calls"].get(key):
            raise ValueError(label + message(": task calls or their order changed.", ": изменились вызовы задачи или их порядок."))
        old, new = base["texts"][key], branch["texts"][key]
        if set(old) != set(new):
            raise ValueError(label + message(": ST parts changed.", ": изменился состав частей ST."))
        for part in sorted(old):
            if old[part] == new[part]:
                continue
            relative = branch["paths"][key] + "/" + part + ".st"
            if part != "implementation":
                raise ValueError(relative + message(": declaration changed.", ": изменилось объявление."))
            changed.append((key, relative))
    return changed


def _check_native(base, branch, implementations):
    edits = {key: branch["texts"][key]["implementation"] for key, _ in implementations}
    try:
        report = compare_native(base["native_xml"], branch["native_xml"], edits=edits,
                                branch_implementations=True)
    except ValueError as error:
        raise ValueError(".native/baseline.export: {0}".format(error))
    allowed = report["allowed_differences"]
    unexpected = report["unexplained_differences"] + [
        item for item in allowed
        if item["guid"] not in edits or item["reason"] not in ALLOWED_NATIVE_REASONS]
    if unexpected:
        item = unexpected[0]
        label = _label(branch, item["guid"]) if item["guid"] else ".native/baseline.export"
        raise ValueError("{0}, {1}: {2}".format(label, item["path"], item["reason"]))
    confirmed = {item["guid"] for item in allowed if item["reason"] == EXACT_IMPLEMENTATION}
    for key, relative in implementations:
        if key not in confirmed:
            raise ValueError(relative + message(": native XML does not match the exact edited text.", ": native XML не подтвердил точный текст правки."))


def prove(base, branch):
    """Return all admitted ST paths after validating the complete branch export."""
    try:
        _validate_export_projections(base)
    except ValueError as error:
        raise ValueError(message("Common ancestor. {0}", "Общий предок. {0}").format(error))
    _validate_export_projections(branch)
    implementations = _changed_implementations(base, branch)
    inventory = copy.deepcopy(branch["inventory"])
    items = {item["guid"]: item for item in inventory["objects"]}
    for key, relative in implementations:
        node = branch["objects"][key]
        try:
            require_target(node, branch["texts"], branch["objects"])
            if require_pou(node, branch["texts"][key]["declaration"]) != "PROGRAM":
                raise ValueError(message("The verified branch profile supports ST PROGRAM implementations.", "Проверенный профиль ветки поддерживает реализацию ST PROGRAM."))
        except ValueError as error:
            raise ValueError("{0}: {1}".format(relative, error))
        items[key]["text_hashes"]["implementation"] = base["base_objects"][key]["text_hashes"]["implementation"]
    if inventory != base["inventory"]:
        raise ValueError(message(".native/inventory.json: inventory changed outside the selected implementation.", ".native/inventory.json: инвентарь изменился за пределами выбранной реализации."))
    _check_native(base, branch, implementations)
    before, after = base["file_hashes"], branch["file_hashes"]
    changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
    paths = sorted(relative for _, relative in implementations)
    expected = (PACKAGE_METADATA | set(paths)) if paths else set()
    if changed != expected:
        if not paths:
            raise ValueError(message("A branch with no ST edits must match its ancestor exactly. Differences: ", "Ветка без правки ST должна целиком совпадать с предком. Отличаются: ") +
                             ", ".join(sorted(changed)))
        raise ValueError(message("Changed files differ from the export of the ST edits. Differences: ", "Набор изменённых файлов расходится с экспортом правок ST. Отличия: ") +
                         ", ".join(sorted(changed ^ expected)))
    return paths
