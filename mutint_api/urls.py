from django.urls import re_path
from mutint_common.guard_registry import costly

from mutint_api import views

# Mounted at ^api/ (apps.py). Every route is GET and public-projects-only; see views.py.
# Names carry the `api_` prefix so they cannot collide with the pages' own route names --
# core has `reference_view`, and a plugin must not shadow it.
urlpatterns = [
    re_path(r'^$', costly('api')(views.index), name='api_index'),
    re_path(r'^projects/$', costly('api')(views.projects), name='api_projects'),
    re_path(r'^projects/(?P<pk>\d+)/$', costly('api')(views.project), name='api_project'),
    re_path(r'^experiments/$', costly('api')(views.experiments), name='api_experiments'),
    re_path(r'^experiments/(?P<pk>\d+)/$', costly('api')(views.experiment), name='api_experiment'),
    re_path(r'^experiments/(?P<pk>\d+)/samples/$', costly('api')(views.experiment_samples),
            name='api_experiment_samples'),
    re_path(r'^experiments/(?P<pk>\d+)/mutations/$', costly('api')(views.experiment_mutations),
            name='api_experiment_mutations'),
    re_path(r'^experiments/(?P<pk>\d+)/reference/$', costly('download')(views.experiment_reference),
            name='api_experiment_reference'),
    re_path(r'^experiments/(?P<pk>\d+)/archive$', costly('download')(views.experiment_archive),
            name='api_experiment_archive'),
    re_path(r'^experiments/(?P<pk>\d+)/versions/$', costly('api')(views.experiment_versions),
            name='api_experiment_versions'),
    re_path(r'^projects/(?P<pk>\d+)/versions/$', costly('api')(views.project_versions),
            name='api_project_versions'),
    re_path(r'^categories/$', costly('api')(views.study_categories), name='api_categories'),
    re_path(r'^samples/$', costly('api')(views.samples), name='api_samples'),
    re_path(r'^samples/(?P<pk>\d+)/$', costly('api')(views.sample), name='api_sample'),
    re_path(r'^samples/(?P<pk>\d+)/gd$', costly('api')(views.sample_gd), name='api_sample_gd'),
    re_path(r'^samples/(?P<pk>\d+)/vcf$', costly('api')(views.sample_vcf), name='api_sample_vcf'),
    re_path(r'^genes/$', costly('api')(views.genes), name='api_genes'),
    re_path(r'^mutations/$', costly('api')(views.mutations), name='api_mutations'),
]
