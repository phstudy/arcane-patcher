import os
import zipfile

import pytest

from arcane_patcher import content_set, infile, patch

# /proc/self/fd/N paths come from the Android app (and exist on Linux); Windows has neither them nor os.pread
pytestmark = pytest.mark.skipif(os.name == "nt", reason="no /proc/self/fd paths or os.pread on Windows")


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data, zipfile.ZIP_DEFLATED)
    return path


def test_fd_path_is_read_through_the_descriptor(tmp_path):
    """/proc/self/fd/N reads the open descriptor without opening the path again (the Android app's picked files), with
    a position of its own for every reader, and leaves the descriptor open."""
    z = _zip(tmp_path / "in.zip", {"a.txt": b"alpha" * 1000, "b.txt": b"beta" * 1000})
    fd = os.open(z, os.O_RDONLY)
    try:
        path = f"/proc/self/fd/{fd}"
        assert infile.fd_of(path) == fd and infile.fd_of(z) is None
        assert infile.is_file(path) and infile.size(path) == z.stat().st_size
        with infile.zip_input(path) as one, infile.zip_input(path) as two, one.open("a.txt") as fa:
            assert fa.read(5) == b"alpha"
            assert two.read("b.txt") == b"beta" * 1000  # another reader in between
            assert fa.read() == b"alpha" * 999
        with infile.open_input(path) as f:
            assert f.read() == z.read_bytes()
        assert os.fstat(fd).st_size == z.stat().st_size  # still open
        assert patch.file_sha256(path) == patch.file_sha256(z)
    finally:
        os.close(fd)


def test_fd_path_not_a_zip(tmp_path):
    bad = tmp_path / "notes.txt"
    bad.write_text("not a zip", encoding="utf-8")
    fd = os.open(bad, os.O_RDONLY)
    try:
        with pytest.raises(patch.PatchError, match="not a zip file"):
            content_set.ContentSet(f"/proc/self/fd/{fd}", "v29")
        with pytest.raises(patch.PatchError, match="not a zip file"):
            patch.read_inputs(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)
