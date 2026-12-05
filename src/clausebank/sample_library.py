"""A small starter library: an NDA and a costs-agreement-style engagement letter built from shared clauses.

Precedent wording is illustrative only and must be reviewed by a lawyer before use.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from .models import Kind, Status, User
from .services import library

CLAUSES = [
    (
        "parties",
        "Parties",
        ["general"],
        """\
**{{ parties | map(attribute='name') | join_and }}** (each a **Party**{% if parties | length == 2 %}, together the **Parties**{% endif %}).

{% for p in parties %}
{{ loop.index }}. {{ p.name }}{{ ' (ABN ' ~ p.abn ~ ')' if p.abn }}{{ ' of ' ~ p.address if p.address }}
{% endfor %}""",
    ),
    (
        "confidentiality",
        "Confidentiality obligations",
        ["nda"],
        """\
{% if mutual %}Each Party{% else %}The Recipient{% endif %} must keep the Confidential Information confidential, use it \
only for the Purpose, and disclose it only to its officers, employees and advisers who need to know it for the Purpose \
and are bound by obligations of confidence no less protective than this agreement.""",
    ),
    (
        "permitted-disclosures",
        "Permitted disclosures",
        ["nda"],
        """\
The obligations in this agreement do not apply to information that is or becomes public other than through a breach of \
this agreement, was lawfully known to the recipient before disclosure, or must be disclosed by law or the rules of a \
securities exchange (after giving the discloser prompt notice where lawful).""",
    ),
    (
        "term",
        "Term",
        ["nda"],
        """\
This agreement starts on {{ effective_date | long_date }} and the confidentiality obligations continue for \
{{ term_years | int | number_words }} ({{ term_years | int }}) year{{ 's' if term_years != 1 }} from that date.""",
    ),
    (
        "governing-law",
        "Governing law and jurisdiction",
        ["general"],
        """\
This agreement is governed by the laws of {{ jurisdiction }}, Australia. Each Party submits to the non-exclusive \
jurisdiction of the courts of {{ jurisdiction }} and courts competent to hear appeals from them.""",
    ),
]

NDA = """\
# {{ 'Mutual ' if mutual }}Confidentiality Agreement

Dated {{ effective_date | long_date }}

## Parties

{{ clause('parties') }}

## Background

The Parties wish to exchange information for the purpose of {{ purpose }} (the **Purpose**).

## Agreed terms

1. **Confidential Information** means all information disclosed {% if mutual %}by a Party to another Party{% else %}\
by {{ parties[0].name }} to {{ parties[1].name }} (the **Recipient**){% endif %} in connection with the Purpose.
2. {{ clause('confidentiality') }}
3. {{ clause('permitted-disclosures') }}
4. {{ clause('term') }}
{% if return_on_request %}
5. On written request, the recipient must promptly return or destroy all Confidential Information and confirm it has done so.
{% endif %}
{{ '6' if return_on_request else '5' }}. {{ clause('governing-law') }}
"""

NDA_VARS = [
    {"name": "parties", "type": "party_list", "label": "Parties (discloser first)"},
    {"name": "mutual", "type": "bool", "required": False, "default": True, "label": "Mutual obligations?"},
    {"name": "purpose", "type": "text", "help": "e.g. evaluating a potential software licence"},
    {"name": "effective_date", "type": "date"},
    {"name": "term_years", "type": "number", "default": 3},
    {
        "name": "jurisdiction",
        "type": "choice",
        "choices": ["New South Wales", "Victoria", "Queensland", "Western Australia", "South Australia"],
    },
    {"name": "return_on_request", "type": "bool", "required": False, "default": True},
]

ENGAGEMENT = """\
# Engagement letter

{{ today | long_date }}

{{ client_name }}

## {{ matter_description }}

Thank you for instructing us. {{ solicitor }} will be responsible for your matter.

1. **Scope.** We will act for you in relation to {{ matter_description | lower }}.
2. **Estimate.** Our current estimate of total legal costs is {{ estimate | aud }} \
({{ estimate | amount_words }}) excluding GST and disbursements. We will tell you promptly if this estimate changes \
significantly.
3. **Billing.** We bill in six-minute units at the hourly rates set out in the attached schedule.
{% if trust_deposit %}
4. **Money on account.** Please pay {{ trust_deposit | aud }} into our trust account before we start work.
{% endif %}
{{ '5' if trust_deposit else '4' }}. {{ clause('governing-law') }}
"""

ENGAGEMENT_VARS = [
    {"name": "client_name", "type": "text"},
    {"name": "matter_description", "type": "text"},
    {"name": "solicitor", "type": "text", "label": "Responsible solicitor"},
    {"name": "estimate", "type": "money"},
    {"name": "trust_deposit", "type": "money", "required": False},
    {"name": "jurisdiction", "type": "choice", "choices": ["New South Wales", "Victoria", "Queensland"]},
]


def load(db: Session, author: User, reviewer: User) -> None:
    """Create and approve the starter library (author drafts, a different reviewer approves)."""
    for key, title, tags, body in CLAUSES:
        asset = library.create_asset(db, author, Kind.CLAUSE, key=key, title=title, body=body, tags=tags)
        v = asset.latest()
        library.submit(db, author, v)
        library.approve(db, reviewer, v, "Approved for the precedent bank")
    for key, title, tags, body, schema in [
        ("mutual-nda", "Confidentiality Agreement", ["nda", "commercial"], NDA, NDA_VARS),
        ("engagement-letter", "Engagement Letter", ["client-care", "costs"], ENGAGEMENT, ENGAGEMENT_VARS),
    ]:
        asset = library.create_asset(
            db, author, Kind.TEMPLATE, key=key, title=title, body=body, tags=tags, variables_schema=schema
        )
        v = asset.latest()
        library.submit(db, author, v)
        library.approve(db, reviewer, v, "Approved")
    assert all(a.latest(Status.APPROVED) for a in library.search(db, Kind.TEMPLATE))
    db.commit()
