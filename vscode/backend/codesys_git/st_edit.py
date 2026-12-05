# -*- coding: utf-8 -*-
"""Narrow ordinary ST POU/member identity; no general IEC parser."""
from __future__ import unicode_literals

from .messages import english_message
import re
import copy
from .model import POU, APPLICATION, FOLDER, TEXT_PARTS
from .tree_package import text_bytes, digest


def initial_expected(package, baseline):
    """Start with captured baseline text, never the final edited package."""
    expected = copy.deepcopy(package)
    expected['objects'] = copy.deepcopy(baseline['objects'])
    expected['texts'] = copy.deepcopy(baseline['texts'])
    return expected


def preflight_edits(raw, capture, operations):
    """Check every native target before allowing the first write."""
    from .native_guard import _parse
    from .local_variable import inserted_locals, require_native_program
    unused_root, records, entries, unused_views = _parse(raw)
    for index, operation in enumerate(operations):
        if operation['operation'] != 'edit_text':
            continue
        key = operation['guid']
        try:
            part = operation['part']
            original = capture['texts'][key][part]
            if part == 'declaration':
                require_native_program(entries[key], records[key], records)
                inserted_locals(records[key], original, operation['after_text'])
            else:
                require_native_target(entries[key], records[key], entries, records)
            if digest(text_bytes(original)) != operation['before_sha256']:
                raise ValueError(english_message('original {0} hash differs',
                    "Исходный хеш {0} отличается.").format(part))
        except (ValueError, KeyError) as error:
            raise ValueError(english_message('ST preflight operation {0}, object {1}: {2}',
                "Предварительная проверка ST, операция {0}, объект {1}: {2}").format(index + 1, key, error))

OBJECT = "Single[@Name='Object']/"
IMPLEMENTATION = OBJECT + "Single[@Name='Implementation']/Single[@Name='TextDocument']/Single[@Name='TextBlobForSerialisation']"
DECLARATION = OBJECT + "Single[@Name='Interface']/Single[@Name='TextDocument']/Single[@Name='TextBlobForSerialisation']"
METHOD = 'f8a58466-d7f6-439f-bbb8-d4600e41d099'
ACTION = '8ac092e5-3128-4e26-9e7e-11016c6684f2'
PROPERTY = '5a3b8626-d3e9-4f37-98b5-66420063d91e'
ACCESSOR = '792f2eb6-721e-4e64-ba20-bc98351056db'


def require_accessor_pair(node, texts, records):
    prop = records.get(node['parent_guid'])
    if prop is None or prop['type_guid'] != PROPERTY:
        raise ValueError(english_message('Accessor requires a Property owner: ',
            "Для Get/Set требуется родительское свойство Property: ") + node['guid'])
    declaration = text_bytes(texts.get(prop['guid'], {}).get('declaration', '')).decode('utf-8')
    pattern = r'\APROPERTY[ \t]+' + re.escape(prop['name']) + r'[ \t]*:[ \t]*DINT[ \t]*(?:\n\s*|)\Z'
    if set(texts.get(prop['guid'], {})) != set(['declaration']) or not re.match(pattern, declaration, re.IGNORECASE):
        raise ValueError(english_message('Unsupported DINT property declaration: ',
            "Неподдерживаемое объявление свойства DINT: ") + prop['guid'])
    pair = [n for n in records.values() if n['parent_guid'] == prop['guid']]
    if len(pair) != 2 or sorted(n['name'] for n in pair) != ['Get', 'Set']:
        raise ValueError(english_message('Property requires exactly one Get and Set: ',
            "Для свойства нужны ровно один Get и один Set: ") + prop['guid'])
    for member in pair:
        parts = texts.get(member['guid'], {})
        if (member['type_guid'] != ACCESSOR or set(parts) != set(['declaration', 'implementation'])
                or not re.match(r'\AVAR\s+END_VAR\s*\Z', text_bytes(parts.get('declaration', '')).decode('utf-8'), re.IGNORECASE)
                or any(n['parent_guid'] == member['guid'] for n in records.values())):
            raise ValueError(english_message('Unsupported empty ST accessor: ',
                "Неподдерживаемая структура Get/Set на ST: ") + member['guid'])
    owner = records.get(prop['parent_guid'])
    if owner is None or require_pou(owner, texts.get(owner['guid'], {}).get('declaration', '')) != 'FUNCTION_BLOCK':
        raise ValueError(english_message('Property requires ordinary FB owner: ',
            "Свойство должно принадлежать обычному функциональному блоку: ") + prop['guid'])
    if records.get(owner['parent_guid'], {}).get('type_guid') not in (APPLICATION, FOLDER):
        raise ValueError(english_message('Property FB must belong to Application or folder: ',
            "Функциональный блок свойства должен находиться в приложении или папке: ") + owner['guid'])
    return prop, owner, pair


def require_native_parent(entry, node, owner):
    from .native_guard import _one
    for path, name in (("Single[@Name='ParentSVNodeGuid']", 'ParentSVNodeGuid'),
                       ("Single[@Name='MetaObject']/Single[@Name='ParentGuid']", 'ParentGuid')):
        field = _one(entry, path, name)
        if field.attrib != {'Name': name, 'Type': 'System.Guid'} or len(field) or field.text != owner['guid']:
            raise ValueError(english_message('Inconsistent native owner: ',
                "Данные о родителе в штатном XML расходятся: ") + node['guid'])


def require_native_accessor(entry, node, entries, records):
    from .native_guard import _one
    texts = {}
    for key, item in entries.items():
        texts[key] = {}
        for part, path in (('declaration', DECLARATION), ('implementation', IMPLEMENTATION)):
            field = item.find(path)
            if field is not None:
                texts[key][part] = field.text or ''
    prop, owner, pair = require_accessor_pair(node, texts, records)
    require_native_pou(entries[owner['guid']], owner)
    require_native_parent(entries[prop['guid']], prop, owner)
    require_native_documents(entries[prop['guid']], prop, PROPERTY)
    obj = _one(entries[prop['guid']], "Single[@Name='Object']", english_message('Property Object', 'Object свойства'))
    if [(c.tag, c.get('Name')) for c in obj] != [('Single', 'Interface'), ('Single', 'UniqueIdGenerator')]:
        raise ValueError(english_message('Unsupported Property Object fields: ',
            "Неподдерживаемые поля Object у свойства: ") + prop['guid'])
    generator = _one(obj, "Single[@Name='UniqueIdGenerator']", english_message('property generator', 'генератор идентификаторов свойства'))
    if (generator.attrib != {'Name': 'UniqueIdGenerator', 'Type': 'string'} or len(generator)
            or not re.match(r'\A[0-9]+\Z', generator.text or '')):
        raise ValueError(english_message('Unsupported Property generator: ',
            "Неподдерживаемый генератор идентификаторов свойства: ") + prop['guid'])
    for member in pair:
        current = entries[member['guid']]
        require_native_parent(current, member, prop)
        require_native_documents(current, member, ACCESSOR)
        obj = _one(current, "Single[@Name='Object']", english_message('accessor Object', 'Object блока Get/Set'))
        if [(c.tag, c.get('Name')) for c in obj] != [('Single', 'Implementation'), ('Single', 'Interface'), ('Single', 'IsGet')]:
            raise ValueError(english_message('Unsupported accessor Object fields: ',
                "Неподдерживаемые поля Object у Get/Set: ") + member['guid'])
        flag = _one(obj, "Single[@Name='IsGet']", 'IsGet')
        if (flag.attrib != {'Name': 'IsGet', 'Type': 'bool'} or len(flag)
                or flag.text != ('True' if member['name'] == 'Get' else 'False')):
            raise ValueError(english_message('Accessor name/IsGet mismatch: ',
                "Имя Get/Set расходится с признаком IsGet: ") + member['guid'])
        timestamp = _one(current, "Single[@Name='MetaObject']/Single[@Name='Timestamp']", english_message('accessor Timestamp', 'Timestamp блока Get/Set'))
        if (timestamp.attrib != {'Name': 'Timestamp', 'Type': 'long'} or len(timestamp)
                or not re.match(r'\A[0-9]+\Z', timestamp.text or '')):
            raise ValueError(english_message('Unsupported accessor Timestamp: ',
                "Неподдерживаемый Timestamp у Get/Set: ") + member['guid'])
    # These objects have a smaller, separately measured document shape than
    # POU/method profiles. Do not accept an unknown nested editor payload.
    for item in [prop] + pair:
        for part in (('Interface',) if item['type_guid'] == PROPERTY else ('Interface', 'Implementation')):
            editor = _one(entries[item['guid']], OBJECT + "Single[@Name='" + part + "']", part)
            if [(c.tag, c.get('Name')) for c in editor] != [('Single', 'TextDocument')]:
                raise ValueError(english_message('Unsupported accessor/property editor fields: ',
                    "Неподдерживаемые поля редактора свойства или Get/Set: ") + item['guid'])
            document = _one(editor, "Single[@Name='TextDocument']", 'TextDocument')
            if [(c.tag, c.get('Name')) for c in document] != [('Single', 'TextBlobForSerialisation'), ('Single', 'LineInfoPersistence')]:
                raise ValueError(english_message('Unsupported accessor/property document fields: ',
                    "Неподдерживаемые поля документа свойства или Get/Set: ") + item['guid'])
            line_info = _one(document, "Single[@Name='LineInfoPersistence']", 'LineInfoPersistence')
            if line_info.attrib != {'Name': 'LineInfoPersistence', 'Type': 'string'} or len(line_info):
                raise ValueError(english_message('Unsupported accessor/property line info: ',
                    "Неподдерживаемые сведения о строках свойства или Get/Set: ") + item['guid'])


def require_action(node, texts):
    if node['type_guid'] != ACTION or set(texts) != set(['implementation']):
        raise ValueError(english_message('ST action requires implementation only: ',
            "Для действия ST поддержана только реализация: ") + node['guid'])


def require_method(node, declaration):
    text = text_bytes(declaration).decode('utf-8')
    pattern = r'\AMETHOD[ \t]+' + re.escape(node['name']) + r'(?:[ \t]*:[ \t]*DINT)?[ \t]*(?:\n|\Z)'
    match = re.match(pattern, text, re.IGNORECASE)
    if (node['type_guid'] != METHOD or not match
            or node['name'].lower().startswith('fb_')
            or node['name'].startswith('__')):
        raise ValueError(english_message('Unsupported ordinary ST method: ',
            "Этот метод ST выходит за рамки профиля обычных методов: ") + node['guid'])
    if not re.match(r'\A\s*(?:VAR(?:_INPUT|_OUTPUT|_IN_OUT|_TEMP|_STAT|_EXTERNAL)?\b|\Z)', text[match.end():], re.IGNORECASE):
        raise ValueError(english_message('Unsupported method declaration prefix: ',
            "Неподдерживаемое начало объявления метода: ") + node['guid'])


def require_target(node, texts, records):
    if node['type_guid'] == ACCESSOR:
        require_accessor_pair(node, texts, records)
        return
    if node['type_guid'] not in (METHOD, ACTION):
        require_pou(node, texts[node['guid']].get('declaration', ''))
        owner = node
    else:
        if node['type_guid'] == ACTION:
            require_action(node, texts[node['guid']])
        else:
            require_method(node, texts[node['guid']].get('declaration', ''))
        owner = records.get(node['parent_guid'])
        if owner is None or require_pou(owner, texts.get(owner['guid'], {}).get('declaration', '')) != 'FUNCTION_BLOCK':
            raise ValueError(english_message('ST member requires an ordinary FB owner: ',
                "Дочерний объект ST должен принадлежать обычному функциональному блоку: ") + node['guid'])
    if records.get(owner['parent_guid'], {}).get('type_guid') not in (APPLICATION, FOLDER):
        raise ValueError(english_message('ST POU must belong to Application or ordinary folder: ',
            "Объект ST POU должен находиться в приложении или обычной папке: ") + node['guid'])


def require_native_target(entry, node, entries, records):
    from .native_guard import _one
    if node['type_guid'] == ACCESSOR:
        return require_native_accessor(entry, node, entries, records)
    if node['type_guid'] not in (METHOD, ACTION):
        return require_native_pou(entry, node)
    is_action = node['type_guid'] == ACTION
    if not is_action:
        require_method(node, _one(entry, DECLARATION, english_message('method declaration', 'объявление метода')).text or '')
    owner = records.get(node['parent_guid'])
    if owner is None:
        raise ValueError(english_message('Missing member owner: ',
            "Отсутствует владелец дочернего объекта: ") + node['guid'])
    owner_entry = entries[owner['guid']]
    require_native_pou(owner_entry, owner)
    if require_pou(owner, _one(owner_entry, DECLARATION, english_message('owner declaration', 'объявление владельца')).text or '') != 'FUNCTION_BLOCK':
        raise ValueError(english_message('Member owner is not FB: ',
            "Владелец дочернего объекта должен быть функциональным блоком: ") + node['guid'])
    for path, name in (("Single[@Name='ParentSVNodeGuid']", 'ParentSVNodeGuid'),
                       ("Single[@Name='MetaObject']/Single[@Name='ParentGuid']", 'ParentGuid')):
        field = _one(entry, path, name)
        if field.attrib != {'Name': name, 'Type': 'System.Guid'} or len(field) or field.text != owner['guid']:
            raise ValueError(english_message('Inconsistent native member owner: ',
                "Данные о владельце дочернего объекта в штатном XML расходятся: ") + node['guid'])
    obj = _one(entry, "Single[@Name='Object']", english_message('method Object', 'Object метода'))
    expected_fields = [('Single', 'Implementation'), ('Single', 'UniqueIdGenerator' if is_action else 'Interface')]
    if [(c.tag, c.get('Name')) for c in obj] != expected_fields:
        raise ValueError(english_message('Unsupported member Object fields: ',
            "Неподдерживаемые поля Object у дочернего объекта: ") + node['guid'])
    if is_action:
        generator = _one(entry, OBJECT + "Single[@Name='UniqueIdGenerator']", english_message('action generator', 'генератор идентификаторов действия'))
        if (generator.attrib != {'Name': 'UniqueIdGenerator', 'Type': 'string'}
                or len(generator) or not re.match(r'\A[0-9]+\Z', generator.text or '')):
            raise ValueError(english_message('Unsupported action generator: ',
                "Неподдерживаемый генератор идентификаторов действия: ") + node['guid'])
    require_native_documents(entry, node, node['type_guid'])


def require_pou(node, declaration):
    # Leading comments/pragmas are intentionally outside this initial profile.
    pattern = r'\A(PROGRAM|FUNCTION_BLOCK)[ \t]+' + re.escape(node['name']) + r'[ \t]*(?:\n|\Z)'
    text = text_bytes(declaration).decode('utf-8')
    match = re.match(pattern, text, re.IGNORECASE)
    if not match:
        pattern = r'\A(FUNCTION)[ \t]+' + re.escape(node['name']) + r'[ \t]*:[ \t]*(?:DINT|BOOL)[ \t]*(?:\n|\Z)'
        match = re.match(pattern, text, re.IGNORECASE)
    if node['type_guid'] != POU or not match:
        raise ValueError(english_message('ST edit requires an ordinary PROGRAM, FUNCTION_BLOCK or DINT/BOOL FUNCTION declaration: ',
            "Для правки ST требуется обычное объявление PROGRAM, FUNCTION_BLOCK или FUNCTION с типом результата DINT либо BOOL: ") + node['guid'])
    if match.group(1).upper() in ('FUNCTION_BLOCK', 'FUNCTION'):
        # IEC whitespace can continue a header on another line. Keep this
        # profile closed: after its header only a variable section or EOF.
        # Comments/pragmas before the first section are outside this profile.
        remainder = text[match.end():]
        if not re.match(r'\A\s*(?:VAR(?:_INPUT|_OUTPUT|_IN_OUT|_TEMP|_STAT|_EXTERNAL)?\b|\Z)', remainder, re.IGNORECASE):
            raise ValueError(english_message('Unsupported POU header continuation or declaration prefix: ',
                "Неподдерживаемое продолжение заголовка или начало объявления POU: ") + node['guid'])
    return match.group(1).upper()


def require_native_pou(entry, node):
    from .native_guard import _one
    # Program, FB and Function share the serialized POU GUID. The Interface header
    # is the measured discriminator; the GUID alone proves neither kind.
    require_pou(node, _one(entry, DECLARATION, english_message('POU declaration', 'объявление POU')).text or '')
    require_native_documents(entry, node, POU)
    for name, kind, value in (
            ('SpecialFunc', '{0db3d7bb-cde0-4416-9a7b-ce49a0124323}', 'None'),
            ('POULevel', '{8e575c5b-1d37-49c6-941b-5c0ec7874787}', 'Standard')):
        field = _one(entry, OBJECT + "Single[@Name='" + name + "']", name)
        if field.attrib != {'Name': name, 'Type': kind} or len(field) or field.text != value:
            raise ValueError(english_message('Unsupported special POU profile: ',
                "Неподдерживаемый специальный профиль POU: ") + node['guid'])


def require_native_documents(entry, node, object_type):
    from .native_guard import _one
    parts = TEXT_PARTS[object_type]
    for path, name, kind in (
            ("Single[@Name='Object']", 'Object', '{' + object_type + '}'),
            (OBJECT + "Single[@Name='Interface']", 'Interface', '{a9ed5b7e-75c5-4651-af16-d2c27e98cb94}'),
            (OBJECT + "Single[@Name='Interface']/Single[@Name='TextDocument']", 'TextDocument', '{f3878285-8e4f-490b-bb1b-9acbb7eb04db}'),
            (OBJECT + "Single[@Name='Implementation']/Single[@Name='TextDocument']", 'TextDocument', '{f3878285-8e4f-490b-bb1b-9acbb7eb04db}')):
        if 'declaration' not in parts and "[@Name='Interface']" in path:
            continue
        if 'implementation' not in parts and "[@Name='Implementation']" in path:
            continue
        if _one(entry, path, name).attrib != {'Name': name, 'Type': kind, 'Method': 'IArchivable'}:
            raise ValueError(english_message('Unsupported native POU/editor wrapper: ',
                "Неподдерживаемая структура POU или редактора в штатном XML: ") + node['guid'])
    if 'declaration' in parts:
        declaration = _one(entry, DECLARATION, english_message('POU declaration', 'объявление POU'))
        if declaration.attrib != {'Name': 'TextBlobForSerialisation', 'Type': 'string'} or len(declaration):
            raise ValueError(english_message('Unsupported declaration document: ',
                "Неподдерживаемый документ объявления: ") + node['guid'])
    if 'implementation' not in parts:
        return
    implementation = _one(entry, OBJECT + "Single[@Name='Implementation']", english_message('ST implementation', 'реализация ST'))
    if implementation.attrib != {'Name': 'Implementation', 'Type': '{3b83b776-fb25-43b8-99f2-3c507c9143fc}', 'Method': 'IArchivable'}:
        raise ValueError(english_message('Implementation is not the measured ST editor: ',
            "Формат редактора реализации отличается от проверенного редактора ST: ") + node['guid'])
    blob = _one(entry, IMPLEMENTATION, english_message('ST text', 'текст ST'))
    if blob.attrib != {'Name': 'TextBlobForSerialisation', 'Type': 'string'} or len(blob):
        raise ValueError(english_message('Unsupported ST text document: ',
            "Неподдерживаемый текстовый документ ST: ") + node['guid'])
