# Documentation governance

How this documentation set stays true after the day it was written.

The 2026-08 reconstruction found the same failure repeatedly: a hand-maintained
list and a line-number citation both go wrong silently. A list of eleven
commands stays a list of eleven commands after a twelfth is added, and reads as
authoritative. A citation to `internets.py:412` still resolves after an edit
above it; the line exists, it just says something else now. Neither fails a
build, a test, or a review that is not specifically looking for it.

The rules below exist to make that class of drift either impossible or loud.
Two of them run as CI steps, one has a test behind it, and one is convention
only. Section 7 says which is which, and each rule below states how much its
check actually proves - a gate credited with more strength than it has is worse
than an acknowledged convention, because nobody re-reads what they believe is
machine-checked.

---

## 1. Rules in force

**Source is authoritative.** Where this documentation and the code disagree, the
code is right and the documentation is a defect. Documentation describes what the
code does, not what it was meant to do. Where the behavior is a defect, the doc
says so and links to [known-issues](known-issues.md) rather than describing the
intent as if it worked.

**Citations are symbol-based, and partly machine-checked.** The form is
`` `internets.py - IRCBot._dispatch()` ``, not `` `internets.py:618` ``. A symbol
citation survives every edit that does not rename the symbol, where a line
citation survives nothing and can only be checked for range sanity.
`scripts/verify-doc-citations.py` parses the cited file's AST and fails when the
symbol is not there.

How much that proves is stated in full under the script's entry in section 2,
and it is less than the phrase "machine-checked" suggests: the match is on the
last dotted component only, so a wrong or invented class name passes as long as
the method name exists somewhere in the file, and a citation written without the
`.py` filename is not seen by the checker at all. Treat the rule as a convention
with a backstop that catches the common case, a renamed or deleted method, not
as a gate that makes a wrong citation impossible.

Current census: run `scripts/verify-doc-citations.py --summary`. One reading on
2026-08-16 gave 1356 citations - 1249 symbol-verified, 105 prose line ranges in
range, 2 line citations, 0 failures. Take the totals as a marker and nothing
more; they move with every documentation edit, and that reading was already
stale within the same hour. The part that is a contract is the last column:
zero failures, which is what the CI step asserts.

**Any list that can be generated is generated.** The command inventory in
[command-reference](command-reference.md) comes from
`scripts/gen-command-reference.py`, which walks `modules/` and reads each
module's `COMMANDS` mapping plus `AdminCommandsMixin._CORE` rather than trusting
prose. Hand-editing it is a
regression even when the edit is correct, because the next generated run will
not agree with it.

**A hand-maintained enumeration that cannot be generated gets a completeness
gate.** `tests/run_tests.py` carries one: it enumerates the security-relevant
modules and asserts each references `strip_ctrl`. That is the pattern to copy
when a list must stay in sync with code and no generator is practical. Copy the
honesty with it: section 4 sets out what that particular gate does and does not
prove, and a gate whose limit is not written down gets read as proving more.

---

## 2. Tooling

Four scripts. Two of them run in CI; two are manual (section 7).

| Script | What it does | Run it |
|---|---|---|
| `gen-command-reference.py` | regenerates the command inventory | after any command change; `--check` also runs in CI |
| `verify-doc-citations.py` | AST-resolves every symbol citation | before every commit touching docs or cited source; also runs in CI |
| `remap-doc-citations.py` | renumbers surviving line citations | only after a source edit, with `--apply` second |
| `build-docs.sh` | builds HTML and PDF | before a release, and after structural doc changes |

### `scripts/gen-command-reference.py`

Imports every module under `modules/`, finds the one `BotModule` subclass each
defines, and reads the class-level `COMMANDS` mapping off it. Nothing is
instantiated and no handler runs, so no API keys and no network access are
needed. It folds aliases into their primary command and emits the Markdown
table. Two modes:

```bash
scripts/gen-command-reference.py                              # emit Markdown
scripts/gen-command-reference.py --check docs/command-reference.md
```

`--check` is the drift gate: it exits 1 listing every registered command whose
name does not appear anywhere in the file. Three limits worth knowing:

- It proves presence, not correctness of the surrounding description, so a
  command whose behavior changed passes the gate while its prose is wrong.
- Presence is a plain substring test for `.<name>` over the whole file, so a
  short name is satisfied by a longer one containing it. `.pw` is present in
  every mention of `.pwn`, `.dns` in every `.rdns`, `.ly` in every `.hourly`.
- Only primary commands are checked. Aliases are folded into their primary by
  `primary_commands()` and never looked for, so a dropped alias is invisible
  here.

Run it from the repository root; it inserts the repo root on `sys.path` and
sets `sys.argv` because `config.py` parses argv at import time.

### `scripts/verify-doc-citations.py`

Walks `README.md`, `CONTRIBUTING.md`, `SECURITY.md`, and every `.md` under
`docs/` except `_build` and `autoapi`. For a symbol citation it parses the cited
file's AST and confirms the symbol exists as a module-level function, a class, a
method, a class attribute, or a `self.x` assignment inside a method. Basenames
are deliberately ambiguous in this repo (`base.py` exists twice, `__init__.py`
many times), so it collects every candidate path and accepts a symbol found in
any of them, ranked by path affinity to the citing document.

```bash
scripts/verify-doc-citations.py             # full report, exit 1 on failure
scripts/verify-doc-citations.py --summary   # counts only
```

Line citations are reported as REVIEW, never PASS, and only checked for
existence and range. That asymmetry is the point: the tool cannot content-verify
a line citation, so it refuses to bless one. Bare prose ranges ("lines 42-103")
inside `docs/internals/` are range-checked against the source file the page is
named after.

#### What it does not catch

Four gaps, all in the accept path, so each one is a silent pass rather than a
noisy failure:

- **The match is on the bare tail.** `main()` compares the citation against the
  AST symbol set with `sym in known or tail in known or any(k.endswith("." +
  tail) for k in known)`, where `tail` is the last dotted component. So
  `` `store.py - Store.user_purge()` `` and `` `store.py - Invented.user_purge()` ``
  are equally acceptable: only `user_purge` has to exist. A class rename, a
  method that moved to a different class, and a fabricated class name all
  survive. The check fails only when the final name is absent from every
  candidate file.
- **Candidates are plural by design.** A bare basename such as `base.py`
  resolves to every file with that name, and a symbol found in any of them is
  accepted. That is deliberate (see the docstring on `candidates()`), and it
  widens the accept path further.
- **A citation with no `.py` in it is invisible.** Both regexes anchor on a
  filename ending in `.py`, so a dotted module-path form such as
  `` `sender.Sender._MAX_IRC_LINE` `` matches neither pattern. It is not
  checked, not counted, and not rejected. If you write that form, nothing will
  ever tell you it broke.
- **`PRIVACY.md` is outside the walk.** `doc_files()` takes three named files
  at the repository root - README, CONTRIBUTING, SECURITY - plus everything
  under `docs/`. `PRIVACY.md` is not one of them. `docs/privacy.md` pulls it in
  with an `{include}` directive, but the checker reads that file's own text,
  which is the directive and nothing else, so the notice's symbol citations are
  never resolved. Check them by hand when you edit it.

The practical rule: the checker catches the drift a rename or deletion causes,
which is the common case and worth the CI step. It does not certify that a
citation points where the prose says it does. Reviewing a citation still means
opening the file.

### `scripts/remap-doc-citations.py`

A mechanical helper for line citations, kept for the ones a future edit strands
rather than for a current backlog: the corpus has no real line citations left.
Every one the checker still counts is an illustrative example inside this page
itself, and the `file.py` forms elsewhere are placeholders it skips by name.
The script diffs a source file at a git ref against the working tree with
`difflib`, builds an exact old-to-new line map, and rewrites the citations.
Report first, apply second:

```bash
scripts/remap-doc-citations.py HEAD internets.py admin_cmds.py
scripts/remap-doc-citations.py HEAD internets.py admin_cmds.py --apply
```

Lines deleted outright are reported UNMAPPABLE and left for a human, which
usually means the surrounding prose needs rewriting rather than renumbering.
This tool makes a citation arithmetically correct and nothing more. `difflib`
can mis-anchor when a block moves and is edited in the same commit, and an
off-by-one still resolves to a real line, so spot-check by content afterwards.
It is not a substitute for `verify-doc-citations.py`, and neither is a
substitute for converting the citation to symbol form.

### `scripts/build-docs.sh`

```bash
scripts/build-docs.sh          # HTML and PDF
scripts/build-docs.sh html     # HTML only
scripts/build-docs.sh pdf      # PDF only
```

Both outputs are required. A change that renders in HTML can overflow the
printed page, most often a table wider than four columns or a code line over
about 90 characters.

:::{admonition} The PDF build hides its own layout warnings
:class: warning
`build_pdf()` runs three `xelatex` passes as
`xelatex -interaction=nonstopmode "$TEXNAME" >/dev/null 2>&1 || true`. Every
warning goes to `/dev/null` and the non-zero exit is swallowed. The script's
only failure check is whether a PDF file exists afterwards, so a PDF full of
text running off the right margin is reported as a clean build.

Overfull boxes must be measured from the log directly:

```bash
grep -c 'Overfull \\hbox' docs/_build/latex/internets.log
grep 'Overfull \\hbox' docs/_build/latex/internets.log | head -20
```

On 2026-08-16 that log reported 334 overfull horizontal boxes, the worst about
96pt (roughly 1.3 inches) past the margin. Treat the count
as a budget: `docs/_build/` is gitignored, so the log is a local artifact that
the next build overwrites and a fresh clone does not have at all. The number
therefore has to be recorded by whoever runs the build - here, or in the commit
message - and compared against the next run. If it rises after your change,
find what you added that is too wide.
:::

---

## 3. What to update when you change X

This is the section that saves the most time, and the one most worth reading
before an edit rather than after. Each row is a change whose obvious edit is
incomplete and whose incompleteness does not fail loudly. It extends the
coordinated-update points in [handoff](handoff.md#changes-that-require-coordinated-updates)
with the documentation side of each.

| Change | Code artifacts | Doc artifacts |
|---|---|---|
| Add a core command | `_CORE`, `_CORE_PUBLIC` | command-reference (generated), administration |
| Add a module | `COMMANDS`, `_MODULE_GROUPS`, autoload, `forget()` | command-reference (generated), modules |
| Add a provider | 5 code sites, see below | providers, writing-providers, configuration |
| Add a config key | `config.ini.example` | configuration, deployment |
| Add a secret | `KNOWN_SECRETS`, `CONFIG_LOCATIONS`, `config.ini.example` | configuration, security-model, handoff |
| Change a state schema | `store._SCHEMA_VERSION` | state-and-persistence, operations |
| Add a metric | `MetricsRegistry._register_defaults()` | metrics-and-observability |

The detail behind each row follows.

### Add a core command

Code: `admin_cmds.py - AdminCommandsMixin._CORE` maps the word to the method
name. `AdminCommandsMixin._CORE_PUBLIC` decides whether it works
unauthenticated; anything absent from that frozenset is derived as admin-only by
`_core_admin_cmds()`, so the help output and the admin gate both follow
automatically once the set is right.

Docs: regenerate [command-reference](command-reference.md) and run
`gen-command-reference.py --check` against it. The counts printed at the bottom
of that file are generated, so do not hand-edit them. If the command is
operator-facing, [administration](administration.md) needs a prose entry too;
that one has no gate.

### Add a command module

Code: `COMMANDS` values must name `async def` methods on the class.
`modules.base.BotModule.__init_subclass__` validates this at class-definition
time, so a typo or a synchronous handler raises `TypeError` at import rather
than at first use. Add the module to `[bot] autoload` if it should load at
startup. Implement `is_configured()` returning `False` when a required key is
absent, so the module hides from `.help` cleanly. Override `forget(nick)` if it
persists anything per-nick, because `.forgetme` reaches modules only through
that hook.

The easily-missed one: `admin_cmds._MODULE_GROUPS` is a hand-maintained mapping
of module name to `.help` category. A module absent from it still appears,
collected into the ungrouped leftover line at the end, so this degrades visibly
rather than silently. It is still wrong.

Docs: regenerate [command-reference](command-reference.md); add the module to
[modules](modules.md); follow [output-conventions](output-conventions.md) for
the reply shape.

### Add a weather provider

Five code sites, per [handoff](handoff.md#adding-a-weather-provider): the
package under `weather_providers/<id>/` with `get_*` capability methods, the
factory registration in `weather_providers/__init__.py`,
`secret_store.KNOWN_SECRETS` and `secret_store.CONFIG_LOCATIONS`,
`weather_providers/_dispatch.py - DEFAULT_RELIABILITY` for every capability the
provider answers, and `config.ini.example`. Four of the five fail quietly: a
misspelled method name means the capability simply does not exist, and a
capability missing from the reliability table gets rank 99 and sorts last.

Docs: [providers](providers.md) for the per-provider entry,
[writing-providers](writing-providers.md) if the contract changed, and
[configuration](configuration.md) for the new keys.

### Add a config key

Code: add it to `config.ini.example` in the right section. Anything read through
`cfg[...].get(...)` with a default works without a schema change, which is what
makes this one easy to under-document.

Docs: [configuration](configuration.md) is the key-by-key reference and is the
one artifact that must change. [deployment](deployment.md) needs it too if the
key affects a deployment decision. `config.ini.example` is a shipped artifact
and part of the documentation surface, not just a template. Note the standing
caveat recorded in [handoff](handoff.md): the example file already cannot
configure much of what the code reads, so the gap is pre-existing and growing.

### Add a secret

Code: `secret_store.KNOWN_SECRETS` (a name absent from it is invisible to
`secret_store list`), `secret_store.CONFIG_LOCATIONS` (a name absent from it is
invisible to `migrate`), and the `[secrets]` block of `config.ini.example`.

Docs: [configuration](configuration.md) for the key,
[security-model](security-model.md) if it changes the trust surface, and the
secrets inventory in [handoff](handoff.md). Never record a value, only a name
and a location.

### Change a state file schema

Code: `store.py - _SCHEMA_VERSION`, currently 2. `store._unwrap()` rejects an
unknown version with `_StoreRejected` rather than best-effort parsing it, so a
bump without a migration path makes existing state unreadable and quarantined.
Additive fields do not need a bump; a bump is for a change that requires
transforming stored data.

Docs: [state-and-persistence](state-and-persistence.md) for the shape,
[operations](operations.md) for the backup and recovery consequences.

### Add a metric

Code: `metrics.py - MetricsRegistry._register_defaults()`, so the attribute
exists on the shared registry and call sites can do
`registry.<name>.inc(labels={...})` without a lookup.

Docs: [metrics-and-observability](metrics-and-observability.md) carries two
hand-maintained tables, one of metric names and one of emission sites. Both need
the new metric. Neither is generated and neither is gated, which makes this the
most drift-prone row in this section.

### Edit a source file that documentation cites

Symbol citations survive a line-number shift; that is the whole reason for the
form. No real line citation is left in the corpus, so there is currently
nothing to renumber, and the rule is simply: do not introduce one. If you do,
editing the file above it invalidates it silently, and
`remap-doc-citations.py` is the repair.

What symbol citations do not survive is a rename, and the checker only catches
part of that (see section 2). If you rename a class, grep the docs for the old
class name as well as running the checker - a citation naming the old class
still passes as long as the method kept its name.

---

## 4. ADR lifecycle

[design-decisions](design-decisions.md) holds numbered architectural decision
records, ADR-001 through ADR-016. An ADR captures a decision that a future
engineer would otherwise re-litigate or accidentally revert: one that is
non-obvious, that cost something, or whose obvious cleanup reintroduces a
failure the project already had.

Existing entries carry six fields: Decision, Context, Rationale, Alternatives,
Tradeoffs, Constraints. Constraints is the load-bearing one, because it states
what a future change must not break.

### Status

The existing sixteen entries carry no explicit status line; all of them are
accepted and current. Going forward, a new or changed entry declares one:

| Status | Meaning |
|---|---|
| proposed | written, not yet implemented; the code does not match it yet |
| accepted | implemented and current; the code matches |
| superseded by ADR-NNN | no longer governs; kept for the reasoning it records |

### Supersession

An ADR is never deleted and never edited into its own replacement. The reason a
decision was made is exactly what a future engineer needs when the replacement
looks wrong. Supersession is two edits:

1. The old entry's status becomes `superseded by ADR-NNN`. Its body is left
   alone.
2. The new entry's Context explains what changed since the old one, and its
   Alternatives section names the superseded approach explicitly, so the
   question does not get re-opened from scratch a third time.

Numbers are never reused.

### Machine-checkable decisions

A decision that lives only in prose gets violated and then distrusted. Where a
decision can be checked mechanically, it gets an enforcing test in the same
change that adds the ADR, and the ADR names the test.

The pattern already exists in-repo. `tests/run_tests.py` enumerates six
security-relevant modules and asserts each references `strip_ctrl`, then checks
`weather` separately because it keeps an equivalent `_sanitize` of its own.
That is the sanitization decision made executable, and the enumeration is the
valuable half - a module added later is not covered until someone adds it here.

Be precise about what the assertion proves, because the test does not say it
itself. It reads the module file as text and asserts the substring `strip_ctrl`
appears somewhere in it. That is satisfied by an import, by a comment, or by a
docstring mentioning the name, and it stays satisfied after the last real call
site is deleted as long as any mention survives. It does not check that the
string you emitted passed through the sanitizer. So it catches a module added
with no sanitization at all, and misses a module that lost its sanitization.

State that limit wherever such a gate is cited. An honest partial gate is
correct governance; a gate credited with more than it proves is worse than
none, because it stops anyone looking.

Where a decision genuinely cannot be checked (ADR-001's rule that no accessor
reachable from a worker may become a coroutine, for instance), the ADR says so
in Constraints, and that absence is itself information: it tells a reviewer this
one depends on them.

---

## 5. Known-issues lifecycle

[known-issues](known-issues.md) is the defect register. It is not a backlog and
not a wish list. A fixed entry moves to the table at the end, with its number and date.

### What enters it

A defect enters when it changes runtime behavior and has been **verified against
source**, meaning reproduced or confirmed by reading the code, not inferred from
a comment. Each entry carries:

- the symbol, in citation form
- what actually happens, in the present tense
- how it was verified
- the shape a fix would take, naming an in-repo model where one exists
- severity, judged on user impact rather than on how hard the fix is

Style matters here in a specific way: an entry describes behavior, never blame,
and never asserts a cause it did not verify. If the mechanism is unclear, the
entry says the mechanism is unclear.

### How an entry leaves

An entry is removed only when a regression test exists that **fails without the
fix and passes with it**, exercising the real production path. A fix without
that test does not close the entry; it changes the entry to record that the code
was changed and the test is still owed.

The reason is the register's own history. Its closing section records that no
end-to-end dispatch test exists, that about half of the files under `modules/` have
no behavioral test. A resistor test once asserted a miscalculated value, which locked
the fault in as expected behavior. A test
that was never seen failing has unknown power, and one written to match current
output has negative power. A test written after the fix, which is the common
case here, recovers its proof value by mutation: break the invariant in the
implementation, watch exactly that test go red, restore, re-run green.

### Risk acceptance

Deciding not to fix something is the maintainer's call, and it is a legitimate
outcome. It is recorded **in the entry**, not by deleting the entry:

```markdown
**Accepted risk (2026-08-16):** not fixed. The exposure requires an
authenticated admin session, and the fix would change the audit record
format. Revisit if the audit format changes for another reason.
```

Deleting an accepted-risk entry destroys the only record that the risk was
considered, and guarantees the next reader rediscovers it and re-does the
analysis. The register is allowed to contain things that will never be fixed.

---

## 6. Periodic review

None of this survives without someone looking. The intervals below are what the
artifacts actually decay at, not a ritual.

| Frequency | Check | Who runs it |
|---|---|---|
| every commit touching docs | `verify-doc-citations.py` exits 0 | you, then CI |
| every commit adding a command | `gen-command-reference.py --check` exits 0 | you, then CI |
| every release | full `build-docs.sh`, plus the overfull-box count | you |
| quarterly | the reconciliation pass below | you |

Running the first two locally is not redundant with CI. CI runs on a push to
`main` and on a pull request against it, which is after the commit is written,
and both checks pass on drift they cannot see (section 2).

The quarterly pass is the one that catches what the per-commit checks cannot,
because a curated document cannot reveal its own omissions:

- **Known-issues against reality.** Walk each open entry and re-verify it still
  reproduces. A fixed-but-not-closed entry sends the next reader chasing a
  defect that no longer exists, which costs as much trust as a missed one.
- **ADR constraints against the code.** For each ADR's Constraints section, check
  the constraint still holds. This is where a silent revert shows up.
- **Generated artifacts against their generators.** Re-run
  `gen-command-reference.py` and diff against the committed file, rather than
  trusting that `--check` passing means the file is current. `--check` only
  proves presence.
- **The overfull-box budget.** Compare the current count against the last
  recorded one.
- **Hand-maintained enumerations.** The two tables in
  [metrics-and-observability](metrics-and-observability.md),
  `admin_cmds._MODULE_GROUPS`, `weather_providers/_dispatch.py - DEFAULT_RELIABILITY`,
  and the secrets inventory in [handoff](handoff.md). None is generated and none
  is gated.
- **`config.ini.example` against what the code reads.** The known gap here is
  recorded in [handoff](handoff.md) and grows by default.

---

## 7. What is and is not enforced

Stated plainly, because a governance page that implies more enforcement than
exists is itself a drift hazard - and one that implies less sends a reader
looking for a gate that is already there.

`.github/workflows/` contains `tests.yml`, `security.yml`, and `codeql.yml`.
The `lint` job in `tests.yml` ends with two documentation steps, both
unconditional, on every push to `main` and every pull request against it:

```yaml
- name: Docs - every source citation resolves to a real symbol
  run: python scripts/verify-doc-citations.py

- name: Docs - command reference matches registered commands
  run: python scripts/gen-command-reference.py --check docs/command-reference.md
```

So a commit that renames a cited method, or adds a command without
regenerating the reference, lands red. That is the enforcement this page's
rules rest on, and it is worth reading section 2 for what those two steps do
**not** catch - both accept on a weaker test than their names suggest.

Not enforced anywhere:

- **`build-docs.sh`.** No workflow builds the documentation, so a change that
  breaks the Sphinx build or overflows the PDF margin is found by whoever
  builds next. The overfull-box budget is a manual measurement of a gitignored
  log.
- **`scripts/sbom.sh`.** It exists and is referenced by other pages, but no
  workflow runs it, so an SBOM is produced only when someone asks for one.
- **Everything in section 3.** The what-to-update-when-you-change-X table is a
  reading aid, not a gate. Nothing checks that a new metric reached
  [metrics-and-observability](metrics-and-observability.md), that a new secret
  reached the inventory in [handoff](handoff.md), or that a new module was
  added to `admin_cmds._MODULE_GROUPS`.
- **Prose accuracy generally.** Both CI steps check names, not statements. A
  paragraph describing behavior the code no longer has passes every gate in
  this repository.

There is no `Makefile` and no `.pre-commit-config.yaml`, so nothing runs before
a commit is made. Section 6 remains the real mechanism for everything in the
list above.

---

## Related reading

- [handoff](handoff.md) - the coordinated-update points this page extends, and
  the open-defect list.
- [knowledge-recovery](knowledge-recovery.md) - how the corpus was reconstructed
  and why content checking beats renumbering.
- [testing](testing.md) - the two suites, and the conventions a regression test
  must follow.
- [design-decisions](design-decisions.md) - the ADR set itself.
- [known-issues](known-issues.md) - the defect register itself.
- [output-conventions](output-conventions.md) - the sibling rules for what the
  bot emits.

## Coverage: the other direction

The verification regime described above ran in one direction only, and that gap
shipped a regression the same week it was written.

`verify-doc-citations.py` resolves every claim the corpus makes back to a real
symbol. It finds STALE references. It structurally cannot find a MISSING one,
because a citation that was never written has nothing to resolve. So
`modules/base.py` gained five additions to the module authoring contract -
`SECRET_ARGS`, `on_connect`, `on_disconnect`, `spawn`, `scrub_secrets` - and the
page that *is* that contract documented none of them while every gate stayed
green.

`scripts/verify-doc-coverage.py` runs source to docs and closes it. Four checks,
driven by `docs/coverage-manifest.json`:

| Check | Catches |
| --- | --- |
| symbols | A public name on a tracked surface that no mapped document mentions |
| trees | A module or provider that shipped with no page |
| counts | A hard-coded population figure in prose that no longer matches reality |
| toctree | A document reachable from no toctree, so it reaches neither build |

Together the two scripts give omission detection in one direction and
stale-reference detection in the other. Both run in the `lint` job.

**Adding a tracked surface.** Edit the manifest, giving the source, the
documents expected to explain it, and a `why` recording what went wrong to earn
the entry. Keep `ignore` small: it is the escape hatch that turns a gate back
into decoration.

**The gate was mutation-tested, not merely observed green.** Each of the four
real regressions was reintroduced one at a time and confirmed to fail the gate,
then reverted. A check that has only ever reported success is unproven; this
one has been watched failing for the exact reasons it exists.

**What it deliberately does not do.** It checks that a public name is mentioned,
not that the prose about it is correct. Mention is mechanical; accuracy is not.
The value is that an addition can no longer pass silently - a human still has to
write something true about it.
