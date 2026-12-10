"""``latex-forge logo ...`` commands and the logo pickers of ``profile set``.

Kept apart from ``cli.py``: this module owns the argument parser of the
``logo`` command group, its handlers, and the interactive University /
Faculty prompts that ``profile set`` delegates to.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Callable

from .logos import (
    Catalogue,
    CatalogueError,
    Component,
    Institution,
    InstalledLogos,
    SearchHit,
    add_custom_logo,
    component_json,
    custom_logos_dir,
    install_logos,
    institution_json,
    list_custom_logos,
    load_catalogue,
    logo_ref,
    normalize_name,
    refresh_catalogue,
    remove_custom_logo,
)

# Where people ask for their institution to be added to the catalogue.
LOGO_REQUEST_URL = (
    "https://github.com/thmsgo18/latex-forge-gallery/issues/new?template=logo-request.yml"
)

# Logo files `logo add` owns in a project: replaced when the institution changes.
_MANAGED_LOGO = re.compile(r"^(university|faculty)(-(color|black|white))?\.(pdf|png|jpe?g)$")


# ── Parser ────────────────────────────────────────────────────────────────


def _json_flag(parser: argparse.ArgumentParser, what: str) -> None:
    parser.add_argument(
        "--json", action="store_true", dest="json_output", help=f"Output {what} as JSON."
    )


def add_logo_parser(subparsers) -> None:
    """Register the ``logo`` command group on the main parser's *subparsers*."""
    logo_parser = subparsers.add_parser(
        "logo",
        help="Browse the institution logo catalogue and manage your own logos.",
        description=(
            "Institution logos (universities, UFR, faculties...) come from the "
            "latex-forge gallery. Pick yours once with `latex-forge logo use` or "
            "`latex-forge profile set`: every new project then gets them in "
            "assets/logos/, together with your own logos (`latex-forge logo custom`)."
        ),
    )
    logo_sub = logo_parser.add_subparsers(dest="logo_command", required=True)

    search = logo_sub.add_parser("search", help="Search institutions and their components.")
    search.add_argument("query", nargs="+", help="Name, short name or alias (e.g. paris cite maths).")
    search.add_argument("--limit", type=int, default=20, help="Maximum number of results (default: 20).")
    _json_flag(search, "the results")

    lst = logo_sub.add_parser("list", help="List the institutions of the catalogue.")
    lst.add_argument("--country", default=None, help="Two-letter country code (e.g. fr).")
    lst.add_argument("--city", default=None, help="City (e.g. Paris).")
    _json_flag(lst, "the catalogue")

    show = logo_sub.add_parser("show", help="Show an institution's logos and components.")
    show.add_argument("ref", help="Institution id, or <institution>/<component>.")
    _json_flag(show, "the institution")

    add = logo_sub.add_parser(
        "add",
        help="Put an institution's logos into a project (and point its title page at them).",
    )
    add.add_argument("ref", help="Institution id, or <institution>/<component>.")
    add.add_argument(
        "--project", type=Path, default=None,
        help="Project folder (default: current directory).",
    )
    _json_flag(add, "the copied files")

    use = logo_sub.add_parser(
        "use",
        help="Choose your institution in your profile, for every new project.",
    )
    target = use.add_mutually_exclusive_group(required=True)
    target.add_argument("ref", nargs="?", help="Institution id, or <institution>/<component>.")
    target.add_argument("--none", action="store_true", help="Stop adding institution logos.")

    logo_sub.add_parser("update", help="Check for a catalogue update now.")

    custom = logo_sub.add_parser("custom", help="Manage your own logos, added to every project.")
    custom_sub = custom.add_subparsers(dest="custom_command", required=True)
    c_list = custom_sub.add_parser("list", help="List your own logos.")
    _json_flag(c_list, "your logos")
    c_add = custom_sub.add_parser("add", help="Copy logo files into your logos folder.")
    c_add.add_argument("files", nargs="+", type=Path, help="PDF, PNG or JPG files.")
    c_remove = custom_sub.add_parser("remove", help="Delete one of your logos.")
    c_remove.add_argument("name", help="File name of the logo (see `logo custom list`).")


# ── Helpers ───────────────────────────────────────────────────────────────


def _err(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def _load() -> Catalogue | None:
    try:
        return load_catalogue()
    except CatalogueError as exc:
        print(f"Logo catalogue unavailable: {exc}", file=sys.stderr)
        return None


def _resolve(catalogue: Catalogue, ref: str) -> tuple[Institution, Component | None] | None:
    try:
        return catalogue.resolve(ref)
    except KeyError as exc:
        print(exc.args[0] if exc.args else str(exc), file=sys.stderr)
        hits = catalogue.search(ref.replace("/", " ").replace("-", " "), limit=5)
        if hits:
            print("Did you mean:", file=sys.stderr)
            for hit in hits:
                print(f"  {hit.ref}", file=sys.stderr)
        return None


def _variants(logos) -> str:
    return ", ".join(lg.variant + (" (default)" if lg.default else "") for lg in logos) or "none"


def _print_hits(hits: list[SearchHit]) -> None:
    width = max(len(h.ref) for h in hits)
    for hit in hits:
        print(f"  {hit.ref:<{width}}  {hit.label}")


# ── Handlers ──────────────────────────────────────────────────────────────


def _cmd_search(args) -> int:
    catalogue = _load()
    if catalogue is None:
        return 1
    hits = catalogue.search(" ".join(args.query), limit=args.limit)
    if args.json_output:
        print(json.dumps([
            {
                "ref": h.ref,
                "label": h.label,
                "institution": h.institution.id,
                "component": h.component.id if h.component else None,
            }
            for h in hits
        ], indent=2, ensure_ascii=False))
        return 0
    if not hits:
        print("No institution found.")
        print(f"Ask for yours to be added: {LOGO_REQUEST_URL}")
        return 0
    _print_hits(hits)
    print()
    print("Use one in your profile:  latex-forge logo use <ref>")
    return 0


def _cmd_list(args) -> int:
    catalogue = _load()
    if catalogue is None:
        return 1
    institutions = [
        inst for inst in catalogue.institutions
        if (not args.country or inst.country.lower() == args.country.lower())
        and (not args.city or normalize_name(inst.city) == normalize_name(args.city))
    ]
    institutions.sort(key=lambda inst: normalize_name(inst.name))
    if args.json_output:
        print(json.dumps({
            "source": catalogue.source,
            "institutions": [institution_json(catalogue, inst) for inst in institutions],
        }, indent=2, ensure_ascii=False))
        return 0
    if not institutions:
        print("No institution in the catalogue matches.")
        return 0
    width = max(len(inst.id) for inst in institutions)
    for inst in institutions:
        count = len(inst.components)
        suffix = f"  ({count} component{'s' if count != 1 else ''})" if count else ""
        print(f"  {inst.id:<{width}}  {inst.name} — {inst.city}{suffix}")
    return 0


def _cmd_show(args) -> int:
    catalogue = _load()
    if catalogue is None:
        return 1
    resolved = _resolve(catalogue, args.ref)
    if resolved is None:
        return 1
    inst, comp = resolved
    if args.json_output:
        data = component_json(catalogue, inst, comp) if comp else institution_json(catalogue, inst)
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    if comp is not None:
        print(f"{comp.name}  [{logo_ref(inst, comp)}]")
        print(f"  Part of   {inst.name}")
        print(f"  Logos     {_variants(comp.logos)}"
              + ("" if comp.logos else f" — {inst.name}'s logos are used"))
        return 0
    print(f"{inst.name}  [{inst.id}]")
    location = ", ".join(x for x in (inst.city, inst.region, inst.country.upper()) if x)
    print(f"  Location  {location}")
    if inst.website:
        print(f"  Website   {inst.website}")
    print(f"  Logos     {_variants(inst.logos)}")
    if inst.components:
        print("\nComponents:")
        width = max(len(logo_ref(inst, c)) for c in inst.components)
        for c in inst.components:
            own = "own logo" if c.logos else "university logo"
            print(f"  {logo_ref(inst, c):<{width}}  {c.name}  ({own})")
    return 0


def _cmd_add(args) -> int:
    from .profile import set_logo_placeholders

    project = (args.project or Path.cwd()).resolve()
    if not project.is_dir():
        return _err(f"Project folder not found: {project}")
    catalogue = _load()
    if catalogue is None:
        return 1
    resolved = _resolve(catalogue, args.ref)
    if resolved is None:
        return 1
    inst, comp = resolved

    dest = project / "assets" / "logos"
    dest.mkdir(parents=True, exist_ok=True)
    # Switching institution: the previous one's logos must not linger
    # under the names the title page points at.
    replaced = [p.name for p in dest.iterdir() if p.is_file() and _MANAGED_LOGO.match(p.name)]
    for name in replaced:
        (dest / name).unlink()

    result: InstalledLogos = install_logos(catalogue, inst, comp, dest)
    placeholders = []
    if result.university:
        placeholders = set_logo_placeholders(project, {
            "universitylogo": result.university,
            "facultylogo": result.faculty or "",
        })

    if args.json_output:
        print(json.dumps({
            "ref": logo_ref(inst, comp),
            "files": result.files,
            "university": result.university,
            "faculty": result.faculty,
            "placeholders": placeholders,
            "warnings": result.warnings,
        }, indent=2, ensure_ascii=False))
        return 0 if result.files else 1

    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    if not result.files:
        return _err("No logo could be copied.")
    print(f"Logos of {comp.name if comp else inst.name} copied to {dest}:")
    for name in result.files:
        print(f"  {name}")
    if placeholders:
        print("frontmatter/metadata.tex updated:")
        shown = {"universitylogo": result.university, "facultylogo": result.faculty}
        for cmd in placeholders:
            print(f"  \\{cmd:<15} {shown[cmd] or '(empty: the university logo stands alone)'}")
    else:
        print("Include them with \\includegraphics{assets/logos/<file>}.")
    return 0


def _apply_selection(values: dict[str, str], inst: Institution | None, comp: Component | None) -> None:
    """Point the profile at *inst* / *comp*, keeping the name fields in step."""
    previous_inst = values.get("university_id", "")
    previous_comp = values.get("faculty_id", "")
    if inst is None:
        values["university_id"] = ""
        values["faculty_id"] = ""
        return
    values["university_id"] = inst.id
    values["university"] = inst.name
    if comp is not None:
        values["faculty_id"] = comp.id
        values["faculty"] = comp.name
    elif previous_inst != inst.id or previous_comp:
        values["faculty_id"] = ""
        if previous_comp:
            values["faculty"] = ""


def _cmd_use(args) -> int:
    from .profile import load_profile, profile_path, save_profile

    values = load_profile()
    if args.none:
        _apply_selection(values, None, None)
        save_profile(values)
        print("New projects will no longer get institution logos.")
        return 0

    catalogue = _load()
    if catalogue is None:
        return 1
    resolved = _resolve(catalogue, args.ref)
    if resolved is None:
        return 1
    inst, comp = resolved
    _apply_selection(values, inst, comp)
    save_profile(values)
    chosen = f"{comp.name} — {inst.name}" if comp else inst.name
    print(f"Profile updated ({profile_path()}): {chosen}")
    print("New projects will get its logos in assets/logos/.")
    return 0


def _cmd_update(args) -> int:
    try:
        result = refresh_catalogue()
    except CatalogueError as exc:
        return _err(f"Logo catalogue unavailable: {exc}")

    count = len(result.catalogue.institutions)
    institutions = f"{count} institution{'s' if count != 1 else ''}"
    if result.status == "fallback":
        return _err(
            f"Could not update the logo catalogue ({result.reason}). "
            f"Using the copy from {result.cache_date:%Y-%m-%d %H:%M}: {institutions}."
        )
    message = {
        "updated": "updated",
        "unchanged": "already up to date",
        "local": "up to date",
    }[result.status]
    print(f"Logo catalogue {message}: {institutions}.")
    return 0


def _cmd_custom(args) -> int:
    from .profile import load_profile

    profile = load_profile()
    directory = custom_logos_dir(profile)

    if args.custom_command == "list":
        logos = list_custom_logos(directory)
        if args.json_output:
            print(json.dumps({
                "dir": str(directory),
                "main": profile.get("company_logo", ""),
                "logos": [
                    {"name": p.name, "path": str(p), "uri": p.resolve().as_uri()} for p in logos
                ],
            }, indent=2, ensure_ascii=False))
            return 0
        print(f"Your logos — {directory}")
        if not logos:
            print("  (none yet) Add some with: latex-forge logo custom add <file>")
        for p in logos:
            marker = "  (main, \\companylogo)" if p.name == profile.get("company_logo") else ""
            print(f"  {p.name}{marker}")
        return 0

    if args.custom_command == "add":
        status = 0
        for source in args.files:
            try:
                target = add_custom_logo(source.expanduser(), profile)
            except (ValueError, FileNotFoundError, FileExistsError, OSError) as exc:
                print(str(exc), file=sys.stderr)
                status = 1
                continue
            print(f"Added {target.name} to {directory}")
        return status

    if args.custom_command == "remove":
        try:
            remove_custom_logo(args.name, profile)
        except (ValueError, FileNotFoundError, OSError) as exc:
            return _err(str(exc))
        print(f"Removed {args.name}.")
        return 0

    return 1


_HANDLERS: dict[str, Callable] = {
    "search": _cmd_search,
    "list": _cmd_list,
    "show": _cmd_show,
    "add": _cmd_add,
    "use": _cmd_use,
    "update": _cmd_update,
    "custom": _cmd_custom,
}


def run_logo_command(args) -> int:
    """Dispatch ``latex-forge logo <subcommand>``."""
    return _HANDLERS[args.logo_command](args)


# ── Pickers used by `profile set` ─────────────────────────────────────────


def _choose(ask: Callable[[str], str], prompt: str, count: int, default: int | None) -> int | None:
    """Ask for a number in 0..count; Enter gives *default*. None on EOF."""
    while True:
        try:
            answer = ask(prompt).strip()
        except (EOFError, OSError, KeyboardInterrupt):
            return None
        if not answer and default is not None:
            return default
        if answer.isdigit() and 0 <= int(answer) <= count:
            return int(answer)
        print(f"    Please enter a number between 0 and {count}.")


def prompt_university(
    values: dict[str, str],
    catalogue: Catalogue | None,
    ask: Callable[[str], str] | None = None,
) -> bool:
    """University prompt of ``profile set``, backed by the logo catalogue.

    What the user types is searched in the catalogue; picking a result sets
    both the name and ``university_id`` (and the faculty, when the result is
    a component). A name that isn't in the catalogue is kept as typed, with
    no logo. Returns False when input ends (EOF / Ctrl-C).
    """
    ask = ask or input
    current = values.get("university", "")
    try:
        answer = ask(f"  University [{current}]: " if current else "  University: ").strip()
    except (EOFError, OSError, KeyboardInterrupt):
        return False
    if not answer:
        return True

    hits = catalogue.search(answer, limit=9) if catalogue else []
    if not hits:
        if values.get("university_id") and answer != current:
            _apply_selection(values, None, None)
        values["university"] = answer
        if catalogue is not None:
            print("    Not in the logo catalogue yet: kept as typed, without a logo.")
            print(f"    Ask for it to be added: {LOGO_REQUEST_URL}")
        return True

    print("    Matches in the logo catalogue:")
    for i, hit in enumerate(hits, 1):
        print(f"      {i}. {hit.label}")
    print(f"      0. None of these: keep \"{answer}\" as typed, without a logo")
    choice = _choose(ask, f"    Choose [0-{len(hits)}, Enter = 1]: ", len(hits), default=1)
    if choice is None:
        return False
    if choice == 0:
        _apply_selection(values, None, None)
        values["university"] = answer
        return True
    hit = hits[choice - 1]
    _apply_selection(values, hit.institution, hit.component)
    return True


def prompt_faculty(
    values: dict[str, str],
    catalogue: Catalogue | None,
    ask: Callable[[str], str] | None = None,
) -> bool:
    """Faculty / UFR prompt of ``profile set``.

    When the chosen university is in the catalogue, its components are
    listed to pick from by number; typed text is matched against them and
    otherwise kept as typed. Returns False when input ends.
    """
    ask = ask or input
    current = values.get("faculty", "")
    inst_id = values.get("university_id", "")
    inst = catalogue.institution(inst_id) if (catalogue and inst_id) else None

    if inst is not None and inst.components:
        print(f"    Components of {inst.name}:")
        for i, comp in enumerate(inst.components, 1):
            own = "" if comp.logos else "  (university logo)"
            print(f"      {i}. {comp.name}{own}")
        print("      0. None (university logo only)")
        prompt = f"  Faculty / UFR — number or name [{current}]: " if current else \
            "  Faculty / UFR — number or name: "
    else:
        prompt = f"  Faculty / UFR [{current}]: " if current else "  Faculty / UFR: "

    try:
        answer = ask(prompt).strip()
    except (EOFError, OSError, KeyboardInterrupt):
        return False
    if not answer:
        return True

    if inst is not None and inst.components and answer.isdigit():
        index = int(answer)
        if index == 0:
            # A name picked from the catalogue goes with its id; a name
            # typed by hand (a program, a department...) is kept.
            if values.get("faculty_id"):
                values["faculty"] = ""
            values["faculty_id"] = ""
            return True
        if 1 <= index <= len(inst.components):
            comp = inst.components[index - 1]
            values["faculty_id"] = comp.id
            values["faculty"] = comp.name
            return True

    comp = inst.match_component(answer) if inst is not None else None
    if comp is None and inst is not None:
        hits = [h for h in catalogue.search(answer, limit=None)
                if h.institution.id == inst.id and h.component is not None]
        comp = hits[0].component if len(hits) == 1 else None
    values["faculty"] = comp.name if comp else answer
    values["faculty_id"] = comp.id if comp else ""
    return True


def load_catalogue_for_prompts() -> Catalogue | None:
    """The catalogue for ``profile set``, or None (with a note) when offline."""
    try:
        return load_catalogue()
    except CatalogueError:
        print("  (Logo catalogue unavailable: university and faculty are kept as typed.)")
        return None
