# CLAUDE.md — mutint-api

MutInt's public read API, at `/api/`. Optional: a deployment that does not list this repo in
`.gitmodules` has no API. `docs/using/api.md` is the endpoint reference; this file is the
reasoning.

**It faces another MutInt.** The vision is that a local instance pulls a public one's data
into itself, so the vocabulary is MutInt's own (projects, experiments, populations, samples,
mutations, calls) and what a sample publishes is what the Add page accepts: its `.gd`
(`mutint_import.gd_import.export_gd_text`), its VCF (`mutint_import.vcf_export`), and the
experiment's reference through core's own FASTA and GFF3 routes. The payloads carry
`source_name`, the `A-F-I-R` coordinate as imported, because that is how the importer
places a file. No payload links into a page.

**It was `mutint_interop_query` in core**: six endpoints shaped for one other website, POSTs
for lookups, and search links back to aledb.org baked into every row. None of that survives,
including the path; there is no `/interop-query/` alias. What did survive is the posture its
last rewrite established, and it is worth keeping: public projects only; the reader's filter
parameters, parsed by core's `ViewFilter`, unfiltered by default and a 400 when unparseable
rather than a quiet "everything"; and no key ever emitted under two names.

**Public means `Project.is_public`, checked here, not through `permissions.py`.** An
anonymous caller already gets `ROLE_READ` on a public project there, so the two agree; the
direct check is so that a private project is *absent* (404) rather than forbidden (403), and
the API cannot be used to learn what exists. Soft-deleted projects and experiments are absent
too.

**A call is one caller's word, and `source` is part of the contract.** A mutation two callers
found in one sample is two calls; `?merged=1` gives the one the pages show. Unmerged is the
default because a pull wants the record: it includes the calls of callers the experiment does
not count (`callers_not_counted` on the experiment) and the ones a curator ignored (each call's
`review`), where the merged form leaves both out. A sample's `call_sets` names the values `source` takes,
and `?source=` on its `.gd` and VCF asks for one caller's file.

**Two ancestor rules, deliberately.** `experiments/<id>/mutations/` is a pull and publishes
the record whole, ancestor included, with `ancestor_sample_id` beside it. `mutations/?gene=`
is a question across experiments and subtracts designated ancestry the way Search does.
The docs say so; a caller who wants the other behaviour has the other endpoint.

**`experiments/<id>/archive` is the pull.** It serves core's MutInt archive
(`mutint_import.archive.archive_bytes`), the same zip **Export experiment** offers a reader,
so an instance pulling a public experiment gets the reference, every sample's mutations and
the experiment's details in one request and imports them on one tab; the per-sample `.gd`
and VCF routes stay for a script that wants one piece. The 404 posture is the same as
everywhere here: a private experiment's archive is absent, and so is one for an experiment
with no reference, which has nothing to export the mutations against. `samples/<id>/vcf` answers for
every sample: the file it arrived as, or one core generates from the mutations, whose header
counts what VCF cannot spell -- see **Reading VCF** in `mutint-core/CLAUDE.md`.

**GET only, and the `api_` prefix on route names.** Core has `reference_view`, `sample_bam`
and the like; a plugin's route names must not shadow a page's.

## Tests

`./mutint test mutint_api` from an assembled project; core has no plugin discovery. The
fixture is a real breseq-folder import through `mutint_import.tests.breseq_fixture`, made
public, beside a private one that must never appear.

## Public sequencing runs

Each sample payload carries `sequencing_runs`, core's `sequencing_runs.described(sample)`: the
runs in the public read archives it is recorded as coming from, with the basis of each match.
It is not `sequencing`, the older key beside it, which is the reference and date the sample's
file named. `/api/samples/` finds public samples by exactly one of `run`, `experiment`,
`submission`, `biosample` or `study`, and is a 400 with none: it is a finder, and listing
every public sample is what an experiment's own `samples/` is for. It passes `_experiments()`
to core's `find`, so the public rule stays this plugin's own.

## Versions

Where core's `accessions.versions_enabled()` is true, payloads carry `version` beside
`accession`, `experiments/<id>/versions/` and `projects/<id>/versions/` list core's `Release`
and `ProjectRelease` rows, and `archive?version=N` serves the kept file through
`releases.open_release`. Off, the two lists are 404 and no payload has the key. The public
rule is unchanged: every one of them goes through `_experiment` or `_project`.

