# -*- coding: utf-8 -*-
"""Prove the native PLC and library changes that accompany EtherCAT attachment."""
from __future__ import unicode_literals

from codesys_git.messages import message

import copy
import re

from codesys_git.native_guard import _canonical, _tail

META = "Single[@Name='MetaObject']"
OBJECT = "Single[@Name='Object']"
INDEX = "Single[@Name='Index']"
TIMESTAMP = META + "/Single[@Name='Timestamp']"
LIBRARY_MANAGER = "adb5cb65-8e1d-4a00-b70a-375ea27582f3"
PLC_LOGIC = "40b404f9-e5dc-42c6-907f-c89f4a517386"
DRIVER_LIBS = ".//Single[@Name='DriverInfo']/List[@Name='RequiredLibs']/Single"

# SP21 Patch 4 resolves the EtherCAT driver catalog on the first attachment.
# Some resolutions are present even if the project uses none of their devices.
# Restrict those ambient resolutions to their measured system libraries.
CATALOG = {
    "IODrvEtherCAT": "IODrvEtherCAT, 4.1.0.0 (3S - Smart Software Solutions GmbH)",
    "IODrvEtherCATDriver": "IODrvEtherCATDriver, 4.10.0.0 (CODESYS)",
    "EtherCATStackLibrary": "EtherCATStack, 4.10.0.0 (CODESYS)",
    "IoDrvEL6224": "IoDrvEL6224, 4.10.0.0 (CODESYS)",
    "IoDrvSIG300": "IoDrvSIG300, 4.10.0.0 (CODESYS)",
}
LIBRARY_FIELDS = {
    "Optional": ("bool", "False"),
    "ResolverGuid": ("System.Guid", "b303f5ce-75ff-4668-a777-7da8debb449c"),
    "SystemLibrary": ("bool", "True"),
    "HideWhenReferencedAsDependency": ("bool", "False"),
    "PublishSymbolsInContainer": ("bool", "False"),
    "QualifiedOnly": ("bool", "False"),
    "LinkAllContent": ("bool", "False"),
}


def require(condition, message):
    if not condition:
        raise ValueError(message("EtherCAT profile. ", "Профиль EtherCAT. ") + message)


def one(node, path):
    items = node.findall(path)
    require(len(items) == 1, message("Expected exactly one XML entry ", "Требуется ровно одна запись XML ") + path)
    return items[0]


def field(node, name):
    return node.findtext("Single[@Name='" + name + "']")


def reset_timestamp(before, after, label):
    left, right = one(before, TIMESTAMP), one(after, TIMESTAMP)
    require(left.attrib == {"Name": "Timestamp", "Type": "long"} and right.attrib == left.attrib
            and not len(left) and not len(right)
            and re.match(r"\A[0-9]+\Z", left.text or "") and re.match(r"\A[0-9]+\Z", right.text or "")
            and int(right.text) >= int(left.text), label + message(": invalid Timestamp.", ": неверный Timestamp."))
    right.text = left.text


def driver_libraries(entries, devices):
    result = {}
    for key in devices:
        for node in entries[key].findall(DRIVER_LIBS):
            placeholder = field(node, "PlaceHolderLib")
            if not placeholder or field(node, "loadAsSystemLibrary") != "True":
                continue
            name, version, vendor = (field(node, part) for part in ("LibName", "Version", "Vendor"))
            if name and version and vendor and (version == "*" or re.match(r"\A\d+\.\d+\.\d+\.\d+\Z", version)):
                result.setdefault(placeholder, set()).add((name, version, vendor))
    return result


def _resolutions(node):
    if _canonical(node) == ("Null", (("Name", "PlaceholderResolution"),), "", ()):
        return []
    require(node.tag == "Dictionary2" and node.attrib == {"Name": "PlaceholderResolution"}
            and not (node.text or "").strip(), message("Unknown PlaceholderResolution format.", "Неизвестный формат PlaceholderResolution."))
    result = []
    for row in node:
        keys = row.findall("Key/Single")
        values = row.findall("Value/Single")
        require(len(keys) == len(values) == 1 and list(row) == [row.find("Key"), row.find("Value")]
                and not row.attrib and row.tag == "Entry" and not _tail(row)
                and all(not parent.attrib and len(parent) == 1 and not (parent.text or "").strip()
                        and not _tail(parent) for parent in row)
                and all(value.attrib == {"Type": "string"} and not len(value) and bool(value.text)
                        and not _tail(value) for value in keys + values), message("Unknown PlaceholderResolution entry.", "Неизвестная запись PlaceholderResolution."))
        result.append((keys[0].text, values[0].text))
    require(len(dict(result)) == len(result), message("Duplicate key in PlaceholderResolution.", "В PlaceholderResolution повторяется ключ."))
    return result


def _pci_modules(entry, connector_id):
    connectors = entry.findall(OBJECT + "/Single[@Name='ConnectorList']/List[@Name='InnerList']/Single")
    matches = [node for node in connectors if field(node, "ConnectorId") == connector_id]
    require(len(matches) == 1 and field(matches[0], "Interface") == "Common.PCI"
            and field(matches[0], "Role") == "Parent", message("The parent Common.PCI connector was not found.", "Не найден родительский разъём Common.PCI."))
    return one(matches[0], "Single[@Name='Adapters']/List[@Name='Adapters']/Single/List[@Name='Modules']")


def _resolved(placeholder, value, dependencies):
    for name, version, vendor in dependencies.get(placeholder, ()):
        pattern = (re.escape(name) + r", " +
                   (r"[0-9]+(?:\.[0-9]+){3}" if version == "*" else re.escape(version)) +
                   r" \(" + re.escape(vendor) + r"\)\Z")
        if re.match(pattern, value, re.I):
            return True
    return False


def verify_plc(before, entry, old_graph, graph, dependencies):
    after = copy.deepcopy(entry)
    attaching = old_graph is None
    if attaching:
        connector = field(graph["plc_connector"], "ConnectorId")
        left, right = _pci_modules(before, connector), _pci_modules(after, connector)
        matching = [item for item in right if _canonical(item) ==
                    ("Single", (("Type", "System.Guid"),), graph["master"], ()) and not _tail(item)]
        require(len(matching) == 1, message("The Common.PCI connection to the new master could not be verified.", "Не подтверждена связь Common.PCI с новым мастером."))
        right.remove(matching[0])
        if not len(right) and not (right.text or "").strip():
            right.text = left.text
        require(_canonical(left) == _canonical(right), message("Other PLC connections changed.", "Изменились другие подключения PLC."))
    owner = one(after, OBJECT)
    left, right = (one(one(item, OBJECT), "*[@Name='PlaceholderResolution']") for item in (before, after))
    previous, current = _resolutions(left), _resolutions(right)
    old_keys = dict(previous)
    require([row for row in current if row[0] in old_keys] == previous,
            message("An existing PLC library resolution changed.", "Изменилось прежнее разрешение библиотек PLC."))
    for name, resolution in current:
        if name not in old_keys:
            require((attaching and CATALOG.get(name) == resolution) or _resolved(name, resolution, dependencies),
                    message("PLC library resolution could not be verified against EtherCAT: ", "Разрешение библиотеки PLC не подтверждено EtherCAT: ") + name)
    replacement = copy.deepcopy(left)
    replacement.tail = right.tail
    owner[list(owner).index(right)] = replacement
    if attaching or previous != current:
        reset_timestamp(before, after, "PLC")
    require(_canonical(before) == _canonical(after), message("The PLC entry changed outside the EtherCAT connection.", "Изменилась запись PLC вне подключения EtherCAT."))


def verify_library(before, entry, dependencies):
    if _canonical(before) == _canonical(entry):
        return set()
    after = copy.deepcopy(entry)
    path = OBJECT + "/List[@Name='Items']"
    left, right = one(before, path), one(after, path)
    require(len(right) > len(left), message("Library Manager changed without adding EtherCAT dependencies.", "Library Manager изменился без добавления зависимостей EtherCAT."))
    placeholders = {field(row, "PlaceholderName") for row in left}
    identifiers = {field(row, "Id") for row in left}
    namespaces = {field(row, "Namespace") for row in left}
    added = set()
    for library in list(right)[len(left):]:
        _verify_library_item(library, dependencies, placeholders, identifiers, namespaces)
        added.add(field(library, "Namespace"))
        right.remove(library)
    reset_timestamp(before, after, "Library Manager")
    require(_canonical(before) == _canonical(after), message("Existing Library Manager entries changed.", "Изменились прежние записи Library Manager."))
    return added


def _verify_library_item(library, dependencies, placeholders, identifiers, namespaces):
    require(library.tag == "Single" and library.attrib ==
            {"Type": "{4723ebe7-5bfc-43c6-be6b-5097002ef6b4}", "Method": "IArchivable"}
            and not (library.text or "").strip() and not _tail(library)
            and len(library) == len(LIBRARY_FIELDS) + 5, message("Unknown EtherCAT library entry.", "Неизвестная запись библиотеки EtherCAT."))
    placeholder, resolution, namespace = (field(library, name) or "" for name in
                                         ("PlaceholderName", "DefaultResolution", "Namespace"))
    require(placeholder not in placeholders and namespace not in namespaces
            and (namespace == placeholder or (placeholder, namespace) == ("IODrvEtherCAT", "IoDrvEthercatLib"))
            and _resolved(placeholder, resolution, dependencies),
            message("Unverified library or duplicate namespace: ", "Неподтверждённая библиотека или повторное пространство имён: ") + placeholder)
    fields = dict(LIBRARY_FIELDS, PlaceholderName=("string", placeholder), DefaultResolution=("string", resolution),
                  Namespace=("string", namespace))
    for name, (kind, value) in fields.items():
        node = one(library, "Single[@Name='" + name + "']")
        require(_canonical(node) == ("Single", (("Name", name), ("Type", kind)), value, ()) and not _tail(node),
                message("Unexpected EtherCAT library property: ", "Неожиданное свойство библиотеки EtherCAT: ") + name)
    identifier = one(library, "Single[@Name='Id']")
    require(identifier.attrib == {"Name": "Id", "Type": "long"} and not len(identifier)
            and not _tail(identifier) and re.match(r"\A[0-9]+\Z", identifier.text or "")
            and int(identifier.text) < 2 ** 32
            and identifier.text not in identifiers
            and _canonical(one(library, "Null[@Name='Params']")) == ("Null", (("Name", "Params"),), "", ()),
            message("Unexpected EtherCAT library ID or parameters.", "Неожиданный ID или параметры библиотеки EtherCAT."))
    placeholders.add(placeholder)
    identifiers.add(identifier.text)
    namespaces.add(namespace)


def _positions(entries, members):
    positions = {}
    for key in members:
        raw = one(entries[key], INDEX).text or ""
        require(re.match(r"\A(?:-1|0|[1-9][0-9]*)\Z", raw), message("Unknown object Index ", "Неизвестный Index объекта ") + key)
        index = int(raw)
        if index >= 0:
            require(index not in positions, message("Ambiguous PLC object Index: ", "Неоднозначный Index объектов PLC: ") + raw)
            positions[index] = key
    return positions


def allowed_plc_shifts(old, new, old_children, new_children, master, attaching):
    if not attaching:
        return {}
    left, right = _positions(old, old_children), _positions(new, new_children)
    positions = [index for index, key in right.items() if key == master]
    require(len(positions) == 1, message("The Index of the new master is undefined.", "Не определён Index нового мастера."))
    index = positions[0]
    shifted = {position + (position >= index): key for position, key in left.items()}
    require(right == dict(list(shifted.items()) + [(index, master)]),
            message("The order of existing PLC children changed.", "Нарушен порядок существующих дочерних объектов PLC."))
    return {key: str(position) for position, key in left.items() if position >= index}

