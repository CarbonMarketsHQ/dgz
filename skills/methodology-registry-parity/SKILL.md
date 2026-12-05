---
name: methodology-registry-parity
description: "Check that a Guardian policy's documents match the registry's own document template. Every field the registry shows must be collected, no fields outside the template may be sent, and the transformation must handle a partly filled form without crashing. Use when digitising or reviewing a methodology that submits to Verra Project Hub, Gold Standard or any other external registry, when a reviewer reports missing, empty, duplicated or wrong fields, or before shipping a policy built by cloning another methodology. Triggers: project hub, registry parity, schema mismatch, missing fields, otherJsonContents, dMRV template, transformation crash."
allowed-tools: Bash, Read, Write, Edit, Glob, Grep, WebFetch
---

# Registry document parity

A Guardian policy that submits documents to an external registry defines only its own side of
the document schema. The registry holds the authoritative copy: it defines what the project
developer fills in, what the validator reads and what the reviewer opens.

A policy can pass an end-to-end run and return the correct emission reduction, yet still reach
review with serious defects: sections left over from the methodology it was cloned from, a
duplicated parameter set, most of the registry's fields left empty, or a transformation that
throws an error on submit when one optional field is left blank. Every check in this skill
catches one of these defects before a reviewer sees the policy.

## What a successful calculation proves

Read the registry's API contract before trusting an accepted submission. On Verra Project Hub:

```
POST /api/dmrv/v2/project-descriptions      otherJsonContents: JToken   (not validated)
POST /api/dmrv/v2/.../calculate-err         reads calculationInputs     (the only check)
```

`otherJsonContents` holds the entire narrative document: every section, every data and
parameter table, and everything a validator reads. The API accepts it without validating any of
it, and `calculate-err` never reads it.

Because of this, a policy can post a document that is two-thirds empty, receive `200 OK` and
`isSuccess: true` with the right number of VCUs, and still be wrong in every way a human
reviewer will notice. A successful calculation is evidence about `calculationInputs` and
nothing else. Never report it as evidence that the document is right.

## Fetch the published template first

Fetch the published registry template before designing a single schema. Building schemas from
the PDF or Word template first and reconciling them with the registry later is what creates
missing, unpopulated and mismatched fields.

Verra Project Hub serves a JSON Schema for every template without authentication:

```bash
BASE=https://projecthub-uat.verra.org/dpm-api
curl -s "$BASE/api/dmrv/get-available-project-description-templates"   # the catalogue
curl -s "$BASE/api/dmrv/template/project-description/vcs.v4.4/VM0048.v1.0?modules=VMD0055.v1.1"
```

The first URL returns the template catalogue. The second URL fetches a template by record type,
standard and methodology version, and takes integrated modules as a query parameter:

- Record type: must be spelled `project-description`, `monitoring-report`, `validation-report`
  or `verification-report`. Any other spelling returns `400 Invalid Record Type`.
- Standard: use the `standardTemplateApiParameter` value from the catalogue (such as `vcs.v4.4`
  or `vcs+ccb.v4.4`).
- Integrated modules: pass them in `?modules=` to add each module's applicability block to the
  returned schema.

The response contains `jsonSchema.properties.input`, with one property per registry field
holding `title`, `description`, `controlId`, `selectionOptions` and `validationConfig`. The
`otherJsonContents` payload you post must have the same shape as `input`.

## Check field coverage with `dgz hub`

`dgz hub` builds a document in which every Guardian schema field is answered, runs the policy's
own transformation over it, and compares the resulting payload against the registry's field
list:

```bash
dgz hub <bundle> \
  --template project-description:vcs.v4.4:VM0048.v1.0 --module VMD0055.v1.1 \
  --baseline-template project-description:vcs.v4.4:VM0047.v1.1 \
  --graft <fixture.json> --cert-type "VCS v4.4"
```

By default, `dgz hub` fetches templates from Verra's test Project Hub (UAT), the `BASE` URL
above, unless `--base` or `DGZ_HUB_BASE` names another registry API. Production templates need
a registry account. Whenever `dgz hub` runs against a test environment, it prints a notice on
stderr and sets `registry_environment` to `test` in its `--out` report. State that the check
ran against the test environment in any result you report. The notice does not change the exit
code.

The field statuses are:

| Status | Meaning |
|---|---|
| `filled` | The registry has the field and the policy sends a value. |
| `empty` | The registry has the field and the policy sends `''` or `null`. |
| `missing` | The registry has the field and the policy never writes the key. |
| `extra` | The policy sends the key and the registry has no such field. |

Because every field in the generated document is answered, any `empty` or `missing` fields are
structural: no amount of care from a project developer can fill them. Report those `empty` and
`missing` counts.

Use `--graft` to borrow `calculationInputs` and `creditPeriod` from a real fixture. Without
`--graft`, a transformation's own guards reject the synthesised calculation tables before
processing reaches the narrative fields.

### Read the baseline split, not overall coverage

Overall coverage says little on its own. A registry template spans every methodology that
shares its standard, so no single policy fills all of it. Verra's production VM0047 policy
fills 37 percent of the full template. What matters is `--baseline-template`, which splits the
template into two parts: the shared standard skeleton, and the fields specific to the
methodology. Verra's production VM0047 policy scores 67 percent on the shared skeleton and
9 percent on the methodology-specific fields.

A cloned policy typically reaches parity on the shared skeleton it inherited, while staying
near zero on the methodology-specific fields that actually define the new methodology. An
overall coverage figure hides that defect, whereas the baseline split exposes it.

## Lint rules that need no registry account

`dgz lint <bundle>` runs the full lint rule catalogue without needing a registry account. The
rules below check registry documents. See docs/lint-rules.md for each rule's check, rationale
and fix, and run `dgz rules` to list every rule.

| Rule | What it finds |
|---|---|
| H001 | A write to a field that belongs to another methodology. |
| H002 | A string method called before the `value === undefined` guard. |
| H003 | A mapping that reads a Guardian path missing from the schema. |
| H004 | One module's parameter set duplicated under another module. |
| H005 | A parameter symbol rendered in snake_case. |
| H006 | Description, unit and equation merged into one label. |
| H007 | A section number that does not extend its parent's number. |
| H010 | Numbered sections that render out of order (`orderPosition` 0 counts as unset). |
| H011 | A share of required fields per document above `--required-max` (default 25%). |
| H012 | Continent, country or state fields without Guardian 3.7 geo field types. |
| H013 | Field titles that are spreadsheet cell names (G5, G12). |
| H014 | Path literals naming another methodology or one of its concepts. |

H014 catches what H001 misses: writes made directly in code, and keys that name a concept from
another methodology rather than a methodology code.

H002 is the rule most likely to fire on a policy that otherwise works. The bug looks like this:

```js
value = getByPath(guardianDoc, rule.guardian);
if (rule.lowercase) value = value.toLowerCase();   // throws on undefined
if (value === undefined) continue;                 // the guard arrives too late
```

Guardian displays the exception as a toast notification and leaves the form unsubmitted, so one
unanswered optional field prevents the whole document from submitting. Move the
`value === undefined` guard above the string method call.

## Other inspection commands

- `dgz hub` also lists foreign keys (keys in the payload that are not in the target template),
  reports coverage per tab, and refuses any `--cert-type` that the transformation does not
  branch on. Pass `--spec <projecthub-ui-spec.json>` to measure coverage against what the
  registry form actually renders, and add `--sections` to break coverage down section by
  section.
- `dgz tree <bundle> <root>` displays the structure of the form.
- `dgz tree --diff A B --root <name>` shows what changed in the form between two builds.
- `gdn policy fingerprint <id> --bundle x.policy` checks whether a live policy matches the
  build you expect.

## Gold Standard and standards with no platform

None of the parity checks depend on Verra. They need only an authoritative external field list,
and the process is the same wherever that list comes from:

- Verra publishes JSON Schema. Fetch it directly.
- Gold Standard has no dMRV platform. Its ground truth is the Word and Excel templates it
  issues, plus its own registration and onboarding forms.

Do not inherit Verra's document structure for a Gold Standard methodology by default. Gold
Standard has its own PD, MR and onboarding forms, so a policy shaped like Verra's documents
will not match any document anyone at Gold Standard reads. Extract the field list from the
issued templates into a JSON file with this structure:

```json
{"jsonSchema": {"properties": {"input": {"properties": { /* one per field */ }}}}}
```

Pass that file to `dgz hub --template-file`, and every check described above works unchanged.
Writing that file is how you decide what the document contains, so do it deliberately rather
than discovering missing fields from a reviewer.

If Gold Standard later ships a platform, only the step that fetches the template changes.

## Order of work when digitising

1. Fetch the registry template first and treat it as the specification for your schemas.
2. Design the Guardian schemas against that template, with one Guardian field for each registry
   field.
3. Write the transformation as a declarative map (`{hub, guardian, hardcode}`) rather than as
   imperative object building. A declarative map can be linted and diffed, whereas an
   imperative transformation must be executed in full before it can be measured.
4. Run `dgz hub` and `dgz lint` before anyone else sees the policy.
5. Only then run `calculate-err`. It checks the arithmetic and nothing else.

## Reviewing a cloned policy

Cloning an existing methodology is legitimate and fast, but it also imports the parent
methodology's entire registry mapping. Before shipping any cloned policy:

- Run `dgz lint` and check H001 findings first. Paths belonging to another methodology are a
  direct sign of leftover mappings from the cloned policy.
- Run `dgz hub --baseline-template`. If methodology-specific coverage is near zero, the new
  methodology has not been built yet, regardless of what the schema count says.
- Grep schema names and descriptions for the parent methodology's code. H001 deliberately
  ignores names and descriptions, because leftover text collects there without proving which
  methodology owns a field.

## Field parity does not mean row parity

The coverage and lint checks above compare field paths only. None of them checks how many rows
a table needs or which row keys must exist. That gap creates its own failure mode, and it is
worse than a missing field because the registry reports it as a success.

A registry often models one logical table as several parallel arrays and joins them on a shared
scalar key. VMD0055 does this with four GIS array slots keyed on `baselineValidityPeriod`:

```
dataAllocatedPA[]                     periods 1, 2
dataAllocatedLB[]                     periods 1, 2
sampleStratificationMapProjectArea[]  period  1        (short)
sampleStratificationMapLeakageBelt[]  period  1        (short)
```

Nothing in JSON Schema expresses that cross-array join, so the short arrays are still well
formed and pass validation. When the registry's engine merges them, period 2 resolves to NaN,
and NaN zeroes out every aggregate. `calculate-err` still returns `200` with `isSuccess: true`
and no exceptions, and every per-stratum intermediate value computes normally. Supplying the
missing rows restores the total.

Five rules follow from this:

1. At the start of a digitisation, before you need it, ask the registry for a working payload
   that calculates. One working reference is worth more than any amount of introspection, and
   it costs one email.
2. Compare array row coverage against that reference, not only field names. Both
   `gdn payload keys <payload> --reference <working.json>` and `dgz hub --reference-payload`
   report only the keyed arrays whose row coverage regressed compared with the reference.
   Without a reference the same check is noisy, because a model can legitimately have arrays
   that do not span every key (VMD0055's own `baselineValidity` covers period 1 only).
3. Find out which output field actually responds to inputs. A headline field can be 0 on a
   record known to work while other outputs respond to the inputs. Before treating a zero as a
   failure, confirm that the field is non-zero on a working record.
4. Inspect intermediate values as a table rather than as a count. A count of non-zero
   intermediates hides missing rows. Those values are indexed by stratum and period, so grouping
   them by the join key makes a missing period visible at once.
5. When a calculation returns zero even though intermediates are non-zero, bisect the payload's
   shape (its row counts and join keys) rather than its scalar values. Varying scalars one at a
   time cannot find a cardinality defect.

Also add a guard in the transformation so that a ragged join (parallel arrays missing matching
key values) cannot be submitted at all. The guard should throw an error that names both the
short slots and the missing key values.

## Verifying against the UI

The template API is the UI's source of truth, and each field's `controlId` is its DOM id. Once
per methodology, open a record on the registry and match `controlId` values against the form to
confirm visually that fields actually render. Registry sessions are short-lived, so ask the
human to sign in rather than authenticating for them.

Check every dropdown's options. A `<select>` that renders on the form does not necessarily
accept the value you send. For example, a policy can declare two integrated modules where the
registry's module dropdown offers only one, causing the second row to render with an unset
"Select an Option" and never bind. Open each dropdown and read its options before trusting a
value you send into it. You can also check this in the published template: a code that appears
only inside another module's `controlId` is a field within that module's section, not a module
of its own.

Verify how you count rendered fields on the registry, because a selector-based tally can be
wrong. Project Hub renders narrative fields as `div.custom-editor .content-preview` rather
than `<textarea>`, and a selector that also counts radio inputs by `checked` misreports totals.
Cross-check any tally against a screenshot before reporting it as a finding.
