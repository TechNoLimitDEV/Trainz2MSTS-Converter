import zipfile
from pathlib import Path
import pytest
from trainz2msts.zip_input import cdp_members, copy_member, ZipInputError

def test_zip_nested_and_traversal_names_never_become_paths(tmp_path):
    p = tmp_path / "test.zip"
    with zipfile.ZipFile(p, "w", allowZip64=True) as z:
        z.writestr("../outside.cdp", b"first")
        z.writestr("nested/route.CDP", b"second")
        z.writestr("ignored.txt", b"no")
    with zipfile.ZipFile(p) as z:
        members = cdp_members(z)
        assert len(members) == 2
        dest = tmp_path / "safe.cdp"
        copy_member(z, members[0], dest)
        assert dest.read_bytes() == b"first"
        assert not (tmp_path.parent / "outside.cdp").exists()

def test_no_cdp(tmp_path):
    p = tmp_path / "test.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("readme.txt", "no CDP")
    with zipfile.ZipFile(p) as z, pytest.raises(ZipInputError):
        cdp_members(z)

def test_expanded_limit(tmp_path, monkeypatch):
    import trainz2msts.zip_input as zi
    monkeypatch.setattr(zi, "MAX_EXPANDED", 3)
    p = tmp_path / "test.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("a.cdp", b"1234")
    with zipfile.ZipFile(p) as z, pytest.raises(ZipInputError):
        cdp_members(z)
