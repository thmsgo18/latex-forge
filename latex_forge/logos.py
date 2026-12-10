"""Institution logo catalogue: browse it, cache it, put logos into projects.

The catalogue lives in the gallery repository: one folder per institution
under ``logos/<country>/<institution-id>/`` and a generated index,
``logos.json``, at the repository root. Each institution lists its logo
files (one per variant: color, black, white) and its components (UFR,
faculties, institutes, IUT...), which may have logos of their own.

The user picks an institution and a component in their profile
(``university_id`` / ``faculty_id``). When a project is created, the matching
logos are copied into its ``assets/logos/`` folder under stable names
(``university.png``, ``university-black.pdf``, ``faculty.png``...), together
with the user's own logos from their custom logos folder, so the template
placeholders ``\\universitylogo``, ``\\facultylogo`` and ``\\companylogo``
can point at them.

The index and the logo files are downloaded on demand and cached under
``~/.latex-forge/logos/catalogue/``. Every network failure degrades to the
cache, then to "no logo": a logo must never make project creation fail.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

# Index of the catalogue published by the gallery. Logo paths in the index
# are relative to the folder that contains it.
LOGOS_INDEX_URL = (
    "https://raw.githubusercontent.com/thmsgo18/latex-forge-gallery/main/logos.json"
)

# Overrides the index location with another URL or a local logos.json path
# (a local gallery checkout, or a test fixture).
INDEX_ENV_VAR = "LATEX_FORGE_LOGOS_INDEX"

# Match the five-minute cache of raw.githubusercontent.com.
INDEX_CHECK_INTERVAL_SECONDS = 300

_HTTP_TIMEOUT_SECONDS = 15
_INDEX_CHECK_TIMEOUT_SECONDS = 5

VARIANTS = ("color", "black", "white")

# Formats every LaTeX engine can include without external converters.
IMAGE_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg")

# File names that can be written verbatim inside \includegraphics{...}.
_SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class CatalogueError(Exception):
    """The logo catalogue could not be loaded, or a logo could not be fetched."""


# ── Locations ─────────────────────────────────────────────────────────────


def logos_home() -> Path:
    """Root of everything logo-related in the user's latex-forge folder."""
    return Path.home() / ".latex-forge" / "logos"


def default_custom_logos_dir() -> Path:
    """Where the user's own logos live unless the profile points elsewhere."""
    return logos_home() / "custom"


def custom_logos_dir(profile: dict[str, str] | None = None) -> Path:
    """The custom logos folder from *profile*, or the default one."""
    configured = (profile or {}).get("custom_logos_dir", "").strip()
    if configured:
        return Path(configured).expanduser()
    return default_custom_logos_dir()


def _index_source() -> str:
    return os.environ.get(INDEX_ENV_VAR, "").strip() or LOGOS_INDEX_URL


def _is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def _cache_dir_for(source: str) -> Path:
    """Cache folder of one index source, so two sources never mix their files."""
    if source == LOGOS_INDEX_URL:
        return logos_home() / "catalogue"
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
    return logos_home() / "catalogue-sources" / digest


# ── Data model ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Logo:
    """One logo file of an institution or a component."""

    variant: str
    path: str
    sha256: str = ""
    default: bool = False

    @property
    def suffix(self) -> str:
        return PurePosixPath(self.path).suffix.lower()


@dataclass(frozen=True)
class Component:
    """A component of an institution: UFR, faculty, institute, IUT..."""

    id: str
    name: str
    type: str = ""
    aliases: tuple[str, ...] = ()
    logos: tuple[Logo, ...] = ()


@dataclass(frozen=True)
class Institution:
    """A university or a school, with its logos and its components."""

    id: str
    name: str
    short_name: str = ""
    type: str = ""
    country: str = ""
    city: str = ""
    region: str = ""
    website: str = ""
    source: str = ""
    aliases: tuple[str, ...] = ()
    logos: tuple[Logo, ...] = ()
    components: tuple[Component, ...] = ()

    def component(self, component_id: str) -> Component | None:
        for comp in self.components:
            if comp.id == component_id:
                return comp
        return None

    def match_component(self, name: str) -> Component | None:
        """Return the only component whose name, id or alias equals *name*."""
        return _unique_match(name, self.components, _component_keys)


def _institution_keys(inst: Institution) -> list[str]:
    return [k for k in (inst.name, inst.short_name, inst.id, *inst.aliases) if k]


def _component_keys(comp: Component) -> list[str]:
    return [k for k in (comp.name, comp.id, *comp.aliases) if k]


@dataclass(frozen=True)
class SearchHit:
    """A search result: an institution, or one of its components."""

    institution: Institution
    component: Component | None
    score: int

    @property
    def ref(self) -> str:
        return logo_ref(self.institution, self.component)

    @property
    def label(self) -> str:
        if self.component is None:
            return self.institution.name
        return f"{self.component.name} — {self.institution.name}"


def logo_ref(institution: Institution, component: Component | None = None) -> str:
    """The reference users type: ``<institution>`` or ``<institution>/<component>``."""
    if component is None:
        return institution.id
    return f"{institution.id}/{component.id}"


@dataclass
class Catalogue:
    """The parsed logo index, plus where its files can be fetched from."""

    institutions: list[Institution]
    source: str
    base: str
    generated: str = ""

    @property
    def is_local(self) -> bool:
        return not _is_url(self.base)

    def institution(self, institution_id: str) -> Institution | None:
        for inst in self.institutions:
            if inst.id == institution_id:
                return inst
        return None

    def resolve(self, ref: str) -> tuple[Institution, Component | None]:
        """Resolve ``<institution>`` or ``<institution>/<component>``.

        Raises ``KeyError`` with a readable message when nothing matches.
        """
        inst_id, _, comp_id = ref.strip().strip("/").partition("/")
        inst = self.institution(inst_id)
        if inst is None:
            raise KeyError(f"Unknown institution: {inst_id!r}")
        if not comp_id:
            return inst, None
        comp = inst.component(comp_id)
        if comp is None:
            raise KeyError(f"Unknown component of {inst.id}: {comp_id!r}")
        return inst, comp

    def match_institution(self, name: str) -> Institution | None:
        """Return the only institution whose name, short name, id or alias equals *name*.

        Used to recognise a university typed by hand in an older profile; an
        ambiguous or approximate name matches nothing rather than the wrong
        institution.
        """
        return _unique_match(name, self.institutions, _institution_keys)

    def search(self, query: str, limit: int | None = 20) -> list[SearchHit]:
        """Institutions and components matching *query*, best matches first.

        Matching ignores case, accents and punctuation; every word of the
        query must start a word of the name, short name, id or an alias.
        A component also matches on "<institution> <component>", so
        ``paris cite maths`` finds the UFR of mathematics of Paris Cité.
        """
        query_norm = normalize_name(query)
        if not query_norm:
            hits = [SearchHit(inst, None, 0) for inst in self.institutions]
            hits.sort(key=lambda h: normalize_name(h.institution.name))
            return hits[:limit] if limit else hits

        tokens = query_norm.split()
        hits = []
        for inst in self.institutions:
            inst_keys = _institution_keys(inst)
            score = _score(query_norm, tokens, inst_keys)
            if score:
                hits.append(SearchHit(inst, None, score))
            for comp in inst.components:
                comp_keys = _component_keys(comp)
                combined = [f"{i} {c}" for i in inst_keys for c in comp_keys]
                comp_score = max(
                    _score(query_norm, tokens, comp_keys),
                    _score(query_norm, tokens, combined),
                )
                if comp_score:
                    hits.append(SearchHit(inst, comp, comp_score))

        hits.sort(key=lambda h: (
            -h.score,
            h.component is not None,
            normalize_name(h.institution.name),
            normalize_name(h.component.name) if h.component else "",
        ))
        return hits[:limit] if limit else hits


# ── Text matching ─────────────────────────────────────────────────────────


def normalize_name(text: str) -> str:
    """Lowercase, strip accents, turn punctuation into spaces."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", no_accents.lower()).split())


def _score(query_norm: str, tokens: list[str], keys: list[str]) -> int:
    best = 0
    for key in keys:
        key_norm = normalize_name(key)
        if not key_norm:
            continue
        if key_norm == query_norm:
            return 100
        key_tokens = key_norm.split()
        if all(any(kt.startswith(qt) for kt in key_tokens) for qt in tokens):
            best = max(best, 70 if key_norm.startswith(query_norm) else 50)
    return best


def _unique_match(name, items, keys_of):
    wanted = normalize_name(name)
    if not wanted:
        return None
    found = [item for item in items if wanted in {normalize_name(k) for k in keys_of(item)}]
    return found[0] if len(found) == 1 else None


# ── Parsing ───────────────────────────────────────────────────────────────


def _parse_logos(raw: object) -> tuple[Logo, ...]:
    logos = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path", ""))
        variant = str(entry.get("variant", ""))
        posix = PurePosixPath(path)
        # A path must stay inside the catalogue: never absolute, never "..".
        if (not path or posix.is_absolute() or ".." in posix.parts
                or "\\" in path or variant not in VARIANTS
                or posix.suffix.lower() not in IMAGE_SUFFIXES):
            continue
        logos.append(Logo(
            variant=variant,
            path=path,
            sha256=str(entry.get("sha256", "")),
            default=bool(entry.get("default", False)),
        ))
    return tuple(logos)


def _str_tuple(raw: object) -> tuple[str, ...]:
    return tuple(str(x) for x in raw) if isinstance(raw, list) else ()


def parse_index(data: dict, *, source: str, base: str) -> Catalogue:
    """Build a :class:`Catalogue` from the parsed ``logos.json``.

    Entries without an id or a name are skipped, so a partly broken index
    still yields every usable institution.
    """
    if not isinstance(data, dict) or not isinstance(data.get("institutions"), list):
        raise CatalogueError("Invalid logo index: no 'institutions' list.")

    institutions = []
    for raw in data["institutions"]:
        if not isinstance(raw, dict) or not raw.get("id") or not raw.get("name"):
            continue
        components = []
        raw_components = raw.get("components")
        for comp in raw_components if isinstance(raw_components, list) else []:
            if not isinstance(comp, dict) or not comp.get("id") or not comp.get("name"):
                continue
            components.append(Component(
                id=str(comp["id"]),
                name=str(comp["name"]),
                type=str(comp.get("type", "")),
                aliases=_str_tuple(comp.get("aliases")),
                logos=_parse_logos(comp.get("logos")),
            ))
        institutions.append(Institution(
            id=str(raw["id"]),
            name=str(raw["name"]),
            short_name=str(raw.get("short_name", "")),
            type=str(raw.get("type", "")),
            country=str(raw.get("country", "")),
            city=str(raw.get("city", "")),
            region=str(raw.get("region", "")),
            website=str(raw.get("website", "")),
            source=str(raw.get("source", "")),
            aliases=_str_tuple(raw.get("aliases")),
            logos=_parse_logos(raw.get("logos")),
            components=tuple(components),
        ))
    return Catalogue(
        institutions=institutions,
        source=source,
        base=base,
        generated=str(data.get("generated", "")),
    )


# ── Loading and fetching ──────────────────────────────────────────────────


def _http_get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "latex-forge"})
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise CatalogueError(f"HTTP {exc.code} while downloading {url}") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise CatalogueError(f"Cannot reach {url}: {reason}") from exc


def _http_get_index(
    url: str, *, etag: str | None, last_modified: str | None, timeout: int,
) -> tuple[bytes | None, str | None, str | None]:
    """Return the index and its validators, with a None body for HTTP 304."""
    headers = {"User-Agent": "latex-forge"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise CatalogueError(f"HTTP {response.status} while downloading {url}")
            return (
                response.read(),
                response.headers.get("ETag"),
                response.headers.get("Last-Modified"),
            )
    except urllib.error.HTTPError as exc:
        # urllib delivers 304 as an exception, even for a conditional GET.
        exc.close()
        if exc.code == 304:
            return None, None, None
        raise CatalogueError(f"HTTP {exc.code} while downloading {url}") from exc
    except (OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        raise CatalogueError(f"Cannot reach {url}: {reason}") from exc


def _umask() -> int:
    """The process umask (reading it means setting it, so put it back)."""
    mask = os.umask(0)
    os.umask(mask)
    return mask


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        # mkstemp creates owner-only files; give the usual permissions, since
        # logos are copied from the cache into projects with their mode.
        os.chmod(tmp_name, 0o666 & ~_umask())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class CatalogueRefresh:
    """Outcome of checking the index, including any cached copy used on failure."""

    catalogue: Catalogue
    status: Literal["updated", "unchanged", "fallback", "cached", "local"]
    cache_date: datetime | None = None
    reason: str = ""


def _read_index_metadata(
    path: Path, digest: str,
) -> tuple[float | None, str | None, str | None]:
    """Read the last check and validators associated with these cached bytes."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None, None
    # The index and sidecar are replaced separately. Ignore metadata if a
    # reader observes them between writes or two checks finish concurrently.
    if isinstance(data, dict) and data.get("sha256") == digest:
        checked_at = data.get("checked_at")
        etag = data.get("etag")
        last_modified = data.get("last_modified")
        if (type(checked_at) in (float, int) and 0 <= checked_at < float("inf")
                and all(value is None or (
                    isinstance(value, str) and value.isprintable()
                    and all(ord(char) < 256 for char in value)
                ) for value in (etag, last_modified))):
            return checked_at, etag, last_modified
    return None, None, None


def load_catalogue(*, refresh: bool = False) -> Catalogue:
    """Load the catalogue, silently using a cached copy if a check fails."""
    return _load_catalogue(refresh=refresh).catalogue


def refresh_catalogue() -> CatalogueRefresh:
    """Check for an index update immediately and report what happened."""
    return _load_catalogue(refresh=True)


def _load_catalogue(*, refresh: bool) -> CatalogueRefresh:
    source = _index_source()

    if not _is_url(source):
        path = Path(source).expanduser()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CatalogueError(f"Cannot read the logo index {path}: {exc}") from exc
        catalogue = parse_index(data, source=source, base=str(path.parent.resolve()))
        return CatalogueRefresh(catalogue, "local")

    cache_file = _cache_dir_for(source) / "logos.json"
    metadata_file = cache_file.with_suffix(".meta.json")
    base = source.rsplit("/", 1)[0] + "/"
    cached = None
    cache_date = None
    digest = ""
    try:
        with cache_file.open("rb") as fh:
            payload = fh.read()
            mtime = os.fstat(fh.fileno()).st_mtime
        cached = parse_index(json.loads(payload.decode("utf-8")), source=source, base=base)
        cache_date = datetime.fromtimestamp(mtime)
        digest = hashlib.sha256(payload).hexdigest()
    except (CatalogueError, OSError, ValueError):
        pass  # An unreadable cache needs a full download.

    checked_at, etag, last_modified = None, None, None
    if cached is not None:
        checked_at, etag, last_modified = _read_index_metadata(metadata_file, digest)
    if (
        cached is not None
        and not refresh
        and checked_at is not None
        and 0 <= time.time() - checked_at < INDEX_CHECK_INTERVAL_SECONDS
    ):
        return CatalogueRefresh(cached, "cached", cache_date)

    timeout = _HTTP_TIMEOUT_SECONDS if refresh else _INDEX_CHECK_TIMEOUT_SECONDS
    try:
        payload, new_etag, new_last_modified = _http_get_index(
            source, etag=etag, last_modified=last_modified, timeout=timeout,
        )
        if payload is None:
            if cached is None:
                raise CatalogueError(f"HTTP 304 without a cached logo index from {source}")
            result = CatalogueRefresh(cached, "unchanged", cache_date)
        else:
            catalogue = parse_index(json.loads(payload.decode("utf-8")), source=source, base=base)
            _write_atomic(cache_file, payload)
            digest = hashlib.sha256(payload).hexdigest()
            etag, last_modified = new_etag, new_last_modified
            result = CatalogueRefresh(catalogue, "updated")
    except (CatalogueError, OSError, ValueError) as exc:
        if cached is None:
            raise CatalogueError(f"Cannot load the logo catalogue: {exc}") from exc
        result = CatalogueRefresh(cached, "fallback", cache_date, str(exc))

    # Record failed attempts too, so offline commands avoid repeated waits.
    try:
        _write_atomic(metadata_file, json.dumps({
            "checked_at": time.time(),
            "sha256": digest,
            "etag": etag,
            "last_modified": last_modified,
        }).encode("utf-8"))
    except OSError:
        pass  # A usable index can still be returned if metadata cannot be saved.
    return result


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def logo_url(catalogue: Catalogue, logo: Logo) -> str:
    """Where *logo* can be displayed from: an https URL, or a file URI."""
    if catalogue.is_local:
        return (Path(catalogue.base) / logo.path).resolve().as_uri()
    return catalogue.base + logo.path


def fetch_logo(catalogue: Catalogue, logo: Logo) -> Path:
    """Return a local copy of *logo*, downloading it into the cache if needed.

    A downloaded file whose SHA-256 doesn't match the index is rejected, so
    a truncated or tampered download never ends up in a project.
    """
    if catalogue.is_local:
        path = Path(catalogue.base) / logo.path
        if not path.is_file():
            raise CatalogueError(f"Logo file missing from the catalogue: {path}")
        return path

    dest = _cache_dir_for(catalogue.source) / logo.path
    if dest.is_file() and (not logo.sha256 or _sha256_file(dest) == logo.sha256):
        return dest

    payload = _http_get(catalogue.base + logo.path)
    if logo.sha256 and hashlib.sha256(payload).hexdigest() != logo.sha256:
        raise CatalogueError(f"Checksum mismatch for {logo.path}; not using it.")
    _write_atomic(dest, payload)
    return dest


# ── Installing logos into a project ───────────────────────────────────────


def _target_name(prefix: str, logo: Logo) -> str:
    """``university.png`` for the default logo, ``university-black.pdf`` for the others."""
    stem = prefix if logo.default else f"{prefix}-{logo.variant}"
    return stem + logo.suffix


def _ordered(logos: tuple[Logo, ...]) -> list[Logo]:
    """Default logo first, then by variant order, so it wins name clashes."""
    return sorted(logos, key=lambda lg: (not lg.default, VARIANTS.index(lg.variant)))


@dataclass
class InstalledLogos:
    """What :func:`install_logos` and :func:`install_project_logos` copied."""

    university: str | None = None
    faculty: str | None = None
    company: str | None = None
    files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def install_logos(
    catalogue: Catalogue,
    institution: Institution,
    component: Component | None,
    dest_dir: Path,
    *,
    result: InstalledLogos | None = None,
) -> InstalledLogos:
    """Copy the logos of *institution* (and *component*) into *dest_dir*.

    The institution's logos become ``university*.<ext>`` and the
    component's ``faculty*.<ext>``. A component without logos of its own
    adds nothing: its institution's logos stand for it. Files that can't be
    fetched are reported in ``warnings`` instead of raising.
    """
    result = result or InstalledLogos()
    dest_dir.mkdir(parents=True, exist_ok=True)

    groups = [("university", institution.logos)]
    if component is not None and component.logos:
        groups.append(("faculty", component.logos))

    for prefix, logos in groups:
        for logo in _ordered(logos):
            name = _target_name(prefix, logo)
            try:
                shutil.copy2(fetch_logo(catalogue, logo), dest_dir / name)
            except (CatalogueError, OSError) as exc:
                result.warnings.append(f"Logo {logo.path} skipped: {exc}")
                continue
            if name not in result.files:
                result.files.append(name)
            # The default logo comes first; if it couldn't be fetched, the
            # next variant stands in for it.
            if getattr(result, prefix) is None:
                setattr(result, prefix, name)
    return result


def list_custom_logos(directory: Path) -> list[Path]:
    """Image files directly inside *directory*, sorted by name."""
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in IMAGE_SUFFIXES
    )


def is_safe_file_name(name: str) -> bool:
    """True when *name* can be written verbatim in ``\\includegraphics{...}``."""
    return bool(_SAFE_FILE_NAME.match(name))


def resolve_profile_selection(
    profile: dict[str, str], catalogue: Catalogue
) -> tuple[Institution | None, Component | None]:
    """The institution and component the profile points at.

    ``university_id`` / ``faculty_id`` win. Without them, the free-text
    ``university`` / ``faculty`` fields of older profiles are matched
    against names and aliases (exact matches only).
    """
    inst_id = profile.get("university_id", "").strip()
    inst = (catalogue.institution(inst_id) if inst_id
            else catalogue.match_institution(profile.get("university", "")))
    if inst is None:
        return None, None
    comp_id = profile.get("faculty_id", "").strip()
    comp = (inst.component(comp_id) if comp_id
            else inst.match_component(profile.get("faculty", "")))
    return inst, comp


def install_project_logos(
    project_dir: Path,
    profile: dict[str, str],
    *,
    catalogue: Catalogue | None = None,
) -> InstalledLogos:
    """Copy the profile's institution logos and the user's own logos into a project.

    Never raises: anything that goes wrong (offline with no cache, a missing
    file, an unknown id) is reported in ``warnings`` and the project simply
    gets fewer logos.
    """
    dest_dir = project_dir / "assets" / "logos"
    dest_dir.mkdir(parents=True, exist_ok=True)
    result = InstalledLogos()

    wants_catalogue = any(
        profile.get(key, "").strip() for key in ("university_id", "university")
    )
    if wants_catalogue:
        try:
            catalogue = catalogue or load_catalogue()
        except CatalogueError as exc:
            result.warnings.append(f"No institution logo added: {exc}")
            catalogue = None
        if catalogue is not None:
            inst, comp = resolve_profile_selection(profile, catalogue)
            if inst is not None:
                install_logos(catalogue, inst, comp, dest_dir, result=result)
            elif profile.get("university_id", "").strip():
                result.warnings.append(
                    f"Unknown institution in your profile: {profile['university_id']!r} "
                    "(see `latex-forge logo search`)."
                )

    custom_dir = custom_logos_dir(profile)
    copied_custom = []
    for path in list_custom_logos(custom_dir):
        target = dest_dir / path.name
        if path.name in result.files:
            result.warnings.append(
                f"Custom logo {path.name} skipped: an institution logo has that name."
            )
            continue
        try:
            shutil.copy2(path, target)
        except OSError as exc:
            result.warnings.append(f"Custom logo {path.name} skipped: {exc}")
            continue
        result.files.append(path.name)
        copied_custom.append(path.name)

    preferred = profile.get("company_logo", "").strip()
    if preferred and preferred in copied_custom:
        candidate = preferred
    elif len(copied_custom) == 1:
        candidate = copied_custom[0]
    else:
        candidate = None
    if candidate and is_safe_file_name(candidate):
        result.company = candidate
    elif candidate:
        result.warnings.append(
            f"\\companylogo not set: rename {candidate!r} with only letters, "
            "digits, dots, dashes and underscores."
        )

    return result


def add_custom_logo(source: Path, profile: dict[str, str] | None = None) -> Path:
    """Copy *source* into the custom logos folder and return the new path.

    Raises ``ValueError`` for an unsupported format and ``FileExistsError``
    when a logo with that name is already there.
    """
    if not source.is_file():
        raise FileNotFoundError(f"File not found: {source}")
    if source.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(
            f"Unsupported logo format {source.suffix!r}: use "
            + ", ".join(IMAGE_SUFFIXES)
            + " (convert an SVG to PDF first)."
        )
    directory = custom_logos_dir(profile)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / source.name
    if target.exists():
        raise FileExistsError(f"A custom logo named {source.name} already exists.")
    shutil.copy2(source, target)
    return target


def remove_custom_logo(name: str, profile: dict[str, str] | None = None) -> Path:
    """Delete the custom logo *name* (a file name, not a path)."""
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError(f"Invalid logo name: {name!r}")
    target = custom_logos_dir(profile) / name
    if not target.is_file():
        raise FileNotFoundError(f"No custom logo named {name}.")
    target.unlink()
    return target


# ── JSON views (used by --json and the VS Code extension) ─────────────────


def _logo_json(catalogue: Catalogue, logo: Logo) -> dict:
    return {
        "variant": logo.variant,
        "default": logo.default,
        "format": logo.suffix.lstrip("."),
        "url": logo_url(catalogue, logo),
    }


def component_json(catalogue: Catalogue, inst: Institution, comp: Component) -> dict:
    return {
        "id": comp.id,
        "ref": logo_ref(inst, comp),
        "name": comp.name,
        "type": comp.type,
        "aliases": list(comp.aliases),
        "logos": [_logo_json(catalogue, lg) for lg in _ordered(comp.logos)],
    }


def institution_json(catalogue: Catalogue, inst: Institution) -> dict:
    return {
        "id": inst.id,
        "ref": inst.id,
        "name": inst.name,
        "short_name": inst.short_name,
        "type": inst.type,
        "country": inst.country,
        "city": inst.city,
        "region": inst.region,
        "website": inst.website,
        "aliases": list(inst.aliases),
        "logos": [_logo_json(catalogue, lg) for lg in _ordered(inst.logos)],
        "components": [component_json(catalogue, inst, c) for c in inst.components],
    }
