# -*- coding: utf-8 -*-
"""Read the closed EtherCAT connector graph of a native project export."""
from __future__ import unicode_literals

from codesys_git.messages import message

import re

from codesys_git.apply_contract import DEVICE
from codesys_git.tree_package import ZERO_GUID, _guid


OBJECT = "Single[@Name='Object']"
META_PARENT = "Single[@Name='MetaObject']/Single[@Name='ParentGuid']"
PATH = "Array[@Name='Path']"
CONNECTOR_LIST = "Single[@Name='ConnectorList']/List[@Name='InnerList']"
ADAPTERS = "Single[@Name='Adapters']/List[@Name='Adapters']"
MODULE_ROWS = ADAPTERS + "/Single/*[@Name='Modules']/Single"
PARAMETERS = "Single[@Name='HostParameterSet']/*[@Name='Params']"
SUB_ELEMENTS = "Single[@Name='SubElements']/List2[@Name='elements']/Single"
MAPPING_ROWS = "Single[@Name='Mappings']/List2[@Name='Mappings']"
TASK = "Single[@Name='DriverInfo']/Single[@Name='BusCycleTask']"
ETHERCAT = "Common.Ethercat"
PCI = "Common.PCI"
NATURAL = re.compile(r"\A[0-9]+\Z")
IEC_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")


def _require(condition, detail):
    if not condition:
        raise ValueError(message("EtherCAT graph: ", "Граф EtherCAT: ") + detail)


def _optional(node, path, label):
    rows = node.findall(path)
    _require(len(rows) <= 1, label + message(": duplicate field ", ": повторяющееся поле ") + path)
    return rows[0] if rows else None


def _value(node, path, label):
    row = _optional(node, path, label)
    _require(row is None or not len(row), label + message(": expected a simple field ", ": ожидается простое поле ") + path)
    return row.text if row is not None else None


def _field(node, name, label):
    return _value(node, "Single[@Name='" + name + "']", label)


def _modules(connector, label):
    adapters = _optional(connector, ADAPTERS, label)
    _require(adapters is not None, label + message(": connector adapters missing.", ": отсутствуют адаптеры коннектора."))
    result = []
    for adapter in adapters:
        rows = _optional(adapter, "*[@Name='Modules']", label)
        _require(adapter.tag == "Single" and rows is not None and rows.tag in ("Array", "List"),
                 label + message(": unsupported linked module list.", ": неподдерживаемый список связанных модулей."))
        for row in rows:
            _require(row.tag == "Single" and row.attrib == {"Type": "System.Guid"} and not len(row),
                     label + message(": unsupported module reference.", ": неподдерживаемая ссылка на модуль."))
            key = row.text
            _guid(key, label + message(": module reference", ": ссылка на модуль"))
            if key == ZERO_GUID:
                _require(rows.tag == "Array" and _field(adapter, "AllowEmptySlot", label) == "True",
                         label + message(": empty slot outside the fixed list.", ": пустой слот вне фиксированного списка."))
            else:
                result.append(key)
    _require(len(result) == len(set(result)), label + message(": duplicate module reference.", ": повторяющаяся ссылка на модуль."))
    return tuple(result)


def _connectors(entry, label):
    obj = _optional(entry, OBJECT, label)
    trunk = _optional(obj, CONNECTOR_LIST, label) if obj is not None else None
    _require(trunk is not None and len(trunk), label + message(": connector list missing.", ": отсутствует список коннекторов."))
    result = []
    seen = set()
    for node in trunk:
        key = _field(node, "ConnectorId", label)
        role = _field(node, "Role", label)
        interface = _field(node, "Interface", label)
        _require(node.tag == "Single" and NATURAL.match(key or "") and int(key) not in seen
                 and role in ("Parent", "Child") and interface and interface == interface.strip(),
                 label + message(": ambiguous connector ID, interface or role.", ": неоднозначный ID, интерфейс или роль коннектора."))
        seen.add(int(key))
        result.append((node, key, role, interface, _modules(node, label)))
    return result


def _index(entry, label):
    value = _field(entry, "Index", label)
    _require(NATURAL.match(value or ""), label + message(": invalid module index in the tree.", ": неверный индекс модуля в дереве."))
    return int(value)


def _parameters(connector, label):
    params = _optional(connector, PARAMETERS, label)
    return () if params is None else params.findall("Single")


def _elements(data):
    pending = [data]
    while pending:
        leaf = pending.pop()
        yield leaf
        pending.extend(reversed(leaf.findall(SUB_ELEMENTS)))


def _channel_type(leaf, label):
    data_type = _optional(leaf, "Single[@Name='BaseType']", label)
    if data_type is not None and not len(data_type):
        return data_type.text
    kind = _field(leaf, "Type", label)
    if data_type is not None:
        _require(_field(data_type, "Type", label) == kind, label + message(": ambiguous I/O element type.", ": неоднозначный тип элемента I/O."))
    return kind


def _channel_mappings(entry, connectors, key, label):
    mapped = []
    recognized = set()
    locations = set()
    for connector, port, _, _, _ in connectors:
        for parameter in _parameters(connector, label):
            data = _optional(parameter, "Single[@Name='DalaElement']", label)
            if data is None:
                continue
            for leaf in _elements(data):
                mapping = _optional(leaf, "Single[@Name='IoMapping']", label)
                if mapping is None:
                    continue
                recognized.add(mapping)
                rows = _optional(mapping, MAPPING_ROWS, label)
                _require(rows is not None, label + message(": unsupported I/O mapping structure.", ": неподдерживаемая структура привязки I/O."))
                if not len(rows):
                    continue
                parameter_id = _field(parameter, "Id", label)
                identifier = _field(leaf, "Identifier", label)
                channel = identifier or (parameter_id if leaf is data else None)
                direction = _field(parameter, "ChannelType", label)
                kind = _channel_type(leaf, label)
                _require(NATURAL.match(parameter_id or "") and channel and kind and
                         direction in ("Input", "Output") and (port, channel) not in locations,
                         label + message(": unknown or ambiguous I/O channel, direction or mapping type.", ": неизвестный или неоднозначный канал, направление или тип привязки I/O."))
                locations.add((port, channel))
                _require(len(rows) == 1 and rows[0].tag == "Single", label + message(": ambiguous I/O mapping.", ": неоднозначная привязка I/O."))
                variable = _field(rows[0], "Variable", label)
                _require(variable and len(rows[0]) == 1 and all(IEC_NAME.match(part)
                         for part in variable.split(".")), label + message(": unsupported I/O mapping variable.", ": неподдерживаемая переменная привязки I/O."))
                mapped.append((key, port, channel, direction, kind, variable))
    all_mappings = set(entry.findall(".//Single[@Name='IoMapping']"))
    _require(recognized == all_mappings, label + message(": I/O mapping outside known connector elements.", ": привязка I/O вне известных элементов коннектора."))
    return mapped


def _symbols(entry, label):
    result = set()
    mapped_variables = set(entry.findall(".//Single[@Name='IoMapping']//Single[@Name='Variable']"))
    instance_variables = set()
    for node in entry.findall(".//Single[@Name='Instance']"):
        variable = _optional(node, "Single[@Name='Variable']", label)
        if variable is None:
            continue
        instance_variables.add(variable)
        value = variable.text
        _require(not len(variable) and value and all(IEC_NAME.match(part) for part in value.split(".")),
                 label + message(": unknown instance IEC symbol.", ": неизвестный IEC-символ экземпляра."))
        result.add(value)
    variables = set(entry.findall(".//Single[@Name='Variable']"))
    _require(variables == mapped_variables | instance_variables,
             label + message(": variable outside an I/O mapping or instance.", ": переменная вне привязки I/O или экземпляра."))
    return result


def _bus_task(entry, ports, bus, label):
    name = _value(bus, TASK, label) if bus is not None else None
    task_names = {node.text for node in entry.findall(".//" + TASK) if node.text}
    task_guids = [_field(entry.find(OBJECT), "GuidBusCycleTask", label)]
    for connector, _, _, _, _ in ports:
        task_guids.append(_field(connector, "BusCycleTaskGuid", label))
        _require(not _field(connector, "IoUpdateTask", label),
                 label + message(": unsupported I/O update task selection.", ": неподдерживаемый выбор задачи обновления I/O."))
    _require(not task_names or (task_names == {name} and IEC_NAME.match(name or "")),
             label + message(": cyclic task has no unique link to the master connector.", ": циклическая задача не привязана однозначно к коннектору мастера."))
    _require(all(value in (None, ZERO_GUID) for value in task_guids),
             label + message(": selecting a task by GUID is unsupported.", ": выбор задачи по GUID не поддержан."))
    return name or None


def build_graph(records, entries, views):
    """Prove a single PCI-attached EtherCAT master and its reciprocal module links."""
    interfaces = {key: row.findall(OBJECT + "/" + CONNECTOR_LIST + "/Single")
                  for key, row in entries.items()}
    candidates = {key for key, connectors in interfaces.items() if any(
        node.text == ETHERCAT for connector in connectors for node in connector.findall("Single[@Name='Interface']"))}
    if not candidates:
        return None

    labels = {key: node["name"] + " (" + key + ")" for key, node in records.items()}
    parsed = {key: _connectors(entries[key], labels[key]) for key in candidates}
    masters = [(key, port) for key in sorted(candidates) for port in parsed[key]
               if port[2:4] == ("Parent", ETHERCAT)]
    _require(len(masters) == 1, message("expected exactly one parent connector ", "ожидается ровно один родительский коннектор ") + ETHERCAT + ".")
    master, bus = masters[0]
    plc = records[master]["parent_guid"]
    _require(plc in records and records[plc]["type_guid"] == DEVICE and records[plc]["parent_guid"] is None
             and records[master]["type_guid"] == DEVICE and views[master] == views[plc],
             labels[master] + message(": the master must belong to the root PLC.", ": мастер должен принадлежать корневому PLC."))
    pci = [port for port in _connectors(entries[plc], labels[plc])
           if port[2:4] == ("Parent", PCI) and master in port[4]]
    _require(len(pci) == 1, labels[master] + message(": expected one Common.PCI backlink from the PLC.", ": требуется одна обратная связь Common.PCI от PLC."))

    devices, mappings, symbols = set(), [], set()
    pending = [(master, plc, PCI, (records[plc]["name"],))]
    tree_children = {}
    for key, record in records.items():
        tree_children.setdefault(record["parent_guid"], set()).add(key)
    while pending:
        key, parent, interface, ancestors = pending.pop()
        _require(key in entries and key not in devices, message("broken or duplicate link to ", "оборванная или повторяющаяся связь с ") + key)
        label = labels[key]
        entry = entries[key]
        path = _optional(entry, PATH, label)
        _require(records[key]["parent_guid"] == parent and _value(entry, META_PARENT, label) == parent
                 and path is not None and tuple(node.text for node in path) == ancestors
                 and views[key] == views[plc], label + message(": graph and tree owners differ.", ": владелец в графе и в дереве не совпадает."))
        obj = _optional(entry, OBJECT, label)
        host = _field(obj, "HostObjectGuid", label)
        _require(host == plc if records[key]["type_guid"] == DEVICE else host in (None, plc),
                 label + message(": node points outside its PLC.", ": узел указывает за пределы своего PLC."))
        ports = parsed.get(key)
        if ports is None:
            ports = _connectors(entry, label)
        incoming = [port for port in ports if port[2] == "Child"]
        _require(len(incoming) == 1 and incoming[0][3:] == (interface, (parent,)),
                 label + message(": no unique reciprocal connector ", ": нет однозначного встречного коннектора ") + interface + ".")
        _require(interface not in (ETHERCAT, PCI) or records[key]["type_guid"] == DEVICE,
                 label + message(": expected a device object on the bus.", ": ожидается объект устройства на шине."))

        children = []
        child_indexes = []
        for port in ports:
            if port[2] != "Parent":
                continue
            _require(key != master or port == bus or not port[4],
                     label + message(": unrelated branch on the master connector.", ": посторонняя ветка на коннекторе мастера."))
            indexes = [_index(entries[child], labels[child]) for child in port[4] if child in entries]
            _require(len(indexes) == len(port[4]) and indexes == sorted(set(indexes)),
                     label + message(": connector module order or membership differs from the tree.", ": порядок или состав модулей коннектора не совпадает с деревом."))
            child_indexes.extend(indexes)
            children.extend((child, key, port[3], ancestors + (records[key]["name"],)) for child in port[4])
        child_keys = {child[0] for child in children}
        _require(len(child_keys) == len(children) == len(set(child_indexes))
                 and child_keys == tree_children.get(key, set()),
                 label + message(": tree descendants differ from the connector links.", ": состав потомков в дереве и их связи через коннекторы не совпадают."))
        devices.add(key)
        pending.extend(reversed(children))
        mappings.extend(_channel_mappings(entry, ports, key, label))
        symbols.update(_symbols(entry, label))
        name = _bus_task(entry, ports, bus[0] if key == master else None, label)
        if key == master:
            task_name = name
    _require(candidates <= devices, message("found an EtherCAT connector outside the verified topology.", "найден коннектор EtherCAT вне доказанной топологии."))
    for key in set(interfaces) - devices:
        for connector in interfaces[key]:
            if key == plc and connector is pci[0][0]:
                continue
            _require(not devices.intersection(row.text for row in connector.findall(MODULE_ROWS)),
                     labels[key] + message(": unrelated link to an EtherCAT node.", ": посторонняя связь с узлом EtherCAT."))
    return {"plc": plc, "master": master, "devices": devices,
            "task_name": task_name, "mappings": tuple(mappings), "symbols": symbols,
            "plc_connector": pci[0][0]}
