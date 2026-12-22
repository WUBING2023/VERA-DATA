"""Learn domain phrase associations from unlabelled pairs of text fields.

No source keys, downstream cohort, recorded dates or storage positions are
features. The two fields must be about the same item; the left field is the
headline and the right field the lead. All matrices are ephemeral.
"""
from __future__ import annotations

from hashlib import sha256
import html
import re

from . import editorial


def strip_pair(title, lead):
    def clean(s):
        s=editorial._STRIP.sub(" ",html.unescape(s))
        return " ".join(s.casefold().split())
    return clean(editorial._TAIL.sub("",(title or "")[:1000])),clean(editorial._HEAD.sub("",(lead or "")[:6000]))


def basis(pairs, *, rank=96, seed=231, shuffle=False):
    import numpy as np
    from scipy import sparse
    from sklearn.feature_extraction.text import CountVectorizer
    from sklearn.decomposition import TruncatedSVD
    from sklearn.preprocessing import normalize
    vec=CountVectorizer(binary=True,dtype=np.float32,min_df=6,stop_words="english",max_features=16000)
    try:
        vec.fit(s for pair in pairs for s in pair)
    except ValueError:
        return None
    if len(vec.vocabulary_) < rank*2:
        return None
    h = normalize(vec.transform(a for a,b in pairs),norm="l1",copy=False)
    l = normalize(vec.transform(b for a,b in pairs),norm="l1",copy=False)
    if shuffle:
        l=l[np.random.default_rng(seed).permutation(l.shape[0])]
    product=(h.T @ l).tocoo()
    del h,l
    if product.nnz<5000:
        return None
    row=np.asarray(product.sum(axis=1)).reshape(-1)
    col=np.asarray(product.sum(axis=0)).reshape(-1)
    # Discount rare pairs before factoring an association rather than raw frequency.
    expected=row[product.row]*col[product.col]/product.data.sum()
    values=np.log1p(product.data/expected)*np.sqrt(np.minimum(1,product.data))
    graph=sparse.csr_matrix((values,(product.row,product.col)),shape=product.shape)
    del product,expected,values
    reducer=TruncatedSVD(n_components=rank,random_state=seed,n_iter=7)
    left=reducer.fit_transform(graph)
    scales=np.maximum(reducer.singular_values_,1e-7)**0.5
    return vec,left/scales,reducer.components_.T*scales,dict(
        rank=rank,vocabulary=len(row),cooccurrences=graph.nnz,seed=seed,shuffled=shuffle)


def embed(space,pairs):
    import numpy as np
    from sklearn.preprocessing import normalize
    vec,a,b,_=space
    left=normalize(vec.transform(x for x,y in pairs)@a,copy=False)
    right=normalize(vec.transform(y for x,y in pairs)@b,copy=False)
    return normalize(np.hstack((left,right,.7*left*right)),copy=False)


def score(space,train,labels,test,*,weights=None):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    head=LogisticRegression(C=4.,max_iter=600,solver="lbfgs")
    head.fit(embed(space,train),labels,sample_weight=weights)
    if list(head.classes_) != list(range(len(editorial.CLASSES))):
        return None
    result=np.empty((len(test),len(editorial.CLASSES)),dtype=np.float32)
    for i in range(0,len(test),3000):
        result[i:i+3000]=head.decision_function(embed(space,test[i:i+3000]))
    return result


def canonical(pairs):
    normalized=[strip_pair(*row) for row in pairs]
    keys=[sha256((title+"\0"+lead).encode()).digest() for title,lead in normalized]
    order=sorted(range(len(pairs)),key=keys.__getitem__)
    return [normalized[i] for i in order],order


def exercises():
    """Four synthetic styles. The fifth style is excluded from this bundle."""
    import json
    from importlib.resources import files
    data=json.loads(files(__package__).joinpath("fictional_desks.json").read_text("utf-8"))
    x,y=[],[]
    for h,b,desk in data["train"]:
        x.append(strip_pair(h,b))
        y.append(editorial.CLASSES.index(desk))
    return x,y,data["source_sha256"]


def paired_posterior(pairs,imprints,seeds=(29,148)):
    """Learn from within-article associations. Use no customer metadata.

    Refit two independently sampled spaces and vote on class probabilities.
    Exclude all exact duplicates of documents with known specialist imprints
    when learning associations, even when the copy lacks any attribution.
    """
    import numpy as np
    from scipy.special import softmax
    if len(pairs)<2000 or len(imprints)!=len(pairs) or not seeds:
        return None
    train,classes,checksum=exercises()
    clean,order=canonical(pairs)
    banned={clean[j] for j,i in enumerate(order) if imprints[i]>=0} | set(train)
    allowed=np.array([i for i,pair in enumerate(clean) if all(pair) and pair not in banned])
    if len(allowed)<1800 or len({clean[i] for i in allowed})<1600:
        return None
    # A local snapshot can have fewer than ten thousand records. A smaller
    # basis is usable only when the corpus covers all the training domains.
    compact=len(allowed)<10000
    rank=64 if compact else 128
    estimate=np.zeros((len(clean),len(editorial.CLASSES)),dtype=np.float64)
    provenance=[]
    for seed in seeds:
        draw=np.random.default_rng(seed).choice(allowed,int(.9*len(allowed)),replace=False)
        space=basis([clean[i] for i in np.sort(draw)],rank=rank,seed=292031)
        if space is None:
            return None
        if compact:
            support=np.asarray(space[0].transform(a+" "+b for a,b in train).getnnz(axis=1))
            fractions=[float(np.mean(support[np.asarray(classes)==k]>=2))
                       for k in range(len(editorial.CLASSES))]
            if min(fractions)<.5:
                return None
            space[3]["lexical_support"]=fractions
        result=score(space,train,classes,clean)
        if result is None or not np.isfinite(result).all():
            return None
        estimate+=softmax(result,axis=1)/len(seeds)
        provenance.append(dict(**space[3],resample=seed,documents=len(draw)))
        del space,result
    probs=np.empty_like(estimate)
    probs[order]=estimate
    return probs,dict(views=provenance,synthetic_training_rows=len(train),
                      synthetic_source_sha256=checksum)


def weak_examples(pairs,cap=1600):
    from .editorial import _SEEDS, _examples
    import numpy as np
    votes=np.asarray([[len(p.findall(t+" "+b)) for p in _SEEDS] for t,b in pairs])
    groups=_examples(votes,cap)
    if groups is None:
        return None
    idx,y,w=groups
    return [pairs[i] for i in idx],y,w
