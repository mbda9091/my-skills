# /// script
# requires-python = ">=3.9"
# dependencies = ["PyYAML>=6,<7"]
# ///
"""Optional Project / PEV document tooling. All mutations require --write."""

import argparse
import difflib
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

import yaml

SKILL = Path(__file__).resolve().parents[1]
STATES = [
    "draft",
    "pending",
    "in_progress",
    "verifying",
    "blocked",
    "paused",
    "completed",
    "cancelled",
    "deprecated",
]
ID = re.compile(r"(?:prj|pev)-[a-z0-9]+(?:-[a-z0-9]+)*")
START = "<!-- project-index:start -->"
END = "<!-- project-index:end -->"
HEADER = re.compile(r"\A\ufeff?---\r?\n(.*?)^---(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)


def require(ok, message):
    if not ok:
        raise ValueError(message)


class Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        require(len(result) == len(node.value), "重复 YAML 键")
        return result


def parse(text):
    match = HEADER.match(text)
    if not match:
        require(not re.match(r"\A\ufeff?---(?:\r?\n|\Z)", text), "未闭合的文档头")
        return None
    raw = match[1]
    data = yaml.load(raw, Loader=Loader)
    if not isinstance(data, dict):
        return None
    kind = data.get("kind")
    key = data.get("id")
    if kind not in ("project", "pev") and not str(key).startswith(("prj-", "pev-")):
        return None
    require(kind in ("project", "pev"), "kind 必须为 project 或 pev")
    prefix = "prj-" if kind == "project" else "pev-"
    require(
        isinstance(key, str) and ID.fullmatch(key) and key.startswith(prefix), f"id 错误: {key}"
    )
    require(data.get("status") in STATES, f"status 错误: {data.get('status')}")
    parent = data.get("parent")
    require("parent" in data, "缺 parent")
    if parent is None:
        require(
            re.search(r"^parent:[ \t]+null[ \t]*(?:#.*)?\r?$", raw, re.MULTILINE),
            "无父级请写 parent: null",
        )
    else:
        require(
            isinstance(parent, str) and ID.fullmatch(parent) and parent.startswith("prj-"),
            "parent 必须是 Project ID",
        )
    if kind == "project":
        subs = data.get("subs")
        require(
            isinstance(subs, list) and all(isinstance(s, str) and ID.fullmatch(s) for s in subs),
            "subs 必须为 ID 列表",
        )
        require(len(set(subs)) == len(subs), "subs 重复")
    else:
        require("subs" not in data, "PEV 禁止 subs")
    return data


def graph(files):
    nodes, paths, errors = {}, {}, []
    for path, text in files.items():
        try:
            doc = parse(text)
        except (ValueError, yaml.YAMLError) as exc:
            errors.append(f"{path}: {exc}")
            continue
        if not doc:
            continue
        key = doc["id"]
        if key in nodes:
            errors.append(f"{key} 重复: {paths[key]} 和 {path}")
            continue
        nodes[key], paths[key] = doc, path
    require(not errors, "\n".join(errors))
    checked = set()
    children = {k: set(doc.get("subs", [])) for k, doc in nodes.items()}
    warnings = []
    for key, doc in nodes.items():
        parent = doc["parent"]
        if parent and key not in children.get(parent, set()):
            errors.append(f"{paths[key]}: {key}.parent → {parent} 缺父或缺少反向 subs")
        for sub in doc.get("subs", []):
            if sub not in nodes or nodes[sub]["parent"] != key:
                errors.append(f"{paths[key]}: {key}.subs → {sub} 缺子或 parent 不匹配")
            elif doc["status"] == "completed" and nodes[sub]["status"] != "completed":
                warnings.append(f"核对范围: {key} 已完成，{sub} 为 {nodes[sub]['status']}")
        chain = {}
        current = key
        while current in nodes and current not in checked:
            if current in chain:
                errors.append("归属环: " + " → ".join(list(chain)[chain[current] :] + [current]))
                break
            chain[current] = len(chain)
            current = nodes[current]["parent"]
        checked.update(chain)
    require(not errors, "\n".join(errors))
    return nodes, paths, warnings


def set_field(text, field, value):
    # Preserve all other front matter and the original body byte for byte.
    match = HEADER.match(text)
    raw = match[1]
    for token in yaml.scan(raw):
        require(
            not isinstance(token, (yaml.AnchorToken, yaml.AliasToken)),
            "关联编辑不支持 YAML 锚点，请手工维护",
        )
    pairs = yaml.compose(raw, Loader=Loader).value
    node = next(v for k, v in pairs if k.value == field)
    start = match.start(1) + node.start_mark.index
    end = match.start(1) + node.end_mark.index
    fragment = text[start:end]
    require("#" not in fragment, f"{field} 内有注释，请手工维护")
    literal = "[" + ", ".join(value) + "]" if isinstance(value, list) else value or "null"
    if isinstance(node, yaml.SequenceNode) and not node.flow_style:
        literal += "\r\n" if "\r\n" in raw else "\n"
        # PyYAML supports unindented block sequences; switch to inline form.
        start = text.rindex(":", match.start(1), start) + 1
        require("#" not in text[start:end], "请手工保留 subs 注释")
        literal = " " + literal
    return text[:start] + literal + text[end:]


def attach(files, nodes, paths, key, parent):
    require(key in nodes, f"不存在: {key}")
    old = nodes[key]["parent"]
    if old == parent:
        return
    if parent is not None:
        require("subs" in nodes.get(parent, {}), f"未找到 Project: {parent}")
        path = paths[parent]
        files[path] = set_field(files[path], "subs", nodes[parent]["subs"] + [key])
    if old:
        path = paths[old]
        files[path] = set_field(files[path], "subs", [s for s in nodes[old]["subs"] if s != key])
    files[paths[key]] = set_field(files[paths[key]], "parent", parent)


def generate(args, files, nodes, paths):
    relative = Path(args.path)
    require(
        not relative.is_absolute() and ".." not in relative.parts and ".git" not in relative.parts,
        "路径越界",
    )
    require(
        relative.suffix == ".md" and (args.custom or relative.parts[0] == "plan"),
        "需使用 plan/ 下的 .md 路径或 --custom",
    )
    path = args.root[0] / relative
    require(not path.exists() and path not in files, f"不覆盖已有文件: {path}")
    require(
        args.title.strip()
        and "\n" not in args.title
        and "\r" not in args.title
        and "<!--" not in args.title,
        "标题应为单行文本",
    )
    project = args.kind == "project"
    if not args.custom:
        require(str(relative).lower() != "plan/readme.md", "保留索引路径")
        require(
            (relative.name == "PROJECT.md" and len(relative.parts) >= 3)
            if project
            else relative.name != "PROJECT.md",
            "Project 使用 plan/<目录>/PROJECT.md；PEV 另取文件名",
        )
    key = args.id or ("prj-" if project else "pev-") + str(uuid.uuid4())
    require(key not in nodes, f"重复 ID: {key}")
    doc = {"kind": args.kind, "id": key, "status": "draft", "parent": None}
    if project:
        doc["subs"] = []
        template = (SKILL / "assets/project.md").read_text(encoding="utf-8")
    else:
        template_path = SKILL.parent / "plan-execute-verify/assets/outline-template.md"
        template = template_path.read_text(encoding="utf-8").partition("\n---\n")[2].lstrip()
        require(template.startswith("# 〈主题〉"), "PEV 初稿模板格式变化，请手工核对")
    body = template.replace("〈主题〉", args.title.strip(), 1)
    files[path] = "---\n" + yaml.safe_dump(doc, sort_keys=False) + "---\n" + body
    nodes[key], paths[key] = doc, path
    return key


def link(src, dst, label):
    url = quote(os.path.relpath(dst, src.parent), safe="/.-_")
    return f"[{label}]({url})"


def navigation(files, path, title, lines):
    old = files.get(path, f"# {title}\n\n{START}\n{END}\n")
    if START not in old and END not in old:
        print(f"手写导航，请人工核对: {path}", file=sys.stderr)
        return
    require(
        old.count(START) == old.count(END) == 1 and old.index(START) < old.index(END),
        f"导航标记冲突: {path}",
    )
    prefix, rest = old.split(START)
    suffix = rest.split(END)[1]
    require(START in old.splitlines() and END in old.splitlines(), f"导航标记须独占一行: {path}")
    fences = re.compile(r"^[ \t]*(```|~~~)", re.MULTILINE)
    require(
        len(fences.findall(prefix)) % 2 == 0 and not fences.search(rest.split(END)[0]),
        f"导航标记与代码块重叠，需人工核对: {path}",
    )
    newline = "\r\n" if "\r\n" in old else "\n"
    files[path] = prefix + newline.join([START, *lines, END]) + suffix


def indexes(files, nodes, paths, roots, custom):
    def entry(src, key):
        dest = paths[key]
        heading = re.search(
            r"^# (.+)$", files[dest][HEADER.match(files[dest]).end() :], re.MULTILINE
        )
        title = re.sub(r"[\[\]<>\\]", "", heading[1].strip()) if heading else key
        return "- " + link(src, dest, title) + f" · `{key}`"

    if custom:
        return
    manual = set()
    for key, doc in nodes.items():
        if "subs" in doc:
            path = paths[key]
            if START not in files[path]:
                manual.add(key)
            navigation(files, path, "", [entry(path, s) for s in doc["subs"]] or ["暂无条目"])
    for root in roots:
        home = root / "README.md"
        active, archive = root / "plan/README.md", root / "archive/README.md"
        require(
            not set(paths.values()).intersection([home, active, archive]),
            "索引不能兼作受管节点，请用 --custom",
        )
        navigation(
            files,
            home,
            "文档",
            ["- " + link(home, active, "进行中"), "- " + link(home, archive, "归档")],
        )
        for index, title in [(active, "进行中"), (archive, "归档")]:
            items = []
            for key, path in sorted(paths.items()):
                if index.parent not in path.parents:
                    continue
                parent = nodes[key]["parent"]
                if (
                    index == active
                    and parent
                    and parent not in manual
                    and index.parent in paths[parent].parents
                ):
                    continue
                line = entry(index, key)
                if index == archive:
                    date = re.search(
                        r"^>?\s*归档(?:日期)?[：:].*?(\d{4}-\d{2}-\d{2})", files[path], re.MULTILINE
                    )
                    line += " · " + (date[1] if date else "归档日期待核实")
                items.append(line)
            navigation(
                files, index, title, [link(index, home, "文档总索引"), "", *(items or ["暂无条目"])]
            )


def fail_scan(error):
    raise error


def scan(roots, custom):
    files = {}
    for root in roots:
        require(root.is_dir(), f"文档根不存在: {root}")
        if not custom:
            for section in ("plan", "archive"):
                require(
                    not (root / section).is_symlink(), f"请明确指定真实文档根: {root / section}"
                )
        for folder, dirs, names in os.walk(root, onerror=fail_scan):
            base = Path(folder)
            dirs[:] = [
                d
                for d in dirs
                if d != ".git"
                and not (base / d).is_symlink()
                and (custom or base != root or d in ("plan", "archive"))
            ]
            for name in names:
                path = base / name
                if not custom and base == root and name != "README.md":
                    continue
                if name.endswith(".md") and not path.is_symlink() and path.is_file():
                    files[path] = path.read_bytes().decode("utf-8")
    return files


def check_snapshot(path, expected):
    require(path.resolve() == path and not path.is_symlink(), f"路径含软链: {path}")
    current = path.read_bytes().decode("utf-8") if path.exists() else None
    require(current == expected, f"文件已变化: {path}")


def save(before, changes):
    for path in changes:
        check_snapshot(path, before.get(path))
    done = []
    try:
        for path, text in changes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            check_snapshot(path, before.get(path))
            if path not in before:
                with path.open("xb") as out:
                    out.write(text.encode())
            else:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
                    out.write(text.encode())
                tmp = Path(out.name)
                try:
                    tmp.chmod(path.stat().st_mode & 0o777)
                    check_snapshot(path, before[path])
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)
            done.append(path)
            check_snapshot(path, text)
    except (OSError, ValueError, KeyboardInterrupt):
        print("已写:", *done, "待核对:", *(p for p in changes if p not in done), file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    for name in ["generate", "validate", "index", "reparent"]:
        cmd = commands.add_parser(name)
        cmd.add_argument("--root", action="append", type=Path, help="文档根，可重复")
        cmd.add_argument("--custom", action="store_true", help="扫描自定义目录，不生成默认 README")
        if name == "validate":
            cmd.add_argument("--file", type=Path)
        else:
            cmd.add_argument("--write", action="store_true")
        if name == "index":
            cmd.add_argument("--check", action="store_true", help="受管索引与预期不同时返回非零")
        if name in ("generate", "reparent"):
            cmd.add_argument("--id", required=name == "reparent")
            cmd.add_argument("--parent", default="null", required=name == "reparent")
        if name == "generate":
            cmd.add_argument("--kind", choices=["project", "pev"], required=True)
            cmd.add_argument("--title", required=True)
            cmd.add_argument("--path", required=True)
    args = parser.parse_args()
    if args.cmd == "validate" and args.file:
        require(not args.root, "单文件检查不能同时指定 --root")
        require(parse(args.file.read_bytes().decode("utf-8")), "未接管的文档")
        print("单文件结构通过:", args.file)
        return
    require(args.root, "需要 --root")
    args.root = list(dict.fromkeys(p.resolve() for p in args.root))
    before = scan(args.root, args.custom)
    files = before.copy()
    nodes, paths, warnings = graph(files)
    if args.cmd in ("generate", "reparent"):
        key = generate(args, files, nodes, paths) if args.cmd == "generate" else args.id
        attach(files, nodes, paths, key, None if args.parent == "null" else args.parent)
        nodes, paths, warnings = graph(files)
    for warning in warnings:
        print(warning, file=sys.stderr)
    print("集合结构通过:", len(nodes), "节点")
    if args.cmd == "validate":
        return
    stack = [(k, 0) for k in sorted(nodes, reverse=True) if nodes[k]["parent"] is None]
    while stack:
        key, level = stack.pop()
        print("  " * level + key, nodes[key]["status"], paths[key])
        stack.extend((s, level + 1) for s in reversed(nodes[key].get("subs", [])))
    require(not (args.custom and args.cmd == "index" and args.write), "自定义索引请按仓库约定维护")
    indexes(files, nodes, paths, args.root, args.custom)
    changes = {p: t for p, t in files.items() if before.get(p) != t}
    for path, text in changes.items():
        check_snapshot(path, before.get(path))
        print(
            "".join(
                difflib.unified_diff(
                    before.get(path, "").splitlines(True), text.splitlines(True), tofile=str(path)
                )
            )
        )
    if args.cmd == "index" and args.check:
        require(not args.write and not args.custom, "--check 仅用于只读默认布局")
        require(not changes, "受管导航缺失或过期，见上方差异")
    if args.write and changes:
        graph(files)
        require(scan(args.root, args.custom) == before, "集合已变化，请重新预览")
        save(before, changes)
        actual = scan(args.root, args.custom)
        require(actual == files, "写后集合有变化，请重新核对")
        graph(actual)
        print("已写入并核对:", len(changes))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"错误: {error}")
