# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import argparse
import ast
import json
import keyword
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, cast

from goygram.api.types import camel, mtname
from goygram.protocol.tl_schema import parse_api_tl_text
from goygram.schema_manager import CACHE_MTPROTO_PATH, CACHE_SCHEMA_PATH, MTPROTO_SCHEMA_URL, SCHEMA_URL

BOT_API_JSON = "https://raw.githubusercontent.com/PaulSonOfLars/telegram-bot-api-spec/main/api.json"
JsonMap = dict[str, Any]
FieldSpec = dict[str, Any]
NamedFields = tuple[str, list[FieldSpec]]
BotMethod = tuple[str, list[FieldSpec], str]
ModuleMethod = tuple[ast.FunctionDef | ast.AsyncFunctionDef, list[str]]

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
    if not out or out[0].isdigit():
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


def _emit_typed(name: str, fields: list[FieldSpec], known: set[str], tag: str | None) -> str:
    ident = _ident(name)
    rows: list[tuple[str, str]] = []
    if tag is not None:
        rows.append(("_", f'Literal["{tag}"]'))
    bad = False
    for f in fields:
        fname = str(f.get("name") or "")
        if not fname or fname == "_":
            continue
        if not fname.isidentifier() or keyword.iskeyword(fname):
            bad = True
            break
        rows.append((fname, _field_ann(f, known)))
    if bad:
        bits = [f'"_": "Literal[\'{tag}\']"'] if tag is not None else []
        for f in fields:
            fname = str(f.get("name") or "")
            if not fname or fname == "_":
                continue
            bits.append(f'"{fname}": "{_field_ann(f, known)}"')
        body = ", ".join(bits) if bits else '"id": "int"'
        return f'{ident} = TypedDict("{ident}", {{{body}}}, total=False)\n'
    lines = [f"class {ident}(TypedDict, total=False):"]
    if not rows:
        lines.append("    pass")
    else:
        for key, ann in rows:
            lines.append(f"    {key}: {ann}")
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
        fields.append({"name": pname, "type": _bot_ann(p.get("types") or [], known)})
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
    t_out = [(name, _bot_fields(spec, known)) for name, spec in types.items()]
    m_out = [
        (name, _bot_fields(spec, known), _bot_response(spec.get("returns") or [], known, variants))
        for name, spec in methods.items()
    ]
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
    tail = rows[body.lineno - 1][: body.col_offset].rstrip()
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
        header[-1] = header[-1][:-1] + result + ": ..."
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
) -> str:
    known = {_ident(n) for n in (*ctors, *methods)}
    chunks = [
        "# generated by python -m goygram.stubgen - not part of the runtime",
        "from __future__ import annotations",
        "from typing import Any, Literal, TypedDict",
        "",
    ]
    emitted: dict[str, str] = {}
    for name, spec in sorted(ctors.items()):
        ident = _ident(name)
        chunks.append(_emit_typed(name, spec.get("fields") or [], known, name))
        chunks.append("")
        emitted[ident] = ident
    for name, spec in sorted(methods.items()):
        ident = _ident(name)
        chunks.append(_emit_typed(name, spec.get("fields") or [], known, None))
        chunks.append("")
        emitted[ident] = ident
        for alias in _aliases(name):
            if alias != ident and alias not in emitted:
                chunks.append(f"{alias} = {ident}")
                emitted[alias] = ident
        chunks.append("")
    known.update(_ident(name) for name, *_ in [*bot_types, *bot_methods])
    for name, fields in bot_types:
        ident = _ident(name)
        chunks.extend((_emit_typed(name, fields, known, None), ""))
        emitted[ident] = ident
    for name, fields, _ in bot_methods:
        ident = _ident(name)
        chunks.extend((_emit_typed(name, fields, known, None), ""))
        emitted[ident] = ident
        for alias in _aliases(name):
            if alias != ident and alias not in emitted:
                chunks.append(f"{alias} = {ident}")
                emitted[alias] = ident
        chunks.append("")
    return "\n".join(chunks)


def _render_client(
    client_src: Path,
    ctors: dict[str, FieldSpec],
    methods: dict[str, FieldSpec],
    results: dict[str, str],
    bot_methods: list[BotMethod],
) -> str:
    core_types = (
        ["from ._client_core import AppCfg as AppCfg, AppCore as AppCore, BotCfg as BotCfg, MtCfg as MtCfg"]
        if client_src.with_name("_client_core.py").is_file()
        else ["AppCfg = Any", "AppCore = Any"]
    )
    rpc: list[str] = [
        "# generated by python -m goygram.stubgen - not part of the runtime",
        "from __future__ import annotations",
        "import asyncio",
        "from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Sequence, TypedDict, Unpack",
        "from . import telegram as _types",
        "from .api.methods import BotAPI",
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
        *core_types,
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
    for name, signature in (
        ("mt_req", "act: str, **kw: Any) -> dict[str, Any]"),
        ("bot_req", "meth: str, **kw: Any) -> Any"),
    ):
        if name not in used_fn:
            used_fn.add(name)
            rpc.append(f"    async def {name}(self, {signature}: ...")
    variants: dict[str, list[str]] = {}
    for name in sorted(ctors):
        if result := results.get(name):
            variants.setdefault(result, []).append(name)
    for name in sorted(methods):
        alias = _ident("mt_" + ".".join(_snake(part) for part in name.split(".")))
        if alias in used_fn or mtname(alias) != name:
            continue
        used_fn.add(alias)
        response = _mt_response(results.get(name, ""), variants)
        rpc.append(f"    async def {alias}(self, **kwargs: Unpack[_types.{_ident(name)}]) -> {response}: ...")
    for name, _, response in bot_methods:
        alias = _ident(_snake(name))
        if alias in used_fn or alias.startswith("mt_") or camel(alias) != name:
            continue
        used_fn.add(alias)
        rpc.append(f"    async def {alias}(self, **kwargs: Unpack[_types.{_ident(name)}]) -> {response}: ...")
    rpc.append("")
    return "\n".join(rpc)


def generate(
    out_dir: Path, *, api_tl: Path | None = None, mtproto_tl: Path | None = None, bot_api_json: Path | None = None
) -> Path:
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
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "telegram.py"
    path.write_text(_render_types(ctors, methods, bot_types, bot_methods), encoding="utf-8")
    client_src = Path(__file__).resolve().parent / "client.py"
    (out_dir / "client.pyi").write_text(
        _render_client(client_src, ctors, methods, results, bot_methods), encoding="utf-8"
    )
    return path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m goygram.stubgen")
    p.add_argument("--out", default="", help="directory (default: installed goygram package)")
    p.add_argument("--api-tl", type=Path)
    p.add_argument("--mtproto-tl", type=Path)
    p.add_argument("--bot-api-json", type=Path)
    args = p.parse_args(argv)
    if args.out:
        dest = Path(args.out)
    else:
        dest = Path(__file__).resolve().parent
    path = generate(dest, api_tl=args.api_tl, mtproto_tl=args.mtproto_tl, bot_api_json=args.bot_api_json)
    compile(path.read_text(encoding="utf-8"), str(path), "exec")
    print(f"wrote {path}")
    print(f"wrote {path.parent / 'client.pyi'}")
    print("from goygram.telegram import message, messages_sendMessage, messages_send_message, sendMessage")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
