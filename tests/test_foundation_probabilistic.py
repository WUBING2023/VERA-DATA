from nexus.foundation_probabilistic import ClusterResolver, PairSignals, RecordSignals, candidate_blocks, cluster_pairs


def signals(name, model='', region=''):
    return RecordSignals.from_row({'name': name, 'model': model, 'region': region}, 'name', ('model',), ('region',))


def test_candidates_keep_code_only_and_competing_exact_matches():
    left = [signals('case widget 45', 'EXW-123'), signals('Radiant harbor')]
    right = [signals('', 'EXW123'), signals('Radiant harbor'), signals('Radiant harbor')]
    candidates, report = candidate_blocks(left, right, neighbors=1)
    assert {(0, 0), (1, 1), (1, 2)} <= candidates
    assert report['identifier_proposals'] > 0


def test_missing_context_is_distinct_from_documented_disagreement():
    a = signals('same title', region='east')
    empty = signals('same title')
    b = signals('same title', region='west')
    pair = PairSignals({'left': [a], 'right': [b, empty]})
    assert pair.compare('left', a, 'right', empty)[-4:] == [False, False, 0.0, -1.0]
    assert pair.compare('left', a, 'right', b)[-4] is True


def test_clusters_reject_scope_collisions_and_transitive_counterevidence():
    resolver = ClusterResolver({0: 'a', 1: 'b', 2: 'c', 3: 'a', 4: 'd'},
        {0: ('east',), 1: ('west',), 2: ('',), 3: ('east',), 4: ('east',)})
    groups, accepted, audit = resolver.resolve(
        [(.99, 0, 1), (.97, 0, 2), (.95, 2, 3), (.92, 2, 4)],
        contradictions=lambda x, y: {x, y} == {0, 4})
    assert accepted == [(.97, 0, 2)]
    assert list(cluster_pairs(groups)) == [(0, 2)]
    assert audit == {'authoritative_scope_conflict': 1, 'same_source_competition': 1,
                     'transitive_counterevidence': 1, 'accepted_edges': 1}
