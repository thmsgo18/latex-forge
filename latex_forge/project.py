"""Core project generation: scaffold a new LaTeX project from a template.

This module implements ``latex-forge create`` (and ``rename``): copying a
template's files into a new project directory, pulling in the local style
files (``.sty``) it depends on, and writing the generated companion files
every project gets — VS Code settings, a ``.gitignore``, standalone setup
scripts, a ``GETTING_STARTED.md``, and an ``AGENTS.md`` briefing for AI
assistants.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable


# Short descriptions shown in `latex-forge list-templates` and the
# interactive template picker.
TEMPLATE_DESCRIPTIONS: dict[str, str] = {
    "blank": "Blank document — minimal pdfLaTeX starter (article class, title, one section)",
    "cv-en": "CV / résumé — education, experience, projects, involvement, skills",
    "cv-fr": "CV — formation, expérience, projets, engagement, compétences",
    "project-report-en": "Project report — ISO/IEEE (requirements, architecture, testing, bibliography, appendices)",
    "project-report-fr": "Rapport de projet — AFNOR/ISO (cahier des charges, architecture, tests, bibliographie, annexes)",
    "research": "Research article — two-column (related work, methodology, experiments, bibliography)",
}

# Build artifacts produced when *compiling* a template's own example PDF;
# never copied into a newly created project (see `should_ignore`/`copy_tree`).
LATEX_BUILD_SUFFIXES = {
    ".aux",
    ".bbl",
    ".bcf",
    ".blg",
    ".fdb_latexmk",
    ".fls",
    ".log",
    ".out",
    ".run.xml",
    ".synctex.gz",
    ".toc",
}

# OS/editor files never copied into a newly created project.
IGNORED_NAMES = {
    ".DS_Store",
}

# Matches \usepackage{...} / \RequirePackage{...} so required local style
# files (styles/packages/*.sty) can be discovered from a template's main.tex.
LOCAL_STYLE_PATTERN = re.compile(
    r"\\(?:RequirePackage|usepackage)(?:\[[^\]]*\])?\{([^}]*)\}"
)

_FORBIDDEN_NAME_CHARS = re.compile(r'[ /\\:*?"<>|]')


_ENGINE_DISPLAY = {
    "lualatex": "LuaLaTeX",
    "xelatex": "XeLaTeX",
    "pdflatex": "pdfLaTeX",
}

_ENGINE_LATEXMK_FLAG = {
    "lualatex": "-lualatex",
    "xelatex": "-xelatex",
    "pdflatex": "-pdf",
}


def _agents_templates_dir() -> Path:
    """Directory of AGENTS.md fragments assembled by `write_agents_md`."""
    return package_dir() / "agents_templates"


def _getting_started_templates_dir() -> Path:
    """Directory of GETTING_STARTED.md fragments assembled by `write_getting_started_guide`."""
    return package_dir() / "getting_started_templates"


def _read_fragment(base_dir: Path, *parts: str) -> str:
    """Read a fragment file (relative to *base_dir*) as text."""
    return base_dir.joinpath(*parts).read_text(encoding="utf-8")


def _read_fragment_if_exists(base_dir: Path, *parts: str) -> str:
    """Read a fragment file, or return "" if it has no entry for this template."""
    path = base_dir.joinpath(*parts)
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _render(template_text: str, replacements: dict[str, str]) -> str:
    """Replace every ``@@TOKEN@@`` in *template_text* with its value from *replacements*.

    Runs two passes so tokens that arrive embedded in another token's
    replacement value (e.g. a ``@@COMPILE_MANUAL@@`` fragment that itself
    contains ``@@NAME@@``) get resolved as well.
    """
    for _ in range(2):
        for token, value in replacements.items():
            template_text = template_text.replace(token, value)
    return template_text


_BIBLIOGRAPHY_MARKERS = ("biblatex", "addbibresource", "\\bibliography{", "printbibliography")


def _project_uses_bibliography(target_dir: Path) -> bool:
    """Return True if any .tex file in the project wires up a bibliography."""
    for tex in target_dir.rglob("*.tex"):
        try:
            text = tex.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(marker in text for marker in _BIBLIOGRAPHY_MARKERS):
            return True
    return False


def write_agents_md(target_dir: Path, name: str, template: str, engine: str = "lualatex") -> None:
    """Generate AGENTS.md by assembling the fragments under `agents_templates/`.

    Built-in templates map to their dedicated fragment family. Installed
    (gallery/user) templates have no bespoke fragments, so they fall back to a
    neutral ``generic`` family — using report-specific structure, commands and
    content for, say, a CV or a poster would be actively misleading.
    """
    is_cv = template in ("cv-fr", "cv-en")
    builtin_with_bibliography = ("project-report-fr", "project-report-en", "research")

    if template == "blank":
        family = "blank"
    elif is_cv:
        family = template
    elif template == "research":
        family = "research"
    elif template in ("project-report-en", "project-report-fr"):
        family = "report"
    else:
        family = "generic"

    if family == "generic":
        # An installed template can carry any kind of bibliography (or none),
        # so detect it from the copied sources rather than a hard-coded list.
        has_bibliography = _project_uses_bibliography(target_dir)
    else:
        has_bibliography = template in builtin_with_bibliography

    commands_family = "cv" if is_cv else family

    templates_dir = _agents_templates_dir()

    def read(*parts: str) -> str:
        return _read_fragment(templates_dir, *parts)

    replacements = {
        "@@NAME@@": name,
        "@@TEMPLATE@@": template,
        "@@DESCRIPTION@@": TEMPLATE_DESCRIPTIONS.get(template, template),
        "@@LANG_NOTE@@": "French" if template in ("cv-fr", "project-report-fr") else "English",
        "@@ENGINE@@": engine,
        "@@ENGINE_DISPLAY@@": _ENGINE_DISPLAY.get(engine, engine),
        "@@LATEXMK_FLAG@@": _ENGINE_LATEXMK_FLAG.get(engine, "-lualatex"),
        "@@BIBLIOGRAPHY@@": "biblatex + biber" if has_bibliography else "none",
        "@@COMPILE_MANUAL@@": read(
            "compile", "with_bibliography.md" if has_bibliography else "without_bibliography.md"
        ),
        "@@STRUCTURE_ROWS@@": read("structure", f"{family}.md"),
        "@@CUSTOM_COMMANDS@@": read("commands", f"{commands_family}.md"),
        "@@ADD_CONTENT@@": read("content", f"{family}.md"),
        # Academic writing guidance suits reports/research and any installed
        # template that has a bibliography (thesis, article…), but not a CV,
        # poster, letter or invoice.
        "@@WRITING_GUIDE@@": (
            read("writing", "academic.md")
            if family in ("report", "research") or (family == "generic" and has_bibliography)
            else ""
        ),
        "@@BIB_ERRORS@@": read("bib_errors.md") if has_bibliography else "",
    }

    content = _render(read("base.md"), replacements)
    (target_dir / "AGENTS.md").write_text(content, encoding="utf-8")


_BUILD_ROW_TEXT = {
    "full": "Compiled PDF — the PDF is tracked (`build/*.pdf`); everything else here is auto-generated, do not commit",
    "pdf-only": "Only the compiled PDF (`build/*.pdf`) is tracked — LaTeX sources are intentionally not shared in this project",
    "none": "Auto-generated — nothing in this project is tracked by git (local-only project)",
}


def _sharing_note(sharing: str, build_before_commit: bool) -> str:
    """Render the '## Sharing' section documenting the chosen git sharing mode."""
    intro = {
        "full": (
            "This project shares both the LaTeX sources and the compiled PDF: "
            "everything is tracked except build artifacts other than the final PDF."
        ),
        "pdf-only": (
            "This project shares only the compiled PDF: LaTeX sources, assets, and "
            "companion files stay local and are not tracked by git."
        ),
        "none": (
            "This project is local-only: nothing is tracked by git, not even the "
            "compiled PDF. Change this with `latex-forge create --sharing`."
        ),
    }[sharing]

    lines = ["## Sharing", "", intro]

    if sharing in ("full", "pdf-only") and not build_before_commit:
        lines += [
            "",
            "> The compiled PDF isn't in the initial commit yet — it doesn't exist "
            "until you build. Run `latex-forge build`, then `git add build/*.pdf && "
            "git commit` to share it.",
        ]

    return "\n".join(lines) + "\n"


def write_getting_started_guide(
    target_dir: Path,
    name: str,
    template: str,
    engine: str = "lualatex",
    sharing: str = "full",
    build_before_commit: bool = False,
) -> None:
    """Generate GETTING_STARTED.md by assembling the fragments under `getting_started_templates/`."""
    templates_dir = _getting_started_templates_dir()

    def read(*parts: str) -> str:
        return _read_fragment(templates_dir, *parts)

    engine_display = _ENGINE_DISPLAY.get(engine, engine)
    build_row = _BUILD_ROW_TEXT[sharing]
    sharing_note = _sharing_note(sharing, build_before_commit)

    if template in ("cv-fr", "cv-en"):
        content = _render(read(f"{template}.md"), {"@@NAME@@": name})
    elif template == "blank":
        content = _render(
            read("blank.md"),
            {
                "@@NAME@@": name,
                "@@ENGINE@@": engine,
                "@@ENGINE_DISPLAY@@": engine_display,
                "@@BUILD_ROW@@": build_row,
                "@@SHARING_NOTE@@": sharing_note,
            },
        )
    else:
        content = _render(
            read("generic", "base.md"),
            {
                "@@NAME@@": name,
                "@@ENGINE@@": engine,
                "@@ENGINE_DISPLAY@@": engine_display,
                "@@EXTRA_FOLDERS@@": _read_fragment_if_exists(
                    templates_dir, "generic", "extra_folders", f"{template}.md"
                ),
                "@@BIBLIOGRAPHY_SECTION@@": _read_fragment_if_exists(
                    templates_dir, "generic", "bibliography", f"{template}.md"
                ),
                "@@BUILD_ROW@@": build_row,
                "@@SHARING_NOTE@@": sharing_note,
            },
        )

    (target_dir / "GETTING_STARTED.md").write_text(content, encoding="utf-8")


def validate_name(name: str) -> None:
    """Raise ValueError if *name* isn't a safe project/folder name.

    Project names become directory and file names (`<name>/<name>.tex`), so
    spaces, path separators and other filesystem-special characters are
    rejected, as is a leading dot (hidden directory).
    """
    if not name:
        raise ValueError("Project name cannot be empty.")
    if _FORBIDDEN_NAME_CHARS.search(name):
        raise ValueError(
            f"Invalid project name: {name!r}. "
            "Avoid spaces and special characters — use hyphens (e.g. my-project)."
        )
    if name.startswith("."):
        raise ValueError(f"Project name cannot start with a dot: {name!r}.")


def package_dir() -> Path:
    """Return the root directory of the installed latex-forge package."""
    return Path(__file__).resolve().parent


def templates_dir() -> Path:
    """Return the directory containing the built-in templates."""
    return package_dir() / "templates"


def user_templates_dir() -> Path:
    """Directory where user-installed templates are stored."""
    return Path.home() / ".latex-forge" / "templates"


def styles_dir() -> Path:
    """Return the directory containing the shared .sty style files."""
    return package_dir() / "styles" / "packages"


def available_templates() -> list[str]:
    """Return the sorted names of all built-in and user-installed templates."""
    built_in = {p.name for p in templates_dir().iterdir() if p.is_dir()}
    user_dir = user_templates_dir()
    user = {p.name for p in user_dir.iterdir() if p.is_dir()} if user_dir.exists() else set()
    return sorted(built_in | user)


def _find_template_source(template: str) -> Path:
    """Resolve a template name to its source directory (built-in or user-installed)."""
    built_in = templates_dir() / template
    if built_in.is_dir():
        return built_in
    user = user_templates_dir() / template
    if user.is_dir():
        return user
    available = ", ".join(available_templates())
    raise ValueError(f"Unknown template: {template}. Available: {available}")


def _read_template_engine(source_dir: Path) -> str:
    """Read the LaTeX engine from latexforge.toml in the template directory.

    Returns one of 'lualatex', 'xelatex', 'pdflatex'. Defaults to 'lualatex'.
    """
    toml_path = source_dir / "latexforge.toml"
    if not toml_path.exists():
        return "lualatex"
    for line in toml_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("engine"):
            parts = line.split("=", 1)
            if len(parts) == 2:
                value = parts[1].strip().strip('"').strip("'")
                if value in ("lualatex", "xelatex", "pdflatex"):
                    return value
    return "lualatex"


def _read_template_tex_packages(source_dir: Path, template: str) -> list[str] | None:
    """Return the TeX Live packages a template declares it needs, if known.

    Built-in templates are listed in the bundled ``tex_packages.json``;
    installed (gallery) templates may carry a ``tex_packages`` array in their
    ``latexforge.toml``. ``None`` means "unknown" — latex-forge then works it
    out from the sources and a test compile instead.
    """
    if source_dir.parent == templates_dir():
        try:
            data = json.loads((package_dir() / "tex_packages.json").read_text(encoding="utf-8"))
            packages = data["templates"].get(template)
            return list(packages) if packages else None
        except (OSError, ValueError, KeyError):
            return None

    from .toolchain import read_tex_packages
    return read_tex_packages(source_dir / "latexforge.toml")


def should_ignore(path: Path) -> bool:
    """Return True if *path* is an OS file or LaTeX build artifact that shouldn't be copied."""
    if path.name in IGNORED_NAMES:
        return True
    return any(path.name.endswith(suffix) for suffix in LATEX_BUILD_SUFFIXES)


def copy_tree(source: Path, destination: Path) -> None:
    """Recursively copy *source* into *destination*, skipping ignored files (see `should_ignore`)."""
    for source_path in source.rglob("*"):
        if should_ignore(source_path):
            continue

        relative_path = source_path.relative_to(source)
        destination_path = destination / relative_path

        if source_path.is_dir():
            destination_path.mkdir(parents=True, exist_ok=True)
            continue

        destination_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, destination_path)


def patch_local_style(style_path: Path) -> None:
    """Rewrite asset paths in a copied .sty file for its new location.

    Within the latex-forge source tree, style files reference shared assets
    (e.g. logos) via ``../../assets/...`` relative to their original location
    under ``styles/packages/``. Once copied into a project's own
    ``styles/packages/`` directory, those assets live at ``assets/...``
    instead, so the relative prefix is rewritten accordingly.
    """
    if not style_path.exists():
        return
    content = style_path.read_text(encoding="utf-8")
    patched = re.sub(r"\.\./\.\./assets/", "assets/", content)
    if patched != content:
        style_path.write_text(patched, encoding="utf-8")


def local_style_dependencies(file_path: Path) -> list[str]:
    """Return the styles/packages/*.sty files that *file_path* \\usepackage's directly."""
    content = file_path.read_text(encoding="utf-8")
    dependencies: list[str] = []

    for match in LOCAL_STYLE_PATTERN.finditer(content):
        packages = [item.strip() for item in match.group(1).split(",")]
        for package_name in packages:
            if not package_name.startswith("styles/packages/"):
                continue
            style_name = package_name.removeprefix("styles/packages/")
            if not style_name.endswith(".sty"):
                style_name += ".sty"
            dependencies.append(style_name)

    return dependencies


def required_style_files(source_dir: Path) -> list[Path]:
    """Return every styles/packages/*.sty file *source_dir*'s main.tex needs, transitively.

    Starts from main.tex's direct \\usepackage references and follows each
    .sty file's own dependencies, so a style that itself depends on another
    local style is included too.
    """
    main_tex = source_dir / "main.tex"
    if not main_tex.exists():
        return []

    pending = local_style_dependencies(main_tex)
    resolved: set[str] = set()

    while pending:
        style_name = pending.pop()
        if style_name in resolved:
            continue

        style_path = styles_dir() / style_name
        if not style_path.exists():
            continue

        resolved.add(style_name)
        pending.extend(local_style_dependencies(style_path))

    return [styles_dir() / style_name for style_name in sorted(resolved)]


def write_project_vscode_settings(target_dir: Path, engine: str = "lualatex") -> None:
    """Write .vscode/settings.json configuring LaTeX Workshop for *engine*.

    Defines a single latexmk-based recipe/tool named after *engine* (e.g.
    "lualatexmk") so the generated project compiles on save with the right
    compiler; `build.py`'s `_detect_latexmk_flag` reads this file back to
    keep `latex-forge build` in sync with VS Code.
    """
    vscode_dir = target_dir / ".vscode"
    vscode_dir.mkdir(parents=True, exist_ok=True)

    latexmk_flag = _ENGINE_LATEXMK_FLAG.get(engine, "-lualatex")
    tool_name = f"{engine}mk"

    settings = {
        "[latex]": {"editor.wordWrap": "on"},
        "[tex]": {"editor.wordWrap": "on"},
        "latex-workshop.view.pdf.viewer": "tab",
        "latex-workshop.latex.autoBuild.run": "onSave",
        "latex-workshop.latex.recipe.default": "first",
        "latex-workshop.latex.outDir": "%DIR%/build",
        "latex-workshop.latex.clean.subfolder.enabled": True,
        "latex-workshop.linting.chktex.enabled": False,
        "latex-workshop.linting.lacheck.enabled": False,
        "latex-workshop.latex.tools": [
            {
                "name": tool_name,
                "command": "latexmk",
                "args": [
                    "-synctex=1",
                    "-interaction=nonstopmode",
                    "-file-line-error",
                    latexmk_flag,
                    "-outdir=%OUTDIR%",
                    "%DOC%",
                ],
            }
        ],
        "latex-workshop.latex.recipes": [
            {"name": tool_name, "tools": [tool_name]}
        ],
    }

    settings_path = vscode_dir / "settings.json"
    settings_path.write_text(
        json.dumps(settings, indent=2) + "\n",
        encoding="utf-8",
    )


def write_project_vscode_extensions(target_dir: Path) -> None:
    """Copy latex-forge's recommended .vscode/extensions.json into the new project."""
    source_path = package_dir() / ".vscode" / "extensions.json"
    if not source_path.exists():
        return

    vscode_dir = target_dir / ".vscode"
    vscode_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, vscode_dir / "extensions.json")


SHARING_MODES = ("full", "pdf-only", "none")

# `full`: share the LaTeX sources and the compiled PDF — ignore everything
# else `build/` produces (aux files, logs, ...) via a `build/*` + `!*.pdf`
# whitelist rather than ignoring `build/` outright.
_GITIGNORE_FULL = """build/*
!build/*.pdf
.DS_Store
*.aux
*.acn
*.acr
*.alg
*.bbl
*.bcf
*.blg
*.dvi
*.fdb_latexmk
*.fls
*.glg
*.glo
*.gls
*.idx
*.ilg
*.ind
*.ist
*.lof
*.log
*.lot
*.nav
*.nlo
*.out
*.ps
*.run.xml
*.snm
*.synctex.gz
*.toc
*.vrb
*.xdv
_minted-*/
"""

# `pdf-only`: share only the compiled PDF — everything else (sources,
# assets, companion files) stays local. `/build/*` + `!/build/*.pdf` is the
# same whitelist trick as above, nested one level deeper since `/*` already
# excludes `build/` itself.
_GITIGNORE_PDF_ONLY = """/*
!/build/
/build/*
!/build/*.pdf
!/.gitignore
"""

# `none`: a personal document (e.g. a cheat sheet for the author) — nothing
# is tracked, the project stays local.
_GITIGNORE_NONE = "*\n"


def write_project_gitignore(target_dir: Path, sharing: str = "full") -> None:
    """Write a .gitignore for the new project, matching the chosen *sharing* mode.

    - ``full``: share LaTeX sources and the compiled PDF.
    - ``pdf-only``: share only the compiled PDF, keep sources local.
    - ``none``: keep the whole project local, nothing tracked.
    """
    if sharing not in SHARING_MODES:
        raise ValueError(f"Unknown sharing mode: {sharing!r} (expected one of {SHARING_MODES})")

    gitignore_content = {
        "full": _GITIGNORE_FULL,
        "pdf-only": _GITIGNORE_PDF_ONLY,
        "none": _GITIGNORE_NONE,
    }[sharing]
    (target_dir / ".gitignore").write_text(gitignore_content, encoding="utf-8")


def write_project_setup_scripts(target_dir: Path) -> None:
    """Write standalone scripts/setup.{py,sh,bat} (+ toolchain.py) into the new project.

    ``setup.py``/``.sh``/``.bat`` are copied verbatim from ``scripts_templates/``;
    ``toolchain.py`` is a copy of :mod:`latex_forge.toolchain`, which is
    standard-library only on purpose. Together they let a project be set up
    on a machine that doesn't have latex-forge installed (e.g. after cloning
    it from GitHub) by running ``scripts/setup.sh`` / ``scripts/setup.bat``:
    LaTeX gets installed (no admin rights needed) along with the packages
    this project uses.
    """
    scripts_dir = target_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    templates_dir = package_dir() / "scripts_templates"
    for filename in ("setup.py", "setup.sh", "setup.bat"):
        (scripts_dir / filename).write_text(_read_fragment(templates_dir, filename), encoding="utf-8")
    shutil.copy2(package_dir() / "toolchain.py", scripts_dir / "toolchain.py")

    (scripts_dir / "setup.py").chmod(0o755)
    (scripts_dir / "setup.sh").chmod(0o755)


def init_git_repo(target_dir: Path) -> bool:
    """Initialize a git repository with an initial commit. Returns True on success.

    The commit uses ``--allow-empty``: with a ``none`` (or not-yet-built
    ``pdf-only``/``full``) sharing mode, ``.gitignore`` can exclude every file,
    so nothing gets staged — a plain ``git commit`` would fail in that case
    even though ``git init`` succeeded.
    """
    if shutil.which("git") is None:
        return False
    try:
        subprocess.run(["git", "init"], cwd=target_dir, capture_output=True, check=True)
        subprocess.run(["git", "add", "-A"], cwd=target_dir, capture_output=True, check=True)
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "Initial commit"],
            cwd=target_dir,
            capture_output=True,
            check=True,
        )
    except subprocess.CalledProcessError:
        return False
    return True


REPO_MODES = ("create", "existing", "none")


def create_project(
    name: str,
    template: str,
    output_dir: Path | None = None,
    repo_mode: str = "none",
    repo_name: str | None = None,
    visibility: str = "private",
    sharing: str = "full",
    build_before_commit: bool = False,
    install_packages: bool = False,
    on_warning: Callable[[str], None] | None = None,
) -> tuple[Path, Path]:
    """Scaffold a new project named *name* from *template* under *output_dir*.

    Copies the template, brings in its required local .sty files and the
    logos chosen in the user's profile (institution logos from the
    catalogue plus their own logos, see ``logos.py``), generates the VS Code/.gitignore/setup-script/GETTING_STARTED/
    AGENTS.md companion files, applies the user's saved profile (if any), and
    sets up versioning per *repo_mode*. The partially created directory is
    removed if any step fails.

    *repo_mode* controls versioning:
    - ``create``: initializes a local git repo, commits, and creates a new
      GitHub repository for it via `gh` (best-effort — a failed remote
      creation doesn't roll back the local project or its local git repo).
    - ``existing``: assumes the project folder already lives inside a
      versioned (e.g. GitHub) folder — no local git init, nothing created.
    - ``none``: no versioning at all; the generated ``.gitignore`` excludes
      everything regardless of *sharing*.

    *sharing* controls what the generated ``.gitignore`` tracks when
    *repo_mode* isn't ``none``: ``full`` (sources + compiled PDF) or
    ``pdf-only`` (compiled PDF only). When *repo_mode* is ``create`` and
    *build_before_commit* is set, the project is built once before the
    initial commit so the PDF is included right away instead of only
    appearing after the user's first manual build.

    With *install_packages*, the LaTeX packages the template needs are
    installed when the distribution allows it without admin rights (a
    lightweight TinyTeX) — see :func:`toolchain.ensure_project_packages`.
    This never fails the creation: worst case, missing packages are
    installed on the first ``latex-forge build``.

    Logos never fail the creation either: what can't be added (offline with
    no cached catalogue, unknown id...) is passed to *on_warning*, which
    prints to stderr by default.

    Returns ``(target_dir, main_tex_file)``.
    """
    validate_name(name)
    if repo_mode not in REPO_MODES:
        raise ValueError(f"Unknown repo mode: {repo_mode!r} (expected one of {REPO_MODES})")
    effective_sharing = "none" if repo_mode == "none" else sharing
    if effective_sharing not in SHARING_MODES:
        raise ValueError(f"Unknown sharing mode: {sharing!r} (expected one of {SHARING_MODES})")

    source_dir = _find_template_source(template)

    base_dir = (output_dir or Path.cwd()).resolve()
    target_dir = base_dir / name
    main_tex_file = target_dir / f"{name}.tex"
    local_style_dir = target_dir / "styles" / "packages"

    if target_dir.exists():
        raise FileExistsError(f"Folder already exists: {target_dir}")

    target_dir.mkdir(parents=True, exist_ok=False)
    try:
        copy_tree(source_dir, target_dir)

        copied_main = target_dir / "main.tex"
        if copied_main.exists():
            copied_main.rename(main_tex_file)

        local_style_dir.mkdir(parents=True, exist_ok=True)
        for style_path in required_style_files(source_dir):
            shutil.copy2(style_path, local_style_dir / style_path.name)

        (target_dir / "assets" / "logos").mkdir(parents=True, exist_ok=True)
        for copied_style in local_style_dir.glob("*.sty"):
            patch_local_style(copied_style)

        (target_dir / "assets" / "logos" / ".gitkeep").touch(exist_ok=True)
        engine = _read_template_engine(source_dir)
        write_project_vscode_settings(target_dir, engine)
        write_project_vscode_extensions(target_dir)
        write_project_gitignore(target_dir, sharing=effective_sharing)
        write_project_setup_scripts(target_dir)

        write_getting_started_guide(
            target_dir,
            name,
            template,
            engine=engine,
            sharing=effective_sharing,
            build_before_commit=build_before_commit,
        )
        write_agents_md(target_dir, name, template, engine=engine)

        from .logos import install_project_logos
        from .profile import apply_profile_to_project, load_profile
        profile = load_profile()
        logos = install_project_logos(target_dir, profile)
        warn = on_warning or (lambda message: print(f"Warning: {message}", file=sys.stderr))
        for message in logos.warnings:
            warn(message)
        apply_profile_to_project(target_dir, template, profile, logos=logos)

        if install_packages:
            from .toolchain import ensure_project_packages
            ensure_project_packages(
                target_dir,
                main_tex_file.name,
                engine,
                declared=_read_template_tex_packages(source_dir, template),
            )

        if repo_mode == "create":
            if build_before_commit:
                from .build import run_build
                run_build(target_dir)
            init_git_repo(target_dir)
            from .github import create_github_repo
            create_github_repo(target_dir, repo_name or name, visibility)
    except Exception:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise

    return target_dir, main_tex_file


def _rename(old_dir: Path, new_name: str) -> tuple[Path, Path]:
    """Rename a project directory and every file that follows the `<old_name>.*` convention.

    Renames the main .tex file, any root files named after the project
    (e.g. a project-specific .bib), and matching build/ artifacts, then
    renames the directory itself.
    """
    validate_name(new_name)

    new_dir = old_dir.parent / new_name
    old_name = old_dir.name

    if not old_dir.is_dir():
        raise FileNotFoundError(f"Project not found: {old_dir}")
    if new_dir.exists():
        raise FileExistsError(f"Target folder already exists: {new_dir}")

    old_main_tex = old_dir / f"{old_name}.tex"
    new_main_tex = old_dir / f"{new_name}.tex"
    if not old_main_tex.exists():
        raise FileNotFoundError(
            f"Main file not found: {old_main_tex}. "
            "The main file name must match the folder name."
        )

    old_main_tex.rename(new_main_tex)

    # Keep the full multi-part extension (e.g. .synctex.gz), not just .suffix
    build_dir = old_dir / "build"
    if build_dir.is_dir():
        for build_file in build_dir.glob(f"{old_name}.*"):
            extension = build_file.name[len(old_name):]
            build_file.rename(build_dir / f"{new_name}{extension}")

    for root_file in old_dir.glob(f"{old_name}.*"):
        if root_file.name == new_main_tex.name:
            continue
        extension = root_file.name[len(old_name):]
        root_file.rename(old_dir / f"{new_name}{extension}")

    # Windows: cannot rename a directory that is the current working directory.
    if Path.cwd().resolve() == old_dir.resolve():
        os.chdir(old_dir.parent)
    old_dir.rename(new_dir)
    return new_dir, new_dir / f"{new_name}.tex"


def rename_project(old_name: str, new_name: str) -> tuple[Path, Path]:
    """Rename the project ``<old_name>`` found in the current directory to *new_name*."""
    return _rename(Path.cwd().resolve() / old_name, new_name)


def rename_current_project(new_name: str) -> tuple[Path, Path]:
    """Rename the project whose directory is the current working directory to *new_name*."""
    return _rename(Path.cwd().resolve(), new_name)
