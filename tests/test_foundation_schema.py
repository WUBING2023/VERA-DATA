from copy import deepcopy

from nexus.foundation_schema import suggest_schema_bindings


def test_source_bound_text_can_support_an_anonymous_column_without_changing_bindings():
    titles = [f"Distinct title for item {i}" for i in range(16)]
    catalogs = {
        "primary": {"name": titles, "source_pk": [str(i) for i in range(16)]},
        "second": {"opaque_a": [f"  {name.upper()}  " for name in titles],
                   "opaque_b": [f"Different label for row {i}" for i in range(16)],
                   "source_key": titles},
    }
    current = {"primary": {"id": "source_pk", "title": "name"}, "second": {"id": "source_key"}}
    prior = deepcopy(current)
    result = suggest_schema_bindings(catalogs, current, {"id": {"type": "string"}, "title": {"type": "string"}})
    candidate, = result
    assert (candidate.source, candidate.target, candidate.column) == ("second", "title", "opaque_a")
    evidence, = candidate.evidence
    assert (evidence.method, evidence.distinct_matches, evidence.observed_coverage) == ("same_task_exact_values", 16, 1.0)
    assert evidence.anchor_sources == ("primary",)
    assert current == prior
    assert not suggest_schema_bindings({"second": catalogs["second"]}, {"second": current["second"]},
                                       {"title": {"type": "string"}})


def test_shared_reference_values_and_equivalent_competing_columns_require_abstention():
    names = [f"Part family {i} display label" for i in range(18)]
    sources = {
        "known": {"display": names, "also_known": names},
        "observe": {"unbound_a": names, "unbound_b": names},
    }
    known = {"known": {"title": "display", "product_name": "also_known"}}
    schema = {"title": {"type": "string"}, "product_name": {"type": "string"}}
    assert not suggest_schema_bindings(sources, known, schema)
    assert not suggest_schema_bindings(sources, {"known": {"title": "display"}}, {"title": {"type": "string"}})
    selected = suggest_schema_bindings(sources, {"known": {"title": "display"}}, {"title": {"type": "string"}},
                                       candidate_columns={"observe": {"unbound_a"}})
    assert len(selected) == 1
    assert selected[0].column == "unbound_a"


def test_codes_need_a_distinct_vocabulary_and_no_competing_meaning():
    terms = ["North", "South", "East", "West", "Center"]
    data = {"anonymous": {"code": terms}}
    target = {"area_code": {"type": "string"}, "shipping_code": {"type": "string"}}
    assert not suggest_schema_bindings(data, {}, target, vocabularies={name: terms for name in target})
    (only,) = suggest_schema_bindings(data, {}, target, vocabularies={"area_code": terms})
    assert only.target == "area_code"
    evidence, = only.evidence
    assert evidence.method == "public_vocabulary" and not evidence.anchor_sources
    assert not suggest_schema_bindings(data, {}, {"area_code": {"type": "string", "enum": terms[:3]}})


def test_numbers_dates_short_identifiers_and_already_bound_targets_remain_unmapped():
    numbers = [str(i) for i in range(20, 50)]
    identifiers = [f"SKU-{i:05}" for i in range(32)]
    date_strings = [f"2023-01-{i:02}" for i in range(1, 31)]
    distractors = {"number": numbers, "sku": identifiers, "current": ["Prior confirmed field"] * 34,
                   "date": date_strings, "title_guess": ["This field also has evidence"] * 34}
    sources = {"a": distractors, "b": {f"c_{key}": values for key, values in distractors.items()}}
    schema = {"amount": {"type": "number"}, "sku": {"type": "string"}, "title": {"type": "string"},
              "date": {"type": "string", "format": "date"}, "supplierId": {"type": "string"}}
    known = {"a": {"amount": "number", "sku": "sku", "date": "date", "title": "title_guess"},
             "b": {"title": "c_current"}}
    assert not suggest_schema_bindings(sources, known, schema, vocabularies={"supplierId": identifiers})
