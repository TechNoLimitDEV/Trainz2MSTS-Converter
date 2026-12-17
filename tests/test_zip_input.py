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


def test_batch_inspect_and_extract(tmp_path):
    import json
    from test_cdp import make_cdp
    from trainz2msts.cli import main
    cdp = tmp_path / "source.cdp"
    make_cdp(cdp)
    archive = tmp_path / "batch.zip"
    with zipfile.ZipFile(archive, "w", allowZip64=True) as z:
        z.write(cdp, "folder1/route.cdp")
        z.write(cdp, "folder2/route.cdp")
    report = tmp_path / "inventory.json"
    assert main(["inspect", str(archive), "--json", str(report)]) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert len(data["assets"]) == 2
    destination = tmp_path / "export"
    assert main(["extract", str(archive), str(destination)]) == 0
    assert (destination / "cdp000001_asset000000" / "mapfile.gnd").read_bytes() == b"HELLO"
    assert (destination / "cdp000002_asset000000" / "mapfile.gnd").read_bytes() == b"HELLO"
    assert json.loads((destination / "batch-report.json").read_text(encoding="utf-8"))["processed"] == 2


def test_batch_failure_does_not_publish_partial_output(tmp_path):
    from test_cdp import make_cdp
    from trainz2msts.cli import main
    cdp = tmp_path / "source.cdp"
    make_cdp(cdp)
    archive = tmp_path / "batch.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.write(cdp, "ok.cdp")
        z.writestr("broken.cdp", b"broken")
    output = tmp_path / "output"
    assert main(["extract", str(archive), str(output)]) != 0
    assert not output.exists()


def test_input_size_limit(tmp_path, monkeypatch):
    from trainz2msts.cli import main
    import trainz2msts.zip_input as zi
    p = tmp_path / "input.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("a.cdp", b"test")
    monkeypatch.setattr(zi, "MAX_ZIP", p.stat().st_size - 1)
    assert main(["inspect", str(p)]) != 0
