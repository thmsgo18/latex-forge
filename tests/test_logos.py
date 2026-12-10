"""Tests for the institution logo catalogue (logos.py) and `latex-forge logo`."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import urllib.error
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest

from latex_forge import cli, logos
from latex_forge.cli import main
from latex_forge.logos import (
    CatalogueError,
    fetch_logo,
    install_logos,
    install_project_logos,
    load_catalogue,
    parse_index,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"png-bytes"
PDF = b"%PDF-1.5\n" + b"pdf-bytes"
JPG = b"\xff\xd8\xff" + b"jpg-bytes"


def _logo(root: Path, rel: str, data: bytes, variant: str, default: bool = False) -> dict:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {
        "variant": variant,
        "default": default,
        "path": rel,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _index(root: Path) -> dict:
    base = "logos/fr/universite-paris-cite"
    sorbonne = "logos/fr/sorbonne-universite"
    return {
        "version": 1,
        "institutions": [
            {
                "id": "universite-paris-cite",
                "name": "Université Paris Cité",
                "short_name": "UPCité",
                "aliases": ["UPC", "Paris Descartes"],
                "type": "university",
                "country": "fr",
                "city": "Paris",
                "region": "Île-de-France",
                "website": "https://u-paris.fr",
                "source": "https://u-paris.fr/charte-graphique-et-outils/",
                "logos": [
                    _logo(root, f"{base}/logo-color.png", PNG, "color", default=True),
                    _logo(root, f"{base}/logo-black.pdf", PDF, "black"),
                ],
                "components": [
                    {
                        "id": "ufr-mathematiques-informatique",
                        "name": "UFR de Mathématiques et Informatique",
                        "type": "ufr",
                        "aliases": ["UFR Maths-Info"],
                        "logos": [_logo(root, f"{base}/ufr-mi/logo.jpg", JPG, "color", default=True)],
                    },
                    {
                        "id": "faculte-de-sante",
                        "name": "Faculté de Santé",
                        "type": "faculty",
                        "aliases": [],
                        "logos": [],
                    },
                ],
            },
            {
                "id": "sorbonne-universite",
                "name": "Sorbonne Université",
                "short_name": "SU",
                "aliases": ["Paris 6"],
                "type": "university",
                "country": "fr",
                "city": "Paris",
                "website": "https://www.sorbonne-universite.fr",
                "source": "https://www.sorbonne-universite.fr",
                "logos": [_logo(root, f"{sorbonne}/logo.png", PNG + b"su", "color", default=True)],
                "components": [],
            },
        ],
    }


@pytest.fixture()
def catalogue_dir(tmp_path, monkeypatch) -> Path:
    """A local catalogue (logos.json + files) that LATEX_FORGE_LOGOS_INDEX points at."""
    root = tmp_path / "gallery"
    root.mkdir()
    (root / "logos.json").write_text(json.dumps(_index(root)), encoding="utf-8")
    monkeypatch.setenv("LATEX_FORGE_LOGOS_INDEX", str(root / "logos.json"))
    return root


@pytest.fixture()
def catalogue(catalogue_dir):
    return load_catalogue()


# ── Search and resolution ─────────────────────────────────────────────────


def test_search_ignores_case_accents_and_punctuation(catalogue):
    refs = [h.ref for h in catalogue.search("universite PARIS-cite")]
    assert refs[0] == "universite-paris-cite"


def test_search_finds_a_component_through_its_institution(catalogue):
    refs = [h.ref for h in catalogue.search("paris cite maths")]
    assert refs == ["universite-paris-cite/ufr-mathematiques-informatique"]


def test_search_matches_aliases_and_short_names(catalogue):
    assert catalogue.search("descartes")[0].ref == "universite-paris-cite"
    assert catalogue.search("paris 6")[0].ref == "sorbonne-universite"


def test_exact_match_ranks_first(catalogue):
    hits = catalogue.search("Sorbonne Université")
    assert hits[0].ref == "sorbonne-universite" and hits[0].score == 100


def test_empty_query_lists_every_institution(catalogue):
    assert [h.ref for h in catalogue.search("")] == ["sorbonne-universite", "universite-paris-cite"]


def test_resolve(catalogue):
    inst, comp = catalogue.resolve("universite-paris-cite/ufr-mathematiques-informatique")
    assert inst.name == "Université Paris Cité" and comp.type == "ufr"
    with pytest.raises(KeyError, match="Unknown institution"):
        catalogue.resolve("nowhere")
    with pytest.raises(KeyError, match="Unknown component"):
        catalogue.resolve("universite-paris-cite/nowhere")


def test_free_text_names_match_only_exactly(catalogue):
    assert catalogue.match_institution("université paris cité").id == "universite-paris-cite"
    assert catalogue.match_institution("UPC").id == "universite-paris-cite"
    assert catalogue.match_institution("Paris") is None


def test_parse_index_drops_paths_that_leave_the_catalogue():
    raw = {"institutions": [{
        "id": "x", "name": "X",
        "logos": [
            {"variant": "color", "path": "../escape.png", "default": True},
            {"variant": "color", "path": "/etc/logo.png"},
            {"variant": "sepia", "path": "logos/x/a.png"},
            {"variant": "color", "path": "logos/x/a.svg"},
            {"variant": "black", "path": "logos/x/ok.png"},
        ],
    }]}
    cat = parse_index(raw, source="s", base="/tmp")
    assert [lg.path for lg in cat.institutions[0].logos] == ["logos/x/ok.png"]


def test_parse_index_rejects_a_non_index():
    with pytest.raises(CatalogueError):
        parse_index({"templates": []}, source="s", base="/tmp")


# ── Loading from the network, with a cache ────────────────────────────────


@pytest.fixture()
def remote(tmp_path, monkeypatch):
    """Serve the index through fake HTTP and logo files through a fake _http_get."""
    root = tmp_path / "remote"
    root.mkdir()
    index = _index(root)
    base = "https://example.test/gallery/"
    files = {base + "logos.json": json.dumps(index).encode("utf-8")}
    for path in root.rglob("*"):
        if path.is_file():
            files[base + path.relative_to(root).as_posix()] = path.read_bytes()
    calls = []
    index_url = base + "logos.json"
    remote = {
        "files": files,
        "calls": calls,
        "base": base,
        "requests": [],
        "etag": '"v1"',
        "last_modified": "Fri, 04 Dec 2026 12:00:00 GMT",
        "offline": False,
        "cache_file": logos._cache_dir_for(index_url) / "logos.json",
    }

    def fake_urlopen(request, *, timeout):
        assert request.full_url == index_url
        remote["requests"].append((dict(request.header_items()), timeout))
        if remote["offline"]:
            raise urllib.error.URLError("offline")
        if index_url not in files:
            raise urllib.error.HTTPError(index_url, 404, "Not Found", {}, BytesIO())
        if remote["etag"] and request.get_header("If-none-match") == remote["etag"]:
            raise urllib.error.HTTPError(index_url, 304, "Not Modified", {}, BytesIO())
        response = BytesIO(files[index_url])
        response.status = 200
        response.headers = {"ETag": remote["etag"], "Last-Modified": remote["last_modified"]}
        return response

    def fake_get(url):
        calls.append(url)
        if url not in files:
            raise CatalogueError(f"HTTP 404 while downloading {url}")
        return files[url]

    monkeypatch.setattr(logos, "_http_get", fake_get)
    monkeypatch.setattr(logos.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("LATEX_FORGE_LOGOS_INDEX", index_url)
    return remote


def _expire_index_check(remote):
    metadata_file = remote["cache_file"].with_suffix(".meta.json")
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    metadata["checked_at"] = time.time() - logos.INDEX_CHECK_INTERVAL_SECONDS - 10
    metadata_file.write_text(json.dumps(metadata), encoding="utf-8")
    return metadata_file


def test_index_is_cached_and_reused(remote):
    load_catalogue()
    load_catalogue()
    assert remote["requests"] == [({"User-agent": "latex-forge"}, 5)]


def test_conditional_check_keeps_unchanged_index(remote):
    load_catalogue()
    metadata_file = _expire_index_check(remote)
    cache_file = remote["cache_file"]
    before = cache_file.stat().st_mtime_ns
    payload = cache_file.read_bytes()

    assert len(load_catalogue().institutions) == 2
    assert remote["requests"][-1] == ({
        "User-agent": "latex-forge",
        "If-none-match": remote["etag"],
        "If-modified-since": remote["last_modified"],
    }, 5)
    assert cache_file.stat().st_mtime_ns == before
    assert cache_file.read_bytes() == payload
    assert json.loads(metadata_file.read_text(encoding="utf-8"))["checked_at"] > time.time() - 300
    load_catalogue()
    assert len(remote["requests"]) == 2


def test_conditional_check_replaces_changed_index(remote):
    load_catalogue()
    metadata_file = _expire_index_check(remote)
    payload = b'{"institutions": [{"id": "new", "name": "New institution"}]}'
    remote["files"][remote["base"] + "logos.json"] = payload
    remote["etag"] = '"v2"'
    remote["last_modified"] = None

    assert [inst.id for inst in load_catalogue().institutions] == ["new"]
    assert remote["requests"][-1][0]["If-none-match"] == '"v1"'
    assert remote["cache_file"].read_bytes() == payload
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    assert metadata["etag"] == '"v2"'
    assert metadata["last_modified"] is None


@pytest.mark.parametrize("sidecar", [None, "{", "[]"])
def test_missing_or_corrupted_sidecar_triggers_unconditional_check(remote, sidecar):
    load_catalogue()
    metadata_file = remote["cache_file"].with_suffix(".meta.json")
    if sidecar is None:
        metadata_file.unlink()
    else:
        metadata_file.write_text(sidecar, encoding="utf-8")

    assert len(load_catalogue().institutions) == 2
    assert remote["requests"] == [({"User-agent": "latex-forge"}, 5)] * 2
    assert json.loads(metadata_file.read_text(encoding="utf-8"))["etag"] == '"v1"'


def test_stale_cache_is_used_silently_by_list_when_offline(remote, capsys):
    load_catalogue()
    _expire_index_check(remote)
    old = time.time() - 30 * 24 * 3600
    os.utime(remote["cache_file"], (old, old))
    remote["offline"] = True

    assert main(["logo", "list"]) == 0
    assert main(["logo", "list"]) == 0
    output = capsys.readouterr()
    assert "Sorbonne Université" in output.out
    assert output.err == ""
    assert len(remote["requests"]) == 2


@pytest.mark.parametrize("payload", [b"{", b'{"templates": []}'])
def test_invalid_download_keeps_cached_index_and_validators(remote, payload):
    load_catalogue()
    metadata_file = _expire_index_check(remote)
    cache_file = remote["cache_file"]
    original = cache_file.read_bytes()
    remote["files"][remote["base"] + "logos.json"] = payload
    remote["etag"] = '"v2"'

    assert len(load_catalogue().institutions) == 2
    assert cache_file.read_bytes() == original
    assert json.loads(metadata_file.read_text(encoding="utf-8"))["etag"] == '"v1"'


def test_no_cache_and_offline_raises(remote):
    remote["files"].clear()
    with pytest.raises(CatalogueError):
        load_catalogue()


def test_fetch_logo_checks_the_checksum(remote):
    cat = load_catalogue()
    logo = cat.institution("sorbonne-universite").logos[0]
    remote["files"][remote["base"] + logo.path] = b"tampered"
    with pytest.raises(CatalogueError, match="Checksum"):
        fetch_logo(cat, logo)
    assert not (logos._cache_dir_for(cat.source) / logo.path).exists()


def test_fetched_logo_is_cached(remote):
    cat = load_catalogue()
    logo = cat.institution("sorbonne-universite").logos[0]
    first = fetch_logo(cat, logo)
    count = len(remote["calls"])
    assert fetch_logo(cat, logo) == first
    assert len(remote["calls"]) == count


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_downloaded_logos_get_the_usual_permissions(remote, tmp_path):
    old = os.umask(0o022)
    try:
        cat = load_catalogue()
        project = tmp_path / "project"
        install_logos(cat, cat.institution("sorbonne-universite"), None, project)
    finally:
        os.umask(old)
    files = [p for p in project.iterdir() if p.is_file()]
    assert files
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o644, path.name


# ── Installing logos into a project ───────────────────────────────────────


def test_profile_ids_install_university_and_faculty_logos(catalogue, tmp_path):
    result = install_project_logos(tmp_path, {
        "university_id": "universite-paris-cite",
        "faculty_id": "ufr-mathematiques-informatique",
    }, catalogue=catalogue)
    dest = tmp_path / "assets" / "logos"
    assert sorted(p.name for p in dest.iterdir()) == [
        "faculty.jpg", "university-black.pdf", "university.png",
    ]
    assert (dest / "university.png").read_bytes() == PNG
    assert (result.university, result.faculty) == ("university.png", "faculty.jpg")
    assert result.warnings == []


def test_component_without_logo_uses_the_university_alone(catalogue, tmp_path):
    result = install_project_logos(tmp_path, {
        "university_id": "universite-paris-cite", "faculty_id": "faculte-de-sante",
    }, catalogue=catalogue)
    assert result.university == "university.png" and result.faculty is None


def test_legacy_free_text_university_is_recognised(catalogue, tmp_path):
    result = install_project_logos(tmp_path, {
        "university": "Université Paris Cité", "faculty": "UFR Maths-Info",
    }, catalogue=catalogue)
    assert (result.university, result.faculty) == ("university.png", "faculty.jpg")


def test_unknown_id_warns(catalogue, tmp_path):
    result = install_project_logos(tmp_path, {"university_id": "nowhere"}, catalogue=catalogue)
    assert result.files == [] and "nowhere" in result.warnings[0]


def test_no_catalogue_never_fails(tmp_path):
    # conftest points the catalogue at a file that doesn't exist.
    result = install_project_logos(tmp_path, {"university_id": "universite-paris-cite"})
    assert result.files == [] and "No institution logo added" in result.warnings[0]


def test_empty_profile_adds_nothing(tmp_path):
    result = install_project_logos(tmp_path, {})
    assert result.files == [] and result.warnings == []
    assert (tmp_path / "assets" / "logos").is_dir()


def test_custom_logos_are_copied_and_one_becomes_companylogo(tmp_path):
    custom = logos.default_custom_logos_dir()
    custom.mkdir(parents=True)
    (custom / "acme.png").write_bytes(PNG)
    (custom / "notes.txt").write_text("not a logo")
    (custom / "drawing.svg").write_text("<svg/>")
    result = install_project_logos(tmp_path / "p", {})
    assert result.files == ["acme.png"] and result.company == "acme.png"


def test_company_logo_preference_and_custom_folder(tmp_path):
    folder = tmp_path / "brand"
    folder.mkdir()
    (folder / "a.png").write_bytes(PNG)
    (folder / "b.pdf").write_bytes(PDF)
    profile = {"custom_logos_dir": str(folder), "company_logo": "b.pdf"}
    result = install_project_logos(tmp_path / "p", profile)
    assert sorted(result.files) == ["a.png", "b.pdf"] and result.company == "b.pdf"
    # Two logos and no preference: no guess.
    del profile["company_logo"]
    assert install_project_logos(tmp_path / "q", profile).company is None


def test_unsafe_custom_name_is_copied_but_not_used_as_companylogo(tmp_path):
    custom = logos.default_custom_logos_dir()
    custom.mkdir(parents=True)
    (custom / "my logo{1}.png").write_bytes(PNG)
    result = install_project_logos(tmp_path, {})
    assert result.files == ["my logo{1}.png"] and result.company is None
    assert "rename" in result.warnings[0]


def test_custom_logo_add_and_remove(tmp_path):
    source = tmp_path / "acme.pdf"
    source.write_bytes(PDF)
    target = logos.add_custom_logo(source)
    assert target.parent == logos.default_custom_logos_dir()
    with pytest.raises(FileExistsError):
        logos.add_custom_logo(source)
    svg = tmp_path / "x.svg"
    svg.write_text("<svg/>")
    with pytest.raises(ValueError, match="SVG"):
        logos.add_custom_logo(svg)
    logos.remove_custom_logo("acme.pdf")
    assert not target.exists()
    with pytest.raises(ValueError):
        logos.remove_custom_logo("../profile.toml")


# ── Project creation ──────────────────────────────────────────────────────


def test_create_project_uses_the_profile_logos(catalogue_dir, tmp_path):
    from latex_forge.profile import save_profile
    from latex_forge.project import create_project

    save_profile({
        "university_id": "universite-paris-cite",
        "faculty_id": "ufr-mathematiques-informatique",
    })
    target, _ = create_project("rapport", "project-report-fr", tmp_path)
    metadata = (target / "frontmatter" / "metadata.tex").read_text(encoding="utf-8")
    assert r"\newcommand{\universitylogo}{university.png}" in metadata
    assert r"\newcommand{\facultylogo}{faculty.jpg}" in metadata
    assert (target / "assets" / "logos" / "faculty.jpg").is_file()


def test_create_project_without_profile_has_no_institution_logo(tmp_path):
    from latex_forge.project import create_project

    for template in ("project-report-en", "project-report-fr", "research"):
        target, _ = create_project(template, template, tmp_path)
        assert [p.name for p in (target / "assets" / "logos").iterdir()] == [".gitkeep"]
        tex = "".join(p.read_text(encoding="utf-8") for p in target.rglob("*.tex"))
        assert "Paris Cite" not in tex and "Paris Cité" not in tex


def test_create_project_reports_logo_warnings(tmp_path):
    from latex_forge.profile import save_profile
    from latex_forge.project import create_project

    save_profile({"university_id": "universite-paris-cite"})
    seen = []
    create_project("p", "blank", tmp_path, on_warning=seen.append)
    assert seen and "No institution logo added" in seen[0]


# ── `latex-forge logo` ────────────────────────────────────────────────────


def test_cli_search_json(catalogue_dir, capsys):
    assert main(["logo", "search", "paris", "cite", "--json"]) == 0
    hits = json.loads(capsys.readouterr().out)
    assert hits[0] == {
        "ref": "universite-paris-cite",
        "label": "Université Paris Cité",
        "institution": "universite-paris-cite",
        "component": None,
    }


def test_cli_list_json_has_logo_urls(catalogue_dir, capsys):
    assert main(["logo", "list", "--city", "paris", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    upc = next(i for i in data["institutions"] if i["id"] == "universite-paris-cite")
    assert upc["logos"][0]["url"].startswith("file://")
    assert upc["components"][0]["ref"] == "universite-paris-cite/ufr-mathematiques-informatique"


def test_cli_show_unknown_suggests(catalogue_dir, capsys):
    assert main(["logo", "show", "universite-paris"]) == 1
    err = capsys.readouterr().err
    assert "Unknown institution: 'universite-paris'" in err and "universite-paris-cite" in err


def test_cli_catalogue_unavailable(capsys):
    assert main(["logo", "list"]) == 1
    assert "Logo catalogue unavailable" in capsys.readouterr().err


def test_cli_use_updates_the_profile(catalogue_dir, capsys):
    from latex_forge.profile import load_profile, save_profile

    save_profile({"first_name": "Ada", "university": "Old"})
    assert main(["logo", "use", "universite-paris-cite/ufr-mathematiques-informatique"]) == 0
    profile = load_profile()
    assert profile["university_id"] == "universite-paris-cite"
    assert profile["university"] == "Université Paris Cité"
    assert profile["faculty"] == "UFR de Mathématiques et Informatique"
    assert profile["first_name"] == "Ada"

    assert main(["logo", "use", "sorbonne-universite"]) == 0
    profile = load_profile()
    assert profile["faculty_id"] == "" and profile["faculty"] == ""

    assert main(["logo", "use", "--none"]) == 0
    assert load_profile()["university_id"] == ""


def test_cli_add_switches_institution(catalogue_dir, tmp_path, capsys):
    from latex_forge.project import create_project

    target, _ = create_project("p", "project-report-en", tmp_path)
    assert main(["logo", "add", "universite-paris-cite/ufr-mathematiques-informatique",
                 "--project", str(target)]) == 0
    assert "faculty.jpg" in capsys.readouterr().out
    assert main(["logo", "add", "sorbonne-universite", "--project", str(target), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["files"] == ["university.png"] and report["faculty"] is None
    names = sorted(p.name for p in (target / "assets" / "logos").iterdir())
    assert names == [".gitkeep", "university.png"]  # Paris Cité's logos are gone
    metadata = (target / "frontmatter" / "metadata.tex").read_text(encoding="utf-8")
    assert r"\newcommand{\facultylogo}{}" in metadata


def test_cli_custom_commands(tmp_path, capsys):
    logo = tmp_path / "brand.png"
    logo.write_bytes(PNG)
    assert main(["logo", "custom", "add", str(logo)]) == 0
    capsys.readouterr()
    assert main(["logo", "custom", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [x["name"] for x in listed["logos"]] == ["brand.png"]
    assert main(["logo", "custom", "remove", "brand.png"]) == 0
    assert main(["logo", "custom", "remove", "brand.png"]) == 1


def test_cli_update_downloads_changed_index(remote, capsys):
    load_catalogue()
    remote["files"][remote["base"] + "logos.json"] = (
        b'{"institutions": [{"id": "new", "name": "New institution"}]}'
    )
    remote["etag"] = '"v2"'
    assert main(["logo", "update"]) == 0
    assert len(remote["requests"]) == 2
    assert remote["requests"][-1][0]["If-none-match"] == '"v1"'
    assert remote["requests"][-1][1] == logos._HTTP_TIMEOUT_SECONDS
    assert capsys.readouterr() == ("Logo catalogue updated: 1 institution.\n", "")


def test_cli_update_reports_unchanged_index(remote, capsys):
    load_catalogue()
    assert main(["logo", "update"]) == 0
    assert len(remote["requests"]) == 2
    assert capsys.readouterr() == ("Logo catalogue already up to date: 2 institutions.\n", "")


def test_cli_update_fails_offline_with_cache(remote, capsys):
    load_catalogue()
    cache_file = remote["cache_file"]
    old = time.time() - 86400
    os.utime(cache_file, (old, old))
    cache_date = datetime.fromtimestamp(cache_file.stat().st_mtime)
    remote["offline"] = True

    assert main(["logo", "update"]) == 1
    assert capsys.readouterr() == (
        "",
        f"Could not update the logo catalogue (Cannot reach {remote['base']}logos.json: offline). "
        f"Using the copy from {cache_date:%Y-%m-%d %H:%M}: 2 institutions.\n",
    )


def test_cli_update_fails_without_network_or_cache(remote, capsys):
    remote["offline"] = True
    assert main(["logo", "update"]) == 1
    assert capsys.readouterr() == (
        "",
        "Logo catalogue unavailable: Cannot load the logo catalogue: "
        f"Cannot reach {remote['base']}logos.json: offline\n",
    )


def test_cli_update_reads_local_index_without_cache(remote, catalogue_dir, capsys):
    assert main(["logo", "update"]) == 0
    assert capsys.readouterr() == ("Logo catalogue up to date: 2 institutions.\n", "")
    assert remote["requests"] == []
    assert not logos.logos_home().exists()


def test_cli_search_text_output(catalogue_dir, capsys):
    assert main(["logo", "search", "maths"]) == 0
    out = capsys.readouterr().out
    assert "universite-paris-cite/ufr-mathematiques-informatique" in out
    assert "latex-forge logo use <ref>" in out

    assert main(["logo", "search", "nowhere"]) == 0
    out = capsys.readouterr().out
    assert "No institution found." in out
    assert "logo-request.yml" in out


def test_cli_list_text_output(catalogue_dir, capsys):
    assert main(["logo", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[0] == "sorbonne-universite"  # sorted by name
    upc = next(line for line in lines if "universite-paris-cite" in line)
    assert upc.endswith("Université Paris Cité — Paris  (2 components)")
    assert "component" not in next(line for line in lines if "sorbonne-universite" in line)

    assert main(["logo", "list", "--city", "Lyon"]) == 0
    assert "No institution in the catalogue matches." in capsys.readouterr().out


def test_cli_show_text_output(catalogue_dir, capsys):
    assert main(["logo", "show", "universite-paris-cite"]) == 0
    out = capsys.readouterr().out
    assert "Université Paris Cité  [universite-paris-cite]" in out
    assert "Location  Paris, Île-de-France, FR" in out
    assert "Website   https://u-paris.fr" in out
    assert "Logos     color (default), black" in out
    assert "universite-paris-cite/ufr-mathematiques-informatique" in out and "(own logo)" in out
    assert "universite-paris-cite/faculte-de-sante" in out and "(university logo)" in out

    assert main(["logo", "show", "universite-paris-cite/faculte-de-sante"]) == 0
    out = capsys.readouterr().out
    assert "Part of   Université Paris Cité" in out
    assert "Logos     none — Université Paris Cité's logos are used" in out


def test_cli_show_json_for_a_component(catalogue_dir, capsys):
    assert main(["logo", "show", "universite-paris-cite/ufr-mathematiques-informatique", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ref"] == "universite-paris-cite/ufr-mathematiques-informatique"
    assert data["logos"][0]["url"].startswith("file://")


def test_cli_use_unknown_ref_suggests_and_keeps_the_profile(catalogue_dir, capsys):
    from latex_forge.profile import load_profile, save_profile

    save_profile({"university_id": "sorbonne-universite"})
    assert main(["logo", "use", "paris-cite"]) == 1
    err = capsys.readouterr().err
    assert "Did you mean:" in err and "universite-paris-cite" in err
    assert load_profile()["university_id"] == "sorbonne-universite"


def test_cli_add_needs_an_existing_project(catalogue_dir, tmp_path, capsys):
    assert main(["logo", "add", "sorbonne-universite", "--project", str(tmp_path / "missing")]) == 1
    assert "Project folder not found" in capsys.readouterr().err


def test_cli_custom_text_output_and_errors(tmp_path, capsys):
    from latex_forge.profile import load_profile, save_profile

    assert main(["logo", "custom", "list"]) == 0
    assert "(none yet)" in capsys.readouterr().out

    svg = tmp_path / "brand.svg"
    svg.write_text("<svg/>", encoding="utf-8")
    png = tmp_path / "brand.png"
    png.write_bytes(PNG)
    assert main(["logo", "custom", "add", str(tmp_path / "missing.png"), str(svg), str(png)]) == 1
    captured = capsys.readouterr()
    assert "File not found" in captured.err and "Unsupported logo format '.svg'" in captured.err
    assert "Added brand.png" in captured.out  # one bad file doesn't stop the others

    assert main(["logo", "custom", "add", str(png)]) == 1
    assert "already exists" in capsys.readouterr().err

    save_profile({**load_profile(), "company_logo": "brand.png"})
    assert main(["logo", "custom", "list"]) == 0
    assert "brand.png  (main, \\companylogo)" in capsys.readouterr().out


# ── `profile set` pickers ─────────────────────────────────────────────────


def _asker(*replies):
    it = iter(replies)
    return lambda prompt="": next(it)


def test_university_picker_selects_from_the_catalogue(catalogue):
    from latex_forge.logo_commands import prompt_faculty, prompt_university

    values = {}
    assert prompt_university(values, catalogue, _asker("paris cite", "1"))
    assert values["university_id"] == "universite-paris-cite"
    assert values["university"] == "Université Paris Cité"
    assert prompt_faculty(values, catalogue, _asker("1"))
    assert values["faculty_id"] == "ufr-mathematiques-informatique"


def test_university_picker_keeps_unknown_names(catalogue, capsys):
    from latex_forge.logo_commands import prompt_university

    values = {"university_id": "universite-paris-cite", "university": "Université Paris Cité"}
    assert prompt_university(values, catalogue, _asker("Université de Nulle Part"))
    assert values["university"] == "Université de Nulle Part"
    assert values["university_id"] == ""
    assert "Ask for it to be added" in capsys.readouterr().out


def test_university_picker_works_offline():
    from latex_forge.logo_commands import prompt_university

    values = {}
    assert prompt_university(values, None, _asker("Université Paris Cité"))
    assert values == {"university": "Université Paris Cité"}


def test_faculty_picker_matches_typed_text(catalogue):
    from latex_forge.logo_commands import prompt_faculty

    values = {"university_id": "universite-paris-cite"}
    assert prompt_faculty(values, catalogue, _asker("ufr maths-info"))
    assert values["faculty_id"] == "ufr-mathematiques-informatique"
    assert prompt_faculty(values, catalogue, _asker("Master Informatique"))
    assert values == {
        "university_id": "universite-paris-cite",
        "faculty": "Master Informatique",
        "faculty_id": "",
    }


def test_profile_set_runs_the_pickers(catalogue_dir, monkeypatch):
    from latex_forge.profile import PROFILE_SCHEMA, CATALOGUE_KEYS, load_profile

    prompted = [k for k, _, _ in PROFILE_SCHEMA if k not in CATALOGUE_KEYS]
    replies = []
    for key in prompted:
        if key == "university":
            replies += ["sorbonne", "1"]
        else:
            replies.append("")
    it = iter(replies)
    monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))
    assert main(["profile", "set"]) == 0
    assert load_profile()["university_id"] == "sorbonne-universite"


# ── Profile file ──────────────────────────────────────────────────────────


def test_save_profile_keeps_unknown_keys():
    from latex_forge.profile import load_profile, save_profile

    save_profile({"first_name": "Ada", "future_field": "kept"})
    assert load_profile()["future_field"] == "kept"


def test_logo_file_names_are_not_latex_escaped(tmp_path):
    from latex_forge.logos import InstalledLogos
    from latex_forge.profile import apply_profile_to_project

    (tmp_path / "frontmatter").mkdir()
    (tmp_path / "frontmatter" / "metadata.tex").write_text(
        "\\newcommand{\\companylogo}{}\n", encoding="utf-8")
    apply_profile_to_project(tmp_path, "x", {}, logos=InstalledLogos(company="acme_logo.png"))
    assert "{acme_logo.png}" in (tmp_path / "frontmatter" / "metadata.tex").read_text()
