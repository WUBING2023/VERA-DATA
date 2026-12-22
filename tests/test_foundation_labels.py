from nexus.foundation_labels import recover_label_binding
from nexus.foundation_label_witnesses import recover_label_from_witnesses


def test_known_peer_labels_recover_unbound_physical_field_with_evidence():
    left = [f'Program {i} original' for i in range(80)]
    right = [f'Program {i} original' for i in range(20, 100)]
    values = {'b23': [f'PROGRAM {i} – ORIGINAL' for i in range(100)],
              'other': [f'Program {i} regional' for i in range(100)]}
    result = recover_label_binding(values, {'left': left, 'right': right})
    assert result.column == 'b23'
    assert result.matches == {'left': 80, 'right': 80}


def test_ambiguous_duplicate_columns_and_weak_overlap_do_not_bind():
    left = [f'Program {i} original' for i in range(80)]
    right = [f'Program {i} original' for i in range(20, 100)]
    values = {'a': left, 'b': list(left)}
    assert recover_label_binding(values, {'left': left, 'right': right}) is None
    assert recover_label_binding({'a': left}, {'left': left, 'right': [f'Other {i}' for i in range(100)]}) is None


def test_scoped_code_witnesses_distinguish_title_from_a_contender():
    target = [{'record_id': str(i), 'model': f'PF-{i:03}', 'brand': 'Nadir'} for i in range(32)]
    left = [{**row, 'title': f'{row["model"]} Nadir laboratory fitting'} for row in target]
    right = [{**row, 'title': f'Nadir laboratory fitting {row["model"]}'} for row in target]
    raw = {row['record_id']: {'obscured': row['title'], 'decoy': 'catalog dispatch information'} for row in left}
    choice = recover_label_from_witnesses(target, raw, {'left': left, 'right': right},
        label='title', code='model', scope='brand')
    assert choice.column == 'obscured'
    assert choice.matched_records == 32
    for original in raw.values():
        original['decoy'] = original['obscured']
    assert recover_label_from_witnesses(target, raw, {'left': left, 'right': right},
        label='title', code='model', scope='brand') is None
    wrong_scope = [{**row, 'brand': 'Quartile'} for row in right]
    assert recover_label_from_witnesses(target, raw, {'left': left, 'right': wrong_scope},
        label='title', code='model', scope='brand', excluded=('decoy',)) is None
