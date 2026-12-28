"""The public read API, end to end, over a real import.

One public experiment imported through the breseq-folder fixture -- two samples in one
population at two time points, a SNP shared by both and an AMP in one -- beside a private
experiment that must never appear. Every endpoint is read as an anonymous client, because
that is who the API is for.

Runs only in an assembled project: `./mutint test mutint_api`.
"""

import json
import shutil
import tempfile

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from mutint_experiment import accessions
from mutint_experiment.models import Experiment, Project, StudyCategory
from mutint_import import breseq_folder
from mutint_import.tests import breseq_fixture
from mutint_sample.tests.second_caller import add_second_caller
from mutint_sample.models import Mutation, Sample

GD_FIXED = """#=GENOME_DIFF\t1.0
#=REFSEQ\ttest_ref
SNP\t1\t.\ttest_ref\t100\tA\tgene_name=thrA\tgene_product=aspartokinase\tfrequency=1
AMP\t2\t.\ttest_ref\t120\t10\t3\tgene_name=thrA\tgene_product=aspartokinase\tfrequency=1
"""

GD_POLYMORPHIC = """#=GENOME_DIFF\t1.0
#=REFSEQ\ttest_ref
SNP\t1\t.\ttest_ref\t100\tA\tgene_name=thrA\tgene_product=aspartokinase\tfrequency=0.42
"""


class _Fixture(TestCase):
    def setUp(self):
        User.objects.create(username="tester", email="t@e.com", is_active=True, is_staff=True)
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)

        self.experiment = self._import("Public", "pub", public=True)
        self.private = self._import("Private", "priv", public=False)
        self.samples = list(Sample.objects.filter(
            population__experiment=self.experiment).order_by("time_point"))

    def _import(self, project_name, experiment_name, *, public):
        drop = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, drop, True)
        breseq_fixture.write_sample(drop, "1-1-1-1", gd_text=GD_FIXED)
        breseq_fixture.write_sample(drop, "1-2-1-1", gd_text=GD_POLYMORPHIC)
        breseq_folder.import_breseq_folders(
            drop, project_name=project_name, experiment_name=experiment_name,
            owner_name="tester")
        experiment = Experiment.objects.get(name=experiment_name)
        Project.objects.filter(pk=experiment.project_id).update(is_public=public)
        return Experiment.objects.get(pk=experiment.pk)

    def get(self, path, **params):
        response = self.client.get(path, params)
        return response.status_code, (json.loads(response.content)
                                      if response["Content-Type"].startswith("application/json")
                                      else response.content.decode())


class IndexTestCase(_Fixture):
    def test_the_index_names_the_versions_and_the_collections(self):
        from mutint_common.version import __version__
        status, body = self.get("/api/")
        self.assertEqual(200, status)
        self.assertEqual(__version__, body["mutint"])
        self.assertEqual(1, body["api"])
        self.assertEqual("/api/projects/", body["projects_url"])
        self.assertEqual(["min_freq", "max_freq", "ignore_genes", "hide_callers"],
                         body["filter_parameters"])

    def test_get_only(self):
        self.assertEqual(405, self.client.post("/api/projects/").status_code)


class ProjectsTestCase(_Fixture):
    def test_only_public_projects_are_listed(self):
        status, body = self.get("/api/projects/")
        self.assertEqual(200, status)
        self.assertEqual(["Public"], [p["name"] for p in body["projects"]])
        self.assertEqual([self.experiment.id], body["projects"][0]["experiment_ids"])

    def test_a_private_project_is_absent_not_forbidden(self):
        status, body = self.get("/api/projects/%d/" % self.private.project_id)
        self.assertEqual(404, status)
        self.assertIn("error", body)

    def test_a_project_lists_its_experiments(self):
        status, body = self.get("/api/projects/%d/" % self.experiment.project_id)
        self.assertEqual(200, status)
        self.assertEqual([self.experiment.id], [e["id"] for e in body["experiments"]])
        self.assertEqual("/api/experiments/%d/" % self.experiment.id,
                         body["experiments"][0]["url"])

    def test_a_deleted_project_is_absent(self):
        from django.utils import timezone
        Project.objects.filter(pk=self.experiment.project_id).update(deleted_at=timezone.now())
        self.assertEqual([], self.get("/api/projects/")[1]["projects"])
        self.assertEqual(404, self.get("/api/experiments/%d/" % self.experiment.id)[0])


class ExperimentsTestCase(_Fixture):
    def test_only_public_experiments_are_listed(self):
        status, body = self.get("/api/experiments/")
        self.assertEqual([self.experiment.id], [e["id"] for e in body["experiments"]])

    def test_an_experiment_carries_its_populations_and_samples(self):
        status, body = self.get("/api/experiments/%d/" % self.experiment.id)
        self.assertEqual(200, status)
        self.assertEqual("pub", body["name"])
        self.assertEqual(["1"], [p["name"] for p in body["populations"]])
        self.assertEqual(["1-1-1-1", "1-2-1-1"], [s["source_name"] for s in body["samples"]])
        self.assertEqual([1.0, 2.0], [s["time_point"] for s in body["samples"]])
        self.assertIsNone(body["ancestor_sample_id"])
        self.assertFalse(body["locked"])

    def test_a_sample_payload_has_what_an_importer_needs_and_no_page_links(self):
        status, body = self.get("/api/samples/%d/" % self.samples[0].id)
        self.assertEqual(200, status)
        for key in ("source_name", "population", "time_point", "name", "sample_type",
                    "treatment", "breseq", "sequencing", "curation", "inputs", "gd_url",
                    "vcf_url"):
            self.assertIn(key, body)
        self.assertEqual("clonal", body["sample_type"])
        self.assertEqual("", body["treatment"])
        self.assertNotIn("url", body)
        self.assertNotIn("aledb.org", json.dumps(body))

    def test_a_samples_treatment_is_published_and_narrows_the_list(self):
        sample = self.samples[0]
        sample.treatment = "glucose"
        sample.save(update_fields=["treatment"])
        experiment_id = sample.population.experiment_id
        status, body = self.get("/api/samples/%d/" % sample.id)
        self.assertEqual("glucose", body["treatment"])
        status, body = self.get("/api/experiments/%d/samples/?treatment=glucose" % experiment_id)
        self.assertEqual(200, status)
        self.assertEqual([sample.id], [s["id"] for s in body["samples"]])
        status, body = self.get("/api/experiments/%d/samples/?treatment=lactose" % experiment_id)
        self.assertEqual([], body["samples"])
        status, body = self.get("/api/experiments/%d/samples/" % experiment_id)
        self.assertGreater(len(body["samples"]), 1)

    def test_a_sample_publishes_what_it_was_made_from(self):
        """The half of the SRA story that makes a pulled sample reproducible: a consumer can
        see what a public sample was built from, not only what it was called."""
        from mutint_sample import inputs

        sample = self.samples[0]
        inputs.record_inputs(sample, [
            inputs.Input(inputs.KIND_READS, "a_R1.fastq.gz", 1, 1),
            inputs.Input(inputs.KIND_READS, "a_R2.fastq.gz", 1, 2),
        ])

        _status, body = self.get("/api/samples/%d/" % sample.id)

        self.assertEqual(["a_R1.fastq.gz", "a_R2.fastq.gz"],
                         [entry["value"] for entry in body["inputs"]])
        self.assertEqual([1, 1], [entry["group"] for entry in body["inputs"]])

    def test_a_sample_publishes_the_public_runs_it_came_from(self):
        from mutint_sample import sequencing_runs
        from mutint_sample.models import SampleRun, SequencingRun

        sample = self.samples[0]
        self.assertEqual([], self.get(reverse("api_sample", args=[sample.id]))[1]["sequencing_runs"])
        sequencing_runs.save_pairings(sample, [
            {"run": "SRR1111111", "basis": SampleRun.NAME, "note": "clone name"}], None)
        SequencingRun.objects.update(biosample="SAMN00000001", study="PRJNA000001",
                                     experiment="SRX0000001", reads=10)
        [run] = self.get(reverse("api_sample", args=[sample.id]))[1]["sequencing_runs"]
        self.assertEqual(
            ("SRR1111111", "name", True, "clone name", "SAMN00000001", "PRJNA000001", 10),
            (run["run"], run["basis"], run["inferred"], run["note"], run["biosample"],
             run["study"], run["reads"]))
        # The old group of that name is still there, and still something else.
        self.assertIn("reference_genome", self.get(reverse("api_sample", args=[sample.id]))[1]["sequencing"])

    def test_samples_are_found_by_run_and_a_private_one_is_not(self):
        from mutint_sample import sequencing_runs
        from mutint_sample.models import SampleRun, SequencingRun

        hidden = Sample.objects.filter(population__experiment=self.private).first()
        for sample in (self.samples[0], hidden):
            sequencing_runs.save_pairings(sample, [
                {"run": "SRR1111111", "basis": SampleRun.STATED, "note": ""}], None)
        SequencingRun.objects.update(biosample="SAMN00000001", biosample_alias="SRS0000001",
                                     study="PRJNA000001", experiment="SRX0000001",
                                     submission="SRA0000001")
        for query in ("run=SRR1111111", "experiment=srx0000001", "submission=SRA0000001",
                      "biosample=SAMN00000001", "biosample=SRS0000001", "study=PRJNA000001"):
            with self.subTest(query):
                found = self.get(reverse("api_samples") + "?" + query)[1]["samples"]
                self.assertEqual([self.samples[0].id], [one["id"] for one in found])
        self.assertEqual([], self.get(reverse("api_samples") + "?run=SRR2222222")[1]["samples"])
        for query in ("", "?run=PRJNA000001", "?run=SRR1111111&study=PRJNA000001"):
            self.assertEqual(400, self.client.get(reverse("api_samples") + query).status_code)

    def test_what_an_imported_sample_publishes_is_what_the_importer_recorded(self):
        """The fixture builds its samples through the real breseq-folder importer, so this is
        core's own record travelling out rather than something the test planted."""
        body = self.get("/api/samples/%d/" % self.samples[1].id)[1]

        self.assertEqual([{"kind": "folder", "value": self.samples[1].source_name,
                           "group": 0, "mate": None}],
                         body["inputs"])

    def test_the_ancestor_is_listed_and_named(self):
        self.experiment.set_ancestor(self.samples[0])
        status, body = self.get("/api/experiments/%d/" % self.experiment.id)
        self.assertEqual(self.samples[0].id, body["ancestor_sample_id"])
        self.assertIn(self.samples[0].id, [s["id"] for s in body["samples"]])

    def test_accession_numbers_are_published_where_the_site_has_them(self):
        url = reverse("api_experiment", args=[self.experiment.pk])
        with self.settings(MUTINT_ACCESSIONS={}):
            self.assertNotIn("accession", self.client.get(url).content.decode())
        with self.settings(MUTINT_ACCESSIONS={"project": "TSTP", "experiment": "TSTX",
                                              "sample": "TSTS"}):
            accessions.ensure(self.experiment)
            text = self.client.get(url).content.decode()
            self.assertIn(self.experiment.accession, text)
            for sample in Sample.objects.filter(population__experiment=self.experiment):
                self.assertTrue(sample.accession)
                self.assertIn(sample.accession, text)
            self.assertIn(Project.objects.get(pk=self.experiment.project_id).accession, self.client.get(
                reverse("api_project", args=[self.experiment.project_id])).content.decode())

    def test_a_private_sample_is_absent(self):
        private = Sample.objects.filter(population__experiment=self.private).first()
        self.assertEqual(404, self.get("/api/samples/%d/" % private.id)[0])


class CategoriesTestCase(_Fixture):

    def test_an_experiment_carries_them_and_the_list_counts_public_ones_only(self):
        ltee = StudyCategory.objects.get(key="long-term-evolution")
        self.experiment.categories.add(ltee)
        self.private.categories.add(ltee, StudyCategory.objects.get(key="bioproduction"))
        listed = {one["key"]: one["experiments"]
                  for one in self.client.get("/api/categories/").json()["categories"]}
        self.assertEqual((1, 0), (listed["long-term-evolution"], listed["bioproduction"]))
        for word, found in (("long-term-evolution", 1), ("bioproduction", 0)):
            experiments = self.client.get(
                "/api/experiments/", {"category": word}).json()["experiments"]
            self.assertEqual(found, len(experiments))
        self.assertEqual(400, self.client.get("/api/experiments/?category=nope").status_code)
        payload = self.client.get("/api/experiments/%d/" % self.experiment.pk).json()
        self.assertEqual([{"key": "long-term-evolution", "name": "Long-term evolution"}],
                         payload["categories"])


class MutationsTestCase(_Fixture):
    def test_an_experiments_mutations_are_matrix_shaped(self):
        status, body = self.get("/api/experiments/%d/mutations/" % self.experiment.id)
        self.assertEqual(200, status)
        self.assertEqual({("SNP", 100), ("AMP", 120)},
                         {(m["mutation_type"], m["start_position"]) for m in body["mutations"]})
        self.assertEqual(3, body["count"], "two calls of the SNP, one of the AMP")
        snp = [m for m in body["mutations"] if m["mutation_type"] == "SNP"][0]
        frequencies = sorted(c["frequency"] for c in body["calls"] if c["mutation_id"] == snp["id"])
        self.assertEqual([0.42, 1.0], frequencies)
        self.assertEqual("thrA", snp["gene"])

    def test_the_readers_filter_applies_and_a_bad_one_is_a_400(self):
        status, body = self.get("/api/experiments/%d/mutations/" % self.experiment.id,
                                min_freq="50")
        self.assertEqual(200, status)
        self.assertEqual(2, body["count"], "the 42% call is hidden")
        status, body = self.get("/api/experiments/%d/mutations/" % self.experiment.id,
                                min_freq="lots")
        self.assertEqual(400, status)
        self.assertIn("error", body)

    def test_the_experiment_is_published_whole_ancestor_included(self):
        self.experiment.set_ancestor(self.samples[0])
        status, body = self.get("/api/experiments/%d/mutations/" % self.experiment.id)
        self.assertEqual(3, body["count"])
        self.assertEqual(self.samples[0].id, body["ancestor_sample_id"])

    def test_the_cross_experiment_lookup_subtracts_ancestry(self):
        status, body = self.get("/api/mutations/", gene="thrA")
        self.assertEqual(200, status)
        self.assertEqual(3, body["count"], "the private experiment's calls are absent")
        self.assertEqual({self.experiment.id}, {m["experiment_id"] for m in body["mutations"]})
        self.experiment.set_ancestor(self.samples[0])
        status, body = self.get("/api/mutations/", gene="thrA")
        self.assertEqual(0, body["count"], "everything in the ancestor is subtracted")

    def test_the_lookup_needs_a_criterion_and_ids_must_be_ids(self):
        self.assertEqual(400, self.get("/api/mutations/")[0])
        self.assertEqual(400, self.get("/api/mutations/", project="seven")[0])
        status, body = self.get("/api/mutations/", experiment=str(self.private.id))
        self.assertEqual(0, body["count"])

    def test_the_lookup_can_name_a_strain_and_a_project(self):
        from mutint_experiment.models import Population
        Population.objects.filter(experiment=self.experiment).update(strain="MG1655")
        self.assertEqual(3, self.get("/api/mutations/", strain="MG1655")[1]["count"])
        self.assertEqual(0, self.get("/api/mutations/", strain="REL606")[1]["count"])
        self.assertEqual(3, self.get("/api/mutations/",
                                     project=str(self.experiment.project_id))[1]["count"])


class GenesTestCase(_Fixture):
    def test_genes_are_listed_once_across_public_projects(self):
        status, body = self.get("/api/genes/")
        self.assertEqual(200, status)
        self.assertEqual(["thrA"], body["genes"])

    def test_an_ignored_gene_is_not_listed(self):
        self.assertEqual([], self.get("/api/genes/", ignore_genes="thrA")[1]["genes"])


class FilesTestCase(_Fixture):
    def test_a_samples_gd_is_the_importable_file(self):
        response = self.client.get("/api/samples/%d/gd" % self.samples[0].id)
        self.assertEqual(200, response.status_code)
        self.assertEqual('attachment; filename="1-1-1-1.gd"', response["Content-Disposition"])
        text = response.content.decode()
        self.assertTrue(text.startswith("#=GENOME_DIFF\t1.0"))
        self.assertIn("SNP", text)
        self.assertIn("\t100\t", text)

    def test_a_sample_that_came_from_no_vcf_gets_a_generated_one(self):
        response = self.client.get("/api/samples/%d/vcf" % self.samples[0].id)
        self.assertEqual(200, response.status_code)
        text = response.content.decode()
        self.assertTrue(text.startswith("##fileformat=VCFv4.2\n##source=MutInt "))
        self.assertIn("##contig=<ID=test_ref,", text)
        self.assertIn("\t100\t", text)

    def test_the_archive_is_the_whole_experiment_as_a_zip(self):
        import io
        import zipfile

        status, body = self.get("/api/experiments/%d/" % self.experiment.id)
        self.assertEqual("/api/experiments/%d/archive" % self.experiment.id, body["archive_url"])

        response = self.client.get(body["archive_url"])
        self.assertEqual(200, response.status_code)
        self.assertEqual("application/zip", response["Content-Type"])
        self.assertEqual('attachment; filename="pub.zip"', response["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(response.content)) as zipped:
            names = zipped.namelist()
            manifest = json.loads(zipped.read("pub/mutint.json").decode())
        self.assertEqual("mutint-archive", manifest["format"])
        self.assertEqual({"1-1-1-1", "1-2-1-1"},
                         {entry["source_name"] for entry in manifest["samples"]})
        self.assertIn("pub/reference/reference.fasta", names)
        self.assertIn("pub/samples/1-1-1-1.gd", names)

    def test_a_private_experiments_archive_is_absent(self):
        self.assertEqual(404, self.client.get(
            "/api/experiments/%d/archive" % self.private.id).status_code)

    def test_a_private_samples_files_are_absent(self):
        private = Sample.objects.filter(population__experiment=self.private).first()
        self.assertEqual(404, self.client.get("/api/samples/%d/gd" % private.id).status_code)
        self.assertEqual(404, self.client.get("/api/samples/%d/vcf" % private.id).status_code)

    def test_the_reference_endpoint_says_where_the_files_are(self):
        status, body = self.get("/api/experiments/%d/reference/" % self.experiment.id)
        self.assertEqual(200, status)
        self.assertEqual(self.experiment.id, body["experiment_id"])
        self.assertIn("contigs", body)
        if body["contigs"]:
            self.assertEqual("/mutations/reference/%d/fasta" % self.experiment.id, body["fasta_url"])
        else:
            self.assertIsNone(body["fasta_url"])


class SeveralCallersTestCase(_Fixture):
    def setUp(self):
        super().setUp()
        add_second_caller(self.experiment)
        self.path = "/api/experiments/%d/mutations/" % self.experiment.id

    def test_every_callers_calls_or_one_per_mutation(self):
        calls = self.get(self.path)[1]["calls"]
        self.assertEqual(6, len(calls))
        self.assertEqual({"breseq", "gatk"}, {call["source"] for call in calls})
        merged = self.get(self.path, merged="1")[1]["calls"]
        self.assertEqual(3, len(merged))
        self.assertEqual({"breseq"}, {call["source"] for call in merged})
        self.assertEqual(3, self.get("/api/mutations/", gene="thrA", merged=1,
                                     experiment=self.experiment.id)[1]["count"])
        self.assertEqual(400, self.get(self.path, merged="maybe")[0])

    def test_the_filter_reads_the_merged_frequency(self):
        """gatk puts everything at 37%; breseq leads."""
        self.assertEqual(2, len(self.get(self.path, merged=1, min_freq=90)[1]["calls"]))

    def test_a_sample_says_whose_results_it_holds_and_gives_each(self):
        sample = self.samples[0]
        body = self.get("/api/samples/%d/" % sample.id)[1]
        self.assertEqual({"breseq", "gatk"}, {one["name"] for one in body["call_sets"]})
        status, text = self.get(body["gd_url"], source="gatk")
        self.assertIn("frequency=0.37", text)
        self.assertNotIn("frequency=0.37", self.get(body["gd_url"])[1])
        self.assertEqual(404, self.get(body["gd_url"], source="lofreq")[0])


class VersionsTestCase(_Fixture):
    """Released versions, on a site that has them; no trace on one that does not."""

    ON = dict(MUTINT_ACCESSIONS={"project": "TSTP", "experiment": "TSTX", "sample": "TSTS"},
              MUTINT_ACCESSION_VERSIONS=True)

    def test_a_site_without_versions_has_none(self):
        from django.test import override_settings

        with override_settings(MUTINT_ACCESSION_VERSIONS=False):
            self._has_none()

    def _has_none(self):
        self.assertNotIn("version", self.get("/api/experiments/%d/" % self.experiment.id)[1])
        self.assertEqual(404, self.get("/api/experiments/%d/versions/" % self.experiment.id)[0])

    def test_versions_are_listed_and_a_kept_archive_is_served(self):
        from django.test import override_settings
        from mutint_import import releases

        with override_settings(**self.ON):
            releases.release(self.experiment, None, "First release")
            self.experiment.refresh_from_db()
            self.assertEqual(1, self.get("/api/experiments/%d/" % self.experiment.id)[1]["version"])
            listed = self.get("/api/experiments/%d/versions/" % self.experiment.id)[1]["versions"]
            self.assertEqual([(1, "First release")],
                             [(one["version"], one["note"]) for one in listed])
            self.assertEqual({1}, {one["version"] for one in listed[0]["samples"]})
            project = self.get("/api/projects/%d/versions/" % self.experiment.project_id)[1]
            self.assertEqual([self.experiment.accession],
                             [one["accession"] for one in project["versions"][0]["experiments"]])
            url = "/api/experiments/%d/archive" % self.experiment.id
            self.assertEqual(200, self.client.get(url, {"version": 1}).status_code)
            self.assertEqual(404, self.client.get(url, {"version": 2}).status_code)
            self.assertEqual(400, self.client.get(url, {"version": "x"}).status_code)

