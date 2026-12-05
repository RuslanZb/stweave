# -*- coding: utf-8 -*-
"""Prove a single complete EtherCAT hardware branch and its independence from ST."""
from __future__ import unicode_literals

from codesys_git.messages import message

import copy
import re

from codesys_git.export_compare import _entry_lists
from codesys_git.model import APPLICATION, GVL, POU, TASK
from codesys_git.native_guard import _ancestors, _canonical, _parse
from ethercat_delta import (INDEX, LIBRARY_MANAGER, OBJECT, PLC_LOGIC, allowed_plc_shifts, reset_timestamp,
                            driver_libraries, field, one, require, verify_library, verify_plc)
from ethercat_graph import build_graph
from merge_proof import PACKAGE_METADATA, _label, _validate_export_projections

TASK_CONFIGURATION = "ae1de277-a207-4a28-9efb-456c06bd52f3"
IEC_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DECLARATION = re.compile(r"\AVAR_GLOBAL\s+((?:[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z_][A-Za-z0-9_]*\s*;\s*)+)END_VAR\s*\Z",
                         re.I)
MEMBER = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z_][A-Za-z0-9_]*)\s*;")
SCALAR = set("BOOL BYTE WORD DWORD LWORD SINT USINT INT UINT DINT UDINT LINT ULINT REAL LREAL".split())
DEVICE_PROPERTY = "cdadfc2b-8598-4621-ad56-5b1df7db910f"
DEVICE_IDENTITY = "{05ee0b98-6639-4276-bc32-b75578b819ef}"
EMPTY_DEVICE_FIELDS = set(("TypeList", "Connectors", "CustomItems", "FunctionalChildren", "UserManagement",
                           "RightsManagement", "PlaceholderResolution", "RedirectedPlaceholderResolution", "Device"))


def _symbols(text):
    return set(word.upper() for word in IEC_NAME.findall(text))


def _topology(package):
    root, records, entries, views = _parse(package["native_xml"])
    return root, records, entries, views, build_graph(records, entries, views)


def _device_rows(state):
    _, _, entries, views, graph = state
    return {key: (views[key], _canonical(entries[key])) for key in graph["devices"]} if graph else {}


def hardware_candidates(base, branches):
    # An unchanged EtherCAT subtree can accompany either ST branch.
    baseline = _device_rows(_topology(base))
    changed = []
    for side, package, label in branches:
        try:
            if package["native_xml"] != base["native_xml"] and _device_rows(_topology(package)) != baseline:
                changed.append(side)
        except ValueError as error:
            raise ValueError(label + " — " + str(error))
    return changed


def _members(package, key):
    source = package["texts"][key].get("declaration", "")
    match = DECLARATION.match(source.strip())
    require(match is not None, _label(package, key) + message(": a new mapping requires a simple VAR_GLOBAL.", ": для новой привязки требуется простой VAR_GLOBAL."))
    rows = [(symbol.upper(), kind.upper()) for symbol, kind in MEMBER.findall(match.group(1))]
    require(len(rows) == len(dict(rows)) and all(kind in SCALAR for _, kind in rows),
            _label(package, key) + message(": ambiguous name or unsupported IEC type.", ": неоднозначное имя или неподдерживаемый тип IEC."))
    return dict(rows)


def _references(branch, app, graph, old_graph, added):
    records = branch["objects"]
    existing_rows = set(old_graph["mappings"] if old_graph else ())
    after = set(graph["mappings"])
    symbols = set(graph.get("symbols", ())) | set(old_graph.get("symbols", ()) if old_graph else ())
    symbols.update(records[key]["name"] for key in graph["devices"])
    for row in existing_rows | after:
        symbols.update(_symbols(row[-1].split(".", 1)[-1]))
    gvl = {}
    for row in after - existing_rows:
        device, _, channel, _, kind, symbol = row
        parts = symbol.upper().split(".")
        label = _label(branch, device) + "/" + channel + ": " + symbol
        require(len(parts) == 3 and parts[0] == records[app]["name"].upper() and
                all(IEC_NAME.match(part) and IEC_NAME.match(part).end() == len(part) for part in parts),
                label + message(": expected a qualified IEC mapping Application.GVL.Variable.", ": требуется квалифицированная IEC-привязка Application.GVL.Variable."))
        groups = [key for key, node in records.items() if node["type_guid"] == GVL and
                  node["parent_guid"] == app and node["name"].upper() == parts[1]]
        require(len(groups) == 1, label + message(": the mapped GVL is missing or ambiguous.", ": GVL привязки отсутствует или неоднозначен."))
        group = groups[0]
        if group not in gvl:
            gvl[group] = (_members(branch, group), set())
        members, mapped = gvl[group]
        require(members.get(parts[2]) == ("BOOL" if kind.upper() == "BIT" else kind.upper()),
                label + message(": IEC type differs from the channel type.", ": тип IEC не совпадает с типом канала."))
        mapped.add(parts[2])
    supported = set()
    for key, (members, mapped) in gvl.items():
        if key in added:
            require(set(members) == mapped, _label(branch, key) + message(": added global symbols outside I/O.", ": добавлены глобальные символы вне I/O."))
            supported.add(key)
    return supported, {str(symbol).upper() for symbol in symbols}


def _task(branch, graph, app, entries, added):
    name = graph["task_name"]
    if not name:
        return set()
    records = branch["objects"]
    matches = [key for key, node in records.items() if node["type_guid"] == TASK and
               node["name"].upper() == name.upper() and app in _ancestors(key, records)]
    require(len(matches) == 1, message("Master cyclic task missing or ambiguous: ", "Циклическая задача мастера отсутствует или неоднозначна: ") + name)
    task = matches[0]
    parent = records[task]["parent_guid"]
    require(records[parent]["type_guid"] == TASK_CONFIGURATION and records[parent]["parent_guid"] == app,
            _label(branch, task) + message(": unknown cyclic task configuration.", ": неизвестная конфигурация циклической задачи."))
    if task not in added:
        return set()
    obj = one(entries[task], OBJECT)
    require(branch["task_calls"].get(task) == [] and field(obj, "Kindoftask") == "Cyclic"
            and field(obj, "AllowEmpty") == "True" and field(obj, "SynchTask") == ""
            and field(obj, "Event") == "" and field(obj, "ExternalEvent") == "",
            _label(branch, task) + message(": the added task must be an empty cyclic bus task.", ": добавленная задача должна быть пустой циклической задачей шины."))
    return {task}


def _validate_companion(entries, records, app, graph, gvl, task):
    for key in gvl | task:
        node = entries[key]
        record = records[key]
        parent = record["parent_guid"]
        meta = one(node, "Single[@Name='MetaObject']")
        path = one(node, "Array[@Name='Path']")
        native_names = ["PLC Logic" if records[item]["type_guid"] == PLC_LOGIC else records[item]["name"]
                        for item in _ancestors(key, records)]
        require(field(meta, "ParentGuid") == parent and [item.text for item in path] == native_names
                and _canonical(one(meta, "Dictionary[@Name='Properties']")) ==
                ("Dictionary", (("Name", "Properties"), ("Type", "{2c41fa04-1834-41c1-816e-303c7aa2c05b}")), "", ()),
                record["name"] + message(": unsupported native path or properties.", ": неподдержанная форма нативного пути или свойств."))
        if key in gvl:
            obj = one(node, OBJECT)
            require(record["parent_guid"] == app and field(obj, "ParameterList") == "False"
                    and field(obj, "AddAttributeSubsequent") == "False"
                    and [item.get("Name") for item in obj] ==
                    ["Interface", "NetVarProperties", "ParameterList", "AddAttributeSubsequent"]
                    and _canonical(one(obj, "Null[@Name='NetVarProperties']")) ==
                    ("Null", (("Name", "NetVarProperties"),), "", ()) and
                    obj.findtext("Single[@Name='Interface']/Single[@Name='TextDocument']/"
                                 "Single[@Name='LineInfoPersistence']") == key + "_Decl_LineIds",
                    record["name"] + message(": GVL contains additional settings.", ": GVL содержит дополнительные настройки."))


def _device_envelope(before, entry, label):
    after = copy.deepcopy(entry)
    first, second = one(before, OBJECT), one(after, OBJECT)
    require(first.attrib == second.attrib and first.tag == second.tag,
            label + message(": device content type changed.", ": изменился тип содержимого устройства."))
    second[:] = list(first)
    second.text = first.text
    one(after, INDEX).text = one(before, INDEX).text
    reset_timestamp(before, after, label)
    require(_canonical(before) == _canonical(after),
            label + message(": device metadata changed outside the configuration.", ": изменились метаданные устройства за пределами конфигурации."))


def _device_shape(entry, label, added):
    obj = one(entry, OBJECT)
    for node in obj:
        if node.get("Name") in EMPTY_DEVICE_FIELDS:
            require(not len(node) and not (node.text or "").strip(),
                    label + message(": unsupported device field ", ": неподдерживаемое поле устройства ") + node.get("Name"))
    require(not any(node.get("Name") in ("TextDocument", "TextBlobForSerialisation", "Implementation", "Declaration")
                    for node in obj.iter()),
            label + message(": device contains additional program text.", ": устройство содержит дополнительный программный текст."))
    if not added:
        return
    require([item.get("Name") for item in entry] ==
            ["IsRoot", "MetaObject", "Object", "ParentSVNodeGuid", "Path", "Index"] and
            field(entry, "IsRoot") == "False", label + message(": unknown native device wrapper.", ": неизвестная нативная оболочка устройства."))
    meta = one(entry, "Single[@Name='MetaObject']")
    require([item.get("Name") for item in meta] ==
            ["Guid", "ParentGuid", "Name", "Properties", "TypeGuid", "EmbeddedTypeGuids", "Timestamp"],
            label + message(": additional device metadata.", ": дополнительные метаданные устройства."))
    properties = one(meta, "Dictionary[@Name='Properties']")
    identity = one(properties, "Entry/Value/Single/Single[@Name='DeviceIdentification']")
    require(len(properties) == 1 and len(properties[0]) == 2 and len(properties[0][0]) == 1
            and len(properties[0][1]) == 1 and len(properties[0][1][0]) == 1
            and properties.findtext("Entry/Key/Single") == DEVICE_PROPERTY
            and identity.attrib == {"Name": "DeviceIdentification", "Type": DEVICE_IDENTITY, "Method": "IArchivable"}
            and [item.get("Name") for item in identity] == ["Type", "Id", "Version", "BaseName"]
            and not any(len(item) for item in identity),
            label + message(": identification metadata could not be verified.", ": не подтверждены метаданные идентификации."))
    device_id = obj.find("Single[@Name='Id']")
    if device_id is not None:
        native_identity = copy.deepcopy(identity)
        native_identity.set("Name", "Id")
        require(_canonical(native_identity) == _canonical(device_id),
                label + message(": metadata identity differs from the device object.", ": идентификация метаданных расходится с объектом устройства."))


def _verify_entries(base, branch, before, after, graph, old_graph, app, new_companions):
    old_root, old_records, old, old_views, _ = before
    new_root, records, new, views, _ = after
    plc, master = graph["plc"], graph["master"]
    attaching = old_graph is None
    if attaching:
        require(master not in old and plc in old, message("The master must be added to an existing PLC.", "Мастер должен быть добавлен к существующему PLC."))
    else:
        require((plc, master) == (old_graph["plc"], old_graph["master"]),
                message("Replacing the master or moving an EtherCAT branch between PLCs is unsupported.", "Замена мастера или перенос ветки EtherCAT между PLC не поддержаны."))
    old_devices = old_graph["devices"] if old_graph else set()
    outside = set(old) - old_devices
    require(outside <= set(new), message("Removed object outside EtherCAT: ", "Удалён объект вне EtherCAT: ") +
            ", ".join(_label(base, key) for key in sorted(outside - set(new))))
    require(not (graph["devices"] & outside), message("An existing unrelated object moved into EtherCAT.", "Существующий посторонний объект перемещён в EtherCAT."))
    require(set(new) - set(old) <= graph["devices"] | new_companions,
            message("Added object outside EtherCAT: ", "Добавлен объект вне EtherCAT: ") + ", ".join(_label(branch, key)
                for key in sorted(set(new) - set(old) - graph["devices"] - new_companions)))
    require(all(views[key] == old_views[plc] for key in graph["devices"] | new_companions),
            message("EtherCAT objects must be in the PLC view.", "Объекты EtherCAT должны находиться в представлении PLC."))
    old_ids = {node.text for node in old_root.iter("Single") if node.get("Type") == "System.Guid"}
    reused = (set(new) - set(old)) & old_ids
    require(not reused, message("The GUID of the added object matches an original reference: ", "GUID добавленного объекта совпадает с исходной ссылкой: ") + ", ".join(sorted(reused)))
    for key in sorted(graph["devices"]):
        _device_shape(new[key], _label(branch, key), key not in old)

    dependencies = driver_libraries(new, graph["devices"])
    shift = allowed_plc_shifts(old, new,
                               [key for key in old if old_records[key]["parent_guid"] == plc],
                               [key for key in new if records[key]["parent_guid"] == plc],
                               master, attaching)
    lib_symbols = set()
    for key in sorted(set(old) & set(new)):
        if key in graph["devices"]:
            require(base["objects"][key] == branch["objects"][key] and base["paths"][key] == branch["paths"][key],
                    _label(branch, key) + message(": moving or renaming a device is unsupported.", ": перенос или переименование устройства не поддержаны."))
            _device_envelope(old[key], new[key], _label(branch, key))
            continue
        if key == plc:
            verify_plc(old[key], new[key], old_graph, graph, dependencies)
        elif records[key]["type_guid"] == LIBRARY_MANAGER and records[key]["parent_guid"] == app:
            lib_symbols.update(verify_library(old[key], new[key], dependencies))
        else:
            entry = new[key]
            if key in shift:
                entry = copy.deepcopy(entry)
                one(entry, INDEX).text = shift[key]
            require(_canonical(old[key]) == _canonical(entry),
                    _label(base, key) + message(": native object changed outside EtherCAT.", ": изменён нативный объект вне EtherCAT."))

    common_outside = (set(old) & set(new)) - graph["devices"]
    old_order = _entry_lists(old_root, common_outside)
    new_order = _entry_lists(new_root, common_outside)
    require(old_order == new_order and _canonical(old_root) == _canonical(new_root),
            message("Project settings, the view or the order of objects outside EtherCAT changed.", "Изменились настройки проекта, представление или порядок объектов вне EtherCAT."))
    return lib_symbols


def _verify_projection(base, branch, hardware, companions):
    common = set(base["objects"]) & set(branch["objects"])
    for key in sorted(common):
        for field_name in ("objects", "paths", "base_objects", "texts", "task_calls"):
            require(base[field_name].get(key) == branch[field_name].get(key),
                    _label(base, key) + message(": existing object changed (", ": изменился существующий объект (") + field_name + ").")
    require(branch["inventory"]["unserialized_objects"] == base["inventory"]["unserialized_objects"],
            message("Unserialized objects changed.", "Изменились несериализованные объекты."))
    before, after = base["file_hashes"], branch["file_hashes"]
    additions = set(branch["objects"]) - set(base["objects"])
    removals = set(base["objects"]) - set(branch["objects"])
    allowed_added = {branch["paths"][key] + "/_object.json" for key in additions}
    for key in companions:
        leaf = "/declaration.st" if branch["objects"][key]["type_guid"] == GVL else "/task-calls.json"
        allowed_added.add(branch["paths"][key] + leaf)
    allowed_removed = {base["paths"][key] + "/_object.json" for key in removals}
    changed = {name for name in set(before) & set(after) if before[name] != after[name]}
    require(removals <= hardware and set(after) - set(before) == allowed_added
            and set(before) - set(after) == allowed_removed and changed <= PACKAGE_METADATA
            and before[".native/baseline.export"] != after[".native/baseline.export"],
            message("The hardware branch files do not match the verified objects.", "Состав файлов аппаратной ветки расходится с подтверждёнными объектами."))


def prove_hardware(base, branch):
    _validate_export_projections(base)
    _validate_export_projections(branch)
    before, after = _topology(base), _topology(branch)
    _, records, entries, _, graph = after
    old_graph = before[-1]
    require(graph is not None and _device_rows(before) != _device_rows(after),
            message("The EtherCAT topology or configuration change could not be verified.", "Изменение топологии или конфигурации EtherCAT не подтверждено."))
    apps = [key for key, node in base["objects"].items() if node["type_guid"] == APPLICATION and
            graph["plc"] in _ancestors(key, base["objects"])]
    require(len(apps) == 1, message("Expected one existing Application under the master's PLC.", "Нет единственной существующей Application под PLC мастера."))
    app = apps[0]
    added = set(entries) - set(before[2])
    gvl, symbols = _references(branch, app, graph, old_graph, added)
    if old_graph:
        symbols.update(base["objects"][key]["name"].upper() for key in old_graph["devices"])
    for topology in (old_graph, graph):
        if topology and topology["task_name"]:
            symbols.add(topology["task_name"].upper())
    task = _task(branch, graph, app, entries, added)
    _validate_companion(entries, records, app, graph, gvl, task)
    libraries = _verify_entries(base, branch, before, after, graph, old_graph, app, gvl | task)
    _verify_projection(base, branch, graph["devices"] | (old_graph["devices"] if old_graph else set()), gvl | task)
    for key in gvl:
        symbols.add(records[key]["name"].upper())
        symbols.update(_members(branch, key))
    for key in task:
        symbols.add(records[key]["name"].upper())
    return symbols | {name.upper() for name in libraries}


def require_independent_st(base, branch, implementation, hardware_symbols):
    target = next(key for key, path in base["paths"].items() if path + "/implementation.st" == implementation)
    records = base["objects"]
    name = records[target]["name"].upper()
    applications = {key for key in _ancestors(target, records) if records[key]["type_guid"] == APPLICATION}
    require(len(applications) == 1, message("The ST PROGRAM must belong to one Application.", "ST PROGRAM должна принадлежать одной Application."))
    matches = [key for key, record in records.items() if record["type_guid"] == POU and
               record["name"].upper() == name and applications.intersection(_ancestors(key, records))]
    calls = [call for key, rows in base["task_calls"].items() if applications.intersection(_ancestors(key, records))
             for call, _ in rows if call.upper() == name]
    require(matches == [target] and len(calls) == 1,
            message("Expected one unambiguous direct call to the ST PROGRAM from an existing task: ", "Ожидается один однозначный прямой вызов ST PROGRAM существующей задачей: ") + implementation)
    touched = {name}
    for package in (base, branch):
        for text in package["texts"][target].values():
            touched.update(_symbols(text))
    # A reference through an unchanged POU can still refer to a mapped symbol.
    queue = list(touched)
    by_name = {}
    for key, node in records.items():
        if key == target or not applications.intersection(_ancestors(key, records)):
            continue
        if key in base["texts"] and base["texts"][key]:
            by_name.setdefault(node["name"].upper(), []).append(key)
    checked = {target}
    while queue:
        for key in by_name.get(queue.pop(), ()):
            if key in checked:
                continue
            checked.add(key)
            for text in base["texts"][key].values():
                new_symbols = _symbols(text) - touched
                queue.extend(new_symbols)
                touched.update(new_symbols)
    overlap = touched & hardware_symbols
    require(not overlap, implementation + message(": overlaps EtherCAT symbols: ", ": пересечение с символами EtherCAT: ") + ", ".join(sorted(overlap)))
