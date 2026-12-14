"""Static checks for resource/pipeline: valid JSON, unique node names, no dangling references."""

import json
import re
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1] / "resource/pipeline"
ATTRIBUTES = re.compile(r"^(\[[A-Za-z]+\])+")


def references(node):
    for key in ("next", "on_error"):
        for item in node.get(key) or []:
            yield item if isinstance(item, str) else item.get("name")
    for key in ("all_of", "any_of"):
        for item in node.get(key) or []:
            if isinstance(item, str):
                yield item
            elif isinstance(item, dict):
                yield from references(item)


def main() -> int:
    nodes, owner, errors = {}, {}, []
    for path in sorted(PIPELINE.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            errors.append(f"{path.name}: invalid JSON: {error}")
            continue
        for name, node in data.items():
            if name in nodes:
                errors.append(f"{name}: defined in both {owner[name]} and {path.name}")
            nodes[name], owner[name] = node, path.name
    for name, node in nodes.items():
        for ref in references(node):
            if not ref or ref.startswith("[Anchor]"):
                continue
            if ATTRIBUTES.sub("", ref) not in nodes:
                errors.append(f"{owner[name]}: {name} references missing node {ref}")
    for error in errors:
        print(error, file=sys.stderr)
    print(f"{len(nodes)} nodes, {len(errors)} problems")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
