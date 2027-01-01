"""MutInt's public read API: what a public instance publishes, for another instance to pull.

Every endpoint is a GET that answers JSON -- or, for a sample's `.gd` and VCF, the file --
and every one sees **public projects only**: `Project.is_public`, and nothing about who is
asking. There is no authentication, because there is nothing here that the site does not
already show an anonymous visitor; a private project is absent rather than forbidden, so
the API cannot be used to learn that one exists.

**The consumer in mind is another MutInt.** A local instance pulls a public one's data:
list the projects, walk an experiment's populations and samples, take each sample's `.gd`
or VCF and the experiment's reference, and hand them to the same importer the Add page
uses. So the payloads use MutInt's own vocabulary and carry the fields an importer needs --
a sample's `source_name` (its `A-F-I-R` coordinate as imported), its time point, its
population's strain -- and never a link into a page.

Two things a caller chooses, in the query string, the way a reader chooses them on a page:

- **The filter.** `min_freq`, `max_freq`, `ignore_genes` and `hide_callers` are the pages' own parameters,
  parsed by the same `ViewFilter`, so the API and the UI cannot disagree about what
  `min_freq=20` means. Unfiltered by default. Anything unparseable is a 400 rather than a
  quiet "everything": a caller who sent `min_freq=abc` and got every call back would have a
  wrong answer dressed as a right one.
- **The ancestor.** An experiment's own data (`experiments/<id>/mutations/`) is published
  *whole*, ancestor's calls included, because a pull wants the record and the local instance
  can designate the ancestor itself -- the experiment payload says which sample it is. The
  cross-experiment lookup (`mutations/?gene=`) subtracts designated ancestry, the way Search
  does: it is asking a question about evolution, and an ancestral mutation is the answer to
  a different one.

**One mutation in one sample may be several calls**, one per caller that found it, each with its
own `source` and frequency. `?merged=1` asks for one per sample and mutation, the one the pages
show. Either way the filter reads the frequency the caller asked about: each call's own, or the
merged one. Results kept for comparison and not counted are in neither.
"""

import logging
import re

from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET

from mutint_common.constants import (REQUEST_ALL, REQUEST_TREATMENT, SAMPLE_TYPE_CLONAL,
                                    SAMPLE_TYPE_MIXED)
from mutint_common.logger import user_extra
from mutint_common.version import __version__
from mutint_experiment import accessions, categories, paths
from mutint_experiment.ancestor import exclude_all_ancestry
from mutint_experiment.models import Experiment, Project, StudyCategory, live
from mutint_experiment.caller_policy import not_counted
from mutint_filter.util import filter_mutation_calls, filtered_mutation_call_queryset
from mutint_filter.view_filter import PARAMS as FILTER_PARAMS, ViewFilter
from mutint_import.gd_import import export_gd_text
from mutint_import.vcf_export import export_vcf_text
from mutint_sample import ncbi, sequencing_runs
from mutint_sample.call_sets import sources_of
from mutint_sample.merged_calls import counted_calls, primary_calls, without_callers
from mutint_sample.models import MutationCall, Sample
from mutint_sample.util import get_mutation_call_queryset, get_ordered_sample_queryset

logger = logging.getLogger(__name__)

API_VERSION = 1

_HTML_TAG_RE = re.compile(r'<[^>]+>')
_GENE_SEP_RE = re.compile(r'[,|;]')
_VALID_GENE_RE = re.compile(r'[A-Za-z0-9]')


class BadRequest(Exception):
    """A caller's mistake, answered with a 400 and the reason."""


# --- the frame every endpoint shares -------------------------------------------------------

def api(fn):
    """GET only; JSON errors with the same shape for 400, 404 and 500."""
    @require_GET
    def wrapped(request, *args, **kwargs):
        try:
            return fn(request, *args, **kwargs)
        except Http404 as missing:
            return JsonResponse({"error": str(missing) or "not found"}, status=404)
        except (BadRequest, ValueError) as bad:
            return JsonResponse({"error": str(bad)}, status=400)
        except Exception:  # noqa: BLE001 -- the API must answer JSON, whatever broke
            logger.exception("api %s broke", request.path, extra=user_extra(request))
            return JsonResponse({"error": "internal error"}, status=500)
    wrapped.__name__ = fn.__name__
    wrapped.__doc__ = fn.__doc__
    return wrapped


def _requested_calls(request, queryset, view_filter=None):
    """`queryset` as the client wants it: every caller's calls, or with `merged` one per
    sample and mutation, as the experiment counts them.

    Every caller's are the calls as stored: one somebody ignored is among them, and says so
    (`review`), and so are those of a caller the experiment does not count
    (`callers_not_counted`). `hide_callers` applies to both."""
    merged = request.GET.get("merged", "0").strip().lower()
    if merged in ("1", "true"):
        return counted_calls(queryset, view_filter)
    if merged in ("0", "false", ""):
        return without_callers(primary_calls(queryset, ignored=True),
                               view_filter.hide_callers if view_filter else ())
    raise BadRequest("merged must be 1 or 0")


def _requested_filter(request):
    """The caller's filter, or None: the page's own parameters, parsed by `ViewFilter`."""
    if not any(name in request.GET for name in FILTER_PARAMS):
        return None
    return ViewFilter.from_params(request.GET)


# --- what is public ------------------------------------------------------------------------

def _projects():
    return live(Project.objects.filter(is_public=True)).order_by("name", "id")


def _project(pk):
    project = _projects().filter(pk=pk).first()
    if project is None:
        raise Http404("no public project %s" % pk)
    return project


def _experiments():
    return live(Experiment.objects.filter(project__is_public=True,
                                          project__deleted_at__isnull=True)
                ).select_related("project").prefetch_related("categories"
                                                              ).order_by("project__name", "name", "id")


def _experiment(pk):
    experiment = _experiments().filter(pk=pk).first()
    if experiment is None:
        raise Http404("no public experiment %s" % pk)
    return experiment


def _samples(experiment):
    # The ancestor too: a pull wants the whole record, and the experiment payload says
    # which sample the ancestor is.
    return (get_ordered_sample_queryset(experiment.id, include_ancestor=True)
            .prefetch_related("call_sets", "sample_runs__run"))


def _sample(pk):
    sample = (Sample.objects.filter(pk=pk)
              .select_related("population__experiment__project").first())
    if sample is None or not _is_public(sample.population.experiment):
        raise Http404("no public sample %s" % pk)
    return sample


def _is_public(experiment):
    project = experiment.project
    return (experiment.deleted_at is None and project is not None
            and project.is_public and project.deleted_at is None)


def _public_calls():
    return MutationCall.objects.filter(**{
        paths.to_experiment(paths.FROM_CALL, "project__is_public"): True,
        paths.to_experiment(paths.FROM_CALL, "project__deleted_at__isnull"): True,
        paths.to_experiment(paths.FROM_CALL, "deleted_at__isnull"): True,
    })


# --- payloads ------------------------------------------------------------------------------

def _accession(obj):
    """Its permanent number, on a site that issues them; no key at all on one that does not."""
    if not accessions.enabled():
        return {}
    # Its version too, on a site that releases them: 0 is never released.
    versioned = {"version": obj.version} if accessions.versions_enabled() else {}
    return {"accession": obj.accession, **versioned}


def _versions(releases, held):
    """A project's or an experiment's released versions, newest first."""
    return {"versions": [{"version": one.version, "released_at": one.released_at.isoformat(),
                          "note": one.note, held: getattr(one, held)} for one in releases]}


def project_payload(project, experiment_ids=None):
    if experiment_ids is None:
        experiment_ids = list(_experiments().filter(project=project)
                              .values_list("id", flat=True))
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "status": project.status,
        "created": project.date.isoformat() if project.date else None,
        "experiment_ids": experiment_ids,
        "url": reverse("api_project", args=[project.id]),
        **_accession(project),
    }


def experiment_payload(experiment):
    return {
        "id": experiment.id,
        "project_id": experiment.project_id,
        "name": experiment.name,
        "notes": experiment.notes or "",
        "publications": [{"title": pub.title, "url": pub.url}
                         for pub in experiment.publication_set.order_by("id")],
        "created": experiment.date.isoformat() if experiment.date else None,
        "locked": experiment.locked_at is not None,
        "ancestor_sample_id": experiment.ancestor_id,
        "callers_not_counted": list(not_counted(experiment)),
        "categories": [{"key": one.key, "name": one.name} for one in experiment.categories.all()],
        "url": reverse("api_experiment", args=[experiment.id]),
        "samples_url": reverse("api_experiment_samples", args=[experiment.id]),
        "mutations_url": reverse("api_experiment_mutations", args=[experiment.id]),
        "reference_url": reverse("api_experiment_reference", args=[experiment.id]),
        "archive_url": reverse("api_experiment_archive", args=[experiment.id]),
        **_accession(experiment),
    }


def population_payload(population):
    return {
        "id": population.id,
        "name": population.name,
        "strain": population.strain or "",
        "species": population.species or "",
        "description": population.description or "",
    }


def sample_payload(sample):
    population = sample.population
    return {
        "id": sample.id,
        "experiment_id": population.experiment_id,
        "population_id": population.id,
        "population": population.name,
        "time_point": sample.time_point,
        "name": sample.name,
        "label": sample.label,
        "description": sample.description or "",
        # The condition the sample was grown under, a free-text label; "" for none. The
        # `metadata.csv` an importer places by carries the same column.
        "treatment": sample.treatment or "",
        # The coordinate as it was imported (`A-F-I-R`), which is what a local instance
        # names the file it pulls, so the importer places it the same way.
        "source_name": sample.source_name or "",
        **_accession(sample),
        "sample_type": SAMPLE_TYPE_MIXED if sample.is_mixed else SAMPLE_TYPE_CLONAL,
        "is_hypermutator": sample.is_hypermutator,
        "is_contaminated": sample.is_contaminated,
        "is_low_coverage": sample.is_low_coverage,
        # The three supplemental groups core writes, verbatim: what breseq said about
        # itself, how the sample was sequenced, and what a curator noted.
        "breseq": dict(sample.breseq),
        "sequencing": dict(sample.sequencing),
        "curation": dict(sample.curation),
        # What the sample was made from -- read files, an SRA accession, the `.gd` or folder
        # it was imported from -- with mates sharing a `group`. Empty for anything imported
        # before core started recording it, which is not backfilled.
        "inputs": list(sample.inputs),
        # The public sequencing runs it is recorded as coming from, each with what the read
        # archive says of the run and the `basis` of the match; `inferred` marks one made
        # from a name or a count, and `partial` a sample holding under 90% of the run's
        # reads (null where either count is unknown). Not `sequencing`, above, which is the
        # reference and date the sample's file named.
        "sequencing_runs": sequencing_runs.described(sample),
        "bam_stored": sample.bam_stored,
        "coverage_stored": sample.coverage_stored,
        "report_stored": sample.report_stored,
        # Whose results the sample holds. `name` is a call's `source`, and what `?source=`
        # takes on the two file links; a mutation added by hand has the source "manual" and no
        # entry here.
        "call_sets": [{"name": one.name, "caller": one.caller, "version": one.version,
                       "is_primary": one.is_primary} for one in sample.call_sets.all()],
        "gd_url": reverse("api_sample_gd", args=[sample.id]),
        "vcf_url": reverse("api_sample_vcf", args=[sample.id]),
    }


def mutation_payload(mutation):
    return {
        "id": mutation.id,
        "experiment_id": mutation.experiment_id,
        "seq_id": mutation.seq_id or "",
        "start_position": mutation.start_position,
        "end_position": mutation.end_position,
        "mutation_type": mutation.mutation_type,
        "sequence_change": mutation.sequence_change,
        "protein_change": mutation.protein_change or "",
        "gene": mutation.gene or "",
        "gene_name": mutation.gene_name or "",
        "locus_tag": mutation.locus_tag or "",
        "product": mutation.product or "",
        "snp_type": mutation.snp_type or "",
        "mutation_category": mutation.mutation_category or "",
        "feature_length": mutation.feature_length,
        "annotation": mutation.annotation,
    }


def call_payload(call):
    return {
        "id": call.id,
        "mutation_id": call.mutation_id,
        "sample_id": call.sample_id,
        "frequency": call.frequency,
        "present": call.present,
        "source": call.source or "",
        # `ignored` or `kept` by a curator, or null.
        "review": call.review,
    }


def _calls_payload(calls):
    """`{"mutations": [...], "calls": [...]}` -- each mutation once, each call once.

    Matrix-shaped rather than nested, so a mutation carried by forty samples is described
    once and a caller can pivot either way.
    """
    mutations = {}
    rows = []
    for call in calls:
        if call.mutation_id not in mutations:
            mutations[call.mutation_id] = mutation_payload(call.mutation)
        rows.append(call_payload(call))
    return {"mutations": list(mutations.values()), "calls": rows,
            "count": len(rows)}


# --- endpoints -----------------------------------------------------------------------------

@api
def index(request):
    """What this API is, and where its collections are."""
    return JsonResponse({
        "mutint": __version__,
        "api": API_VERSION,
        "projects_url": reverse("api_projects"),
        "experiments_url": reverse("api_experiments"),
        "categories_url": reverse("api_categories"),
        "samples_url": reverse("api_samples"),
        "genes_url": reverse("api_genes"),
        "mutations_url": reverse("api_mutations"),
        "filter_parameters": list(FILTER_PARAMS),
    })


@api
def projects(request):
    experiments_by_project = {}
    for project_id, experiment_id in _experiments().values_list("project_id", "id"):
        experiments_by_project.setdefault(project_id, []).append(experiment_id)
    return JsonResponse({"projects": [
        project_payload(project, experiments_by_project.get(project.id, []))
        for project in _projects()]})


@api
def project(request, pk):
    project = _project(pk)
    return JsonResponse({
        **project_payload(project),
        "experiments": [experiment_payload(e)
                        for e in _experiments().filter(project=project)],
    })


@api
def experiments(request):
    found = _experiments()
    if request.GET.get("category"):
        category = categories.find(request.GET["category"])
        if category is None:
            return JsonResponse({"error": "no study category %s" % request.GET["category"]},
                                status=400)
        found = found.filter(categories=category)
    return JsonResponse({"experiments": [experiment_payload(e) for e in found]})


@api
def study_categories(request):
    """The site's study categories, each with how many public experiments have it."""
    used = {one.pk: one.n for one in categories.counts(_experiments())}
    return JsonResponse({"categories": [
        {"key": one.key, "name": one.name, "definition": one.definition, "field": one.field,
         "experiments": used.get(one.pk, 0)} for one in StudyCategory.objects.all()]})


@api
def experiment(request, pk):
    experiment = _experiment(pk)
    samples = list(_samples(experiment).select_related("population"))
    populations = {}
    for sample in samples:
        populations.setdefault(sample.population_id, sample.population)
    return JsonResponse({
        **experiment_payload(experiment),
        "project": project_payload(experiment.project),
        "populations": [population_payload(p) for p in populations.values()],
        "samples": [sample_payload(s) for s in samples],
    })


@api
def experiment_samples(request, pk):
    experiment = _experiment(pk)
    samples = _samples(experiment)
    # `?treatment=` narrows to the samples under one treatment, the page selectors' own
    # parameter; anything else, or nothing, is every sample.
    treatment = request.GET.get(REQUEST_TREATMENT)
    if treatment and treatment != REQUEST_ALL:
        samples = samples.filter(treatment=treatment)
    return JsonResponse({"samples": [
        sample_payload(s) for s in samples.select_related("population")]})


@api
def experiment_mutations(request, pk):
    """Every call in the experiment, through the caller's filter, ancestor included."""
    experiment = _experiment(pk)
    view_filter = _requested_filter(request)
    calls = filter_mutation_calls(_requested_calls(
        request, get_mutation_call_queryset(experiment.id), view_filter),
                                  view_filter=view_filter)
    return JsonResponse({"experiment_id": experiment.id,
                         "ancestor_sample_id": experiment.ancestor_id,
                         **_calls_payload(calls)})


@api
def experiment_reference(request, pk):
    """The reference's contigs, and where core serves the FASTA and GFF3 themselves."""
    experiment = _experiment(pk)
    contigs = [{
        "id": state["id"],
        "length": state["length"],
        "aliases": state["aliases"],
        "accession": state["accession"],
        "status": state["status"],
        "is_verified": state["is_verified"],
    } for state in ncbi.contig_states(experiment)]
    return JsonResponse({
        "experiment_id": experiment.id,
        "contigs": contigs,
        "fasta_url": reverse("reference_fasta", args=[experiment.id]) if contigs else None,
        "gff3_url": reverse("reference_gff3", args=[experiment.id]) if contigs else None,
    })


#: The parameters `/api/samples/` finds by, and the shape each takes.
RUN_PARAMS = {"run": ("accession",), "experiment": ("experiment",),
              "submission": ("submission",), "biosample": ("biosample", "biosample_alias"),
              "study": ("study", "study_alias")}


@api
def samples(request):
    """The public samples recorded as coming from a sequencing run, or from any run of an
    archive experiment, submission, BioSample or study. One of the five is required."""
    given = [(name, request.GET[name].strip()) for name in RUN_PARAMS
             if request.GET.get(name, "").strip()]
    if len(given) != 1:
        raise BadRequest("give one of %s" % ", ".join(RUN_PARAMS))
    name, number = given[0]
    if sequencing_runs.column_for(number) not in RUN_PARAMS[name]:
        raise BadRequest("%s is not the number of a %s" % (number, name))
    found = (sequencing_runs.find(number, experiments=_experiments())
             .prefetch_related("call_sets", "sample_runs__run"))
    return JsonResponse({"samples": [sample_payload(one) for one in found]})


@api
def sample(request, pk):
    sample = _sample(pk)
    return JsonResponse({**sample_payload(sample),
                         "population_detail": population_payload(sample.population)})


def _file(text, filename, content_type="text/plain; charset=utf-8"):
    response = HttpResponse(text, content_type=content_type)
    response["Content-Disposition"] = 'attachment; filename="%s"' % filename
    return response


def _exported(request, pk, write, extension):
    sample = _sample(pk)
    sources = request.GET.getlist("source")
    unknown = set(sources) - set(sources_of(sample))
    if unknown:
        raise Http404("sample %s has no results from %s" % (pk, ", ".join(sorted(unknown))))
    stem = ".".join([str(sample.source_name or sample.id)] + sources)
    return _file(write(sample, sources or None), "%s.%s" % (stem, extension))


@api
def sample_gd(request, pk):
    """The sample's mutations as a GenomeDiff, the file the Add page imports: every caller's
    in one, each mutation once, or with `?source=` (repeatable) those callers' only."""
    return _exported(request, pk, export_gd_text, "gd")


@api
def sample_vcf(request, pk):
    """The sample's mutations as VCF -- core's `vcf_export`: the file the sample arrived as,
    byte for byte, or one generated from its mutations for a sample that came from a `.gd`,
    whose header counts the mutations VCF cannot spell. `?source=` as for `sample_gd`."""
    return _exported(request, pk, export_vcf_text, "vcf")


@api
def experiment_archive(request, pk):
    """The whole experiment as a MutInt archive: reference, every sample's mutations and
    the experiment's details in one zip, which the MutInt Archive tab of another MutInt
    reads back. See `mutint_import.archive`. Absent for an experiment with no reference,
    since every mutation in it is defined against one."""
    from mutint_import import archive

    experiment = _experiment(pk)
    if request.GET.get("version"):
        return _kept_archive(experiment, request.GET["version"])
    # The latest release's kept file, while the data is still what it holds: nothing built.
    from mutint_import import releases
    payload = releases.current_archive(experiment)
    if payload is None:
        try:
            payload = archive.archive_bytes(experiment)
        except archive.ArchiveError:
            raise Http404("experiment %s has no reference genome to export" % pk)
    return _file(payload, archive.archive_filename(experiment),
                 content_type="application/zip")


def _kept_archive(experiment, version):
    """`?version=N`: the archive as that version was released, not as the data stands."""
    from mutint_experiment.models import Release
    from mutint_import import releases

    if not version.isdigit():
        raise BadRequest("version must be a whole number")
    release = (Release.objects.filter(accession=experiment.accession, version=int(version)).first()
               if accessions.versions_enabled() and experiment.accession else None)
    kept = releases.open_release(release) if release else None
    if kept is None:
        raise Http404("experiment %s has no version %s" % (experiment.pk, version))
    with kept:
        return _file(kept.read(), "%s.%d.zip" % (release.accession, release.version),
                     content_type="application/zip")


def _require_versions():
    if not accessions.versions_enabled():
        raise Http404("this site releases no versions")


@api
def experiment_versions(request, pk):
    """An experiment's released versions, newest first, each with its samples and the
    version each was at. `archive?version=N` is that version's data."""
    from mutint_import import releases

    _require_versions()
    experiment = _experiment(pk)
    return JsonResponse(_versions(releases.releases_of(experiment.accession), "samples"))


@api
def project_versions(request, pk):
    """A project's released versions, newest first, each with its experiments and the
    version each was at."""
    from mutint_import import releases

    _require_versions()
    return JsonResponse(_versions(releases.project_releases_of(_project(pk).accession),
                                  "experiments"))


def _strip_html(text):
    """breseq writes a gene column like `<i><b>168 genes</b><BR>yjgN`; the name is the tail."""
    if "<BR>" in text:
        text = text.rsplit("<BR>", 1)[-1]
    return _HTML_TAG_RE.sub("", text).strip()


@api
def genes(request):
    """Every gene named by a call in a public project, through the caller's filter."""
    view_filter = _requested_filter(request)
    queryset, _ = filtered_mutation_call_queryset(counted_calls(
        exclude_all_ancestry(_public_calls()), view_filter),
                                                  view_filter=view_filter)
    names = set()
    for entry in queryset.values_list("mutation__gene", flat=True).distinct():
        if not entry:
            continue
        for name in _GENE_SEP_RE.split(_strip_html(entry)):
            name = name.strip()
            if name and _VALID_GENE_RE.search(name):
                names.add(name)
    # "Do not list a gene I asked you to ignore" -- a set lookup here, where
    # `gene_is_filtered`'s per-mutation subset rule would be the wrong unit.
    if view_filter is not None and view_filter.genes:
        names -= view_filter.genes_set
    return JsonResponse({"genes": sorted(names), "count": len(names)})


@api
def mutations(request):
    """Calls across every public experiment matching `gene`, `strain`, `project` and/or
    `experiment`, designated ancestry subtracted, through the caller's filter."""
    criteria = {}
    gene = request.GET.get("gene", "").strip()
    strain = request.GET.get("strain", "").strip()
    if gene:
        criteria["mutation__gene__icontains"] = gene
    if strain:
        criteria[paths.to_population(paths.FROM_CALL, "strain")] = strain
    for name, path in (("project", paths.to_experiment(paths.FROM_CALL, "project_id")),
                       ("experiment", paths.to_experiment_id(paths.FROM_CALL))):
        value = request.GET.get(name, "").strip()
        if value:
            if not value.isdigit():
                raise BadRequest("%s must be an id" % name)
            criteria[path] = int(value)
    if not criteria:
        raise BadRequest("give at least one of gene, strain, project, experiment")
    view_filter = _requested_filter(request)
    calls = filter_mutation_calls(_requested_calls(request, exclude_all_ancestry(
                                      _public_calls().filter(**criteria)), view_filter),
                                  view_filter=view_filter)
    samples = {}
    for call in calls:
        if call.sample_id not in samples:
            samples[call.sample_id] = sample_payload(call.sample)
    return JsonResponse({"criteria": {k: request.GET[k] for k in
                                      ("gene", "strain", "project", "experiment")
                                      if request.GET.get(k, "").strip()},
                         "samples": list(samples.values()),
                         **_calls_payload(calls)})
