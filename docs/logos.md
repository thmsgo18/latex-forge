# Logos

Every new project can start with the right logos on its title page: your
university's, your UFR's or faculty's, and your own (a company, a lab, an
association). Choose them once; `latex-forge create` copies them into the
project's `assets/logos/` folder.

## Your university and UFR

Institution logos come from a catalogue kept in the
[gallery repository](https://github.com/thmsgo18/latex-forge-gallery/tree/main/logos):
official logos of universities and of their components (UFR, faculties,
institutes, IUT...), starting with the universities of Paris and
Île-de-France.

```bash
latex-forge logo search "paris cite maths"
#   universite-paris-cite/ufr-mathematiques-informatique  UFR de Mathématiques et Informatique — Université Paris Cité

latex-forge logo use universite-paris-cite/ufr-mathematiques-informatique
```

Search ignores case, accents and punctuation, and knows acronyms and former
names (`descartes`, `paris 7`...). `logo use` stores the choice in your
profile (`university_id`, `faculty_id`) and fills the `university` and
`faculty` fields with the official names. `latex-forge profile set` does the
same interactively: what you type at the *University* and *Faculty / UFR*
prompts is looked up in the catalogue.

A new project then gets:

| File in `assets/logos/` | What it is |
|---|---|
| `university.<ext>` | The university's default logo (colour) |
| `university-black.<ext>`, `university-white.<ext>` | The other variants, when they exist |
| `faculty.<ext>` (and variants) | The component's own logo, when it has one |

and `frontmatter/metadata.tex` points `\universitylogo` and `\facultylogo` at
them. The built-in report templates show both logos side by side on the
title page, or the university logo alone when `\facultylogo` is empty.

Without a university in your profile, no institution logo is added: the
title page shows a "University logo" box until you add one.

### An existing project

```bash
cd my-report
latex-forge logo add universite-paris-cite/ufr-mathematiques-informatique
```

This replaces the project's previous `university*` and `faculty*` files and
updates `\universitylogo` / `\facultylogo` in `frontmatter/metadata.tex`.

### Your institution is missing

[Ask for it](https://github.com/thmsgo18/latex-forge-gallery/issues/new?template=logo-request.yml)
with a link to its official logos, or add it yourself: one folder and one
small TOML file, described in the gallery's
[CONTRIBUTING.md](https://github.com/thmsgo18/latex-forge-gallery/blob/main/CONTRIBUTING.md#adding-your-institutions-logos).

## Your own logos

Logos you want in every project — your company's, your lab's — go in your
own logos folder, `~/.latex-forge/logos/custom/` by default (set
`custom_logos_dir` in the profile to use another folder, a shared one for
instance):

```bash
latex-forge logo custom add ~/Downloads/acme.pdf
latex-forge logo custom list
latex-forge logo custom remove acme.pdf
```

Every file of that folder is copied into each new project's `assets/logos/`,
under its own name. Formats: PDF (best), PNG or JPG; convert an SVG to PDF
first, as LaTeX can't include SVG. The main one fills `\companylogo` in
templates that declare it: the file named by `company_logo` in the profile,
or the only file when there is just one.

## Offline

The catalogue index is cached in `~/.latex-forge/logos/catalogue/logos.json`,
along with the logo files already used (checked against the index's SHA-256).
Commands that use the catalogue check for changes if at least five minutes
have passed since the previous attempt. An unchanged index stays in the cache
without another download. If a check fails, commands keep using the cached
index and wait five minutes before checking again. With no cached index,
project creation continues without institution logos and prints a warning.

`latex-forge logo update` checks immediately and reports whether it downloaded
an update or the catalogue was already current. If the check fails, it reports
the error and exits with status 1, showing the date of the cached copy when
available.
