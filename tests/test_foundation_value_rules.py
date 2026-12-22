from decimal import Decimal

from nexus.foundation_value_rules import (
    canonical_colors, canonical_hardware_bus, canonical_hardware_form, canonical_hardware_interface,
    canonical_text_list, corroborated_storage_scale, date_projection, repair_text_encoding,
)


def test_date_projection_retains_precision_and_exclusive_boundary():
    assert date_projection("2004") is None
    projection = date_projection("2004-12", allow_interval_start=True)
    assert projection.raw == "2004-12"
    assert projection.value == "2004-12-01"
    assert projection.evidence == {
        "precision": "month", "earliest": "2004-12-01", "end_exclusive": "2005-01-01",
    }
    assert date_projection("2004-02-29").evidence == {"precision": "day"}
    assert date_projection("2003-02-29") is None
    assert date_projection("2004-02-29 invalid suffix") is None
    assert date_projection("02/03/2024", allow_interval_start=True) is None
    assert date_projection("2004-13", allow_interval_start=True) is None


def test_encoding_repair_is_reversible_and_leaves_healthy_text_unmodified():
    assert repair_text_encoding("glÃ¼cklich") == "glücklich"
    assert repair_text_encoding("glÃƒÂ¼cklich") == "glücklich"
    assert repair_text_encoding("bookâ€¦") == "book…"
    assert repair_text_encoding("bookâ€¦", ascii_punctuation=True) == "book..."
    assert repair_text_encoding("Ângela") is None
    assert repair_text_encoding("a customer’s name") is None


def test_typed_text_arrays_keep_order_duplicates_and_payloads_as_data():
    assert canonical_text_list("['glÃ¼cklich', 'x', 'x']") == '["glücklich","x","x"]'
    assert canonical_text_list(["alpha, beta", "gamma"]) == '["alpha, beta","gamma"]'
    assert canonical_text_list("['x', function_call()]") is None
    assert canonical_text_list("[['x']]") is None
    assert canonical_text_list("[0]") is None


def test_hardware_forms_keep_details_and_bus_projection_is_bounded():
    forms = {"2.5-inch", "3.5-inch", "M.2"}
    assert canonical_hardware_form('2.5" SATA', forms, compound=True) == "2.5-inch SATA"
    assert canonical_hardware_form("M.2 (2280)", forms) == "M.2 2280"
    assert canonical_hardware_form('2.6"', forms) is None
    assert canonical_hardware_form('2.5" SATA', forms) is None
    assert canonical_hardware_interface("USB-A and Lightning") == "USB Type-A and Lightning"
    assert canonical_hardware_interface("Micro USB adapter") == "Micro USB adapter"
    families = {"USB", "SATA", "SAS", "PCIe"}
    assert canonical_hardware_bus("SATA III", families) == "SATA"
    assert canonical_hardware_bus("USB 3.2 Gen 1 (USB 3.0)", families) == "USB 3.0"
    assert canonical_hardware_bus("USB 3.2 Gen 2x2", families) is None
    assert canonical_hardware_bus("PCIe 5.0 x16", families) is None
    assert canonical_hardware_bus("SATA/SAS combo", families) is None
    assert canonical_colors("White+Blue") == "White/Blue"
    assert canonical_colors("U-012 blue") is None


def test_storage_scale_requires_single_dimension_compatible_explanation():
    value, evidence = corroborated_storage_scale("1.0", {"title": "Internal disk 1TB"})
    assert value == Decimal(1000)
    assert evidence == {"source_fields": ("title",), "factor": "1.00E+3", "unit": "GB"}
    assert corroborated_storage_scale("1.0", {"title": "Internal disk 1TB", "desc": "2TB"}) is None
    assert corroborated_storage_scale("1.0", {"title": "Internal disk 1 GB/s"}) is None
    assert corroborated_storage_scale("1.0", {"title": "Internal disk 1Gb"}) is None
    assert corroborated_storage_scale("1 TB", {"title": "Internal disk 1TB"}) is None
    assert corroborated_storage_scale("1000.0", {"title": "Internal disk 1TB"}) is None
    assert corroborated_storage_scale("0", {"title": "Internal disk 1TB"}) is None
