"""Independent, generated documents. No task IDs or category files."""
import random

import numpy as np

from nexus.algorithms import editorial as ed


def test_outlet_transfer_counts_distinct_stories_not_copies():
    base=np.array([2]*251+[3]*230+[0]*40)
    fused=np.array([3]*36+[2]*215+[3]*270)
    observed=np.array([0]*251+[1]*270)
    keys=list(range(len(observed)))
    evidence=ed._specialists(base,fused,observed,keys)
    assert evidence[2]["preserve_boundary"] and not evidence[3]["preserve_boundary"]
    repeated=ed._specialists(base,fused,observed,[0]*36+keys[36:])
    assert not repeated[2]["preserve_boundary"]
    other=ed._specialists(fused,base,observed,keys)
    assert other[3]["preserve_boundary"] and not other[2]["preserve_boundary"]
    current=np.array([0,2,3,3])
    blended=np.array([2,0,0,3])
    scores=np.array([[1.,2.,4.,3.],[3.,1.,2.,0.],[4.,0.,1.,1.],[0.,0.,0.,2.]])
    result=ed._reconcile(current,blended,scores,evidence)
    assert result.tolist()==[3,2,0,3]
    assert blended.tolist()==[2,0,0,3] and scores[0,2]==4.
    p=np.array([[.1,.3,.4,.2],[.5,.1,.1,.3],[.4,.4,.1,.1],[.1,.1,.6,.2]])
    conditional=ed._hierarchy(scores,current,p,evidence,False)
    assert np.array_equal(conditional==2,current==2)
    shifted=p.copy()
    shifted[:,2]*=100
    shifted/=shifted.sum(axis=1,keepdims=True)
    assert np.array_equal(conditional,ed._hierarchy(scores,current,shifted,evidence,False))


def test_conditional_term_network_excludes_anchor_and_diagnostic_documents(monkeypatch):
    from scipy.sparse import csr_matrix
    from nexus.algorithms import term_neighbors
    captured=[]
    def vote(rows,logits,donors):
        captured.append((rows.toarray().tolist(),np.exp(logits),donors.tolist()))
        return logits
    monkeypatch.setattr(term_neighbors,"transfer",vote)
    current=np.array([0,2,1,3])
    paired=np.array([[.1,.4,.3,.2],[.8,.1,.05,.05],[.1,.12,.6,.18],[.5,.14,.1,.26]])
    args=dict(features=csr_matrix(np.arange(4).reshape(-1,1)),donors=[True,True,False,True])
    groups={2:{"preserve_boundary":True}}
    got=ed._hierarchy(np.eye(4),current,paired,groups,False,**args)
    assert got.tolist()==[1,2,3,0]
    ids,prob,mask=captured.pop()
    assert ids==[[0],[2],[3]] and mask==[True,False,True]
    np.testing.assert_allclose(prob.sum(axis=1),1.)
    richer=paired.copy()
    richer[:,2]*=30
    richer/=richer.sum(axis=1,keepdims=True)
    assert got.tolist()==ed._hierarchy(np.eye(4),current,richer,groups,False,**args).tolist()
    np.testing.assert_allclose(captured[-1][1],prob)


def test_generalists_use_only_direct_evidence_while_sufficiently_supported_groups_stay_fixed():
    current=np.asarray([0,1,2,3,1,0])
    base=np.array([[0.,4.,3.,2.],[5.,1.,-2.,8.],[8.,1.,0.,2.],[1.,4.,0.,2.],
                   [1.,6.,3.,1.],[8.,7.,1.,2.]])
    pair=np.array([[.05,.35,.35,.25],[.8,.1,.05,.05],[.4,.1,.4,.1],[.5,.1,.3,.1],
                   [.4,.6,0.,0.],[.2,.1,.4,.3]])
    evidence={k:dict(observations=300,word_hits=250,paired_hits=276) for k in (2,3)}
    result=ed._generalists(base,current,pair,evidence,False)
    assert current.tolist()==[0,1,2,3,1,0] and result.tolist()==[1,0,2,3,1,0]
    alt=pair.copy()
    alt[:,2:]*=10
    alt/=alt.sum(axis=1,keepdims=True)
    assert np.array_equal(ed._generalists(base,current,alt,evidence,False),result)
    evidence[2]["paired_hits"]=10
    assert np.array_equal(ed._generalists(base,current,pair,evidence,False),current)


def test_unmarked_contrast_requires_domain_coverage_and_uses_training_examples_only():
    rows=["opera recital orchestra night"]*600
    assert ed._contrast(rows,[0,3],np.ones(len(rows),dtype=bool)) is None
    from nexus.algorithms.headline_space import exercises
    train,labels,_=exercises()
    docs=[" ".join(pair) for pair,k in zip(train,labels) if k in [1,3]]*4
    values=ed._contrast(docs,[1,3],np.ones(len(docs),dtype=bool))
    assert values.shape==(len(docs),2) and np.allclose(values.sum(axis=1),1.)
    assert ed._contrast(docs,[1,3],np.zeros(len(docs),dtype=bool)) is None


def test_assignment_digest_covers_swaps_and_missing_values_but_not_row_order():
    pairs=[("one","news"),("two","report"),("one","news")]
    result=["a","b",None]
    value=ed.assignment_hash(pairs,result)
    assert value==ed.assignment_hash(pairs[::-1],result[::-1])
    assert value!=ed.assignment_hash(pairs,["b","a",None])
    assert value!=ed.assignment_hash(pairs[:-1],result[:-1])


def test_exercises_only_contain_balanced_synthetic_title_lead_pairs():
    from nexus.algorithms import headline_space
    train,y,sha=headline_space.exercises()
    assert len(train)==len(set(train))==384 and np.bincount(y).tolist()==[96]*4
    assert len(sha)==64 and all(len(row)==2 and all(row) for row in train)


def test_investigation_receipt_binds_the_classifier_input(monkeypatch):
    from types import SimpleNamespace
    from nexus.bench import __main__ as cli
    monkeypatch.setattr(cli,"source_hash",lambda paths,root: {p.relative_to(root).as_posix() for p in paths})
    files=cli.engine(SimpleNamespace(key="investigate"))
    assert {"algorithms/fictional_desks.json","algorithms/editorial.py","algorithms/headline_space.py"}<=files


def test_resampled_fits_are_independent_of_storage_order(monkeypatch):
    from nexus.algorithms import headline_space as space
    pairs=[('term '+str(i),'description') for i in range(12000)]
    cache=[]
    def basis(rows,**_kw):
        assert ("term 0","description") not in rows
        cache.append(rows)
        return (None,None,None,{})
    def score(b,training,y,docs):
        return np.eye(4)[np.asarray([int(a.split()[-1])%4 for a,_ in docs])]
    monkeypatch.setattr(space,'basis',basis)
    monkeypatch.setattr(space,'score',score)
    imprints=np.asarray([1]+[-1]*11999)
    first,_=space.paired_posterior(pairs,imprints)
    last,_=space.paired_posterior(pairs[::-1],imprints[::-1])
    assert cache[:2]==cache[2:] and cache[0]!=cache[1]
    assert (first==last[::-1]).all() and np.allclose(first.sum(axis=1),1.)


def test_small_snapshot_keeps_source_limit_and_requires_coverage_in_every_section(monkeypatch):
    from nexus.algorithms import headline_space as space
    pairs=[("title distinct "+str(i),"description") for i in range(2200)]
    markers=np.full(len(pairs),-1)
    _,classes,_=space.exercises()
    calls=[]
    cover=np.full(len(classes),2)
    class Coverage:
        def transform(self,terms):
            assert len(list(terms))==len(cover)
            return self
        def getnnz(self,axis):
            return cover
    def basis(rows,**kw):
        calls.append(kw["rank"])
        return (Coverage(),None,None,{})
    monkeypatch.setattr(space,"basis",basis)
    monkeypatch.setattr(space,"score",lambda b,t,y,docs: np.zeros((len(docs),4)))
    assert space.paired_posterior([pairs[3]]*len(pairs),markers) is None
    assert not calls
    prob,meta=space.paired_posterior(pairs,markers)
    assert calls==[64,64] and np.allclose(prob,.25)
    assert meta["views"][0]["lexical_support"]==[1.]*4
    cover[np.asarray(classes)==0]=1
    assert space.paired_posterior(pairs,markers) is None


def test_strip_and_conflicting_source_not_a_predictor():
    plain = ed.article("Old libraries", "Report on new open data and software")[0]
    a, weak=ed.article("Old libraries (PC World)", "Report on new open data and software")
    assert plain == a and weak==1
    assert ed.article("Old libraries (PC World)", "Dow Jones - News")[1] == -1
    assert ed.article("HTML &amp; text", "<b>data</b>")[0] == "html & text data"


def test_weak_training_keeps_boundary_ties_without_order_bias():
    ballots=np.repeat(np.identity(4,dtype=int)*4,20,axis=0)
    ballots[1,0]=7
    ids,y,weight=ed._examples(ballots,10)
    assert len(ids)==80 and weight[1]==1
    assert np.allclose(np.bincount(y,weights=weight),10)
    assert np.allclose(weight[2:20],weight[0])


def test_concentration_weight_is_symmetric_and_independent_across_articles():
    from scipy.special import softmax
    a=np.array([[.25]*4,[.2,.5,.05,.25],[0,1.,0,0]])
    b=np.array([[.7,.1,.1,.1],[.2,.05,.5,.25],[.25]*4])
    joint=softmax(ed._pool(a,b),axis=1)
    assert joint[0,0]>.65 and joint[2,1]>.95
    np.testing.assert_allclose(joint[1],(a[1]+b[1])/2)
    np.testing.assert_allclose(ed._pool(a,b),ed._pool(b[::-1],a[::-1])[::-1])


def test_nonuniform_archive_is_not_balanced():
    rows=np.repeat(np.eye(4),[200,5,10,85],axis=0)
    scores,counts,shift=ed._shift(rows)
    assert not shift and counts.tolist()==[200,5,10,85] and np.array_equal(scores,rows)
    assert ed.estimate([("football game score","championship")]*600) is None


def test_learns_from_fresh_documents_no_ids_in_input():
    groups=[
        ("Election minister international","Peace negotiations in parliament after the vote"),
        ("Tennis game victory","Tennis player won a medal at the tournament"),
        ("Oil futures market","Rising profits drive company earnings and stocks"),
        ("Computer science laboratory","Scientists launch a new telescope into orbit"),
    ]
    pairs=[(head+" edition "+str(i),body) for head,body in groups for i in range(135)]
    pairs += [("", ""), ("Football game", "team goal playoff"), pairs[0]]
    before,info=ed.estimate(pairs)
    assert before[::135][:4]==list(ed.CLASSES)
    assert not info["observed_labels"] and before[-3] is None and before[-1]==before[0]
    order=list(range(len(pairs)))
    random.Random(314).shuffle(order)
    after,info2=ed.estimate([pairs[i] for i in order])
    assert after == [before[i]for i in order] and info2==info
