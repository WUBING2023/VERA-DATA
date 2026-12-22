from nexus.business_planning import INPUT_ENVELOPE, bounded_context, context_bytes


def context_with_width(width):
    fields = {f"data_warehouse_reference_{index:03}": {
        "type": "text", "declared_type": "TEXT", "null_count": 18} for index in range(width)}
    return {"requirement": "逐条交付证件 record_id 和工作区 result。",
            "sources": {"root": {"fields": {**fields, "public_record_id": {"type": "text"}}, "primary_key": ["public_record_id"]},
                        "lookup": {"fields": {**fields, "work_zone": {"type": "text", "semantic": "work_zone",
                                                                       "namespace": "operational_site", "comment": "实际记录地点"}},
                                   "unique_keys": [["work_zone"]]}},
            "source_replies": [{"source": "lookup", "fields": ["work_zone"], "text": "work_zone 是实际记录地点。"}]}


def test_request_envelope_packs_repeated_metadata_and_preserves_names_and_signed_evidence():
    context = context_with_width(65)
    assert context_bytes(context) > INPUT_ENVELOPE
    packed = bounded_context(context)
    assert context_bytes(packed) <= INPUT_ENVELOPE
    assert packed["field_metadata_format"]["array_columns"] == ("type", "semantic", "namespace", "unit", "comment")
    assert packed["sources"]["lookup"]["fields"]["work_zone"] == [
        "text", "work_zone", "operational_site", None, "实际记录地点"]
    assert packed["sources"]["root"]["fields"]["public_record_id"] == ""
    for name, source in context["sources"].items():
        assert source["fields"].keys() == packed["sources"][name]["fields"].keys()
        assert {key: value for key, value in source.items() if key != "fields"} == {
            key: value for key, value in packed["sources"][name].items() if key != "fields"}
    assert packed["source_replies"] == context["source_replies"]
    assert packed["requirement"] == context["requirement"]


def test_oversized_packed_catalog_does_not_hide_fields_to_fit_the_envelope():
    context = context_with_width(93)
    bounded = bounded_context(context)
    assert context_bytes(bounded) > INPUT_ENVELOPE
    assert sum(len(source["fields"]) for source in bounded["sources"].values()) == 188
