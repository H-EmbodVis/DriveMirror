"""Fidelity rubric judging: frozen checkpoint banks, judge runtimes, Harbor export, collection and aggregation.

Modules: ``runtime_v2c`` / ``runtime_it2c`` (in-container evidence tools and validators), ``contract`` and
``media`` (IT2C contract and evidence helpers), ``package`` (judge input freezing), ``harbor_export``,
``collect`` and ``aggregate``. This package must stay importable with the standard library only, because
it is copied into the judge container.
"""
