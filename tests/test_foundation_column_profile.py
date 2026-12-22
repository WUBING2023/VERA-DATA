from nexus.foundation_column_profile import ColumnProfile


def test_date_coverage_excludes_out_of_range_and_ambiguous_values():
    profile = ColumnProfile.from_values(['2021', '03.03.2020', 'March 03, 2020', '04/05/2021', '1972', None])
    assert profile.observed == 5
    assert profile.date_fraction('1990-01-01', '2030-12-31') == 3 / 5
    assert profile.date_fraction('1900-01-01', '2030-12-31') == 4 / 5


def test_numeric_ranges_and_controlled_vocabulary_remain_separate():
    profile = ColumnProfile.from_values(['70.0', '8.1', 'UNKNOWN', '99'])
    assert profile.numeric_range(0, 100, integer=True) == 2 / 4
    assert profile.numeric_range(0, 10) == 1 / 4
    assert profile.vocabulary_fraction({'e', 't', 'm'}) == 0
