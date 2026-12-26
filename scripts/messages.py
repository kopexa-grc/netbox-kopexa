"""Collects the plugin's texts and builds the translations. Needs only Python.

python scripts/messages.py          write new texts to the .po files, build the .mo files
python scripts/messages.py --check  fail if a text has no translation
"""

import ast
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent / "netbox_kopexa"
HEADER = "Content-Type: text/plain; charset=UTF-8\\nPlural-Forms: nplurals=2; plural=(n != 1);\\n"


def texts() -> list[str]:
    found = set()
    for file in ROOT.glob("templates/**/*.html"):
        html = file.read_text()
        found.update(re.findall(r'{% trans "(.*?)" %}', html))
        for body in re.findall(r"{% blocktrans.*?%}(.*?){% endblocktrans %}", html, re.S):
            found.add(re.sub(r"{{ (\w+) }}", r"%(\1)s", body))
    for file in ROOT.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_":
                found.add(ast.literal_eval(node.args[0]))
    return sorted(found)


def read(po: Path) -> dict[str, str]:
    pairs = re.findall(r'^msgid (".*")\nmsgstr (".*")$', po.read_text(), re.M) if po.exists() else []
    return {ast.literal_eval(a): ast.literal_eval(b) for a, b in pairs}


def quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def compile_mo(entries: dict[str, str]) -> bytes:
    rows = sorted((a.encode(), b.encode()) for a, b in entries.items() if b)
    ids = b"".join(a + b"\0" for a, _ in rows)
    strings = b"".join(b + b"\0" for _, b in rows)
    start = 28 + 16 * len(rows)
    table_ids, table_strings, at_id, at_string = [], [], start, start + len(ids)
    for a, b in rows:
        table_ids += [len(a), at_id]
        table_strings += [len(b), at_string]
        at_id += len(a) + 1
        at_string += len(b) + 1
    head = [0x950412DE, 0, len(rows), 28, 28 + 8 * len(rows), 0, start]
    numbers = head + table_ids + table_strings
    return struct.pack(f"<{len(numbers)}I", *numbers) + ids + strings


def main() -> int:
    wanted, missing = texts(), 0
    for po in ROOT.glob("locale/*/LC_MESSAGES/django.po"):
        known = read(po)
        entries = {text: known.get(text, "") for text in wanted}
        lacking = [text for text, translation in entries.items() if not translation]
        missing += len(lacking)
        for text in lacking:
            print(f"{po.parent.parent.name}: {text}")
        if "--check" in sys.argv:
            continue
        header = f'msgid ""\nmsgstr {quote(HEADER.replace(chr(92) + "n", chr(10)))}\n'
        body = "\n".join(f"msgid {quote(a)}\nmsgstr {quote(b)}\n" for a, b in entries.items())
        po.write_text(f"{header}\n{body}")
        po.with_suffix(".mo").write_bytes(compile_mo({"": HEADER.replace("\\n", "\n"), **entries}))
    return 1 if missing else 0


sys.exit(main())
