# -*- coding: utf-8 -*-
"""Compare two independently validated exports without preparing an Apply plan."""
from __future__ import unicode_literals

from .messages import message

from .native_guard import _canonical, _parse, _tail
from .project_review import unified_diff
from .tree_package import (PROJECT_SNAPSHOT_HASH, confined_path, digest, json_bytes,
                           load_package, read_bytes, text_bytes)


def load_export(path, expected=None):
    try:
        package = load_package(path)
        if expected is not None and package["fingerprint"] != expected:
            raise ValueError(message("Saved export fingerprint changed", "Отпечаток сохранённого экспорта изменился"))
        for key, obj in package["objects"].items():
            base = package["base_objects"][key]
            if any(value != base[field] for field, value in obj.items()) or any(
                    digest(text_bytes(text)) != base["text_hashes"][part]
                    for part, text in package["texts"][key].items()):
                raise ValueError(message("A clean export is required. Found a draft edit in ", "Нужен чистый экспорт. Обнаружена правка черновика ") + package["paths"][key])
        raw = read_bytes(confined_path(package["root"], ".native/baseline.export"))
        if digest(raw) != package["project"]["baseline_sha256"]:
            raise ValueError(message("Native XML changed while it was being read", "Native XML изменился во время чтения"))
        package["native_xml"] = raw
        return package
    except (ValueError, IOError, OSError) as error:
        raise ValueError(message("Export {0}\n{1}", "Экспорт {0}\n{1}").format(path, error))


def _entry_lists(root, common):
    orders = []
    for listing in root.findall("./StructuredView/Single/List2[@Name='EntryList']"):
        order = []
        for entry in listing:
            key = entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text
            if key in common:
                order.append(key)
        orders.append(order)
        # Only the GUID-matched entries are compared separately. Keep the list
        # element, its attributes, and any mixed text outside its entries.
        for entry in list(listing):
            if _tail(entry):
                raise ValueError(message("Mixed text between EntryList entries", "Смешанный текст между записями EntryList"))
            listing.remove(entry)
    return orders


def _native_changes(before, after, common):
    if before == after:
        return [], []
    try:
        old_root, _, old_entries, old_views = _parse(before)
        new_root, _, new_entries, new_views = _parse(after)
        old_order = _entry_lists(old_root, common)
        new_order = _entry_lists(new_root, common)
    except (ValueError, KeyError, AttributeError) as error:
        return [], [message("Native XML changed. XML comparison unavailable — {0}", "Native XML изменился. Сопоставление XML недоступно — {0}").format(error)]
    matched = [key for key in sorted(common)
               if old_views[key] != new_views[key] or _canonical(old_entries[key]) != _canonical(new_entries[key])]
    notes = []
    if old_order != new_order:
        notes.append(message("Native XML — shared GUID order or placement changed in EntryList.", "Native XML — изменился порядок или размещение общих GUID в списках EntryList."))
    if _canonical(old_root) != _canonical(new_root):
        notes.append(message("Native XML — data outside object entries changed, possibly including project settings.", "Native XML — изменились данные вне записей объектов (в том числе возможные настройки проекта)."))
    if not matched and not notes:
        notes.append(message("Native XML differs byte for byte. No differences found in matched entries and fields.", "Native XML отличается побайтно. Среди сопоставленных записей и полей различий не найдено."))
    return matched, notes


def _path(package, key):
    return "{0} [{1}]".format(package["paths"][key], key)


def _diff(old, new, old_path, new_path):
    return unified_diff(old or "", new or "", "/dev/null" if old is None else "a/" + old_path,
                        "/dev/null" if new is None else "b/" + new_path).rstrip("\n")


def _object_changes(old, new, key, xml_changed):
    before, after = old["objects"].get(key), new["objects"].get(key)
    old_path, new_path = old["paths"].get(key), new["paths"].get(key)
    notes = []
    if before is None:
        notes.append(message("Added ", "Добавлен ") + _path(new, key))
    elif after is None:
        notes.append(message("Removed ", "Удалён ") + _path(old, key))
    else:
        if before["name"] != after["name"]:
            notes.append(message("Renamed {0} → {1}", "Переименован {0} → {1}").format(before["name"], after["name"]))
        if before["parent_guid"] != after["parent_guid"]:
            notes.append(message("Moved {0} → {1}", "Перемещён {0} → {1}").format(old_path, new_path))
        elif old_path != new_path:
            notes.append(message("Path {0} → {1}", "Путь {0} → {1}").format(old_path, new_path))
        for field in ("type_guid", "storage"):
            if before[field] != after[field]:
                notes.append("{0}  {1} → {2}".format(field, before[field], after[field]))
    old_parts, new_parts = old["texts"].get(key, {}), new["texts"].get(key, {})
    for part in sorted(set(old_parts) | set(new_parts)):
        a, b = old_parts.get(part), new_parts.get(part)
        if a != b:
            suffix = "/" + part + ".st"
            notes.append(part + ".st — " + (message("added", "добавлен") if a is None else message("removed", "удалён") if b is None else message("modified", "изменён")))
            diff = _diff(a, b, (old_path or "") + suffix, (new_path or "") + suffix)
            if diff:
                notes.append(diff)
    a, b = old["task_calls"].get(key), new["task_calls"].get(key)
    if a != b:
        a = json_bytes(a).decode("utf-8") if a is not None else None
        b = json_bytes(b).decode("utf-8") if b is not None else None
        notes.extend([message("The task call list changed (order, names or comments).", "Изменился список вызовов задачи (порядок, имена или комментарии)."),
                      _diff(a, b, (old_path or "") + "/task-calls.json", (new_path or "") + "/task-calls.json")])
    if xml_changed:
        notes.append(message("The native XML object entry changed. It can include the fields and ST shown here.", "Содержимое записи native XML изменилось. Запись может включать показанные поля и ST."))
    return notes


def compare_exports(old, new):
    """Inputs are loaded by load_export. Return a standalone, read-only report."""
    keys = set(old["objects"]) | set(new["objects"])
    common = set(old["objects"]) & set(new["objects"])
    matched, native = _native_changes(old["native_xml"], new["native_xml"], common)
    matched = set(matched)
    objects = []
    for key in sorted(keys, key=lambda key: (new["paths"].get(key, old["paths"].get(key)), key)):
        notes = _object_changes(old, new, key, key in matched)
        if notes:
            objects.extend(["", _path(new if key in new["objects"] else old, key)] + notes)

    a, b = (package["inventory"]["unserialized_objects"] for package in (old, new))
    gaps = []
    if a or b:
        gaps.append(message("API objects outside native XML — {0} in the baseline, {1} in the new export. Only descriptions are available.", "Объекты API вне native XML — {0} в базе, {1} в новом экспорте. Доступны только описания.").format(
            len(a), len(b)))
    if sorted(map(json_bytes, a)) != sorted(map(json_bytes, b)):
        native.extend([message("Descriptions of API objects outside native XML changed.", "Изменились описания объектов API вне native XML."),
                       _diff(json_bytes(a).decode("utf-8"), json_bytes(b).decode("utf-8"),
                             "inventory/unserialized_objects", "inventory/unserialized_objects")])
    a, b = (package["project"]["environment"] for package in (old, new))
    if a != b:
        native.append(message("Export environment  {0} → {1}", "Среда экспорта  {0} → {1}").format(a, b))
    a, b = (package["project"].get(PROJECT_SNAPSHOT_HASH) for package in (old, new))
    if a != b:
        native.append(message("Binary .project snapshot  {0} → {1}. SHA-256 cannot identify the cause.", "Бинарный снимок .project  {0} → {1}. Причина по SHA-256 не определяется.").format(
            a or message("missing", "отсутствует"), b or message("missing", "отсутствует")))
    elif a:
        gaps.append(message("The binary .project snapshot SHA-256 matches.", "SHA-256 бинарного снимка .project совпал."))
    else:
        gaps.append(message("Both trees lack a binary .project snapshot.", "Бинарный снимок .project отсутствует в обоих деревьях."))
    if not (objects or native) and old["fingerprint"] != new["fingerprint"]:
        native.append(message("Package files differ byte for byte. No differences found in parsed fields.", "Файлы пакетов различаются побайтно. В разобранных полях различий не найдено."))
    changed = bool(objects or native)
    lines = [message("The exports differ.", "Найдены различия экспортов.") if changed else message("No differences found in the compared export data.", "В сравниваемых экспортных данных различий нет."),
             message("Baseline  ", "База  ") + old["root"], message("New export  ", "Новый экспорт  ") + new["root"], ""]
    lines += native + gaps + [message("This comparison does not verify full project equivalence.", "Полная эквивалентность проектов этим сравнением не проверяется.")] + objects
    return {"changed": changed, "text": "\n".join(lines) + "\n"}
