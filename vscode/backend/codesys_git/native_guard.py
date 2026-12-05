# -*- coding: utf-8 -*-
"""Conservative native-XML comparison for the measured SP21 Patch 4 profile.

The input bytes are never rewritten. Only a private expected XML tree is changed,
and every remaining field, attribute and element is compared. A separately
checked, closed default-security profile permits three regenerated identities
during restore; it never represents exact identity or full-project restoration.
"""
from __future__ import unicode_literals

from .messages import english_message

import copy
import base64
import binascii
import hashlib
import re
import xml.etree.ElementTree as ET

from codesys_git.model import APPLICATION, DUT, FOLDER, GVL, POU, TASK, TEXT_PARTS
from codesys_git.tree_package import (ZERO_GUID, _guid, _native_root, _native_records_from_root,
                                     binary_types, string_types)


PROJECT_SETTINGS = "8753fe6f-4a22-4320-8103-e553c4fc8e04"
MEASURED_TYPES = set(TEXT_PARTS) | set([
    APPLICATION, FOLDER, TASK, PROJECT_SETTINGS,
    "225bfe47-7336-4dbc-9419-4105a7c831fa",  # Device
    "40b404f9-e5dc-42c6-907f-c89f4a517386",  # PLC Logic
    "adb5cb65-8e1d-4a00-b70a-375ea27582f3",  # Library Manager
    "ae1de277-a207-4a28-9efb-456c06bd52f3",  # Task Configuration
])
MOVE_TYPES = set([FOLDER, POU, DUT, GVL])
PARENT_PROPERTY = "829a18f2-c514-4f6e-9634-1df173429203"
PARENT_DICTIONARY = "{fa2ee218-a39b-4b6d-b249-49dbddbd168a}"
PROPERTIES_TYPE = "{2c41fa04-1834-41c1-816e-303c7aa2c05b}"
BUILD_PROPERTY = "24568a24-c491-472c-a21f-ee5d33859fab"
EXCLUDED_FOLDER_PROPERTY = b'''<Entry><Key><Single Type="System.Guid">24568a24-c491-472c-a21f-ee5d33859fab</Single></Key>
<Value><Single Type="{24568a24-c491-472c-a21f-ee5d33859fab}" Method="IArchivable">
<Single Name="MemoryReserveForOnlineChange" Type="int">0</Single>
<Single Name="ExcludeFromBuild" Type="bool">True</Single>
<Single Name="External" Type="bool">False</Single>
<Single Name="EnableSystemCall" Type="bool">False</Single>
<Single Name="CompilerDefines" Type="string"></Single>
<Single Name="LinkAlways" Type="bool">False</Single>
<Array Name="Undefines" Type="string" /></Single></Value></Entry>'''
ENTRY_PATH = "./StructuredView/Single/List2[@Name='EntryList']/Single"
OPTION_TYPE = "{54dd0eac-a6d8-46f2-8c27-2f43c7e49861}"
SECURITY_KEY = "{C70B7845-2722-4a9b-A0EA-88C877A4B36F}"
RULES_KEY = "{29BD8D0C-3586-4548-BB48-497B9A01693F}"
EMPTY_OPTION_KEYS = set([
    "{01976BC1-BA98-4A4D-98A8-EADC3C949CF8}}", "{246001F4-279D-43AC-B241-948EB31120E1}",
    "{40450F57-0AA3-4216-96F3-5444ECB29763}", "{A3BBA713-63D7-4de6-BEC2-E3BAAD8789F8}",
    "{eeeeeeee-3909-4298-8022-501ac3238667}",
])
OTHER_OPTION_KEYS = {
    "{535658C0-5AF5-460d-99A4-BFFB984A829A}": set(["VersionConstraint"]),
    "{ADFBE88D-1C5C-459C-A64E-48BAB890FAA0}": set(["SoftMotionVersion"]),
    "{FE9F63D4-9E34-43ce-9322-D46747A00F33}": set(["SourceDownloadContent", "SourceDownloadContent2"]),
}


def _contains_guid(value, key):
    # Both D and N formats can refer to the same GUID. Braces and case do not
    # prevent finding its compact form inside a larger string/attribute/tail.
    return key.replace("-", "").lower() in value.replace("-", "").lower()


def _check_guid_values(root):
    for node in root.iter():
        if node.get("Type") != "System.Guid" or node.tag == "Array":
            continue
        if node.tag != "Single" or len(node):
            raise ValueError("unsupported typed System.Guid shape")
        if node.text == ZERO_GUID:
            continue
        try:
            _guid(node.text, "Native typed GUID")
        except ValueError:
            # Invalid typed payload can contain arbitrary text; do not echo it.
            raise ValueError("noncanonical typed System.Guid value")


def _table(node, name):
    if node.tag != "Dictionary" or node.attrib != {"Name": name, "Type": "System.Collections.Hashtable"}:
        raise ValueError("unsupported OptionData dictionary")
    result = {}
    for entry in node:
        if (entry.tag != "Entry" or entry.attrib or len(entry) != 2
                or entry[0].tag != "Key" or entry[1].tag != "Value"
                or entry[0].attrib or entry[1].attrib
                or len(entry[0]) != 1 or len(entry[1]) != 1):
            raise ValueError("unsupported OptionData dictionary entry")
        key = entry[0][0]
        if key.tag != "Single" or key.attrib != {"Type": "string"} or len(key):
            raise ValueError("unsupported OptionData dictionary key")
        if key.text in result:
            raise ValueError("duplicate OptionData dictionary key")
        result[key.text] = entry[1][0]
    return result


def _option_node(node, name, root=False):
    attrs = {"Type": OPTION_TYPE, "Method": "IArchivable"}
    if root:
        attrs["{http://www.w3.org/XML/1998/namespace}space"] = "preserve"
    if node.tag != "Single" or node.attrib != attrs or len(node) != 3:
        raise ValueError("unsupported OptionData section")
    if (node[0].tag != "Single" or node[0].attrib != {"Name": "Name", "Type": "string"}
            or node[0].text != name or len(node[0])):
        raise ValueError("unsupported OptionData section name")
    return _table(node[1], "SubKeys"), _table(node[2], "Values")


def _option_canonical(node):
    children = [(_option_canonical(child), _tail(child)) for child in node]
    if node.tag == "Dictionary" and node.get("Type") == "System.Collections.Hashtable":
        # All keys and values remain in this representation; duplicate keys are
        # rejected by the closed schema or exact default-security template.
        children.sort(key=lambda item: item[0])
    return (node.tag, tuple(sorted(node.attrib.items())), _content(node), tuple(children))


def _default_security(ids):
    """The complete measured security section; IDs are the only parameters."""
    everyone, owner, user = ids
    user_type = "{cd83029e-13b0-491e-9e4b-921adda0d86b}"
    group_type = "{daecd4be-1e2b-4335-a125-4a1ac83ea49f}"
    root = ET.Element("Single", {"Type": OPTION_TYPE, "Method": "IArchivable"})
    ET.SubElement(root, "Single", {"Name": "Name", "Type": "string"}).text = SECURITY_KEY
    ET.SubElement(root, "Dictionary", {"Name": "SubKeys", "Type": "System.Collections.Hashtable"})
    values = ET.SubElement(root, "Dictionary", {"Name": "Values", "Type": "System.Collections.Hashtable"})

    def value(name, node):
        entry = ET.SubElement(values, "Entry")
        key = ET.SubElement(entry, "Key")
        ET.SubElement(key, "Single", {"Type": "string"}).text = name
        ET.SubElement(entry, "Value").append(node)

    def field(parent, name, kind, text):
        ET.SubElement(parent, "Single", {"Name": name, "Type": kind}).text = text

    for name, kind, text in [("EnableMaxAuthenticationTrials", "bool", "True"),
                             ("EnableMaxTimeOfInactivity", "bool", "True"),
                             ("EnableNewHashFormat", "bool", "False"),
                             ("MaxAuthenticationTrials", "int", "3"),
                             ("MaxTimeOfInactivity", "int", "10")]:
        node = ET.Element("Single", {"Type": kind})
        node.text = text
        value(name, node)
    groups = ET.Element("Single", {"Type": "{bf4dffda-f055-446d-9d7a-5f126720896b}", "Method": "IArchivable"})
    array = ET.SubElement(groups, "Array", {"Name": "Groups", "Type": group_type})
    for key, name, is_everyone, is_owner in [(everyone, "Everyone", "True", "False"),
                                            (owner, "Owner", "False", "True")]:
        group = ET.SubElement(array, "Single", {"Type": group_type, "Method": "IArchivable"})
        for label, kind, text in [("Id", "System.Guid", key), ("Name", "string", name),
                                  ("Description", "string", ""), ("IsEveryoneGroup", "bool", is_everyone),
                                  ("IsOwnerGroup", "bool", is_owner)]:
            field(group, label, kind, text)
        members = ET.SubElement(group, "List", {"Name": "UserMembers", "Type": "System.Collections.ArrayList"})
        ET.SubElement(members, "Single", {"Type": "System.Guid"}).text = user
        ET.SubElement(group, "List", {"Name": "GroupMembers", "Type": "System.Collections.ArrayList"})
    value("GroupList", groups)
    users = ET.Element("Single", {"Type": "{9fe6b547-6bc8-4f11-b589-b517860c5891}", "Method": "IArchivable"})
    array = ET.SubElement(users, "Array", {"Name": "Users", "Type": user_type})
    person = ET.SubElement(array, "Single", {"Type": user_type, "Method": "IArchivable"})
    for name, kind, text in [("Id", "System.Guid", user), ("Name", "string", "Owner"),
                              ("FullName", "string", ""), ("Description", "string", ""),
                              ("Active", "bool", "True")]:
        field(person, name, kind, text)
    value("UserList", users)
    auth = ET.Element("Single", {"Type": "{3635a671-97f5-41bb-9e29-0ebb9795975c}", "Method": "IArchivable"})
    table = ET.SubElement(auth, "Dictionary", {"Name": "UserToPasswordHash", "Type": "System.Collections.Hashtable"})
    item = ET.SubElement(table, "Entry")
    ET.SubElement(ET.SubElement(item, "Key"), "Single", {"Type": "System.Guid"}).text = user
    ET.SubElement(ET.SubElement(item, "Value"), "Single", {"Type": "string"}).text = hashlib.md5(b"").hexdigest()
    value("UserAuthentication", auth)
    return root


def _security_ids(section):
    subkeys, values = _option_node(section, SECURITY_KEY)
    if subkeys:
        raise ValueError("custom security subkeys")
    groups = values["GroupList"].findall("Array[@Name='Groups']/Single")
    users = values["UserList"].findall("Array[@Name='Users']/Single")
    if len(groups) != 2 or len(users) != 1:
        raise ValueError("custom security users or groups")
    names = [_one(group, "Single[@Name='Name']", "group Name").text for group in groups]
    if set(names) != set(["Everyone", "Owner"]):
        raise ValueError("custom security group names")
    # A second real restore serialized Owner before Everyone. This collection
    # has no execution order; the complete role flags/membership template below
    # still has to match. No other arrays acquire an order exemption.
    groups = [groups[names.index("Everyone")], groups[names.index("Owner")]]
    _one(values["GroupList"], "Array[@Name='Groups']", "default Groups")[:] = groups
    ids = tuple(_one(node, "Single[@Name='Id']", "security Id").text for node in groups + users)
    if len(set(ids)) != 3:
        raise ValueError("security identities are not distinct")
    for key in ids:
        _guid(key, "Security identity")
    if _option_canonical(section) != _option_canonical(_default_security(ids)):
        raise ValueError("security is not the measured Owner/Everyone empty-password default")
    return ids


def _read_options(blob):
    if blob.tag != "Array" or blob.attrib != {"Name": "OptionData", "Type": "byte"} or len(blob):
        raise ValueError("unsupported OptionData envelope")
    raw = base64.b64decode((blob.text or "").encode("ascii"))
    if base64.b64encode(raw).decode("ascii") != blob.text:
        raise ValueError("OptionData base64 is not the measured canonical encoding")
    probe = raw.replace(b"\x00", b"").upper()
    probe = re.sub(br"<\?XML\s[^?]*\?>", b"", probe, count=1)
    if any(marker in probe for marker in (b"<!DOCTYPE", b"<!ENTITY", b"<!--", b"<?")):
        raise ValueError("unsupported OptionData XML declaration")
    root = ET.fromstring(raw)
    _check_guid_values(root)
    sections, values = _option_node(root, "<ProjectRoot>", True)
    expected = EMPTY_OPTION_KEYS | set(OTHER_OPTION_KEYS) | set([SECURITY_KEY, RULES_KEY])
    if values or set(sections) != expected:
        raise ValueError("OptionData contains unmeasured project or ACL sections")
    for name in EMPTY_OPTION_KEYS:
        if any(_option_node(sections[name], name)):
            raise ValueError("unmeasured OptionData section is not empty")
    subs, vals = _option_node(sections[RULES_KEY], RULES_KEY)
    if vals or set(subs) != set(["Rules"]) or any(_option_node(subs["Rules"], "Rules")):
        raise ValueError("OptionData contains non-default rules")
    for name, expected_values in OTHER_OPTION_KEYS.items():
        subs, vals = _option_node(sections[name], name)
        if subs or set(vals) != expected_values:
            raise ValueError("unmeasured OptionData values")
        for label, value in vals.items():
            if label == "VersionConstraint":
                valid = (value.tag == "Single" and value.attrib == {
                    "Type": "{f9079115-a4ba-4f30-bf7c-9e76613146fc}", "Method": "IArchivable"}
                    and len(value) == 1 and value[0].tag == "Single"
                    and value[0].attrib == {"Name": "TheVersion", "Type": "string"}
                    and not len(value[0]))
            elif label == "SourceDownloadContent2":
                valid = (value.tag == "Array" and value.attrib == {"Type": "System.Guid"}
                         and len(value) == 1 and value[0].tag == "Single"
                         and value[0].attrib == {"Type": "System.Guid"} and not len(value[0]))
            else:
                kind = "string" if label == "SoftMotionVersion" else "int"
                valid = value.tag == "Single" and value.attrib == {"Type": kind} and not len(value)
            if not valid:
                raise ValueError("unmeasured non-security OptionData value shape")
    ids = _security_ids(sections[SECURITY_KEY])
    # Scan every value/attribute before substituting. Only these six typed leaf
    # slots may reference security identities; arbitrary other references block.
    expected_counts = dict(zip(ids, (1, 1, 4)))
    counts = dict((key, 0) for key in ids)
    for node in root.iter():
        for value in list(node.attrib.values()) + [node.text or "", node.tail or ""]:
            for key in ids:
                if _contains_guid(value, key):
                    if value != key or node.tag != "Single" or node.get("Type") != "System.Guid" or len(node):
                        raise ValueError("unresolved security identity reference in OptionData")
                    counts[key] += 1
    if counts != expected_counts:
        raise ValueError("unexpected security identity reference count")
    for node in root.iter():
        if node.text in ids:
            node.text = "security-identity-" + str(ids.index(node.text))
    return root, ids


def _closed_native_security_profile(root, entries, ids):
    _check_guid_values(root)
    allowed_keys = set([PARENT_PROPERTY, BUILD_PROPERTY, "cdadfc2b-8598-4621-ad56-5b1df7db910f"])
    views = {}
    for view in root.findall("StructuredView"):
        for entry in view.findall("Single/List2[@Name='EntryList']/Single"):
            views[entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text] = view.get("Guid")
    for guid, entry in entries.items():
        metadata = entry.find("Single[@Name='MetaObject']")
        names = [child.get("Name") for child in metadata]
        if (set(names) != set(["Guid", "ParentGuid", "Name", "Properties", "TypeGuid",
                               "EmbeddedTypeGuids", "Timestamp"]) or len(names) != 7):
            raise ValueError("unknown native metadata may contain access-control data")
        kind = metadata.find("Single[@Name='TypeGuid']").text
        if kind not in MEASURED_TYPES:
            raise ValueError("unmeasured native object prevents security verification")
        props = _one(entry, "Single[@Name='MetaObject']/Dictionary[@Name='Properties']", "Properties")
        if props.attrib != {"Name": "Properties", "Type": PROPERTIES_TYPE}:
            raise ValueError("unmeasured native Properties")
        seen = set()
        for item in props:
            key = item.find("Key/Single[@Type='System.Guid']")
            if key is None or key.text not in allowed_keys or key.text in seen:
                raise ValueError("custom native property or ACL")
            seen.add(key.text)
            if key.text == PARENT_PROPERTY:
                parent = entry.find("Single[@Name='ParentSVNodeGuid']").text
                if views[guid] is None or _canonical(item) != _canonical(_parent_entry(views[guid], parent)):
                    raise ValueError("unmeasured ParentObjects property")
            elif key.text == BUILD_PROPERTY:
                if kind != FOLDER or _canonical(item) != _canonical(ET.fromstring(EXCLUDED_FOLDER_PROPERTY)):
                    raise ValueError("unmeasured build-properties profile")
            else:
                expected_device = ET.fromstring(b'<Entry><Key><Single Type="System.Guid">cdadfc2b-8598-4621-ad56-5b1df7db910f</Single></Key><Value><Single Type="{cdadfc2b-8598-4621-ad56-5b1df7db910f}" Method="IArchivable"><Single Name="DeviceIdentification" Type="{05ee0b98-6639-4276-bc32-b75578b819ef}" Method="IArchivable"><Single Name="Type" Type="int">4096</Single><Single Name="Id" Type="string">0000 0004</Single><Single Name="Version" Type="string">3.5.21.40</Single><Null Name="BaseName" /></Single></Single></Value></Entry>')
                if kind != "225bfe47-7336-4dbc-9419-4105a7c831fa" or _canonical(item) != _canonical(expected_device):
                    raise ValueError("unmeasured DeviceIdentification property")
    blobs = root.findall(".//Array[@Type='byte']")
    if len(blobs) != 1 or blobs[0].get("Name") != "OptionData":
        raise ValueError("opaque binary data prevents security reference verification")
    for node in root.iter():
        if node.tag == "Array" and node.get("Type") == "byte":
            if node.get("Name") != "OptionData":
                raise ValueError("opaque binary data prevents security reference verification")
            continue
        for value in list(node.attrib.values()) + [node.text or "", node.tail or ""]:
            if any(_contains_guid(value, key) for key in ids):
                raise ValueError("security identity reference outside OptionData")


def _allow_default_security(expected, actual, entries, after_entries, report):
    keys = [key for key in entries if entries[key].find(
        "Single[@Name='MetaObject']/Single[@Name='TypeGuid']").text == PROJECT_SETTINGS]
    if len(keys) != 1:
        _difference(report, None, "/ExportFile", "restore requires exactly one Project Settings record")
        return
    key = keys[0]
    path = "Single[@Name='Object']/Array[@Name='OptionData']"
    left = entries[key].find(path)
    right = after_entries[key].find(path)
    if left is None or right is None:
        _difference(report, key, path, "restore requires Project Settings OptionData in both snapshots")
        return
    try:
        a, before_ids = _read_options(left)
        b, after_ids = _read_options(right)
        # The six verified identity fields have been replaced in these private
        # trees. Any remaining reference to either project's IDs is unresolved.
        for root in (a, b):
            for node in root.iter():
                for value in list(node.attrib.values()) + [node.text or "", node.tail or ""]:
                    if any(_contains_guid(value, identity) for identity in before_ids + after_ids):
                        raise ValueError("unresolved cross-project security identity reference")
        _closed_native_security_profile(expected, entries, before_ids + after_ids)
        _closed_native_security_profile(actual, after_entries, before_ids + after_ids)
        if _option_canonical(a) != _option_canonical(b):
            raise ValueError("other typed OptionData settings changed")
    except (ValueError, KeyError, TypeError, ET.ParseError, UnicodeError, binascii.Error) as error:
        report["security_profile_rejection"] = str(error)
        _difference(report, key, path, "restore security identities/settings are outside the closed default profile")
        return
    if left.text != right.text:
        left.text = right.text
        _difference(report, key, path, "allowed_default_security_identity_remap", True)
    report["security_group_order_compared_by"] = "builtin role and name"
    report["loss_of_exact_security_ids"] = before_ids != after_ids
    report["full_restoration"] = False


def _parse(data):
    root = _native_root(data)
    records = _native_records_from_root(root)
    # ElementTree 2.7 discards comments and processing instructions. Refuse such
    # inputs rather than claiming to compare data the parser would omit.
    probe = data.replace(b"\x00", b"")
    probe = re.sub(br"<\?xml\s[^?]*\?>", b"", probe, count=1)
    if b"<!--" in probe or b"<?" in probe:
        raise ValueError(english_message("Native guard does not support comments or processing instructions",
            "Проверка штатного XML не поддерживает комментарии и инструкции обработки."))
    entries = {}
    views = {}
    for view in root.findall("./StructuredView"):
        for listing in view.findall("./Single/List2[@Name='EntryList']"):
            for entry in listing:
                if entry.tag != "Single":
                    raise ValueError(english_message("Native EntryList has an unsupported child",
                        "В штатном EntryList обнаружен неподдерживаемый дочерний элемент."))
                key = entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text
                entries[key] = entry
                views[key] = view.get("Guid")
    return root, records, entries, views


def _one(node, path, label):
    matches = node.findall(path)
    if len(matches) != 1:
        raise ValueError(english_message("Native guard expected exactly one ",
            "В штатном XML ожидался ровно один элемент ") + label)
    return matches[0]


def _ancestors(key, records):
    result = []
    seen = set([key])
    parent = records[key]["parent_guid"]
    while parent is not None:
        if parent in seen or parent not in records:
            raise ValueError(english_message("Native parent graph is incomplete or cyclic at ",
                "Цепочка родительских GUID в штатном XML неполна или содержит цикл у объекта ") + key)
        result.insert(0, parent)
        seen.add(parent)
        parent = records[parent]["parent_guid"]
    return result


def _mapping(value, records, label):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(label + " must be a GUID mapping")
    for key in value:
        if key not in records:
            raise ValueError(label + " object absent from native XML: " + str(key))
    return dict(value)


def _label(node, index):
    name = node.get("Name")
    return node.tag + ("[@Name='" + name + "']" if name else "[" + str(index) + "]")


def _content(node):
    # Structural indentation is an explicitly accepted XML serialization detail.
    # Leaf whitespace (including ST, string values and blobs) remains significant.
    text = node.text or ""
    return "" if len(node) and not text.strip() else text


def _tail(node):
    value = node.tail or ""
    return "" if not value.strip() else value


def _canonical(node):
    return (node.tag, tuple(sorted(node.attrib.items())), _content(node),
            tuple((_canonical(child), _tail(child)) for child in node))


def _difference(report, guid, path, reason, allowed=False):
    name = "allowed_differences" if allowed else "unexplained_differences"
    report[name].append({"guid": guid, "path": path, "reason": reason})


def _compare(left, right, path, report, guid=None):
    if left.tag != right.tag:
        _difference(report, guid, path, "element tag changed")
        return
    if left.attrib != right.attrib:
        _difference(report, guid, path, "XML attributes changed")
    if _content(left) != _content(right):
        reason = "XML text changed"
        if left.tag == "Array" and left.get("Name") == "OptionData":
            reason = ("Project Settings OptionData changed; native import may regenerate "
                      "security identities, whose preservation is not yet verified")
        _difference(report, guid, path, reason)
    if len(left) != len(right):
        _difference(report, guid, path, "XML child count changed")
        return
    for index, (a, b) in enumerate(zip(left, right)):
        child_guid = guid
        if left.tag == "List2" and left.get("Name") == "EntryList":
            meta_guid = a.find("Single[@Name='MetaObject']/Single[@Name='Guid']")
            child_guid = meta_guid.text if meta_guid is not None else guid
        child_path = path + "/" + _label(a, index)
        _compare(a, b, child_path, report, child_guid)
        if _tail(a) != _tail(b):
            _difference(report, child_guid, child_path, "XML mixed-content tail changed")


def _sort_entries(root, other, report):
    a_lists = root.findall("./StructuredView/Single/List2[@Name='EntryList']")
    b_lists = other.findall("./StructuredView/Single/List2[@Name='EntryList']")
    for index, listing in enumerate(a_lists):
        if index >= len(b_lists):
            break
        a = [entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text
             for entry in listing]
        b = [entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text
             for entry in b_lists[index]]
        if a != b and set(a) == set(b):
            _difference(report, None, "/ExportFile/EntryList[" + str(index) + "]",
                        "EntryList serialization order changed; GUID membership preserved", True)
    for listing in a_lists + b_lists:
        listing[:] = sorted(list(listing), key=lambda entry: entry.find(
            "Single[@Name='MetaObject']/Single[@Name='Guid']").text)


def _allow_text(expected, actual, path, value, report, key, reason):
    left = _one(expected, path, key + " " + path)
    right = _one(actual, path, key + " " + path)
    if (left.text or '') != (right.text or '') and (right.text or '') == (value or ''):
        _difference(report, key, path, reason, True)
    left.text = value


def _path_labels(records, entries):
    labels = dict((key, value["name"]) for key, value in records.items())
    observed = {}
    for key, entry in entries.items():
        paths = entry.findall("Array[@Name='Path']")
        if not paths:
            continue
        if len(paths) != 1 or paths[0].attrib != {"Name": "Path", "Type": "string"}:
            raise ValueError("Native Path shape unsupported for " + key)
        ancestors = _ancestors(key, records)
        if len(paths[0]) != len(ancestors):
            raise ValueError("Native Path length disagrees with GUID graph for " + key)
        for ancestor, component in zip(ancestors, paths[0]):
            if (component.tag != "Single" or component.attrib != {"Type": "string"}
                    or len(component)):
                raise ValueError("Native Path component unsupported for " + key)
            label = component.text or ""
            if ancestor in observed and observed[ancestor] != label:
                raise ValueError("Native Path label disagrees between records for " + ancestor)
            observed[ancestor] = label
    labels.update(observed)
    return labels


def _parent_entry(view, parent):
    entry = ET.Element("Entry")
    key = ET.SubElement(entry, "Key")
    ET.SubElement(key, "Single", {"Type": "System.Guid"}).text = PARENT_PROPERTY
    value = ET.SubElement(entry, "Value")
    obj = ET.SubElement(value, "Single", {"Type": "{" + PARENT_PROPERTY + "}",
                                         "Method": "IArchivable"})
    mapping = ET.SubElement(obj, "Dictionary", {"Type": PARENT_DICTIONARY,
                                               "Name": "ParentObjects"})
    item = ET.SubElement(mapping, "Entry")
    slot = ET.SubElement(item, "Key")
    ET.SubElement(slot, "Single", {"Type": "System.Guid"}).text = view.strip("{}")
    slot = ET.SubElement(item, "Value")
    ET.SubElement(slot, "Single", {"Type": "System.Guid"}).text = parent
    return entry


def _adjust_parent_property(expected, actual, old_parent, new_parent, view, report, key):
    path = "Single[@Name='MetaObject']/Dictionary[@Name='Properties']"
    left = _one(expected, path, key + " Properties")
    right = _one(actual, path, key + " Properties")
    if left.attrib != {"Name": "Properties", "Type": PROPERTIES_TYPE}:
        raise ValueError("Native Properties shape unsupported for " + key)
    desired = copy.deepcopy(left)
    found = []
    for index, child in enumerate(left):
        prop_key = child.find("Key/Single[@Type='System.Guid']")
        if prop_key is not None and prop_key.text == PARENT_PROPERTY:
            found.append(index)
    if len(found) > 1:
        raise ValueError("Native ParentObjects property duplicated for " + key)
    if found:
        index = found[0]
        if _canonical(left[index]) != _canonical(_parent_entry(view, old_parent)):
            raise ValueError("Native ParentObjects shape or parent unsupported for " + key)
        desired[index] = _parent_entry(view, new_parent)
    else:
        desired.append(_parent_entry(view, new_parent))
    if _canonical(right) == _canonical(desired) and _canonical(left) != _canonical(right):
        _difference(report, key, path, "measured ParentObjects mapping follows planned move", True)
    left[:] = list(desired)


def compare_native(before_bytes, after_bytes, renames=None, moves=None, phase="operation", edits=None,
                   declarations=None, branch_implementations=False):
    """Return accepted + explained/unexplained differences, without modifying bytes.

    renames maps folder GUIDs to names; moves maps supported object GUIDs to
    existing parent GUIDs. edits maps one supported ST object to its implementation.
    declarations maps one childless PROGRAM to its declaration with a package of simple locals.
    Text comparisons allow one part per operation and cannot mix with structural changes.
    Invalid XML or an invalid request raises ValueError.
    A well-formed but unexpected native change returns accepted=False.
    Restore permits measured Timestamp changes, EntryList order, and a closed
    default-security identity remap. The latter explicitly loses exact IDs.
    """
    if phase not in ("operation", "restore"):
        raise ValueError("Native comparison phase must be operation or restore")
    expected, records, entries, views = _parse(before_bytes)
    renames = _mapping(renames, records, "renames")
    moves = _mapping(moves, records, "moves")
    edits = _mapping(edits, records, 'edits')
    declarations = _mapping(declarations, records, 'declarations')
    batch = branch_implementations and edits and not declarations
    if (edits or declarations) and ((not batch and len(edits) + len(declarations) != 1)
                                     or renames or moves or phase != 'operation'):
        raise ValueError('Native ST edit must be a single document operation')
    if phase == "restore" and (renames or moves):
        raise ValueError("Restore comparison cannot include structural operations")
    report = {"accepted": False, "phase": phase, "allowed_differences": [],
              "unexplained_differences": [], "full_restoration": False,
              "loss_of_exact_security_ids": False}
    if (phase == "operation" and not (renames or moves or edits or declarations)
            and type(before_bytes) in binary_types and type(after_bytes) in binary_types
            and before_bytes == after_bytes):
        for key in records:
            _ancestors(key, records)
        report["accepted"] = True
        return report
    actual, after_records, after_entries, after_views = _parse(after_bytes)
    if set(records) != set(after_records):
        for key in sorted(set(records) - set(after_records)):
            _difference(report, key, "/ExportFile", "native object removed")
        for key in sorted(set(after_records) - set(records)):
            _difference(report, key, "/ExportFile", "native object added")
        return report
    for key in records:
        if views[key] != after_views[key]:
            _difference(report, key, "/ExportFile/StructuredView", "object changed structured view")
    desired_records = copy.deepcopy(records)
    for key, name in renames.items():
        if records[key]["type_guid"] != FOLDER or not isinstance(name, string_types) or not name:
            raise ValueError("Native guard permits only a nonempty folder rename: " + key)
        desired_records[key]["name"] = name
    for key, parent in moves.items():
        if (records[key]["type_guid"] not in MOVE_TYPES or parent not in records
                or records[parent]["type_guid"] not in (FOLDER, APPLICATION)):
            raise ValueError("Native guard does not support this move: " + key)
        if views[key] != views[parent] or views[key] is None:
            raise ValueError("Native move must stay in one measured structured view: " + key)
        desired_records[key]["parent_guid"] = parent
    old_ancestors = dict((key, _ancestors(key, records)) for key in records)
    new_ancestors = dict((key, _ancestors(key, desired_records)) for key in records)
    for key in moves:
        old_app = [item for item in old_ancestors[key] if records[item]["type_guid"] == APPLICATION]
        new_app = [item for item in new_ancestors[key] if records[item]["type_guid"] == APPLICATION]
        if not old_app or old_app != new_app:
            raise ValueError("Native move must stay in the same Application: " + key)
    labels = _path_labels(records, entries) if renames or moves else {}
    labels.update(renames)
    for key in sorted(records):
        left, right = entries[key], after_entries[key]
        kind = records[key]["type_guid"]
        if key in edits or key in declarations:
            from .st_edit import require_native_target, DECLARATION, IMPLEMENTATION, METHOD, ACCESSOR
            from .tree_package import text_bytes
            if key in declarations:
                from .local_variable import inserted_locals, require_native_program
                require_native_program(left, records[key], records)
                require_native_program(right, after_records[key], after_records)
                proposed = text_bytes(declarations[key]).decode('utf-8')
                inserted_locals(records[key], _one(left, DECLARATION, 'original declaration').text or '', proposed)
                _allow_text(left, right, DECLARATION, proposed, report, key, 'exact planned local declarations')
            else:
                require_native_target(left, records[key], entries, records)
                require_native_target(right, after_records[key], after_entries, after_records)
                _allow_text(left, right, IMPLEMENTATION, text_bytes(edits[key]).decode('utf-8'),
                            report, key, 'exact planned ST implementation')
            # After replace(new_text=...), only the selected POU's decimal
            # generator and timestamp may advance.
            for path, name, field_type in (
                    ("Single[@Name='Object']/Single[@Name='UniqueIdGenerator']", 'UniqueIdGenerator', 'string'),
                    ("Single[@Name='MetaObject']/Single[@Name='Timestamp']", 'Timestamp', 'long')):
                if kind in (METHOD, ACCESSOR) and name == 'UniqueIdGenerator':
                    continue
                a, b = _one(left, path, path), _one(right, path, path)
                if (a.attrib != {'Name': name, 'Type': field_type} or b.attrib != a.attrib
                        or len(a) or len(b) or not re.match(r'\A[0-9]+\Z', a.text or '')
                        or not re.match(r'\A[0-9]+\Z', b.text or '') or int(b.text) < int(a.text)):
                    raise ValueError('Invalid ST service-field refresh: ' + key + '/' + name)
                _allow_text(left, right, path, b.text, report, key, 'measured ST ' + name + ' refresh')
        moved = key in moves or bool(set(old_ancestors[key]) & set(moves))
        if key in renames:
            _allow_text(left, right, "Single[@Name='MetaObject']/Single[@Name='Name']",
                        renames[key], report, key, "planned folder rename")
        if key in moves:
            _allow_text(left, right, "Single[@Name='ParentSVNodeGuid']", moves[key],
                        report, key, "planned tree parent")
            _adjust_parent_property(left, right, records[key]["parent_guid"] or ZERO_GUID,
                                    moves[key], views[key], report, key)
        if (renames or moves) and (old_ancestors[key] != new_ancestors[key]
                                  or set(old_ancestors[key]) & set(renames)):
            path = "Array[@Name='Path']"
            a = _one(left, path, key + " Path")
            b = _one(right, path, key + " Path")
            wanted = ET.Element("Array", {"Name": "Path", "Type": "string"})
            for ancestor in new_ancestors[key]:
                ET.SubElement(wanted, "Single", {"Type": "string"}).text = labels[ancestor]
            if _canonical(b) == _canonical(wanted) and _canonical(a) != _canonical(b):
                _difference(report, key, path, "ancestor Path follows planned GUID graph", True)
            a[:] = list(wanted)
        if kind in MEASURED_TYPES and (phase == "restore" or key in renames or moved):
            path = "Single[@Name='MetaObject']/Single[@Name='Timestamp']"
            a = left.findall(path)
            b = right.findall(path)
            if len(a) == 1 and len(b) == 1:
                value = b[0].text or ""
                if (a[0].attrib == {"Name": "Timestamp", "Type": "long"}
                        and b[0].attrib == a[0].attrib and re.match(r"^[0-9]+$", value)):
                    _allow_text(left, right, path, value, report, key,
                                "measured " + phase + " Timestamp refresh")
    if phase == "restore":
        _allow_default_security(expected, actual, entries, after_entries, report)
    _sort_entries(expected, actual, report)
    _compare(expected, actual, "/ExportFile", report)
    report["accepted"] = not report["unexplained_differences"]
    return report
