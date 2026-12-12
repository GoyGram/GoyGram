from html import unescape
from pathlib import Path
import re
import sys

from goygram.api.types import is_hidden_bot_method


def plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def generate(html: str) -> str:
    methods: dict[str, dict[str, tuple[str, bool]]] = {}
    for part in re.split(r"<h4>", html)[1:]:
        heading, _, section = part.partition("</h4>")
        name = plain(heading)
        if re.fullmatch(r"[a-z][A-Za-z0-9]*", name) is None or is_hidden_bot_method(name):
            continue
        tables = re.findall(r"<table\b[^>]*>(.*?)</table>", section, re.S)
        parameters: dict[str, tuple[str, bool]] = {}
        if tables:
            rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", tables[0], re.S)
            headers = [plain(value) for value in re.findall(r"<th\b[^>]*>(.*?)</th>", rows[0], re.S)]
            if headers[:3] == ["Parameter", "Type", "Required"]:
                for row in rows[1:]:
                    field, kind, required, *_ = [plain(value) for value in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
                    parameters[field] = (kind, required == "Yes")
        if parameters or "Requires no parameters" in section or "No parameters" in section:
            methods[name.lower()] = parameters
    if len(methods) < 150 or not methods.get("sendmessage") or "getme" not in methods:
        raise ValueError("unexpected Telegram Bot API documentation layout")
    output = ["PARAMETERS: dict[str, dict[str, tuple[str, bool]]] = {"]
    for method, parameters in sorted(methods.items()):
        if not parameters:
            output.append(f"    {method!r}: {{}},")
            continue
        output.append(f"    {method!r}: {{")
        output.extend(f"        {name!r}: {spec!r}," for name, spec in parameters.items())
        output.append("    },")
    output.append("}")
    return "\n".join(output) + "\n"


if __name__ == "__main__":
    print(generate(Path(sys.argv[1]).read_text(encoding="utf-8")), end="")
