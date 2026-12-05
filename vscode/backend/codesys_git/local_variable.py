# -*- coding: utf-8 -*-
"""Closed profile for inserting simple local declarations in an ordinary ST PROGRAM."""
from __future__ import unicode_literals

from .messages import english_message

import re

from .model import APPLICATION, FOLDER, POU
from .st_edit import DECLARATION, IMPLEMENTATION, OBJECT, require_native_documents
from .tree_package import confined_path, digest, read_bytes, text_bytes


IDENTIFIER = r'[A-Za-z_][A-Za-z_0-9]*'
TOKEN = re.compile(r'[A-Za-z_0-9]+')
DECLARED = re.compile(r'\A[ \t]*(' + IDENTIFIER + r')[ \t]*:[ \t]*(' + IDENTIFIER + r')[ \t]*;[ \t]*\Z')
SIMPLE_TYPES = frozenset('''
    BOOL SINT INT DINT LINT USINT UINT UDINT ULINT BYTE WORD DWORD LWORD
    REAL LREAL TIME LTIME DATE LDATE DATE_AND_TIME DT LDATE_AND_TIME LDT
    TIME_OF_DAY TOD LTIME_OF_DAY LTOD STRING WSTRING
'''.split())
LEGACY_NAME = re.compile(r'\ALocal_[A-Za-z][A-Za-z_0-9]*\Z')
LEGACY_PROFILE = 'local_dint_in_program'
LOCAL_PROFILE = 'local_declarations_in_program'

# IEC declarations, statements, CODESYS export keywords and built-in operators.
RESERVED_NAMES = SIMPLE_TYPES | frozenset('''
    ACTION END_ACTION ARRAY AT BIT CHAR WCHAR T LT D LD
    ANY ANY_BIT ANY_DATE ANY_ELEMENTARY ANY_INT ANY_MAGNITUDE ANY_NUM
    ANY_REAL ANY_SIGNED ANY_STRING ANY_UNSIGNED ANY_DERIVED ANY_INTEGRAL
    ANY_CHARS ANY_CHAR ANY_DURATION ANY_STRUCT ANY_ARRAY
    PROGRAM END_PROGRAM FUNCTION END_FUNCTION FUNCTION_BLOCK END_FUNCTION_BLOCK
    INTERFACE END_INTERFACE METHOD END_METHOD PROPERTY END_PROPERTY GET SET
    TYPE END_TYPE STRUCT END_STRUCT UNION END_UNION ENUM NAMESPACE END_NAMESPACE
    CONFIGURATION END_CONFIGURATION RESOURCE END_RESOURCE TASK ACCESS
    CLASS END_CLASS EXTENDS IMPLEMENTS ABSTRACT FINAL PUBLIC PRIVATE PROTECTED INTERNAL USING
    VAR END_VAR VAR_ACCESS VAR_CONFIG VAR_EXTERNAL VAR_GLOBAL VAR_IN_OUT
    VAR_INPUT VAR_OUTPUT VAR_STAT VAR_TEMP VAR_INST VAR_GENERIC CONSTANT RETAIN
    NON_RETAIN PERSISTENT READ_ONLY READ_WRITE PARAMS POINTER REFERENCE REF_TO REF
    THIS SUPER NULL TRUE FALSE NONE
    IF THEN ELSIF ELSE END_IF CASE OF END_CASE FOR TO BY DO END_FOR
    WHILE END_WHILE REPEAT UNTIL END_REPEAT CONTINUE EXIT RETURN JMP GOTO
    AND ANDN OR ORN XOR XORN NOT MOD ADD SUB MUL DIV EXPT MOVE
    EQ NE LT LE GT GE ABS SQRT LN LOG EXP SIN COS TAN ASIN ACOS ATAN ATAN2
    SHL SHR ROL ROR SEL MUX LIMIT MIN MAX ADR BITADR SIZEOF XSIZEOF
    TRUNC TRUNC_INT INDEXOF ISVALIDREF LOWER_BOUND UPPER_BOUND AND_THEN OR_ELSE CHAR_TO WCHAR_TO
    FB_INIT FB_REINIT FB_EXIT
    STEP END_STEP INITIAL_STEP TRANSITION END_TRANSITION FROM WITH
'''.split())
CONVERSION_TYPES = SIMPLE_TYPES | frozenset(('BIT', 'CHAR', 'WCHAR'))
PART_PATHS = {'declaration': DECLARATION, 'implementation': IMPLEMENTATION}


def declaration_pair(operations):
    return any(op['operation'] == 'edit_text' and op['part'] == 'declaration' for op in operations)


def require_program(node, records):
    from .native_guard import _ancestors
    key = node['guid']
    owners = [records[parent]['type_guid'] for parent in reversed(_ancestors(key, records))]
    if (node['type_guid'] != POU or not re.match(r'\A' + IDENTIFIER + r'\Z', node['name'])
            or APPLICATION not in owners or any(kind != FOLDER for kind in owners[:owners.index(APPLICATION)])
            or any(other['parent_guid'] == key for other in records.values())):
        raise ValueError(english_message('Local declarations require a childless PROGRAM under Application or ordinary folders: ',
            "Для локальных объявлений нужна PROGRAM без дочерних объектов в приложении или обычной папке: ") + key)


def require_native_program(entry, node, records):
    from .native_guard import _one
    from .st_edit import require_native_pou
    require_program(node, records)
    require_native_pou(entry, node)
    children = _one(entry, OBJECT + "List[@Name='ChildObjectGuids']", english_message('PROGRAM children', 'дочерние элементы PROGRAM'))
    if (children.attrib != {'Name': 'ChildObjectGuids', 'Type': 'System.Collections.ArrayList'}
            or len(children) or (children.text or '').strip()):
        raise ValueError(english_message('Unsupported native PROGRAM children: ',
            "Неподдерживаемые дочерние элементы PROGRAM в штатном XML: ") + node['guid'])


def _reserved_name(name):
    source, separator, target = name.partition('_TO_')
    return (name in RESERVED_NAMES or name.startswith('VAR_') or
            (name.startswith('TO_') and name[3:] in CONVERSION_TYPES) or
            (separator and source in CONVERSION_TYPES and target in CONVERSION_TYPES))


def inserted_locals(node, before, after):
    key = node['guid']
    before = text_bytes(before).decode('utf-8').split('\n')
    after = text_bytes(after).decode('utf-8').split('\n')
    end = len(before) - 1
    while end >= 0 and not before[end].strip(' \t'):
        end -= 1
    if (end < 2 or before[0] != 'PROGRAM ' + node['name'] or before[1].strip(' \t') != 'VAR'
            or before[end].strip(' \t') != 'END_VAR'):
        raise ValueError(english_message('Local declarations require an exact PROGRAM header and one plain VAR section: ',
            "Для локальных объявлений требуется точный заголовок PROGRAM и одна обычная секция VAR: ") + key)
    names = set()
    for line in before[2:end]:
        if not line.strip(' \t'):
            continue
        match = DECLARED.match(line)
        if not match or match.group(1).lower() in names:
            raise ValueError(english_message('Unsupported or duplicate local declaration: ',
                "Локальное объявление не поддерживается или дублируется: ") + key)
        names.add(match.group(1).lower())
    count = len(after) - len(before)
    if count < 1 or after[:end] != before[:end] or after[end + count:] != before[end:]:
        raise ValueError(english_message('Expected a contiguous insertion immediately before END_VAR: ',
            "Добавляйте локальные объявления непрерывным блоком непосредственно перед END_VAR: ") + key)
    inserted = []
    for index, line in enumerate(after[end:end + count], end + 1):
        location = english_message('{0}, declaration.st line {1}',
            "{0}, declaration.st, строка {1}").format(key, index)
        match = DECLARED.match(line)
        if not match:
            raise ValueError(english_message('Expected a simple Name : Type; local declaration: ',
                "Ожидалось простое локальное объявление вида «Имя : Тип;»: ") + location)
        name, kind = match.groups()
        if '__' in name or name == '_' or _reserved_name(name.upper()):
            raise ValueError(english_message('Reserved or special local name {0}: {1}',
                "Зарезервированное или специальное локальное имя {0}: {1}").format(name, location))
        if kind.upper() not in SIMPLE_TYPES:
            raise ValueError(english_message('Unsupported local type {0}: {1}',
                "Неподдерживаемый локальный тип {0}: {1}").format(kind, location))
        folded = name.lower()
        if folded in names:
            raise ValueError(english_message('Duplicate local name {0}: {1}',
                "Повторяющееся локальное имя {0}: {1}").format(name, location))
        names.add(folded)
        inserted.append((name, kind))
    return inserted


def local_profile(inserted):
    if len(inserted) == 1 and LEGACY_NAME.match(inserted[0][0]) and inserted[0][1] == 'DINT':
        return LEGACY_PROFILE
    return LOCAL_PROFILE


def verified_baseline_texts(package, entries, records):
    from .native_guard import _one
    base = package['base_objects']
    if set(records) != set(base):
        raise ValueError(english_message('Native baseline and inventory object sets differ',
            "Наборы объектов в исходном штатном XML и инвентаризации различаются."))
    texts = {}
    for key, node in base.items():
        if any(records[key][field] != node[field] for field in ('type_guid', 'name', 'parent_guid')):
            raise ValueError(english_message('Native baseline metadata differs: ',
                "Метаданные исходного штатного XML отличаются: ") + key)
        entry = entries[key]
        parts = node['text_hashes']
        texts[key] = {}
        if parts:
            require_native_documents(entry, node, node['type_guid'])
        blobs = [_one(entry, PART_PATHS[part], english_message('original ', 'исходная часть ') + part) for part in sorted(parts)]
        observed = list(entry.iterfind(".//Single[@Name='TextBlobForSerialisation']"))
        if set(observed) != set(blobs):
            raise ValueError(english_message('Unexpected native baseline text document: ',
                "Неожиданный текстовый документ в исходном штатном XML: ") + key)
        for part, blob in zip(sorted(parts), blobs):
            raw = text_bytes(blob.text or '')
            if digest(raw) != parts[part]:
                raise ValueError(english_message('Native baseline {0} hash differs for {1}',
                    "Хеш части {0} в исходном штатном XML отличается для {1}.").format(part, key))
            texts[key][part] = raw.decode('utf-8')
    return texts


def validate_pair(package, operations):
    from .native_guard import _parse
    if ([(op['operation'], op.get('part')) for op in operations] !=
            [('edit_text', 'declaration'), ('edit_text', 'implementation')]
            or operations[0]['guid'] != operations[1]['guid']):
        raise ValueError(english_message('Local declarations require exactly declaration then implementation of one PROGRAM',
            "Для локальных объявлений нужны ровно две правки одной PROGRAM: сначала объявление, затем реализация."))
    key = operations[0]['guid']
    try:
        native = read_bytes(confined_path(package['root'], '.native/baseline.export'))
    except (IOError, OSError) as error:
        raise ValueError(english_message('Cannot read local declarations native baseline: ',
            "Не удалось прочитать исходный штатный XML для локальных объявлений: ") + str(error))
    if digest(native) != package['project']['baseline_sha256']:
        raise ValueError(english_message('Local declarations native baseline changed while reading',
            "Исходный штатный XML для локальных объявлений изменился во время чтения."))
    unused_root, records, entries, unused_views = _parse(native)
    texts = verified_baseline_texts(package, entries, records)
    node = records[key]
    require_native_program(entries[key], node, records)
    unserialized = package['inventory']['unserialized_objects']
    if any(item['parent_guid'] == key for item in unserialized):
        raise ValueError(english_message('Local declarations require a PROGRAM without API children: ',
            "Для локальных объявлений нужна PROGRAM без дочерних объектов в API: ") + key)
    inserted = inserted_locals(node, texts[key]['declaration'], operations[0]['after_text'])
    new_names = dict((name.lower(), name) for name, unused_kind in inserted)
    for item in list(records.values()) + unserialized:
        name = new_names.get(item['name'].lower())
        if name is not None:
            raise ValueError(english_message('Local name collides with a baseline object: ',
                "Локальное имя совпадает с именем объекта исходной версии: ") + name)
    for item, parts in texts.items():
        for part, original in parts.items():
            for token in TOKEN.findall(original):
                name = new_names.get(token.lower())
                if name is not None:
                    raise ValueError(english_message('Local name occurs in baseline {0}/{1}: {2}',
                        "Локальное имя уже встречается в исходной версии {0}/{1}: {2}").format(item, part, name))
    return texts[key], inserted
