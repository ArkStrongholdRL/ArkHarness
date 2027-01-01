"""Build one game-wide PP-OCRv6 recognizer with uv run --group ocr -m tools.build_global_ocr."""

import ast
import hashlib
import json
import string

import numpy as np
import onnx
from onnx import numpy_helper

from harness.catalog import CATALOG, GAME_DATA, operator_names
from harness.paths import ASSETS, ROOT
from tools.fetch_ocr import UPSTREAM, STATIC_OCR, URL, download


def source(name):
    data = download(URL + name)
    if hashlib.sha256(data).hexdigest() != UPSTREAM[name]:
        raise ValueError(f"Unexpected PP-OCRv6 {name}")
    return data


def catalog_text(value, in_detail=False):
    """Keep names and enemy abilities, skip skill and module descriptions."""
    if isinstance(value, dict):
        for key, child in value.items():
            if in_detail and key in {"desc", "descRaw", "moduleDesc", "moduleDescRaw"}:
                continue
            yield key
            detail = key in {"skill", "skills", "module", "modules", "trait", "traitBase",
                             "traitOverride", "talents", "talentsBase", "talentChanges", "potBelow"}
            yield from catalog_text(child, in_detail or detail)
    elif isinstance(value, list):
        for child in value:
            yield from catalog_text(child, in_detail)
    elif isinstance(value, str):
        yield value


def game_characters():
    chars = set(string.ascii_letters + string.digits + string.punctuation)
    chars.update("ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ×÷±％＋－，。！？：、（）【】《》·…—“”‘’")
    sources = [CATALOG, ASSETS / "interface.json", *GAME_DATA.glob("*.json"),
               *(ASSETS / "data").glob("*.json"), *ASSETS.glob("resource*/pipeline/**/*.json")]
    for path in sources:
        # Decode escaped characters as well as literal Chinese in keys and values.
        for text in catalog_text(json.loads(path.read_bytes())):
            chars.update(text)
    for path in (ROOT / "harness").rglob("*.py"):
        tree = ast.parse(path.read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                chars.update(node.value)
    return {char for char in chars if not char.isspace()}


def build():
    keys = source("keys.txt").decode("utf-8").splitlines()
    chars = game_characters()
    print("Unavailable in source:", "".join(sorted(chars.difference(keys))))
    if missing := set("".join(operator_names())).difference(keys, {" "}):
        raise ValueError(f"Missing operator characters: {sorted(missing)}")
    # PP-OCR inserts the CTC blank first and appends the space after keys.txt.
    selected = [i for i, key in enumerate(keys, 1) if key in chars]
    indices = [0, *selected, len(keys) + 1]
    model = onnx.load_from_string(source("rec.onnx"))
    graph = model.graph
    matmul, add, identity, softmax = graph.node[-4:]
    if [n.op_type for n in (matmul, add, identity, softmax)] != ["MatMul", "Add", "Identity", "Softmax"]:
        raise ValueError("Unexpected recognition head")
    params = {p.name: p for p in graph.initializer}
    for param in (params[matmul.input[1]], params[add.input[1]]):
        if param.dims[-1] != len(keys) + 2:
            raise ValueError(f"Dictionary and {param.name} disagree")
        weights = np.take(numpy_helper.to_array(param), indices, axis=-1)
        param.CopyFrom(numpy_helper.from_array(weights, param.name))
    outputs = {n.output[0] for n in (matmul, add, identity, softmax)}
    for value in [*graph.value_info, *graph.output]:
        if value.name in outputs:
            value.type.tensor_type.shape.dim[-1].dim_value = len(indices)
    # MaaFramework uses the zero default. ONNX Runtime can override it per crop.
    mask = np.zeros(len(indices), dtype=np.float32)
    graph.input.append(onnx.helper.make_tensor_value_info("char_mask", onnx.TensorProto.FLOAT, mask.shape))
    graph.initializer.append(numpy_helper.from_array(mask, "char_mask"))
    masked = onnx.helper.make_node("Add", [softmax.input[0], "char_mask"], ["masked_logits"])
    softmax.input[0] = "masked_logits"
    graph.node.insert(len(graph.node) - 1, masked)
    onnx.checker.check_model(model, full_check=True)
    STATIC_OCR.mkdir(parents=True, exist_ok=True)
    onnx.save(model, STATIC_OCR / "rec.onnx")
    (STATIC_OCR / "keys.txt").write_bytes("".join(keys[i - 1] + "\n" for i in selected).encode())
    print(f"{len(selected)} characters, {len(indices)} output classes: {STATIC_OCR}")


if __name__ == "__main__":
    build()
