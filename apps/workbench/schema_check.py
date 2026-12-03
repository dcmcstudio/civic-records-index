"""A small, strict JSON Schema (Draft 2020-12) validator for the canonical research-record schema.

Only the keywords listed in SUPPORTED are understood. A schema that uses any other keyword is
refused (SchemaDefinitionError) instead of being silently under-enforced, so the canonical schema
file stays the single source of truth for structural rules. `format` is asserted for `date` and
`date-time`. References are local only (`#/$defs/<name>`). No network access, no dependencies.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

SUPPORTED = frozenset({
    '$schema', '$id', '$defs', '$ref', '$comment', 'title', 'description', 'type', 'properties', 'required',
    'additionalProperties', 'items', 'minItems', 'maxItems', 'uniqueItems', 'enum', 'const', 'pattern',
    'minLength', 'maxLength', 'minimum', 'maximum', 'format'})
DRAFT = 'https://json-schema.org/draft/2020-12/schema'
MAX_ERRORS = 50


class SchemaDefinitionError(ValueError):
    """The schema itself uses something this validator does not implement."""


def _pointer(path):
    return '/' + '/'.join(str(p).replace('~', '~0').replace('/', '~1') for p in path) if path else '/'


def _type_ok(value, name):
    if name == 'object':
        return isinstance(value, dict)
    if name == 'array':
        return isinstance(value, list)
    if name == 'string':
        return isinstance(value, str)
    if name == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if name == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == 'boolean':
        return isinstance(value, bool)
    if name == 'null':
        return value is None
    raise SchemaDefinitionError(f'unsupported type {name!r}')


def _format_ok(value, fmt):
    if not isinstance(value, str):
        return True
    try:
        if fmt == 'date':
            dt.date.fromisoformat(value)
        elif fmt == 'date-time':
            dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        else:
            raise SchemaDefinitionError(f'unsupported format {fmt!r}')
    except ValueError:
        return False
    return True


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


class Validator:
    def __init__(self, schema: dict):
        if schema.get('$schema') != DRAFT:
            raise SchemaDefinitionError('schema must declare JSON Schema Draft 2020-12')
        self.schema = schema
        self._patterns = {}
        self._check_definition(schema, ())

    @classmethod
    def from_file(cls, path):
        return cls(json.loads(Path(path).read_text(encoding='utf-8')))

    # ------------------------------------------------------------ schema self-check
    def _check_definition(self, node, where):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise SchemaDefinitionError(f'schema node at {_pointer(where)} is not an object')
        unknown = set(node) - SUPPORTED
        if unknown:
            raise SchemaDefinitionError(f'unsupported keyword(s) {sorted(unknown)} at {_pointer(where)}')
        if '$ref' in node:
            self._resolve(node['$ref'])
        if 'pattern' in node:
            self._compile(node['pattern'])
        for key in ('properties', '$defs'):
            for name, child in node.get(key, {}).items():
                self._check_definition(child, (*where, key, name))
        for key in ('items', 'additionalProperties'):
            if key in node:
                self._check_definition(node[key], (*where, key))
        types = node.get('type')
        for name in ([types] if isinstance(types, str) else types or []):
            _type_ok(None, name)

    def _resolve(self, ref):
        if not isinstance(ref, str) or not ref.startswith('#/$defs/'):
            raise SchemaDefinitionError(f'only local #/$defs references are supported: {ref!r}')
        name = ref[len('#/$defs/'):]
        try:
            return self.schema['$defs'][name]
        except KeyError:
            raise SchemaDefinitionError(f'unresolved reference {ref!r}') from None

    def _compile(self, pattern):
        if pattern not in self._patterns:
            self._patterns[pattern] = re.compile(pattern)
        return self._patterns[pattern]

    # ------------------------------------------------------------ validation
    def errors(self, instance):
        """All structural errors (up to MAX_ERRORS) as dicts {code, path, message}."""
        found = []
        self._validate(instance, self.schema, [], found)
        return found[:MAX_ERRORS]

    def _add(self, found, path, message):
        if len(found) < MAX_ERRORS:
            found.append({'code': 'schema_violation', 'path': _pointer(path), 'message': message})

    def _validate(self, value, node, path, found):
        if len(found) >= MAX_ERRORS or node is True:
            return
        if node is False:
            self._add(found, path, 'value not allowed here')
            return
        if '$ref' in node:
            self._validate(value, self._resolve(node['$ref']), path, found)
        if 'type' in node:
            types = [node['type']] if isinstance(node['type'], str) else node['type']
            if not any(_type_ok(value, t) for t in types):
                self._add(found, path, f'expected {" or ".join(types)}')
                return
        if 'const' in node and _canonical(value) != _canonical(node['const']):
            self._add(found, path, f'must equal {json.dumps(node["const"])}')
        if 'enum' in node and _canonical(value) not in {_canonical(e) for e in node['enum']}:
            allowed = ', '.join(json.dumps(e) for e in node['enum'][:20])
            self._add(found, path, f'must be one of {allowed}')
        if isinstance(value, str):
            if 'minLength' in node and len(value) < node['minLength']:
                self._add(found, path, f'must be at least {node["minLength"]} characters')
            if 'maxLength' in node and len(value) > node['maxLength']:
                self._add(found, path, f'must be at most {node["maxLength"]} characters')
            if 'pattern' in node and not self._compile(node['pattern']).search(value):
                self._add(found, path, 'has an invalid format')
            if 'format' in node and not _format_ok(value, node['format']):
                self._add(found, path, f'is not a valid {node["format"]}')
        if _type_ok(value, 'number'):
            if 'minimum' in node and value < node['minimum']:
                self._add(found, path, f'must be at least {node["minimum"]}')
            if 'maximum' in node and value > node['maximum']:
                self._add(found, path, f'must be at most {node["maximum"]}')
        if isinstance(value, list):
            if 'minItems' in node and len(value) < node['minItems']:
                self._add(found, path, f'must have at least {node["minItems"]} item(s)')
            if 'maxItems' in node and len(value) > node['maxItems']:
                self._add(found, path, f'must have at most {node["maxItems"]} item(s)')
            if node.get('uniqueItems') and len({_canonical(v) for v in value}) != len(value):
                self._add(found, path, 'must not contain duplicates')
            if 'items' in node:
                for index, child in enumerate(value):
                    self._validate(child, node['items'], [*path, index], found)
        if isinstance(value, dict):
            for name in node.get('required', []):
                if name not in value:
                    self._add(found, [*path, name], 'is required')
            properties = node.get('properties', {})
            for name, child in value.items():
                if name in properties:
                    self._validate(child, properties[name], [*path, name], found)
                elif 'additionalProperties' in node:
                    extra = node['additionalProperties']
                    if extra is False:
                        self._add(found, [*path, name], 'is not an allowed property')
                    else:
                        self._validate(child, extra, [*path, name], found)
