# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import copy
import base64
import unittest
import xml.etree.ElementTree as ET

from codesys_git.model import APPLICATION, FOLDER, GVL, POU
from codesys_git.native_guard import compare_native
from codesys_git.tree_package import ZERO_GUID


APP = "00000000-0000-0000-0000-000000000001"
LEFT = "00000000-0000-0000-0000-000000000002"
RIGHT = "00000000-0000-0000-0000-000000000003"
BLOCK = "00000000-0000-0000-0000-000000000004"
METHOD = "00000000-0000-0000-0000-000000000005"
GLOBALS = "00000000-0000-0000-0000-000000000006"
SETTINGS = "00000000-0000-0000-0000-000000000007"
VIEW = "d9b2b2cc-ea99-4c3b-aa42-1e5c49e65b84"
METHOD_TYPE = "f8a58466-d7f6-439f-bbb8-d4600e41d099"
SETTINGS_TYPE = "8753fe6f-4a22-4320-8103-e553c4fc8e04"
META = "Single[@Name='MetaObject']/"


def single(node, name, kind, value):
    result = ET.SubElement(node, "Single", {"Name": name, "Type": kind})
    result.text = value
    return result


def parent_property(parent):
    return ET.fromstring(('''<Entry><Key><Single Type="System.Guid">829a18f2-c514-4f6e-9634-1df173429203</Single></Key>
<Value><Single Type="{829a18f2-c514-4f6e-9634-1df173429203}" Method="IArchivable">
<Dictionary Name="ParentObjects" Type="{fa2ee218-a39b-4b6d-b249-49dbddbd168a}">
<Entry><Key><Single Type="System.Guid">''' + VIEW + '''</Single></Key>
<Value><Single Type="System.Guid">''' + parent + '''</Single></Value></Entry>
</Dictionary></Single></Value></Entry>''').encode("utf-8"))


def fixture():
    root = ET.Element("ExportFile")
    view = ET.SubElement(root, "StructuredView", {"Guid": "{" + VIEW + "}"})
    wrapper = ET.SubElement(view, "Single")
    entries = ET.SubElement(wrapper, "List2", {"Name": "EntryList"})
    records = [
        (APP, "Application", APPLICATION, ZERO_GUID, ZERO_GUID, []),
        (LEFT, "Left", FOLDER, APP, ZERO_GUID, ["Application"]),
        (RIGHT, "Right", FOLDER, APP, ZERO_GUID, ["Application"]),
        (BLOCK, "Alpha", POU, LEFT, APP, ["Application", "Left"]),
        (METHOD, "ReadValue", METHOD_TYPE, BLOCK, BLOCK, ["Application", "Left", "Alpha"]),
        (GLOBALS, "Globals", GVL, APP, APP, ["Application"]),
        (SETTINGS, "Project Settings", SETTINGS_TYPE, ZERO_GUID, ZERO_GUID, []),
    ]
    for key, name, kind, parent, owner, ancestors in records:
        entry = ET.SubElement(entries, "Single")
        meta = ET.SubElement(entry, "Single", {"Name": "MetaObject"})
        for field, field_type, value in [("Guid", "System.Guid", key),
                                        ("TypeGuid", "System.Guid", kind),
                                        ("ParentGuid", "System.Guid", owner),
                                        ("Name", "string", name), ("Timestamp", "long", "100")]:
            single(meta, field, field_type, value)
        props = ET.SubElement(meta, "Dictionary", {
            "Name": "Properties", "Type": "{2c41fa04-1834-41c1-816e-303c7aa2c05b}"})
        ET.SubElement(meta, "Null", {"Name": "EmbeddedTypeGuids"})
        if kind == FOLDER or key == BLOCK:
            props.append(parent_property(parent))
        single(entry, "ParentSVNodeGuid", "System.Guid", parent)
        obj = ET.SubElement(entry, "Single", {"Name": "Object"})
        single(obj, "Payload", "string", "UNCHANGED")
        if key == SETTINGS:
            blob = ET.SubElement(obj, "Array", {"Name": "OptionData", "Type": "byte"})
            blob.text = "QUJD"
        path = ET.SubElement(entry, "Array", {"Name": "Path", "Type": "string"})
        for component in ancestors:
            ET.SubElement(path, "Single", {"Type": "string"}).text = component
    set_options(root, option_fixture())
    return root


def entries(root):
    return root.find("./StructuredView/Single/List2[@Name='EntryList']")


def record(root, key):
    for entry in entries(root):
        if entry.find(META + "Single[@Name='Guid']").text == key:
            return entry
    raise AssertionError(key)


def timestamp(root, key, value="200"):
    record(root, key).find(META + "Single[@Name='Timestamp']").text = value


def new_path(root, key, values):
    path = record(root, key).find("Array[@Name='Path']")
    path[:] = []
    for value in values:
        ET.SubElement(path, "Single", {"Type": "string"}).text = value


def move_block(root):
    entry = record(root, BLOCK)
    entry.find("Single[@Name='ParentSVNodeGuid']").text = RIGHT
    props = entry.find(META + "Dictionary[@Name='Properties']")
    props[:] = [parent_property(RIGHT)]
    new_path(root, BLOCK, ["Application", "Right"])
    new_path(root, METHOD, ["Application", "Right", "Alpha"])
    timestamp(root, BLOCK)
    timestamp(root, METHOD)


def option_fixture(first="10000000", second="20000000", third="30000000"):
    ids = [prefix + "-0000-0000-0000-000000000001" for prefix in (first, second, third)]
    option_type = "{54dd0eac-a6d8-46f2-8c27-2f43c7e49861}"
    security_key = "{C70B7845-2722-4a9b-A0EA-88C877A4B36F}"

    def option(name):
        node = ET.Element("Single", {"Type": option_type, "Method": "IArchivable"})
        single(node, "Name", "string", name)
        ET.SubElement(node, "Dictionary", {"Type": "System.Collections.Hashtable", "Name": "SubKeys"})
        ET.SubElement(node, "Dictionary", {"Type": "System.Collections.Hashtable", "Name": "Values"})
        return node

    def put(table, key, value):
        entry = ET.SubElement(table, "Entry")
        ET.SubElement(ET.SubElement(entry, "Key"), "Single", {"Type": "string"}).text = key
        ET.SubElement(entry, "Value").append(value)

    root = option("<ProjectRoot>")
    root.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for key in ["{01976BC1-BA98-4A4D-98A8-EADC3C949CF8}}", "{246001F4-279D-43AC-B241-948EB31120E1}",
                "{40450F57-0AA3-4216-96F3-5444ECB29763}", "{A3BBA713-63D7-4de6-BEC2-E3BAAD8789F8}",
                "{eeeeeeee-3909-4298-8022-501ac3238667}"]:
        put(root[1], key, option(key))
    key = "{29BD8D0C-3586-4548-BB48-497B9A01693F}"
    rules = option(key)
    put(rules[1], "Rules", option("Rules"))
    put(root[1], key, rules)
    for key, content in [
        ("{535658C0-5AF5-460d-99A4-BFFB984A829A}", [("VersionConstraint", '<Single Type="{f9079115-a4ba-4f30-bf7c-9e76613146fc}" Method="IArchivable"><Single Name="TheVersion" Type="string">3.5.21.40</Single></Single>')]),
        ("{ADFBE88D-1C5C-459C-A64E-48BAB890FAA0}", [("SoftMotionVersion", '<Single Type="string">4.19.0.0</Single>')]),
        ("{FE9F63D4-9E34-43ce-9322-D46747A00F33}", [("SourceDownloadContent", '<Single Type="int">1</Single>'),
                                                ("SourceDownloadContent2", '<Array Type="System.Guid"><Single Type="System.Guid">b0b53f83-af78-49aa-8133-0063f476bd7c</Single></Array>')]),
    ]:
        section = option(key)
        for label, xml in content:
            put(section[2], label, ET.fromstring(xml.encode("ascii")))
        put(root[1], key, section)
    security = option(security_key)
    for label, kind, text in [("EnableMaxAuthenticationTrials", "bool", "True"),
                              ("EnableMaxTimeOfInactivity", "bool", "True"),
                              ("EnableNewHashFormat", "bool", "False"),
                              ("MaxAuthenticationTrials", "int", "3"), ("MaxTimeOfInactivity", "int", "10")]:
        field = ET.Element("Single", {"Type": kind})
        field.text = text
        put(security[2], label, field)
    groups = ET.fromstring(b'<Single Type="{bf4dffda-f055-446d-9d7a-5f126720896b}" Method="IArchivable"><Array Name="Groups" Type="{daecd4be-1e2b-4335-a125-4a1ac83ea49f}" /></Single>')
    for index, name in enumerate(["Everyone", "Owner"]):
        group = ET.fromstring(b'<Single Type="{daecd4be-1e2b-4335-a125-4a1ac83ea49f}" Method="IArchivable" />')
        for label, kind, text in [("Id", "System.Guid", ids[index]), ("Name", "string", name),
                                  ("Description", "string", ""), ("IsEveryoneGroup", "bool", str(index == 0)),
                                  ("IsOwnerGroup", "bool", str(index == 1))]:
            single(group, label, kind, text)
        member = ET.SubElement(group, "List", {"Name": "UserMembers", "Type": "System.Collections.ArrayList"})
        ET.SubElement(member, "Single", {"Type": "System.Guid"}).text = ids[2]
        ET.SubElement(group, "List", {"Name": "GroupMembers", "Type": "System.Collections.ArrayList"})
        groups[0].append(group)
    put(security[2], "GroupList", groups)
    users = ET.fromstring(b'<Single Type="{9fe6b547-6bc8-4f11-b589-b517860c5891}" Method="IArchivable"><Array Name="Users" Type="{cd83029e-13b0-491e-9e4b-921adda0d86b}"><Single Type="{cd83029e-13b0-491e-9e4b-921adda0d86b}" Method="IArchivable" /></Array></Single>')
    for label, kind, text in [("Id", "System.Guid", ids[2]), ("Name", "string", "Owner"),
                              ("FullName", "string", ""), ("Description", "string", ""), ("Active", "bool", "True")]:
        single(users[0][0], label, kind, text)
    put(security[2], "UserList", users)
    auth = ET.fromstring(('<Single Type="{3635a671-97f5-41bb-9e29-0ebb9795975c}" Method="IArchivable"><Dictionary Name="UserToPasswordHash" Type="System.Collections.Hashtable"><Entry><Key><Single Type="System.Guid">' + ids[2] + '</Single></Key><Value><Single Type="string">d41d8cd98f00b204e9800998ecf8427e</Single></Value></Entry></Dictionary></Single>').encode("ascii"))
    put(security[2], "UserAuthentication", auth)
    put(root[1], security_key, security)
    return root


def set_options(native, options):
    blob = record(native, SETTINGS).find("Single[@Name='Object']/Array")
    xml = ET.tostring(options, encoding="utf-8").decode("utf-8")
    blob.text = base64.b64encode(xml.encode("utf-16")).decode("ascii")


class NativeGuardTests(unittest.TestCase):
    def setUp(self):
        self.before = fixture()
        self.after = copy.deepcopy(self.before)

    def compare(self, **kwargs):
        return compare_native(ET.tostring(self.before, encoding="utf-8"),
                              ET.tostring(self.after, encoding="utf-8"), **kwargs)

    def assertRejected(self, **kwargs):
        report = self.compare(**kwargs)
        self.assertFalse(report["accepted"], report)
        self.assertTrue(report["unexplained_differences"])
        return report

    def test_identical_native_is_accepted(self):
        self.assertTrue(self.compare()["accepted"])

    def test_entry_order_is_explicitly_accepted(self):
        listing = entries(self.after)
        listing[:] = list(reversed(list(listing)))
        report = self.compare()
        self.assertTrue(report["accepted"], report)
        self.assertTrue(any("serialization order" in item["reason"]
                            for item in report["allowed_differences"]))

    def test_other_list_order_remains_significant(self):
        props = record(self.after, BLOCK).find(META + "Dictionary[@Name='Properties']/Entry")
        props[:] = list(reversed(list(props)))
        self.assertRejected()

    def test_unknown_element_is_not_ignored(self):
        ET.SubElement(record(self.after, BLOCK), "VendorExtension").text = "new"
        self.assertRejected()

    def test_unknown_attribute_is_not_ignored(self):
        record(self.after, BLOCK).set("VendorFlag", "new")
        self.assertRejected()

    def test_payload_and_leaf_whitespace_are_significant(self):
        record(self.after, BLOCK).find("Single[@Name='Object']/Single").text += " "
        self.assertRejected()

    def test_semantic_owner_must_remain_unchanged(self):
        move_block(self.after)
        record(self.after, BLOCK).find(META + "Single[@Name='ParentGuid']").text = RIGHT
        self.assertRejected(moves={BLOCK: RIGHT})

    def test_folder_rename_changes_descendant_paths_only(self):
        record(self.after, LEFT).find(META + "Single[@Name='Name']").text = "Renamed"
        timestamp(self.after, LEFT)
        new_path(self.after, BLOCK, ["Application", "Renamed"])
        new_path(self.after, METHOD, ["Application", "Renamed", "Alpha"])
        self.assertTrue(self.compare(renames={LEFT: "Renamed"})["accepted"])

    def test_unapplied_planned_rename_is_rejected(self):
        self.assertRejected(renames={LEFT: "Renamed"})

    def test_unplanned_rename_is_rejected(self):
        record(self.after, LEFT).find(META + "Single[@Name='Name']").text = "Renamed"
        self.assertRejected()

    def test_rename_wrong_descendant_path_is_rejected(self):
        record(self.after, LEFT).find(META + "Single[@Name='Name']").text = "Renamed"
        self.assertRejected(renames={LEFT: "Renamed"})

    def test_move_tracks_parent_property_path_and_descendant_timestamp(self):
        move_block(self.after)
        self.assertTrue(self.compare(moves={BLOCK: RIGHT})["accepted"])

    def test_move_adds_only_exact_measured_property(self):
        node = record(self.after, GLOBALS)
        node.find("Single[@Name='ParentSVNodeGuid']").text = RIGHT
        node.find(META + "Dictionary[@Name='Properties']").append(parent_property(RIGHT))
        new_path(self.after, GLOBALS, ["Application", "Right"])
        timestamp(self.after, GLOBALS)
        self.assertTrue(self.compare(moves={GLOBALS: RIGHT})["accepted"])
        ET.SubElement(node.find(META + "Dictionary[@Name='Properties']"), "Unknown")
        self.assertRejected(moves={GLOBALS: RIGHT})

    def test_move_requires_exact_parent_property(self):
        move_block(self.after)
        props = record(self.after, BLOCK).find(META + "Dictionary[@Name='Properties']")
        props[:] = [parent_property(LEFT)]
        self.assertRejected(moves={BLOCK: RIGHT})

    def test_unapplied_move_is_rejected(self):
        self.assertRejected(moves={BLOCK: RIGHT})

    def test_move_does_not_allow_unrelated_timestamp(self):
        move_block(self.after)
        timestamp(self.after, GLOBALS)
        self.assertRejected(moves={BLOCK: RIGHT})

    def test_restore_permits_measured_types_timestamp(self):
        for key in [APP, LEFT, RIGHT, BLOCK, METHOD, GLOBALS, SETTINGS]:
            timestamp(self.after, key)
        self.assertTrue(self.compare(phase="restore")["accepted"])

    def test_restore_does_not_permit_unknown_type_timestamp(self):
        for root in (self.before, self.after):
            record(root, GLOBALS).find(META + "Single[@Name='TypeGuid']").text = RIGHT
        timestamp(self.after, GLOBALS)
        self.assertRejected(phase="restore")

    def test_timestamp_unknown_attributes_are_not_ignored(self):
        field = record(self.after, BLOCK).find(META + "Single[@Name='Timestamp']")
        field.set("Unknown", "changed")
        field.text = "200"
        self.assertRejected(phase="restore")

    def test_restore_settings_blob_change_blocks_without_leaking_content(self):
        record(self.after, SETTINGS).find("Single[@Name='Object']/Array").text = "SECRET"
        report = self.assertRejected(phase="restore")
        self.assertIn("security identities", report["unexplained_differences"][0]["reason"])
        self.assertNotIn("SECRET", str(report))

    def test_added_or_removed_objects_are_rejected(self):
        entries(self.after).remove(record(self.after, BLOCK))
        self.assertRejected()

    def test_unknown_nodes_in_entry_list_are_rejected(self):
        ET.SubElement(entries(self.after), "Unknown")
        self.assertRaises(ValueError, self.compare)

    def test_comments_processing_instructions_and_dtd_are_rejected(self):
        native = ET.tostring(self.before, encoding="utf-8")
        for prefix in (b"<!--metadata-->", b"<?vendor value?>", b"<!DOCTYPE ExportFile>"):
            self.assertRaises(ValueError, compare_native, native, prefix + native)
            self.assertRaises(ValueError, compare_native, prefix + native, prefix + native)

    def test_identical_native_with_cyclic_parent_is_rejected(self):
        record(self.before, LEFT).find("Single[@Name='ParentSVNodeGuid']").text = LEFT
        native = ET.tostring(self.before, encoding="utf-8")
        self.assertRaises(ValueError, compare_native, native, native)

    def test_request_scope_is_checked(self):
        self.assertRaises(ValueError, self.compare, renames={BLOCK: "Other"})
        self.assertRaises(ValueError, self.compare, moves={LEFT: BLOCK})
        self.assertRaises(ValueError, self.compare, moves={LEFT: LEFT})
        self.assertRaises(ValueError, self.compare, renames={LEFT: "Other"}, phase="restore")


class DefaultSecurityGuardTests(unittest.TestCase):
    def setUp(self):
        self.before = fixture()
        self.after = fixture()
        self.a = option_fixture()
        self.b = option_fixture("40000000", "50000000", "60000000")

    def compare(self, phase="restore"):
        set_options(self.before, self.a)
        set_options(self.after, self.b)
        return compare_native(ET.tostring(self.before, encoding="utf-8"),
                              ET.tostring(self.after, encoding="utf-8"), phase=phase)

    def value(self, options, name):
        for entry in options.findall(".//Entry"):
            key = entry.find("Key/Single")
            if key is not None and key.text == name:
                return entry.find("Value")[0]
        raise AssertionError(name)

    def test_default_identity_alpha_map_reports_identity_loss(self):
        listing = self.b.find("Dictionary[@Name='SubKeys']")
        listing[:] = list(reversed(list(listing)))
        result = self.compare()
        self.assertTrue(result["accepted"], result)
        self.assertTrue(result["loss_of_exact_security_ids"])
        self.assertFalse(result["full_restoration"])
        self.assertTrue(any(item["reason"] == "allowed_default_security_identity_remap"
                            for item in result["allowed_differences"]))

    def test_security_remap_is_never_allowed_during_operations(self):
        self.assertFalse(self.compare(phase="operation")["accepted"])

    def test_measured_builtin_group_serialization_order_is_accepted(self):
        groups = self.value(self.b, "GroupList")[0]
        groups[:] = list(reversed(list(groups)))
        result = self.compare()
        self.assertTrue(result["accepted"], result)
        self.assertEqual("builtin role and name", result["security_group_order_compared_by"])

    def test_group_order_exemption_does_not_accept_changed_roles(self):
        groups = self.value(self.b, "GroupList")[0]
        groups[:] = list(reversed(list(groups)))
        groups[0].find("Single[@Name='IsOwnerGroup']").text = "False"
        self.assertFalse(self.compare()["accepted"])

    def test_changed_nonsecurity_setting_is_rejected(self):
        self.value(self.b, "SoftMotionVersion").text = "changed"
        self.assertFalse(self.compare()["accepted"])

    def test_changed_security_setting_is_rejected(self):
        self.value(self.b, "MaxAuthenticationTrials").text = "100"
        self.assertFalse(self.compare()["accepted"])

    def test_even_unchanged_nondefault_security_setting_is_rejected(self):
        for options in (self.a, self.b):
            self.value(options, "EnableNewHashFormat").text = "True"
        self.assertFalse(self.compare()["accepted"])

    def test_nonempty_password_even_if_unchanged_is_rejected_without_logging_it(self):
        for options in (self.a, self.b):
            auth = self.value(options, "UserAuthentication")
            auth.find("Dictionary/Entry/Value/Single").text = "test-secret-hash"
        result = self.compare()
        self.assertFalse(result["accepted"])
        self.assertNotIn("test-secret-hash", str(result))

    def test_identical_valid_default_profile_is_accepted(self):
        self.b = copy.deepcopy(self.a)
        result = self.compare()
        self.assertTrue(result["accepted"], result)
        self.assertFalse(result["loss_of_exact_security_ids"])
        self.assertFalse(result["allowed_differences"])

    def test_identical_nondefault_password_profile_is_rejected(self):
        self.value(self.a, "UserAuthentication").find("Dictionary/Entry/Value/Single").text = "test-secret-hash"
        self.b = copy.deepcopy(self.a)
        result = self.compare()
        self.assertFalse(result["accepted"])
        self.assertTrue(result["unexplained_differences"])
        self.assertNotIn("test-secret-hash", str(result))

    def test_identical_custom_acl_profile_is_rejected(self):
        self.b = copy.deepcopy(self.a)
        for native in (self.before, self.after):
            props = record(native, BLOCK).find(META + "Dictionary[@Name='Properties']")
            custom = parent_property(LEFT)
            custom.find("Key/Single").text = APP
            props.append(custom)
        self.assertFalse(self.compare()["accepted"])

    def test_restore_without_settings_is_rejected(self):
        for native in (self.before, self.after):
            entries(native).remove(record(native, SETTINGS))
        result = compare_native(ET.tostring(self.before, encoding="utf-8"),
                                ET.tostring(self.after, encoding="utf-8"), phase="restore")
        self.assertFalse(result["accepted"])

    def test_extra_user_is_rejected(self):
        users = self.value(self.b, "UserList")[0]
        users.append(copy.deepcopy(users[0]))
        self.assertFalse(self.compare()["accepted"])

    def test_extra_group_is_rejected(self):
        groups = self.value(self.b, "GroupList")[0]
        groups.append(copy.deepcopy(groups[0]))
        self.assertFalse(self.compare()["accepted"])

    def test_dangling_group_member_is_rejected(self):
        groups = self.value(self.b, "GroupList")[0]
        groups[0].find("List[@Name='UserMembers']/Single").text = APP
        self.assertFalse(self.compare()["accepted"])

    def test_duplicate_security_identity_is_rejected(self):
        groups = self.value(self.b, "GroupList")[0]
        groups[1].find("Single[@Name='Id']").text = groups[0].find("Single[@Name='Id']").text
        self.assertFalse(self.compare()["accepted"])

    def test_reference_outside_option_blob_is_rejected(self):
        old_id = self.value(self.a, "UserList")[0][0].find("Single[@Name='Id']").text
        for native in (self.before, self.after):
            record(native, BLOCK).find("Single[@Name='Object']/Single").text = old_id
        self.assertFalse(self.compare()["accepted"])

    def test_reference_elsewhere_inside_option_blob_is_rejected(self):
        for options in (self.a, self.b):
            user_id = self.value(options, "UserList")[0][0].find("Single[@Name='Id']").text
            self.value(options, "SourceDownloadContent2")[0].text = user_id
        self.assertFalse(self.compare()["accepted"])

    def test_noncanonical_typed_guid_references_inside_and_outside_are_rejected(self):
        old_id = self.value(self.a, "UserList")[0][0].find("Single[@Name='Id']").text
        variants = [old_id.replace("-", ""), old_id.upper(), "{" + old_id + "}"]
        for spelling in variants:
            self.setUp()
            for options in (self.a, self.b):
                self.value(options, "SourceDownloadContent2")[0].text = spelling
            self.assertFalse(self.compare()["accepted"], spelling)
            self.setUp()
            for native in (self.before, self.after):
                ET.SubElement(record(native, BLOCK).find("Single[@Name='Object']"),
                              "Single", {"Type": "System.Guid"}).text = spelling
            self.assertFalse(self.compare()["accepted"], spelling)

    def test_compact_string_attribute_and_tail_references_are_rejected(self):
        old_id = self.value(self.a, "UserList")[0][0].find("Single[@Name='Id']").text.replace("-", "").upper()
        for location in ("text", "attribute", "tail"):
            self.setUp()
            for native in (self.before, self.after):
                node = record(native, BLOCK).find("Single[@Name='Object']/Single")
                if location == "attribute":
                    node.set("Reference", "{" + old_id + "}")
                elif location == "tail":
                    node.tail = old_id
                else:
                    node.text = old_id
            self.assertFalse(self.compare()["accepted"], location)

    def test_nonsecurity_typed_guids_also_require_canonical_spelling(self):
        ordinary = self.value(self.a, "SourceDownloadContent2")[0].text
        for spelling in (ordinary.upper(), "{" + ordinary + "}", ordinary.replace("-", "")):
            self.setUp()
            for options in (self.a, self.b):
                self.value(options, "SourceDownloadContent2")[0].text = spelling
            self.assertFalse(self.compare()["accepted"], spelling)

    def test_unknown_native_acl_property_even_if_unchanged_is_rejected(self):
        for native in (self.before, self.after):
            props = record(native, BLOCK).find(META + "Dictionary[@Name='Properties']")
            custom = parent_property(LEFT)
            custom.find("Key/Single").text = APP
            props.append(custom)
        self.assertFalse(self.compare()["accepted"])

    def test_unknown_metadata_even_if_unchanged_is_rejected(self):
        for native in (self.before, self.after):
            ET.SubElement(record(native, BLOCK).find("Single[@Name='MetaObject']"),
                          "Single", {"Name": "AccessRights"}).text = "custom"
        self.assertFalse(self.compare()["accepted"])

    def test_unknown_option_section_even_if_unchanged_is_rejected(self):
        for options in (self.a, self.b):
            table = options.find("Dictionary[@Name='SubKeys']")
            extra = copy.deepcopy(table[0])
            extra.find("Key/Single").text = "custom-acl"
            table.append(extra)
        self.assertFalse(self.compare()["accepted"])

    def test_nonempty_rules_even_if_unchanged_are_rejected(self):
        for options in (self.a, self.b):
            rules = self.value(options, "Rules")
            rules.find("Dictionary[@Name='Values']").append(ET.Element("Entry"))
        self.assertFalse(self.compare()["accepted"])

    def test_additional_opaque_blob_prevents_identity_reference_proof(self):
        for native in (self.before, self.after):
            blob = ET.SubElement(record(native, BLOCK), "Array", {"Name": "Unknown", "Type": "byte"})
            blob.text = "QUJD"
        self.assertFalse(self.compare()["accepted"])

    def test_measured_excluded_folder_property_is_preserved(self):
        for native in (self.before, self.after):
            prop = ET.Element("Entry")
            ET.SubElement(ET.SubElement(prop, "Key"), "Single", {"Type": "System.Guid"}).text = "24568a24-c491-472c-a21f-ee5d33859fab"
            obj = ET.SubElement(ET.SubElement(prop, "Value"), "Single", {
                "Type": "{24568a24-c491-472c-a21f-ee5d33859fab}", "Method": "IArchivable"})
            for label, kind, text in [("MemoryReserveForOnlineChange", "int", "0"),
                                      ("ExcludeFromBuild", "bool", "True"),
                                      ("External", "bool", "False"), ("EnableSystemCall", "bool", "False"),
                                      ("CompilerDefines", "string", ""), ("LinkAlways", "bool", "False")]:
                single(obj, label, kind, text)
            ET.SubElement(obj, "Array", {"Name": "Undefines", "Type": "string"})
            record(native, LEFT).find(META + "Dictionary[@Name='Properties']").append(prop)
        self.assertTrue(self.compare()["accepted"])
        for native in (self.before, self.after):
            field = record(native, LEFT).find(".//Single[@Name='EnableSystemCall']")
            field.text = "True"
        self.assertFalse(self.compare()["accepted"])


if __name__ == "__main__":
    unittest.main()
