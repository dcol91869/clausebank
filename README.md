# ClauseBank

**Document template management for law firms.** ClauseBank keeps a versioned clause library and templates that assemble those clauses with typed, validated variables. Every clause and template goes through **four-eyes review**: a reviewer must approve it, and authors can't approve their own work. Lawyers then fill in a form to produce a document in Word or Markdown. Each generated document records exactly which versions produced it, so it can be **reproduced word for word** years later.

[![CI](https://github.com/dcol91869/clausebank/actions/workflows/ci.yml/badge.svg)](https://github.com/dcol91869/clausebank/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%E2%80%933.13-blue)
![Stack](https://img.shields.io/badge/FastAPI-Jinja2%20sandbox-009688)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

Most firms keep precedents as loose Word files. Nobody can say which version of the limitation clause went into which contract, or which precedents need updating when the law changes. ClauseBank treats precedents like code: versioned, reviewed, tested before release and traceable after.

---

## How it fits together

```mermaid
flowchart LR
    subgraph Library[Precedent bank]
        C1[Clause<br/>governing-law v1 → v2]
        C2[Clause<br/>confidentiality v1]
        T[Template<br/>mutual-nda v1<br/>+ variable schema]
    end
    A[Author] -->|draft · submit| R{Reviewer<br/>four-eyes}
    R -->|approve| Library
    R -->|reject + note| A
    T -. "clause('governing-law')" .-> C1
    T -. "clause('confidentiality')" .-> C2
    U[Lawyer] -->|form inputs| G[Generate]
    Library --> G
    G --> D[.docx / .md]
    G --> L[(Generation record<br/>template + clause version ids<br/>inputs · output SHA-256)]
    L -->|reproduce| D
```

## Features

| Area | What it does |
|---|---|
| **Clause library** | Reusable clauses, each identified by a short key (e.g. `governing-law`), with tags, search and immutable numbered versions. Clauses can use the template's variables, such as `{{ jurisdiction }}`. |
| **Templates** | Jinja2 syntax with conditional sections and loops. Clauses are pulled in with `{{ clause('governing-law') }}`. Static analysis of the template finds every variable and clause it uses. |
| **Typed variables** | Supported types: `text`, `number`, `money`, `date`, `bool`, `choice` and `party_list`, with required flags, defaults and help text. The schema drives the input form (`GET /templates/{key}/form`) and is enforced on every generation, with errors reported field by field. |
| **Validation before review** | A template can't be submitted if it uses an unknown clause, a clause with no approved version, an undeclared variable (including inside included clauses) or a declared variable it never uses. |
| **Review workflow** | Versions move draft → in review → approved (the previous approval becomes superseded). A reviewer can reject with a note, which returns the version to draft. Authors can't approve their own work. Only approved versions generate documents, and approved versions can't be changed. |
| **Safe rendering** | Jinja2 runs sandboxed with `StrictUndefined`. Template authors can't reach Python internals, and a misspelt variable fails loudly instead of leaving a blank in a contract. |
| **Drafting filters** | `aud` ($18,500.00) · `amount_words` (eighteen thousand, five hundred dollars) · `long_date` (7 December 2026) · `number_words` · `ordinal` · `join_and` (A, B and C). |
| **Word output** | Generates `.docx` with real Heading 1/2 styles, numbered and bulleted paragraphs, bold text, and a footer showing the template version and document number. |
| **Reproducibility** | Each generation stores the template version, the exact clause version used for each clause, the typed inputs, the date and the output's SHA-256. `POST /generations/{id}/reproduce` re-renders the document after clauses have moved on and confirms it is identical. |
| **Impact analysis** | `GET /clauses/{key}/impact` lists every live template that uses a clause, before you change it. |
| **Diffs and usage** | Unified diff between any two versions. A usage report counts documents per template and per clause. |
| **Roles** | **author** drafts, **reviewer** approves, **user** generates, **admin** can do everything except approve their own work. |

## Quick start

```bash
git clone https://github.com/dcol91869/clausebank.git && cd clausebank
pip install -e ".[dev]"

python scripts/demo.py --out out/              # full walkthrough; saves a generated .docx
pytest                                         # 22 tests + doctests

python -m clausebank.seed --with-library       # users + starter NDA / engagement-letter library
uvicorn clausebank.api.app:app --reload        # API docs at http://localhost:8000/docs
```

### Demo output (abridged)

```
▶ A lawyer generates a mutual NDA (Markdown)
  # Mutual Confidentiality Agreement
  Dated 7 December 2026
  ## Parties
  **Harbourside Robotics Pty Ltd and Northshore Analytics Pty Ltd** (each a **Party**, together the **Parties**).
  1. Harbourside Robotics Pty Ltd (ABN 51 824 753 556) of 1 George Street, Sydney NSW 2000
  ...
  4. This agreement starts on 7 December 2026 and the confidentiality obligations continue for three (3) years ...

▶ Engagement letter: money in figures and words
  2. **Estimate.** Our current estimate of total legal costs is $18,500.00 (eighteen thousand, five hundred dollars) ...

▶ Bad inputs are rejected field by field
  effective_date: use the format YYYY-MM-DD
  jurisdiction: must be one of ['New South Wales', 'Victoria', 'Queensland', 'Western Australia', 'South Australia']

▶ Four-eyes review
  user tries to approve   -> 403 only reviewers can approve
  reviewer approves       -> approved

▶ New documents use the new clause; the old one still reproduces exactly
  doc #1 reproduced with mutual-nda@v1 + pinned clauses -> identical=True
```

## Writing a template

```jinja
# {{ 'Mutual ' if mutual }}Confidentiality Agreement

Dated {{ effective_date | long_date }}

## Parties
{{ clause('parties') }}

1. {{ clause('confidentiality') }}
2. {{ clause('term') }}
{% if return_on_request %}
3. On written request, the recipient must return or destroy all Confidential Information.
{% endif %}
{{ '4' if return_on_request else '3' }}. {{ clause('governing-law') }}
```

```json
[
  {"name": "parties", "type": "party_list", "label": "Parties (discloser first)"},
  {"name": "mutual", "type": "bool", "required": false, "default": true},
  {"name": "effective_date", "type": "date"},
  {"name": "term_years", "type": "number", "default": 3},
  {"name": "jurisdiction", "type": "choice", "choices": ["New South Wales", "Victoria", "Queensland"]},
  {"name": "return_on_request", "type": "bool", "required": false, "default": true}
]
```

## API

| Method and path | Purpose |
|---|---|
| `POST /clauses` · `POST /templates` | Create an asset with its first draft |
| `GET /clauses?q=&tag=` · `GET /templates/{key}` | Search; detail with full version history |
| `POST /{clauses,templates}/{key}/versions` · `PUT …/versions/{n}` | New draft; edit a draft (author only) |
| `POST …/versions/{n}/submit` · `/approve` · `/reject` | Review workflow |
| `GET …/{key}/diff?a=1&b=2` · `GET /clauses/{key}/impact` | Compare versions; templates affected by a clause |
| `GET /templates/{key}/form` | Input form definition for a UI |
| `POST /templates/{key}/preview` | Render a draft for its author (not recorded) |
| `POST /templates/{key}/generate` | Produce `.docx` or `.md`; returns `X-Generation-Id` and `X-Output-SHA256` |
| `GET /generations/{id}` · `POST /generations/{id}/reproduce` · `GET /reports/usage` | Records, reproduction, usage |

Authentication uses an `X-API-Key` header, and keys are stored only as SHA-256 hashes. Errors are structured JSON, for example `{"error": "InvalidInput", "detail": "...", "context": {"errors": {...}}}`.

## Architecture

```
src/clausebank/
├── models.py               # assets, immutable versions, generation records, audit events
├── services/
│   ├── library.py          # lifecycle, four-eyes review, validation, impact, generation, reproduction
│   ├── rendering.py        # sandboxed Jinja2, AST analysis, drafting filters, DOCX writer
│   └── variables.py        # typed variable schema and input coercion
├── sample_library.py       # starter NDA + engagement letter built from shared clauses
├── api/app.py              # FastAPI routes (clauses and templates share one route set)
└── seed.py                 # users
```

> The sample precedent wording is illustrative and must be reviewed by a qualified lawyer before use.

## Roadmap

- Import existing Word precedents, converting fields into variables
- Clause alternatives (fallback positions) and negotiation playbooks
- Redline output (tracked changes) between template versions
- Scheduled review reminders and a retired status for out-of-date precedents
- Single sign-on, per-practice-group permissions and a web template editor

## License

MIT. See [LICENSE](LICENSE).
