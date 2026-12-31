# The API

A MutInt instance with the `mutint-api` component installed publishes its **public projects**
at `/api/`, read-only and without signing in. Nothing is published that a visitor to the site
could not already see: private projects are absent, not forbidden.

It exists so that one MutInt can pull another's data. Walk the projects, take an
experiment's samples, fetch each sample's `.gd` or VCF and the experiment's reference, and
hand them to the Add page (or `./mutint import`) of a local instance.

Every endpoint answers JSON except the two file downloads. Errors answer JSON too:
`{"error": "..."}` with status 400 for a bad request, 404 for anything not public.

| Endpoint | What it answers |
|---|---|
| `GET /api/` | the MutInt version, the API version, and where the collections are |
| `GET /api/projects/` | every public project, with its experiment ids |
| `GET /api/projects/<id>/` | one project and its experiments |
| `GET /api/experiments/` | every public experiment; `?category=<key>` narrows to one study category |
| `GET /api/experiments/<id>/` | one experiment, its populations and its samples |
| `GET /api/experiments/<id>/samples/` | the samples alone; `?treatment=<label>` narrows to one treatment |
| `GET /api/experiments/<id>/mutations/` | every mutation and every call in the experiment, matrix-shaped |
| `GET /api/experiments/<id>/reference/` | the reference's contigs, and where the FASTA and GFF3 are served |
| `GET /api/categories/` | the site's study categories, each with its definition, its field (`biotechnology`, `medicine`, `fundamental` or empty) and number of public experiments |
| `GET /api/samples/?run=<SRR…>` | the public samples recorded as coming from a sequencing run; or `?experiment=<SRX…>`, `?submission=<SRA…>`, `?biosample=<SAMN… or SRS…>`, `?study=<PRJNA… or SRP…>` for any run of one. Exactly one is required |
| `GET /api/samples/<id>/` | one sample |
| `GET /api/samples/<id>/gd` | the sample's mutations as a GenomeDiff file; `?source=<name>` for one caller's |
| `GET /api/samples/<id>/vcf` | the sample's mutations as VCF; `?source=` as above |
| `GET /api/genes/` | every gene named by a call in a public project |
| `GET /api/mutations/?gene=&strain=&project=&experiment=` | calls across public experiments matching the criteria |

## Versions

On a site that releases versions of its numbers, a project, experiment or sample carries
`version` beside `accession` (0 when never released), and:

| Address | Answers |
|---|---|
| `/api/experiments/<id>/versions/` | each released version, newest first: `version`, `released_at`, `note`, and `samples` with the version each was at |
| `/api/projects/<id>/versions/` | the same for a project, with `experiments` |
| `/api/experiments/<id>/archive?version=N` | the archive as version N was released |

Without `?version=`, the archive is the data as it stands, which may have changed since the
newest version. A site that releases no versions has none of these.

## Public sequencing runs

Each sample carries `sequencing_runs`: the runs in the public read archives it is recorded as
coming from. Empty for a sample nobody has matched to one.

| Key | Holds |
|---|---|
| `run` | SRR, ERR or DRR |
| `basis` | how the match was made: `downloaded` (MutInt fetched this run to make the sample), `read_files` (its read files are named for it), `stated` (by the paper or its authors), `name_and_reads`, `name` or `order` |
| `inferred` | true for the last three |
| `partial` | true when the sample has under 90% of the run's reads; null when either count is unknown |
| `note` | free text from whoever recorded it |
| `experiment`, `submission`, `biosample`, `biosample_alias`, `study`, `study_alias` | the archive's other numbers for the run; blank until looked up |
| `submitted_name`, `reads`, `layout` | what the submitter called the sample, the run's read count as the archive gives it, and `PAIRED` or `SINGLE` |

This is not `sequencing`, which is the reference and date named in the sample's own file, nor
`inputs`, which is what the sample was made from on this site.

## Filtering

`min_freq`, `max_freq` and `ignore_genes` are accepted wherever calls are answered, and mean
exactly what they mean on the site's pages: the same parser reads both. Nothing is filtered
unless you ask. A value that cannot be parsed is a 400, not an unfiltered answer.

## Several callers

A mutation found in one sample by two callers is two calls. Each has a `source`: the name of one
of the sample's `call_sets`, or `manual` for a mutation added by hand. Add `?merged=1` to
`experiments/<id>/mutations/` or `mutations/` for one call per sample and mutation, with the
frequency the pages show. The filter then reads that frequency.

## The ancestor

`experiments/<id>/mutations/` publishes the experiment **whole**, the designated ancestor's
calls included; the experiment payload names that sample in `ancestor_sample_id`, so a local
instance can designate it too. The cross-experiment lookup at `mutations/` subtracts
designated ancestry, as Search does: it asks what evolved, and an ancestral mutation is the
answer to a different question.

## Pulling an experiment

The whole experiment is one download, and it is the way to move one between MutInts:

```bash
base=https://example.org/api
curl -s $base/experiments/ | jq '.experiments[] | {id, name}'
curl -s -o experiment.zip $base/experiments/7/archive
```

The zip is a MutInt archive -- the reference, every sample's mutations and the experiment's
details -- and a local MutInt imports it on the **MutInt Archive** tab of an experiment's
Import data page, or with `./mutint import experiment.zip --experiment-id <id>`. The
experiment payload carries the address as `archive_url`. An experiment with no reference has
no archive.

The pieces are also available one at a time, for a script that wants only some of them:

```bash
curl -s $base/experiments/7/ | jq '.samples[] | {id, source_name}'
curl -s -o 1-500-1-1.gd $base/samples/123/gd
curl -s -o reference.fasta https://example.org/mutations/reference/7/fasta
```

Each `.gd` and VCF carries the sample's placement in its header, so the importer puts it
under the same population and time point whatever the file is called.
