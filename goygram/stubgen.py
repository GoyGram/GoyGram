# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import argparse
import ast
import json
import keyword
import re
import sys
import textwrap
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from goygram.api.types import camel, is_hidden_bot_method, mtname
from goygram.protocol.tl_schema import parse_api_tl_text
from goygram.schema_manager import (
    CACHE_MTPROTO_PATH,
    CACHE_SCHEMA_PATH,
    CACHE_SECRET_PATH,
    MTPROTO_SCHEMA_URL,
    SCHEMA_URL,
    SECRET_SCHEMA_URL,
)

if TYPE_CHECKING:
    from goygram._stub_docs import MethodDocs

BOT_API_JSON = "https://raw.githubusercontent.com/PaulSonOfLars/telegram-bot-api-spec/main/api.json"
JsonMap = dict[str, Any]
FieldSpec = dict[str, Any]
NamedFields = tuple[str, list[FieldSpec], str]
BotMethod = tuple[str, list[FieldSpec], str, str, str]
ModuleMethod = tuple[ast.FunctionDef | ast.AsyncFunctionDef, list[str]]

_BOT_SECTION_STARTS = {
    "getUpdates": "Getting updates",
    "getMe": "Available methods",
    "editMessageText": "Updating messages",
    "sendSticker": "Stickers",
    "sendRichMessage": "Rich messages",
    "answerInlineQuery": "Inline mode",
    "sendInvoice": "Payments",
    "setPassportDataErrors": "Telegram Passport",
    "sendGame": "Games",
}

PRIM = {
    "#": "int",
    "int": "int",
    "Int": "int",
    "long": "int",
    "Long": "int",
    "double": "float",
    "Double": "float",
    "string": "str",
    "String": "str",
    "bytes": "bytes | str",
    "Bytes": "bytes | str",
    "true": "bool",
    "True": "bool",
    "Bool": "bool",
    "boolTrue": "bool",
    "boolFalse": "bool",
    "int128": "bytes | str",
    "int256": "bytes | str",
}


def _fetch(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "goygram-stubgen"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _ident(name: str) -> str:
    out = re.sub(r"[^0-9A-Za-z_]", "_", name)
    if not out or out[0].isdigit() or keyword.iskeyword(out):
        out = "_" + out
    return out


def _py_type(raw: str, known: set[str]) -> str:
    if raw in PRIM:
        return PRIM[raw]
    ident = _ident(raw)
    if ident in known:
        return ident
    return "Any"


def _field_ann(field: FieldSpec, known: set[str]) -> str:
    if field.get("is_vector"):
        inner = field.get("vector_inner") or "int"
        if field.get("vector_inner_is_vector"):
            return f"list[list[{_py_type(inner, known)}]]"
        return f"list[{_py_type(inner, known)}]"
    raw = str(field.get("type") or "Any")
    if raw in PRIM:
        return PRIM[raw]
    if raw in {"int", "str", "bool", "float", "Any"} or "|" in raw or raw.startswith("list["):
        return raw
    return _py_type(raw, known)


def _plain_text(value: object) -> str:
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        return "\n\n".join(" ".join(text.split()) for text in cast(list[object], value) if isinstance(text, str))
    return ""


def _docstring(summary: str, descriptions: dict[str, str], indent: str, heading: str) -> list[str]:
    entries: list[str] = []
    width = 82 - len(indent)
    for paragraph in summary.split("\n\n"):
        if paragraph:
            entries.extend(textwrap.wrap(paragraph, width))
            entries.append("")
    if descriptions:
        entries.append(heading + ":")
        for name, description in descriptions.items():
            entries.extend(
                textwrap.wrap(f"{name}: {description}", width, initial_indent="    ", subsequent_indent="        ")
            )
    while entries and not entries[-1]:
        entries.pop()
    if not entries:
        return []
    escaped = [
        "".join(
            {"\\": "\\\\", '"': '\\"'}.get(char, char) if char.isprintable() else ascii(char)[1:-1] for char in entry
        )
        for entry in entries
    ]
    if len(escaped) == 1 and len(indent + escaped[0]) + 6 <= 120:
        return [indent + '"""' + escaped[0] + '"""']
    return [indent + '"""' + escaped[0], *(indent + entry if entry else "" for entry in escaped[1:]), indent + '"""']


def _description_fields(fields: list[FieldSpec]) -> dict[str, str]:
    return {str(field["name"]): text for field in fields if (text := _plain_text(field.get("description")))}


def _annotation_lines(annotation: str, indent: str) -> list[str]:
    words = annotation.split()
    lines: list[str] = []
    line = indent
    for word in words:
        if line != indent and len(line) + 1 + len(word) > 120:
            lines.append(line)
            line = indent
        line += (" " if line != indent else "") + word
    return [*lines, line]


def _emit_typed(
    name: str,
    fields: list[FieldSpec],
    known: set[str],
    tag: str | None,
    summary: str = "",
    descriptions: dict[str, str] | None = None,
) -> str:
    ident = _ident(name)
    rows = [("_", f"Literal[{tag!r}]")] if tag is not None else []
    rows.extend(
        (fname, _field_ann(field, known))
        for field in fields
        if (fname := str(field.get("name") or "")) and fname != "_"
    )
    if any(not key.isidentifier() or keyword.iskeyword(key) for key, _ in rows):
        return "\n".join(
            [
                f"{ident} = TypedDict(",
                f"    {ident!r},",
                "    {",
                *(f"        {key!r}: {ann!r}," for key, ann in rows),
                "    },",
                "    total=False,",
                ")",
                "",
            ]
        )
    lines = [f"class {ident}(TypedDict, total=False):"]
    lines.extend(_docstring(summary, descriptions or _description_fields(fields), "    ", "Fields"))
    for key, ann in rows:
        line = f"    {key}: {ann}"
        lines.extend(
            [line]
            if len(line) <= 120
            else [
                f"    {key}: (",
                *_annotation_lines(ann, "        "),
                "    )",
            ]
        )
    if len(lines) == 1:
        lines.append("    pass")
    return "\n".join(lines) + "\n"


def _read_source(path: Path | None, cache: Path, url: str) -> str:
    if path is not None:
        return path.read_text(encoding="utf-8")
    return cache.read_text(encoding="utf-8") if cache.exists() else _fetch(url)


def _load_tl(api_tl: Path | None, mtproto_tl: Path | None) -> tuple[JsonMap, dict[str, str]]:
    api = _read_source(api_tl, CACHE_SCHEMA_PATH, SCHEMA_URL)
    mtp = _read_source(mtproto_tl, CACHE_MTPROTO_PATH, MTPROTO_SCHEMA_URL)
    merged = mtp + "\n---types---\n" + api
    results: dict[str, str] = {}
    for line in merged.splitlines():
        declaration = re.match(r"^\s*([A-Za-z0-9_.]+)#[0-9a-fA-F]+\s.*?=\s*([^;]+);", line)
        if declaration:
            results[declaration[1]] = declaration[2].strip()
    return parse_api_tl_text(merged), results


def _load_secret(secret_tl: Path | None) -> dict[str, FieldSpec]:
    text = _read_source(secret_tl, CACHE_SECRET_PATH, SECRET_SCHEMA_URL)
    constructors: dict[str, FieldSpec] = parse_api_tl_text(text).get("constructors") or {}
    return {name: spec for name, spec in constructors.items() if name != "true"}


def _mt_response(raw: str, variants: dict[str, list[str]]) -> str:
    if raw in {"auth.Authorization", "auth.SentCode", "auth.LoginToken", "account.Password"}:
        return "dict[str, Any]"
    vector = re.fullmatch(r"(?:Vector|vector)<(.+)>", raw)
    key = vector[1].lstrip("%") if vector else raw
    constructors = variants.get(key) or []
    payload = " | ".join(dict.fromkeys(f"_types.{_ident(name)}" for name in constructors))
    if vector:
        payload = f"list[{payload or 'Any'}]"
    return f"_MTReply[{payload}]" if payload else "dict[str, Any]"


def _bot_ann(types: list[Any], known: set[str]) -> str:
    parts: list[str] = []
    for t in types:
        t = str(t).strip()
        if t.startswith("Array of "):
            parts.append(f"list[{_bot_ann([t[9:]], known)}]")
            continue
        mapped = {"Integer": "int", "String": "str", "Boolean": "bool", "Float": "float", "True": "bool"}.get(t)
        if mapped:
            parts.append(mapped)
            continue
        ident = _ident(t)
        parts.append(ident if ident in known else "Any")
    out: list[str] = []
    for p in parts:
        if p not in out:
            out.append(p)
    return out[0] if len(out) == 1 else " | ".join(out) if out else "Any"


def _bot_fields(spec: JsonMap, known: set[str]) -> list[FieldSpec]:
    fields: list[FieldSpec] = []
    source: list[object] = spec.get("fields") or []
    for p in source:
        if not isinstance(p, dict):
            continue
        p = cast(JsonMap, p)
        pname = p.get("name")
        if not pname:
            continue
        fields.append(
            {
                "name": pname,
                "type": _bot_ann(p.get("types") or [], known),
                "description": p.get("description"),
            }
        )
    return fields


def _bot_response(raw: list[Any], known: set[str], variants: dict[str, list[Any]]) -> str:
    def one(name: str, active: frozenset[str] = frozenset()) -> str:
        if name.startswith("Array of "):
            return f"list[{one(name[9:], active)}]"
        if name == "True":
            return "Literal[True]"
        if name in variants and name not in active:
            return " | ".join(one(str(variant), active | {name}) for variant in variants[name])
        annotation = _bot_ann([name], known)
        return f"_types.{annotation}" if annotation in known else annotation

    return " | ".join(dict.fromkeys(one(str(name).strip()) for name in raw)) or "Any"


def _bot_spec(path: Path | None) -> tuple[list[NamedFields], list[BotMethod]]:
    raw = cast(JsonMap, json.loads(path.read_text(encoding="utf-8") if path is not None else _fetch(BOT_API_JSON)))
    type_specs: dict[str, object] = raw.get("types") or {}
    method_specs: dict[str, object] = raw.get("methods") or {}
    types = {name: cast(JsonMap, spec) for name, spec in type_specs.items() if isinstance(spec, dict)}
    methods = {name: cast(JsonMap, spec) for name, spec in method_specs.items() if isinstance(spec, dict)}
    known = {_ident(n) for n in types}
    variants = {name: spec["subtypes"] for name, spec in types.items() if spec.get("subtypes")}
    t_out = [(name, _bot_fields(spec, known), _plain_text(spec.get("description"))) for name, spec in types.items()]
    m_out: list[BotMethod] = []
    category = "Available methods"
    for name, spec in methods.items():
        if is_hidden_bot_method(name):
            continue
        category = _BOT_SECTION_STARTS.get(name, category)
        m_out.append(
            (
                name,
                _bot_fields(spec, known),
                _bot_response(spec.get("returns") or [], known, variants),
                _plain_text(spec.get("description")),
                _plain_text(spec.get("category")) or category,
            )
        )
    return t_out, m_out


def _snake(name: str) -> str:
    out: list[str] = []
    for i, c in enumerate(name):
        if c.isupper() and i:
            out.append("_")
        out.append(c.lower())
    return "".join(out)


def _aliases(raw: str) -> list[str]:
    us = raw.replace(".", "_")
    if "." in raw:
        ns, rest = raw.split(".", 1)
        snake = ns + "_" + _snake(rest)
    else:
        snake = _snake(raw)
    names = [us, snake, "mt_" + us, "mt_" + snake]
    out: list[str] = []
    for n in names:
        ident = _ident(n)
        if ident not in out:
            out.append(ident)
    return out


def _bound_methods(path: Path, module: ast.Module) -> dict[tuple[str, str], ModuleMethod]:
    bound: dict[tuple[str, str], ModuleMethod] = {}
    for item in module.body:
        if not isinstance(item, ast.ImportFrom) or item.module not in {"_client_parts", "goygram._client_parts"}:
            continue
        for alias in item.names:
            member_path = path.parent / "_client_parts" / f"{alias.name}.py"
            member_source = member_path.read_text(encoding="utf-8")
            rows = member_source.splitlines()
            for member in ast.parse(member_source).body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    bound[(alias.asname or alias.name, member.name)] = (member, rows)
    return bound


def _public_signature(method: ModuleMethod, name: str, *, bound: bool) -> list[str]:
    node, rows = method
    body = node.body[0]
    header = rows[node.lineno - 1 : body.lineno - 1]
    tail = rows[body.lineno - 1].encode()[: body.col_offset].decode().rstrip()
    if tail:
        header.append(tail)
    if bound:
        first = node.args.posonlyargs or node.args.args
        if first and first[0].arg == "self" and first[0].annotation is not None:
            argument = first[0]
            line = argument.lineno - node.lineno
            last = (argument.end_lineno or argument.lineno) - node.lineno
            end_col = argument.end_col_offset or argument.col_offset + len(argument.arg)
            header[line : last + 1] = [header[line][: argument.col_offset] + argument.arg + header[last][end_col:]]
        header[0] = header[0].replace(f"def {node.name}(", f"def {name}(", 1)
        header = ["    " + row for row in header]
    header[-1] = header[-1].rstrip()
    if header[-1].endswith(":"):
        result = " -> Any" if node.returns is None else ""
        header[-1] = header[-1][:-1] + result + ":"
        if doc := ast.get_docstring(node):
            header.extend(_docstring(doc, {}, "        ", ""))
            header.append("        ...")
        else:
            header[-1] += " ..."
    if any(isinstance(value, ast.Name) and value.id == "property" for value in node.decorator_list):
        header.insert(0, "    @property")
    return header


def _core_pyi(client_py: Path) -> tuple[list[str], set[str]]:
    lines: list[str] = []
    seen: set[str] = set()
    classes: list[tuple[ast.ClassDef, list[str], dict[tuple[str, str], ModuleMethod]]] = []
    for path, names in (
        (client_py, {"AppCore", "GoyGram"}),
        (client_py.with_name("_client_core.py"), {"AppCore"}),
        (client_py.with_name("_client_media.py"), {"ClientMedia"}),
    ):
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        module = ast.parse(source)
        rows = source.splitlines()
        bound = _bound_methods(path, module)
        for node in module.body:
            if isinstance(node, ast.ClassDef) and node.name in names:
                classes.append((node, rows, bound))
    classes.sort(key=lambda entry: entry[0].name != "GoyGram")
    for node, rows, bound in classes:
        for item in node.body:
            match item:
                case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                    method = (item, rows)
                    is_bound = False
                case ast.Assign(
                    targets=[ast.Name(id=name)], value=ast.Attribute(value=ast.Name(id=module_name), attr=member_name)
                ):
                    resolved = bound.get((module_name, member_name))
                    if resolved is None:
                        continue
                    method = resolved
                    is_bound = True
                case _:
                    continue
            if name in {"mt_req", "bot_req"}:
                continue
            if (name.startswith("_") and name != "__init__") or name in seen or name == "typed_peer":
                continue
            seen.add(name)
            lines.extend(_public_signature(method, name, bound=is_bound))
    return lines, seen


def _render_types(
    ctors: dict[str, FieldSpec],
    methods: dict[str, FieldSpec],
    bot_types: list[NamedFields],
    bot_methods: list[BotMethod],
    mt_docs: dict[str, MethodDocs],
    constructor_docs: dict[str, MethodDocs],
    secret_ctors: dict[str, FieldSpec] | None = None,
) -> str:
    secret_ctors = secret_ctors or {}
    known = {_ident(n) for n in (*ctors, *methods)}
    known.update(_ident(f"secret_{n}") for n in secret_ctors)
    chunks = [
        "# generated by python -m goygram.stubgen - not part of the runtime",
        "from __future__ import annotations",
        "from typing import Any, Literal, TypedDict",
        "",
    ]
    emitted: dict[str, str] = {}
    for name, spec in sorted(ctors.items()):
        ident = _ident(name)
        docs = constructor_docs.get(name)
        chunks.append(
            _emit_typed(
                name, spec.get("fields") or [], known, name, docs.summary if docs else "", docs.fields if docs else None
            )
        )
        chunks.append("")
        emitted[ident] = ident
    for name, spec in sorted(methods.items()):
        ident = _ident(name)
        docs = mt_docs.get(name)
        chunks.append(
            _emit_typed(
                name, spec.get("fields") or [], known, None, docs.summary if docs else "", docs.fields if docs else None
            )
        )
        chunks.append("")
        emitted[ident] = ident
        for alias in _aliases(name):
            if alias != ident and alias not in emitted:
                chunks.append(f"{alias} = {ident}")
                emitted[alias] = ident
        chunks.append("")
    for name, spec in sorted(secret_ctors.items()):
        ident = _ident(f"secret_{name}")
        chunks.extend(
            (
                _emit_typed(
                    f"secret_{name}",
                    spec.get("fields") or [],
                    known,
                    name,
                    f"End-to-end secret chat constructor {name}.",
                ),
                "",
            )
        )
        emitted[ident] = ident
    known.update(_ident(name) for name, *_ in [*bot_types, *bot_methods])
    for name, fields, summary in bot_types:
        ident = _ident(name)
        chunks.extend((_emit_typed(name, fields, known, None, summary), ""))
        emitted[ident] = ident
    for name, fields, _, summary, _ in bot_methods:
        ident = _ident(name)
        chunks.extend((_emit_typed(name, fields, known, None, summary), ""))
        emitted[ident] = ident
        for alias in _bot_names(name):
            if alias != ident and alias not in emitted:
                chunks.append(f"{alias} = {ident}")
                emitted[alias] = ident
        chunks.append("")
    return "\n".join(chunks)


def _mt_names(name: str) -> tuple[str, ...]:
    snake = _ident("mt_" + ".".join(_snake(part) for part in name.split(".")))
    original = _ident("mt_" + name)
    return tuple(alias for alias in dict.fromkeys((snake, original)) if mtname(alias) == name)


def _bot_names(name: str) -> tuple[str, ...]:
    return tuple(
        alias
        for alias in dict.fromkeys((_ident(_snake(name)), _ident(name)))
        if not alias.startswith("mt_") and not alias[:1].isupper() and camel(alias) == name
    )


def _rpc_method(
    alias: str,
    name: str,
    response: str,
    summary: str,
    fields: dict[str, str],
) -> list[str]:
    args = f"**kwargs: Unpack[_types.{_ident(name)}]"
    docs = _docstring(summary, fields, "        ", "Keyword arguments")
    header = f"    async def {alias}(self, {args}) -> {response}:"
    if len(header) + (0 if docs else 4) <= 120:
        return [header, *docs, "        ..."] if docs else [header + " ..."]
    lines = [f"    async def {alias}(", "        self,", f"        {args},", f"    ) -> {response}:"]
    if len(lines[-1]) > 120:
        lines[-1:] = ["    ) -> (", *_annotation_lines(response, "        "), "    ):"]
    return [*lines, *docs, "        ..."]


def _append_group(rpc: list[str], title: str, declarations: list[str]) -> None:
    if declarations:
        rpc.extend(("", f"    # {re.sub(r'[^ -~]', ' ', title)[:112]}", *declarations))


def _render_client(
    client_src: Path,
    ctors: dict[str, FieldSpec],
    methods: dict[str, FieldSpec],
    results: dict[str, str],
    bot_methods: list[BotMethod],
    mt_docs: dict[str, MethodDocs],
) -> str:
    core_types = (
        ["from ._client_core import AppCfg as AppCfg, AppCore as AppCore, BotCfg as BotCfg, MtCfg as MtCfg"]
        if client_src.with_name("_client_core.py").is_file()
        else []
    )
    rpc: list[str] = [
        "# generated by python -m goygram.stubgen - not part of the runtime",
        "from __future__ import annotations",
        "import asyncio",
        "import os",
        "from pathlib import Path",
        "from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Sequence, TypedDict, Unpack",
        "from . import telegram as _types",
        *core_types,
        "from .api.methods import BotAPI",
        "from .calls import Call, CallManager, GroupCall, RtmpStream",
        "from .secret import SecretManager",
        "from .core.disp import Middleware",
        "from .core.fsm import AsyncStorage, FSMEngine",
        "from .filters import FilterLike",
        "from .session import Session",
        "from .transports.botapi import BotNet",
        "from .transports.mtproto import MTNet",
        "from .types.obj import Obj",
        "",
        "Fn = Callable[[Obj], Awaitable[Any]]",
        "CbFn = Fn",
        "PollFn = Fn",
        "MemFn = Fn",
        "InlineFn = Fn",
        *([] if core_types else ["AppCfg = Any", "AppCore = Any"]),
        "_UsingCtx = Any",
        "_HandlerGroup = Any",
        "_DialogIter = Any",
        "_SearchIter = Any",
        "",
        "class _MTSuccess[T](TypedDict):",
        "    ok: Literal[True]",
        "    result: T",
        "",
        "class _MTError(TypedDict):",
        "    ok: Literal[False]",
        "    error: str",
        "    error_message: str",
        "    raw_result_hex: str",
        "",
        "type _MTReply[T] = _MTSuccess[T] | _MTError",
        "",
        "class GoyGram:",
        "    api: BotAPI | None",
        "    bot: BotNet | None",
        "    core: AppCore",
        "    fsm: FSMEngine",
        "    mt: MTNet | None",
        "    session: Session",
        "    def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]: ...",
    ]
    core, used_fn = _core_pyi(client_src)
    rpc.extend(core)
    for name, param in (("mt_req", "act"), ("bot_req", "meth")):
        used_fn.add(name)
        rpc.append(f"    async def {name}(self, {param}: str, **kw: Any) -> Any: ...")
    variants: dict[str, list[str]] = {}
    for name in sorted(ctors):
        if result := results.get(name):
            variants.setdefault(result, []).append(name)
    mt_groups: dict[str, list[str]] = {}
    for name in sorted(methods):
        namespace = name.partition(".")[0] if "." in name else "transport"
        group = mt_groups.setdefault(namespace, [])
        response = _mt_response(results.get(name, ""), variants)
        docs = mt_docs.get(name)
        for alias in _mt_names(name):
            if alias not in used_fn:
                used_fn.add(alias)
                group.extend(
                    _rpc_method(alias, name, response, docs.summary if docs else "", docs.fields if docs else {})
                )
    for namespace, methods_in_namespace in sorted(mt_groups.items()):
        _append_group(rpc, f"MTProto: {namespace}", methods_in_namespace)
    bot_groups: dict[str, list[str]] = {}
    for name, fields, response, summary, category in bot_methods:
        group = bot_groups.setdefault(category, [])
        for alias in _bot_names(name):
            if alias not in used_fn:
                used_fn.add(alias)
                group.extend(_rpc_method(alias, name, response, summary, _description_fields(fields)))
    for category, methods_in_category in bot_groups.items():
        _append_group(rpc, f"Bot API: {category}", methods_in_category)
    rpc.append("")
    return "\n".join(rpc)


def generate(
    out_dir: Path,
    *,
    api_tl: Path | None = None,
    mtproto_tl: Path | None = None,
    bot_api_json: Path | None = None,
    fetch_docs: bool = False,
    fetch_index: bool = False,
    docs_cache: Path | None = None,
    offline: bool = False,
    secret_tl: Path | None = None,
) -> Path:
    from goygram._stub_docs import load_tl_docs

    if offline:
        if bot_api_json is None:
            raise ValueError("--offline requires --bot-api-json")
        if not (api_tl or CACHE_SCHEMA_PATH).is_file() or not (mtproto_tl or CACHE_MTPROTO_PATH).is_file():
            raise ValueError("--offline requires local TL files or an existing TL cache")
        api_tl = api_tl or CACHE_SCHEMA_PATH
        mtproto_tl = mtproto_tl or CACHE_MTPROTO_PATH
    schema, results = _load_tl(api_tl, mtproto_tl)
    ctors: dict[str, FieldSpec] = schema.get("constructors") or {}
    methods: dict[str, FieldSpec] = schema.get("methods") or {}
    bot_types: list[NamedFields] = []
    bot_methods: list[BotMethod] = []
    try:
        bot_types, bot_methods = _bot_spec(bot_api_json)
    except Exception as exc:
        if bot_api_json is not None:
            raise
        print(f"bot api spec skipped: {exc}", file=sys.stderr)
    mt_docs, constructor_docs = load_tl_docs(
        tuple(methods),
        tuple(ctors),
        fetch=fetch_docs and not offline,
        fetch_index=fetch_index and not offline,
        cache_dir=docs_cache,
        expected_fields={
            name: tuple(
                str(field["name"])
                for field in cast(list[FieldSpec], spec.get("fields") or [])
                if field.get("name") and field["name"] not in {"flags", "flags2"}
            )
            for name, spec in methods.items()
        }
        if fetch_docs and not offline
        else None,
    )
    secret_ctors: dict[str, FieldSpec] = {}
    try:
        secret_ctors = _load_secret(secret_tl or (CACHE_SECRET_PATH if offline else None))
    except Exception as exc:
        if secret_tl is not None:
            raise
        print(f"secret schema skipped: {exc}", file=sys.stderr)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "telegram.py"
    path.write_text(
        _render_types(ctors, methods, bot_types, bot_methods, mt_docs, constructor_docs, secret_ctors),
        encoding="utf-8",
    )
    client_src = Path(__file__).resolve().parent / "client.py"
    (out_dir / "client.pyi").write_text(
        _render_client(client_src, ctors, methods, results, bot_methods, mt_docs), encoding="utf-8"
    )
    return path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m goygram.stubgen")
    p.add_argument("--out", default="", help="directory (default: installed goygram package)")
    p.add_argument("--api-tl", type=Path)
    p.add_argument("--mtproto-tl", type=Path)
    p.add_argument("--bot-api-json", type=Path)
    p.add_argument("--secret-tl", type=Path)
    p.add_argument("--fetch-docs", action="store_true", help="retrieve missing official MTProto method documentation")
    p.add_argument("--docs-cache", type=Path, help="directory for cached MTProto method documentation")
    p.add_argument("--offline", action="store_true", help="only use local schema inputs and cached documentation")
    args = p.parse_args(argv)
    if args.out:
        dest = Path(args.out)
    else:
        dest = Path(__file__).resolve().parent
    try:
        path = generate(
            dest,
            api_tl=args.api_tl,
            mtproto_tl=args.mtproto_tl,
            bot_api_json=args.bot_api_json,
            fetch_docs=args.fetch_docs,
            fetch_index=not args.offline,
            docs_cache=args.docs_cache,
            offline=args.offline,
            secret_tl=args.secret_tl,
        )
    except ValueError as exc:
        p.error(str(exc))
    for generated in (path, path.parent / "client.pyi"):
        compile(generated.read_text(encoding="utf-8"), str(generated), "exec")
    print(f"wrote {path}")
    print(f"wrote {path.parent / 'client.pyi'}")
    print("from goygram.telegram import message, messages_sendMessage, messages_send_message, sendMessage")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
