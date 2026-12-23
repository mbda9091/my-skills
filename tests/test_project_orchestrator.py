"""CLI and write interruption tests. All writes target temporary fixtures."""

import contextlib
import io
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

REPO = Path(__file__).resolve().parents[1]
CLI = Path(
    os.getenv("PROJECT_CLI", REPO / "skills/project-orchestrator/scripts/project.py")
).resolve()


def header(path):
    return yaml.safe_load(path.read_text(encoding="utf-8-sig").split("---", 2)[1])


class ProjectCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="project-cli-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "sample docs"
        self.root.mkdir()

    def snapshot(self):
        return {
            p.relative_to(self.base): p.read_bytes() if p.is_file() else None
            for p in self.base.rglob("*")
        }

    def cli(self, command, *args, ok=True):
        result = subprocess.run(
            [sys.executable, "-B", CLI, command, "--root", self.root, *args],
            check=False,
            cwd=self.base,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if ok is not None:
            self.assertEqual(result.returncode == 0, ok, f"{args}: {result.stdout}{result.stderr}")
        return result.stdout

    def node(self, name, parent=None, subs=(), *, root=None, status="draft", path=None):
        project = name.startswith("prj-")
        data = {
            "kind": "project" if project else "pev",
            "id": name,
            "status": status,
            "parent": parent,
        }
        if project:
            data["subs"] = list(subs)
        target = (root or self.root) / (path or f"plan/{name}.md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"---\n{yaml.safe_dump(data)}---\n# {name}\n", encoding="utf-8")
        return target

    def test_preview_generate_and_repeat(self):
        project = (
            "--kind",
            "project",
            "--title",
            "服务端",
            "--id",
            "prj-main",
            "--path",
            "plan/backend/PROJECT.md",
        )
        before = self.snapshot()
        self.cli("generate", *project)
        self.assertEqual(before, self.snapshot())
        self.cli("generate", *project, "--write")
        parent = self.root / project[-1]
        self.assertEqual(header(parent)["subs"], [])
        child = (
            "--kind",
            "pev",
            "--title",
            "本地作业",
            "--parent",
            "prj-main",
            "--id",
            "pev-local",
            "--path",
            "plan/backend/local.md",
        )
        self.cli("generate", *child, "--write")
        leaf = self.root / child[-1]
        self.assertEqual(
            header(leaf),
            {"kind": "pev", "id": "pev-local", "parent": "prj-main", "status": "draft"},
        )
        self.assertEqual(header(parent)["subs"], ["pev-local"])
        with leaf.open("a", encoding="utf-8") as f:
            f.write("\n手写验证记录\n")
        before = self.snapshot()
        self.cli("generate", *child, "--write", ok=None)
        self.cli("validate")
        self.assertEqual(before, self.snapshot())

    def test_project_sections_survive_index_refresh(self):
        self.cli(
            "generate",
            "--kind",
            "project",
            "--id",
            "prj-team",
            "--title",
            "团队",
            "--path",
            "plan/team/PROJECT.md",
            "--write",
        )
        project = self.root / "plan/team/PROJECT.md"
        text = project.read_text()
        sections = [line for line in text.splitlines() if line.startswith("## ")]
        self.assertEqual(
            sections,
            [
                "## 1. 项目背景与目标",
                "## 2. 范围与边界",
                "## 3. 总体方案与技术路线",
                "## 4. 阶段规划与里程碑",
                "## 5. 子项目与交付方案",
                "## 6. 项目验收标准",
                "## 7. 关键决策与方向校准",
                "## 8. 风险与遗留事项",
                "## 9. 项目验收记录",
                "## 10. 当前进展与下一步",
            ],
        )
        start, end = "<!-- project-index:start -->", "<!-- project-index:end -->"
        self.assertTrue(
            text.index(sections[4]) < text.index(start) < text.index(end) < text.index(sections[5])
        )
        text = text.replace(start, "试点支撑第一阶段。\n\n" + start)
        project.write_text(text)
        self.cli(
            "generate",
            "--kind",
            "pev",
            "--id",
            "pev-pilot",
            "--parent",
            "prj-team",
            "--title",
            "试点",
            "--path",
            "plan/team/pilot.md",
            "--write",
        )
        updated = project.read_text()
        self.assertIn("pilot.md", updated.split(start)[1].split(end)[0])
        self.assertEqual(
            text.split("---", 2)[2].split(start)[0], updated.split("---", 2)[2].split(start)[0]
        )
        self.assertEqual(text.split(end)[1], updated.split(end)[1])

    def test_reparent_cycle_and_detach(self):
        top = self.node("prj-top", subs=["pev-a", "prj-sub"])
        sub = self.node("prj-sub", "prj-top")
        leaf = self.node("pev-a", "prj-top", status="verifying")
        self.cli("index", "--write")
        before = self.snapshot()
        self.cli("reparent", "--id", "prj-top", "--parent", "prj-sub", "--write", ok=False)
        move = ("--id", "pev-a", "--parent", "prj-sub")
        self.cli("reparent", *move)
        self.assertEqual(before, self.snapshot())
        self.cli("reparent", *move, "--write")
        self.assertEqual(header(top)["subs"], ["prj-sub"])
        self.assertEqual(header(sub)["subs"], ["pev-a"])
        self.assertEqual(header(leaf)["parent"], "prj-sub")
        self.cli("reparent", "--id", "pev-a", "--parent", "null", "--write")
        self.assertEqual(header(sub)["subs"], [])
        self.assertIsNone(header(leaf)["parent"])
        self.assertEqual(header(leaf)["status"], "verifying")
        self.cli("validate")

    def test_invalid_graph_is_read_only(self):
        for case in (
            "missing",
            "duplicate",
            "two-parents",
            "cycle",
            "one-sided",
            "leaf-subs",
            "status",
        ):
            with self.subTest(case=case):
                self.root = self.base / case
                self.node(
                    "prj-root",
                    "prj-b" if case == "cycle" else None,
                    ["prj-b"] if case == "cycle" else ["pev-a"],
                )
                if case == "cycle":
                    self.node("prj-b", "prj-root", ["prj-root"])
                elif case != "missing":
                    leaf = self.node(
                        "pev-a",
                        None if case == "one-sided" else "prj-root",
                        status="finished" if case == "status" else "draft",
                    )
                    if case == "duplicate":
                        self.node("pev-a", "prj-root", path="archive/copy.md")
                    if case == "two-parents":
                        self.node("prj-b", subs=["pev-a"])
                    if case == "leaf-subs":
                        leaf.write_text(leaf.read_text().replace("---\n", "---\nsubs: []\n", 1))
                before = self.snapshot()
                self.cli("validate", ok=False)
                self.assertEqual(before, self.snapshot())

    def test_statuses_and_legacy_notes(self):
        states = "draft pending in_progress verifying blocked paused completed cancelled deprecated"
        for i, status in enumerate(states.split()):
            self.node(f"prj-{i}", subs=[f"pev-{i}"], status=status)
            self.node(f"pev-{i}", f"prj-{i}", status=status)
        (self.root / "plan/legacy.md").write_text("# Legacy\n```yaml\n---\nid: pev-0\n---\n```\n")
        self.cli("index", "--write")
        before = self.snapshot()
        self.cli("validate")
        self.assertEqual(before, self.snapshot())

    def test_index_cannot_close_parent_or_child(self):
        parent = self.node("prj-main", subs=["pev-done"], status="verifying")
        self.node("pev-done", "prj-main", status="completed")
        pending = self.node("pev-local", status="verifying")
        with pending.open("a", encoding="utf-8") as f:
            f.write("本地验收通过，待提交对账。\n")
        self.cli("index", "--write")
        self.assertEqual(header(parent)["status"], "verifying")
        self.assertEqual(header(pending)["status"], "verifying")
        self.assertIn("待提交对账", pending.read_text())

    def test_indexes_archive_and_idempotence(self):
        before = self.snapshot()
        self.cli("index")
        self.assertEqual(before, self.snapshot())
        self.cli("index", "--write")
        main, active, archive = [
            self.root / p for p in ("README.md", "plan/README.md", "archive/README.md")
        ]
        for path in (active, archive):
            self.assertIn(path.relative_to(self.root).as_posix(), main.read_text())
            self.assertIn("../README.md", path.read_text())
        leaf = self.node("pev-done", status="completed")
        self.cli("index", "--write")
        self.assertIn(leaf.name, active.read_text())
        dest = archive.parent / leaf.name
        self.assertEqual(dest.resolve(), self.root.resolve() / "archive/pev-done.md")
        self.assertEqual(leaf.resolve(), self.root.resolve() / "plan/pev-done.md")
        leaf.rename(dest)
        with archive.open("a", encoding="utf-8") as f:
            f.write("\n保留说明\n")
        self.cli("index", "--write")
        self.assertNotIn(dest.name, active.read_text())
        self.assertIn(dest.name, archive.read_text())
        self.assertIn("保留说明", archive.read_text())
        before = self.snapshot()
        self.cli("index", "--write")
        self.assertEqual(before, self.snapshot())

    def test_invalid_header_and_unsafe_destinations(self):
        node = self.node("prj-top")
        original = node.read_text()
        for bad in ("parent:", "parent: null\nparent: null", "parent: null\nsubs: []"):
            node.write_text(original.replace("parent: null", bad))
            self.cli("validate", ok=False)
        node.write_text(original)
        (self.root / "plan/link").symlink_to(self.base, target_is_directory=True)
        for path in ("../x.md", "plan/link/escape.md", "plan/README.md"):
            before = self.snapshot()
            self.cli(
                "generate", "--kind", "pev", "--path", path, "--title", "拒绝", "--write", ok=False
            )
            self.assertEqual(before, self.snapshot())

    def test_explicit_cross_repo_and_archived_links(self):
        other = self.base / "second"
        top = self.node("prj-top", subs=["pev-done"])
        with top.open("a") as f:
            f.write("<!-- project-index:start -->\n<!-- project-index:end -->\n")
        leaf = self.node(
            "pev-done", "prj-top", status="completed", root=other, path="archive/a b.md"
        )
        with leaf.open("a") as f:
            f.write("> 归档：已归档，2026-01-10\n")
        self.cli("index", "--write", ok=False)
        self.cli("index", "--root", other, "--write")
        self.assertIn("second/archive/a%20b.md", top.read_text())
        self.assertIn("2026-01-10", (other / "archive/README.md").read_text())
        self.assertNotIn("pev-done", (other / "plan/README.md").read_text())

    def test_handwritten_index_and_bom_preserved(self):
        top = self.node("prj-top")
        raw = top.read_text().replace("kind: project", 'kind: project\nextra: "other"')
        top.write_bytes(("\ufeff" + raw.replace("\n", "\r\n")).encode())
        manual = self.root / "README.md"
        manual.write_text("# hand-written\n")
        self.cli(
            "generate",
            "--kind",
            "pev",
            "--parent",
            "prj-top",
            "--title",
            "PEV",
            "--path",
            "plan/a.md",
            "--write",
        )
        self.assertIn(b'extra: "other"\r\n', top.read_bytes())
        self.assertTrue(top.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(manual.read_text(), "# hand-written\n")

    def test_interruption_and_stale_snapshot(self):
        tool = runpy.run_path(str(CLI))
        top = self.node("prj-top", subs=["pev-a"]).resolve()
        leaf = self.node("pev-a", "prj-top").resolve()
        old = {p: p.read_text() for p in (top, leaf)}
        new = {
            top: tool["set_field"](old[top], "subs", []),
            leaf: tool["set_field"](old[leaf], "parent", None),
        }
        move = Path.replace

        def interrupt(src, dest):
            if dest == leaf:
                raise OSError("interrupted")
            return move(src, dest)

        log = io.StringIO()
        with (
            patch.object(Path, "replace", interrupt),
            contextlib.redirect_stderr(log),
            self.assertRaises(OSError),
        ):
            tool["save"](old, new)
        self.assertIn(str(leaf), log.getvalue())
        self.assertEqual(top.read_text(), new[top])
        self.cli("validate", ok=False)
        leaf.write_text(old[leaf] + "用户并发编辑\n")
        with self.assertRaises(ValueError):
            tool["save"](old, {leaf: new[leaf]})
        reread = leaf.read_text()
        tool["save"]({leaf: reread}, {leaf: tool["set_field"](reread, "parent", None)})
        self.cli("validate")
        self.assertIn("用户并发编辑", leaf.read_text())

    def test_index_check_and_custom_generation(self):
        self.cli("index", "--check", ok=False)
        self.cli("index", "--write")
        self.cli("index", "--check")
        self.node("pev-later")
        self.cli("index", "--check", ok=False)
        self.root = self.base / "custom"
        self.root.mkdir()
        manual = self.root / "index.md"
        manual.write_text("Original")
        self.cli(
            "generate",
            "--custom",
            "--kind",
            "project",
            "--title",
            "custom",
            "--path",
            "work/main.md",
            "--write",
        )
        self.assertEqual(manual.read_text(), "Original")
        self.assertFalse((self.root / "plan").exists())
        self.assertFalse((self.root / "archive").exists())
        self.cli("validate", "--custom")

    def test_cross_root_and_custom_layout(self):
        other = self.base / "other"
        self.node("prj-main", subs=["pev-a"], path="roadmap/main.md")
        self.node("pev-a", "prj-main", root=other, path="notes/a.md")
        before = self.snapshot()
        self.cli("validate", "--custom", ok=False)
        self.cli("validate", "--custom", "--root", other)
        self.cli("index", "--custom", "--root", other)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
