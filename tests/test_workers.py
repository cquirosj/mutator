import errno
import sys
from pathlib import Path

import pytest

from links import linked
from mutator.workers import delete_tree, symlink


def test_delete_tree_retries_when_a_directory_gains_a_file(tmp_path, monkeypatch):
    tree = tmp_path / "worker"
    tree.mkdir()
    (tree / "old-report.xml").write_text("done", encoding="utf-8")
    injected = {"count": 0}
    original_rmdir = Path.rmdir

    def rmdir(self):
        if self == tree and injected["count"] == 0:
            injected["count"] += 1
            (self / "late-report.xml").write_text("flushed", encoding="utf-8")
            raise OSError(errno.ENOTEMPTY, "Directory not empty")
        return original_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    delete_tree(tree, attempts=3, sleep=lambda _: None)
    assert not tree.exists()
    assert injected["count"] == 1


def test_delete_tree_tolerates_a_file_that_vanishes(tmp_path, monkeypatch):
    tree = tmp_path / "worker"
    tree.mkdir()
    vanishing = tree / "report.xml"
    vanishing.write_text("temp", encoding="utf-8")
    original_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == vanishing and vanishing.exists():
            original_unlink(self)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    delete_tree(tree, attempts=1, sleep=lambda _: None)
    assert not tree.exists()


def test_delete_tree_ignores_a_missing_path(tmp_path):
    missing = tmp_path / "already-gone"
    delete_tree(missing, attempts=1, sleep=lambda _: None)
    assert not missing.exists()


def test_delete_tree_removes_a_regular_file(tmp_path):
    path = tmp_path / "worker-file"
    path.write_text("x", encoding="utf-8")
    delete_tree(path, attempts=1, sleep=lambda _: None)
    assert not path.exists()


def test_delete_tree_unlinks_a_symlink_without_following_it(tmp_path):
    real = tmp_path / "project"
    real.mkdir()
    kept = real / "important.txt"
    kept.write_text("keep", encoding="utf-8")
    tree = tmp_path / "worker"
    tree.mkdir()
    symlink(tree / "src", real)
    link_root = tmp_path / "worker-link"
    symlink(link_root, real)
    delete_tree(tree, attempts=1, sleep=lambda _: None)
    delete_tree(link_root, attempts=1, sleep=lambda _: None)
    assert not tree.exists()
    assert not link_root.exists()
    assert kept.read_text(encoding="utf-8") == "keep"


def test_delete_tree_unlinks_a_symlink_that_vanishes(tmp_path, monkeypatch):
    real = tmp_path / "project"
    real.mkdir()
    kept = real / "important.txt"
    kept.write_text("keep", encoding="utf-8")
    link = tmp_path / "worker-link"
    symlink(link, real)
    original_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == link and linked(link):
            original_unlink(self)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    delete_tree(link, attempts=1, sleep=lambda _: None)
    assert not link.exists()
    assert kept.read_text(encoding="utf-8") == "keep"


def test_symlink_replaces_a_file_and_creates_a_missing_parent(tmp_path):
    target = tmp_path / "real.txt"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "nested" / "link.txt"
    link.parent.mkdir()
    link.write_text("old", encoding="utf-8")
    symlink(link, target)
    other = tmp_path / "deep" / "child" / "link.txt"
    symlink(other, target)
    assert linked(link)
    assert link.read_text(encoding="utf-8") == "keep"
    assert linked(other)
    assert other.read_text(encoding="utf-8") == "keep"
    assert target.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(sys.platform != "win32", reason="the symlink privilege and junctions are Windows-only")
def test_without_the_symlink_privilege_a_worker_still_links_and_deletes_safely(tmp_path, monkeypatch):
    def no_privilege(self, *args, **kwargs):
        raise OSError(errno.EPERM, "A required privilege is not held by the client", str(self), 1314)

    monkeypatch.setattr(Path, "symlink_to", no_privilege)
    real = tmp_path / "project"
    (real / "src").mkdir(parents=True)
    kept = real / "src" / "core.py"
    kept.write_text("keep", encoding="utf-8")
    config = real / "setup.cfg"
    config.write_text("[tool]", encoding="utf-8")
    worker = tmp_path / "worker"
    symlink(worker / "src", real / "src")
    symlink(worker / "setup.cfg", config)
    assert linked(worker / "src") and linked(worker / "setup.cfg")
    assert (worker / "src" / "core.py").read_text(encoding="utf-8") == "keep"
    delete_tree(worker, attempts=1, sleep=lambda _: None)
    assert not worker.exists()
    assert kept.read_text(encoding="utf-8") == "keep"
    assert config.read_text(encoding="utf-8") == "[tool]"


def test_delete_tree_reraises_after_the_attempts_are_exhausted(tmp_path, monkeypatch):
    tree = tmp_path / "worker"
    tree.mkdir()
    (tree / "stuck.txt").write_text("x", encoding="utf-8")

    def rmdir(self):
        raise OSError(errno.ENOTEMPTY, "Directory not empty")

    monkeypatch.setattr(Path, "rmdir", rmdir)
    sleeps: list[float] = []
    with pytest.raises(OSError) as caught:
        delete_tree(tree, attempts=3, sleep=sleeps.append)
    assert caught.value.errno == errno.ENOTEMPTY
    assert sleeps == [0.25, 0.5]
    assert tree.exists()


def test_an_importer_already_private_in_a_worker_is_left_alone(tmp_path):
    from mutator.workers import _copy_importer

    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.mjs").write_text("original", encoding="utf-8")
    worker = tmp_path / "worker"
    (worker / "src").mkdir(parents=True)
    private = worker / "src" / "a.mjs"
    private.write_text("private", encoding="utf-8")
    _copy_importer(worker, root, "src/a.mjs")
    assert private.read_text(encoding="utf-8") == "private"
    assert not linked(private)
