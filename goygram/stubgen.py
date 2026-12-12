# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import argparse
import json
import keyword
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, cast

from goygram.protocol.tl_schema import parse_api_tl_text
from goygram.schema_manager import CACHE_MTPROTO_PATH, CACHE_SCHEMA_PATH, MTPROTO_SCHEMA_URL, SCHEMA_URL

BOT_API_JSON = "https://raw.githubusercontent.com/PaulSonOfLars/telegram-bot-api-spec/main/api.json"
JsonMap = dict[str, Any]
FieldSpec = dict[str, Any]
NamedFields = tuple[str, list[FieldSpec]]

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


def _bot_spec(path: Path | None) -> tuple[list[NamedFields], list[tuple[str, list[FieldSpec], str]]]:
    raw = cast(JsonMap, json.loads(path.read_text(encoding="utf-8") if path is not None else _fetch(BOT_API_JSON)))
    type_specs: dict[str, object] = raw.get("types") or {}
    method_specs: dict[str, object] = raw.get("methods") or {}
    types = {name: cast(JsonMap, spec) for name, spec in type_specs.items() if isinstance(spec, dict)}
    methods = {name: cast(JsonMap, spec) for name, spec in method_specs.items() if isinstance(spec, dict)}
    known = {_ident(n) for n in types}
    variants = {name: spec["subtypes"] for name, spec in types.items()
                if spec.get("subtypes")}
    t_out = [(name, _bot_fields(spec, known)) for name, spec in types.items()]
    m_out = [(name, _bot_fields(spec, known), _bot_response(spec.get("returns") or [], known, variants))
             for name, spec in methods.items()]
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


def _core_pyi(client_py: Path) -> list[str]:
    import ast
    lines: list[str] = []
    seen: set[str] = set()
    classes: list[tuple[ast.ClassDef, list[str]]] = []
    for path, names in ((client_py, {"AppCore", "GoyGram"}), (client_py.with_name("_client_media.py"), {"ClientMedia"})):
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        rows = source.splitlines()
        for node in ast.parse(source).body:
            if isinstance(node, ast.ClassDef) and node.name in names:
                classes.append((node, rows))
    classes.sort(key=lambda entry: entry[0].name != "GoyGram")
    for node, rows in classes:
        for item in node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if item.name.startswith("_") and item.name != "__init__":
                continue
            if item.name in seen:
                continue
            seen.add(item.name)
            if any(isinstance(value, ast.Name) and value.id == "property" for value in item.decorator_list):
                lines.append("    @property")
            end = item.body[0].lineno - 1 if item.body else item.end_lineno or item.lineno
            header = rows[item.lineno - 1:end]
            if not header:
                continue
            header[-1] = header[-1].rstrip()
            if header[-1].endswith(":"):
                result = " -> Any" if item.returns is None else ""
                header[-1] = header[-1][:-1] + result + ": ..."
            lines.extend(header)
    return lines


def generate(out_dir: Path, *, api_tl: Path | None = None, mtproto_tl: Path | None = None,
             bot_api_json: Path | None = None) -> Path:
    schema, results = _load_tl(api_tl, mtproto_tl)
    ctors: dict[str, FieldSpec] = schema.get("constructors") or {}
    methods: dict[str, FieldSpec] = schema.get("methods") or {}
    known = {_ident(n) for n in list(ctors) + list(methods)}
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
    bot_methods: list[tuple[str, list[FieldSpec], str]] = []
    try:
        bot_types, bot_methods = _bot_spec(bot_api_json)
        for name, *_ in [*bot_types, *bot_methods]:
            known.add(_ident(name))
        for name, fields in bot_types:
            ident = _ident(name)
            chunks.append(_emit_typed(name, fields, known, None))
            chunks.append("")
            emitted[ident] = ident
        for name, fields, _ in bot_methods:
            ident = _ident(name)
            chunks.append(_emit_typed(name, fields, known, None))
            chunks.append("")
            emitted[ident] = ident
            for alias in _aliases(name):
                if alias != ident and alias not in emitted:
                    chunks.append(f"{alias} = {ident}")
                    emitted[alias] = ident
            chunks.append("")
    except Exception as exc:
        if bot_api_json is not None:
            raise
        print(f"bot api spec skipped: {exc}", file=sys.stderr)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "telegram.py"
    path.write_text("\n".join(chunks), encoding="utf-8")
    client_src = Path(__file__).resolve().parent / "client.py"
    rpc: list[str] = [
        "# generated by python -m goygram.stubgen - not part of the runtime",
        "from __future__ import annotations",
        "import asyncio",
        "from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Sequence, TypedDict, Unpack, overload",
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
        "AppCfg = Any",
        "AppCore = Any",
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
    used_fn: set[str] = set()
    if client_src.exists():
        core = [ln for ln in _core_pyi(client_src) if "def mt_req(" not in ln and "def bot_req(" not in ln]
        rpc.extend(core)
        for line in core:
            m = re.search(r"def (\w+)\(", line)
            if m:
                used_fn.add(m.group(1))
    variants: dict[str, list[str]] = {}
    for name in sorted(ctors):
        if result := results.get(name):
            variants.setdefault(result, []).append(name)
    mt_returns = {name: _mt_response(results.get(name, ""), variants) for name in methods}
    for name in sorted(methods):
        ident = _ident(name)
        response = mt_returns[name]
        for alias in (alias for alias in _aliases(name) if alias.startswith("mt_")):
            if alias in used_fn:
                continue
            used_fn.add(alias)
            rpc.append(f"    async def {alias}(self, **kwargs: Unpack[_types.{ident}]) -> {response}: ...")
    for name, _, response in bot_methods:
        ident = _ident(name)
        for alias in (alias for alias in _aliases(name) if not alias.startswith("mt_")):
            if alias in used_fn:
                continue
            used_fn.add(alias)
            rpc.append(f"    async def {alias}(self, **kwargs: Unpack[_types.{ident}]) -> {response}: ...")
    for name in sorted(methods):
        ident = _ident(name)
        response = mt_returns[name]
        lits = ", ".join(f'"{x}"' for x in dict.fromkeys([name, ident, *_aliases(name)]))
        rpc.append("    @overload")
        rpc.append(f"    async def mt_req(self, act: Literal[{lits}], /, **kwargs: Unpack[_types.{ident}]) -> {response}: ...")
    if methods:
        rpc.append("    @overload")
    rpc.append("    async def mt_req(self, act: str, **kwargs: Any) -> Any: ...")
    for name, _, response in bot_methods:
        ident = _ident(name)
        rpc.append("    @overload")
        rpc.append(f'    async def bot_req(self, meth: Literal["{name}"], /, **kwargs: Unpack[_types.{ident}]) -> {response}: ...')
    if bot_methods:
        rpc.append("    @overload")
    rpc.append("    async def bot_req(self, meth: str, **kwargs: Any) -> Any: ...")
    rpc.append("")
    (out_dir / "client.pyi").write_text("\n".join(rpc), encoding="utf-8")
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
