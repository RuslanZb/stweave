# -*- coding: utf-8 -*-
"""Preconditions for structural or ST application."""
from __future__ import unicode_literals

from .messages import english_message

import copy
import unicodedata

from codesys_git.model import APPLICATION, DUT, FOLDER, GVL, POU, TEXT_PARTS
from codesys_git.tree_package import PROJECT_SNAPSHOT_HASH, digest, json_bytes, object_directories, text_bytes
from codesys_git.tree_plan import build_plan


META_FIELDS = ("guid", "type_guid", "parent_guid", "name", "storage")
MOVABLE_TYPES = frozenset((FOLDER, POU, DUT, GVL))
PROFILE_ENVIRONMENT = "CODESYS 3.5 SP21 Patch 4"
NATIVE_TYPES = frozenset((
    FOLDER, APPLICATION,
    "8753fe6f-4a22-4320-8103-e553c4fc8e04",  # project settings
    "225bfe47-7336-4dbc-9419-4105a7c831fa",  # device
    "40b404f9-e5dc-42c6-907f-c89f4a517386",  # PLC logic
    "adb5cb65-8e1d-4a00-b70a-375ea27582f3",  # library manager
    "ae1de277-a207-4a28-9efb-456c06bd52f3",  # task configuration
    "98a2708a-9b18-4f31-82ed-a1465b24fa2d",  # task
))
TRANSIENT_TYPES = frozenset((
    "413e2a7d-adb1-4d2c-be29-6ae6e4fab820",  # task call
    "8e687a04-7ca7-42d3-be06-fcbda676c5ef",  # visualization style role
))
DEVICE = "225bfe47-7336-4dbc-9419-4105a7c831fa"


def needs_project_snapshot(records):
    return any(node["type_guid"] not in TEXT_PARTS and (
        node["type_guid"] not in NATIVE_TYPES or
        (node["type_guid"] == DEVICE and node["parent_guid"] is not None))
        for node in records)


class ApplyProfileError(ValueError):
    def __init__(self, limitations):
        self.limitations = limitations
        ValueError.__init__(self, english_message("Prepare application: ",
            "Подготовка Apply: ") + "; ".join(limitations))


def _validate_profile(package):
    limitations = []
    if package.get("project", {}).get("environment") != PROFILE_ENVIRONMENT:
        limitations.append(english_message("unsupported environment; expected ",
            "Неподдерживаемая среда. Требуется ") + PROFILE_ENVIRONMENT)
    for records in (package["base_objects"], package["objects"]):
        if sum(node["type_guid"] == APPLICATION for node in records.values()) != 1:
            limitations.append(english_message("the structural ST profile requires exactly one Application",
                "Для структурных изменений ST в проекте должно быть ровно одно приложение."))
        paths = object_directories(list(records.values()))
        for key in sorted(records, key=paths.get):
            node = records[key]
            kind = node["type_guid"]
            if kind in TEXT_PARTS:
                expected_storage = "native_plus_text"
            elif kind in NATIVE_TYPES or PROJECT_SNAPSHOT_HASH in package["project"]:
                expected_storage = "native_only"
            else:
                limitations.append(english_message("unsupported profile object {0} (type {1})",
                    "Объект {0} (тип {1}) выходит за рамки профиля.").format(paths[key], kind))
                continue
            if node["storage"] != expected_storage:
                limitations.append(english_message("unsupported storage for profile object ",
                    "Профиль не поддерживает способ хранения объекта ") + paths[key])
    descriptions = package["inventory"]["unserialized_objects"]
    _stable_descriptions(descriptions, english_message("Prepare application",
        "Подготовка Apply"))
    for item in descriptions:
        if item["type_guid"] not in TRANSIENT_TYPES:
            parent = package["paths"].get(item["parent_guid"])
            path = parent + "/" + item["name"] if parent else item["name"]
            limitations.append(english_message("unsupported transient object {0} (type {1})",
                "Неподдерживаемый несериализуемый объект {0} (тип {1})").format(path, item["type_guid"]))
    if limitations:
        raise ApplyProfileError(sorted(set(limitations)))


def _metadata(records):
    return dict((key, dict((field, node[field]) for field in META_FIELDS))
                for key, node in records.items())


def _name_key(name):
    return unicodedata.normalize("NFC", name).upper()


def _ancestors(records, key):
    seen = set()
    while key is not None:
        if key in seen or key not in records:
            raise ValueError(english_message("Apply contract: cyclic or missing ancestor: ",
                "Apply: цепочка родителей неполна или содержит цикл у объекта ") + key)
        seen.add(key)
        yield records[key]
        key = records[key]["parent_guid"]


def _application(records, key):
    for node in _ancestors(records, key):
        if node["type_guid"] == APPLICATION:
            return node["guid"]
    return None


def _can_execute(records, operation):
    key = operation["guid"]
    node = records[key]
    kind = operation["operation"]
    parent = operation["after"] if kind == "move" else node["parent_guid"]
    name = operation["after"] if kind == "rename" else node["name"]
    if parent is not None and any(ancestor["guid"] == key for ancestor in _ancestors(records, parent)):
        return False
    for other_key, other in records.items():
        if other_key != key and other["parent_guid"] == parent and _name_key(other["name"]) == _name_key(name):
            return False
    return True


def prepare_application(package, plan):
    """Validate an already loaded snapshot and order structural operations.

    The caller must still verify the actual input files, import the baseline,
    validate its captured identity/text hashes, and check the actual IDE version.
    This does not authorize or execute an IDE mutation.
    """
    current_plan = build_plan(package)
    if not isinstance(plan, dict) or json_bytes(plan) != json_bytes(current_plan):
        raise ValueError(english_message("Prepare application: stale package or modified plan; rebuild and review it",
            "Подготовка Apply: дерево устарело или план изменился. Пересоберите и проверьте план."))
    return prepare_built_plan(package, current_plan)


def prepare_built_plan(package, plan):
    """Validate the application profile of a plan built from this snapshot."""
    if plan["status"] == "blocked":
        findings = ["{0}:{1} ({2})".format(issue["code"], issue["guid"], issue["message"])
                    for issue in plan["issues"]
                    if issue["severity"] == "blocking"]
        raise ValueError(english_message("Prepare application: blocked plan: ",
            "Подготовка Apply: план заблокирован: ") + ", ".join(findings))
    for issue in plan["issues"]:
        if issue["severity"] != "review" or issue["code"] != "inherited_properties_not_checked":
            raise ValueError(english_message("Prepare application: unresolved issue: ",
                "Подготовка Apply: остаётся нерешённое замечание: ") + issue["code"])
    _validate_profile(package)
    old = _metadata(package["base_objects"])
    desired = _metadata(package["objects"])
    operations = copy.deepcopy(plan["operations"])
    if PROJECT_SNAPSHOT_HASH in package["project"] and any(
            op["operation"] != "edit_text" or op.get("part") != "implementation"
            for op in operations):
        raise ValueError(english_message("Prepare application: project snapshot supports only ST implementation edits",
            "Подготовка Apply: для снимка проекта поддержаны только изменения реализации ST."))
    if any(op['operation'] == 'edit_text' for op in operations):
        from .local_variable import declaration_pair, validate_pair
        from .st_edit import require_target
        if old != desired:
            raise ValueError(english_message('Prepare application: ST edit requires unchanged metadata',
                "Подготовка Apply: правка ST требует неизменных метаданных."))
        if declaration_pair(operations):
            validate_pair(package, operations)
            return {'operations': operations, 'expected': copy.deepcopy(desired),
                    'input_fingerprint': package['fingerprint']}
        if any(op['operation'] != 'edit_text' or op.get('part') != 'implementation' for op in operations):
            raise ValueError(english_message('Prepare application: only implementation edits without other operations are supported',
                "Подготовка Apply: допускаются только правки реализации ST без других операций."))
        if len(set(op['guid'] for op in operations)) != len(operations):
            raise ValueError(english_message('Prepare application: duplicate implementation target',
                "Подготовка Apply: реализация одного объекта указана несколько раз."))
        for operation in operations:
            key = operation['guid']
            node = desired[key]
            if node['storage'] != 'native_plus_text':
                raise ValueError(english_message('Prepare application: ST edit requires text storage: ',
                    "Подготовка Apply: для редактирования ST нужен объект с текстовым представлением: ") + key)
            if _application(old, key) is None:
                raise ValueError(english_message('Prepare application: ST POU must belong to Application or ordinary folder: ',
                    "Подготовка Apply: объект ST POU должен находиться в приложении или обычной папке: ") + key)
            require_target(node, package['texts'], desired)
        return {'operations': operations, 'expected': copy.deepcopy(desired),
                'input_fingerprint': package['fingerprint']}
    for operation in operations:
        key, kind = operation["guid"], operation["operation"]
        node = desired[key]
        if kind == "rename":
            if node["type_guid"] != FOLDER:
                raise ValueError(english_message("Prepare application: only folder renaming is supported: ",
                    "Подготовка Apply: можно переименовывать только папки: ") + key)
            field = "name"
        elif kind == "move":
            if node["type_guid"] not in MOVABLE_TYPES:
                raise ValueError(english_message("Prepare application: unsupported move type: ",
                    "Подготовка Apply: перемещение объекта этого типа не поддерживается: ") + key)
            parent = desired.get(node["parent_guid"])
            if parent is None or parent["type_guid"] not in (APPLICATION, FOLDER):
                raise ValueError(english_message("Prepare application: unsupported destination parent: ",
                    "Подготовка Apply: тип родительского объекта назначения не поддерживается: ") + key)
            field = "parent_guid"
        else:
            raise ValueError(english_message("Prepare application: structural-only stage does not apply ",
                "Подготовка Apply: этап структурных изменений не поддерживает операцию ") + kind + ": " + key)
        before_app, after_app = _application(old, key), _application(desired, key)
        if before_app is None or before_app != after_app:
            raise ValueError(english_message("Prepare application: operation must remain within one Application: ",
                "Подготовка Apply: операция должна выполняться в пределах одного приложения: ") + key)
        if operation["before"] != old[key][field] or operation["after"] != desired[key][field]:
            raise ValueError(english_message("Prepare application: operation values disagree with package: ",
                "Подготовка Apply: значения в операции расходятся с деревом: ") + key)
        for records in (old, desired):
            parent = records.get(records[key]["parent_guid"])
            if parent is None or parent["type_guid"] not in (APPLICATION, FOLDER):
                raise ValueError(english_message("Prepare application: source/destination must be an ordinary folder or Application: ",
                    "Подготовка Apply: исходный и целевой родитель должны быть обычной папкой или приложением: ") + key)

    state, pending, ordered = copy.deepcopy(old), operations[:], []
    # A child must leave an old ancestor before that ancestor can move beneath
    # it. Simulate real intermediate trees instead of using GUID order as API order.
    while pending:
        progressed = False
        for operation in pending[:]:
            if not _can_execute(state, operation):
                continue
            field = "name" if operation["operation"] == "rename" else "parent_guid"
            state[operation["guid"]][field] = operation["after"]
            ordered.append(operation)
            pending.remove(operation)
            progressed = True
        if not progressed:
            raise ValueError(english_message("Prepare application: no safe intermediate order for objects: ",
                "Подготовка Apply: нет безопасного порядка операций для объектов: ") +
                             ", ".join(operation["guid"] for operation in pending))
    if state != desired:
        raise ValueError(english_message("Prepare application: simulated result differs from desired structure",
            "Подготовка Apply: расчётное дерево отличается от требуемой структуры."))
    return {"operations": ordered, "expected": copy.deepcopy(desired),
            "input_fingerprint": package["fingerprint"]}


def _stable_descriptions(items, label):
    if not isinstance(items, list):
        raise ValueError(label + english_message(": expected stable object descriptions",
            ": ожидался список устойчивых описаний объектов"))
    fields = set(("name", "type_guid", "parent_guid"))
    if any(not isinstance(item, dict) or set(item) != fields for item in items):
        raise ValueError(label + english_message(": unexpected transient fields (GUID/index is not stable identity)",
            ": лишние поля несериализуемых объектов (GUID и индекс не являются устойчивыми идентификаторами)"))
    return sorted(json_bytes(item) for item in items)


def validate_capture(package, capture, desired=False):
    """Check all captured serialized objects, text, calls and transient roles.

    Native-only objects may have no text key or an empty text dictionary.
    Their metadata/properties must still be captured, and extra text is rejected.
    """
    fields = ("objects", "texts", "task_calls", "properties", "unserialized")
    if not isinstance(capture, dict) or any(field not in capture for field in fields):
        raise ValueError(english_message("Validate capture: missing required observations",
            "Проверка снимка: отсутствуют обязательные данные наблюдений."))
    for field in fields[:-1]:
        if not isinstance(capture[field], dict):
            raise ValueError(english_message("Validate capture: expected mapping for ",
                "Проверка снимка: ожидался словарь в поле ") + field)
    expected = _metadata(package["objects"] if desired else package["base_objects"])
    if set(capture["objects"]) != set(expected):
        missing = sorted(set(expected) - set(capture["objects"]))
        extra = sorted(set(capture["objects"]) - set(expected))
        raise ValueError(english_message("Validate capture: object GUID sets differ; missing={0}, extra={1}",
            "Проверка снимка: состав GUID объектов различается. Отсутствуют {0}, лишние {1}.").format(missing, extra))
    if set(capture["properties"]) != set(expected):
        raise ValueError(english_message("Validate capture: property observations must cover every serialized object",
            "Проверка снимка: свойства должны быть зафиксированы для каждого сериализуемого объекта."))
    if set(capture["texts"]) - set(expected):
        raise ValueError(english_message("Validate capture: text observation refers to an unknown object",
            "Проверка снимка: текст относится к неизвестному объекту."))
    for key in sorted(expected):
        actual = capture["objects"][key]
        if not isinstance(actual, dict) or set(actual) != set(META_FIELDS):
            raise ValueError(english_message("Validate capture: unexpected metadata fields: ",
                "Проверка снимка: неожиданный набор полей метаданных: ") + key)
        for field in META_FIELDS:
            if actual[field] != expected[key][field]:
                raise ValueError(english_message("Validate capture: object {0} differs in {1}",
                    "Проверка снимка: у объекта {0} отличается поле {1}.").format(key, field))
        if not isinstance(capture["properties"][key], dict):
            raise ValueError(english_message("Validate capture: properties must be a mapping: ",
                "Проверка снимка: свойства должны быть записаны словарём: ") + key)
        parts = capture["texts"].get(key, {})
        hashes = package["base_objects"][key]["text_hashes"]
        if not isinstance(parts, dict) or set(parts) != set(hashes):
            raise ValueError(english_message("Validate capture: text parts differ: ",
                "Проверка снимка: набор текстовых частей различается: ") + key)
        for part in sorted(hashes):
            actual_bytes = text_bytes(parts[part])
            if desired:
                expected_parts = package["texts"].get(key, {})
                if set(expected_parts) != set(hashes) or actual_bytes != text_bytes(expected_parts[part]):
                    raise ValueError(english_message("Validate capture: desired text differs: {0}/{1}",
                        "Проверка снимка: целевой текст отличается в {0}/{1}.").format(key, part))
            elif digest(actual_bytes) != hashes[part]:
                raise ValueError(english_message("Validate capture: native baseline text hash differs: {0}/{1}",
                    "Проверка снимка: хеш текста в исходном штатном XML отличается в {0}/{1}.").format(key, part))
    if json_bytes(capture["task_calls"]) != json_bytes(package["inventory"]["task_calls"]):
        raise ValueError(english_message("Validate capture: task call order, names or comments differ",
            "Проверка снимка: различаются порядок вызовов задачи, имена или комментарии."))
    if _stable_descriptions(capture["unserialized"], english_message("Validate capture",
        "Проверка снимка")) != _stable_descriptions(
            package["inventory"]["unserialized_objects"], english_message("Package inventory",
                "Состав пакета")):
        raise ValueError(english_message("Validate capture: stable transient object descriptions differ",
            "Проверка снимка: устойчивые описания несериализуемых объектов различаются."))
    return True


def validate_properties(before, after):
    """Require unchanged complete property observations, including validity flags."""
    if not isinstance(before, dict) or not isinstance(after, dict) or set(before) != set(after):
        raise ValueError(english_message("Validate properties: observed object GUID sets differ",
            "Проверка свойств: наборы GUID объектов различаются."))
    for key in sorted(before):
        if not isinstance(before[key], dict) or not isinstance(after[key], dict):
            raise ValueError(english_message("Validate properties: expected property mapping: ",
                "Проверка свойств: ожидался словарь свойств объекта ") + key)
        if json_bytes(before[key]) != json_bytes(after[key]):
            raise ValueError(english_message("Validate properties: properties changed for object ",
                "Проверка свойств: изменились свойства объекта ") + key)
    return True
