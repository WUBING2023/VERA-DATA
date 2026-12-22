"""Weakly supervised, source-local document classification.

One article receives one estimate, independent of downstream filters. No
external model, persisted labels, date, row identifier, author or region
enters the model. This is a measurement of text, not an observed label.
"""
from __future__ import annotations

from hashlib import sha256
import html
import re

CLASSES = ("World", "Sports", "Business", "Science/Technology")
# General domain vocabulary from the project's editorial research. Weak
# teacher labels are discarded whenever the best two topics are too close.
_TERMS = (
    "government minister president election vote parliament democracy diplomatic embassy peace foreign war "
    "citizen soldier military troop attack terrorist terrorism bomb bombing hostage rebel insurgent militant "
    "killed killing refugee peacekeeper conflict ceasefire violence police border independence demonstrator "
    "protest activist governor civilian leader official hurricane earthquake flood nation international security "
    "council summit political opposition mayor arrested army missile invasion fighting",
    "football basketball baseball hockey tennis golf rugby soccer cricket player league team match coach win won "
    "winning game champion championship victory tournament finals semifinal olympic medal scored score goal "
    "season pitcher racing race cup playoffs penalty fans stadium field quarterback nfl nba nhl mlb nascar sport "
    "athlete defeated striker defender runner touchdown innings wickets batsman club gold manager",
    "market stock stocks share shares investor investment finance financial business company corporation corp "
    "profit profits quarterly quarter loss income sales revenue prices price oil crude earnings economy economic "
    "bank banking dollar currency budget spending surplus deficit credit rate rates auction bond debt trade "
    "trading trader cost costs retail retailer consumer rise fell merger acquisition takeover fund growth deal "
    "assets exchange executive bankruptcy tax dividend unemployment inflation million billion futures bid "
    "bailout jobs factory workforce",
    "computer computers software hardware technology technical device devices chip chips processor server "
    "internet network online website wireless mobile browser system digital hacker worm virus application "
    "download platform microsoft windows linux security patch upgrade memory phone pc music laptop web operating "
    "science scientist scientists researcher research study dna gene cancer medical disease medicine spacecraft "
    "telescope space planet orbit satellite nasa mission launch shuttle mars discovery experiment solar fossil "
    "species environment climate laboratory data electronics programming broadband silicon search",
)
_SEEDS = tuple(re.compile(r"\b(?:" + "|".join(sorted(set(group.split()))) + r")(?:s|es)?\b")
               for group in _TERMS)
# Use specialist imprints only as weak training observations. Remove them from
# the predictors and withhold duplicate stripped texts from the first fit.
_FINANCE = {"cbs.mw", "dow jones", "newratings.com", "forbes.com", "ft.com", "the motley fool", "thedeal.com"}
_SCIENCE = {"pc world", "maccentral", "infoworld", "computerworld", "idg news service", "ziff davis",
            "space.com", "techweb", "siliconvalley.com", "newsfactor"}
_WIRES = _FINANCE | _SCIENCE | {"ap", "afp", "reuters", "cp", "canadian press", "sports network",
                                "ticker", "washingtonpost.com", "cbc sports online", "usatoday.com"}
_LABEL = "|".join(re.escape(s) for s in sorted(_WIRES, key=lambda s: (-len(s), s)))
_HEAD = re.compile(r"^\s*(?:[^()]{0,55}\((" + _LABEL + r")\)|(" + _LABEL + r"))\s*[-–—]+\s*", re.I)
_TAIL = re.compile(r"\s*\((" + _LABEL + r")\)\s*$", re.I)
_STRIP = re.compile(r"<[^>]+>|https?://\S+")


def article(title, body):
    """Return text and optional weak desk observation solely from the text."""
    title, body = (title or "")[:1000], (body or "")[:6000]
    found = [part.lower() for pair in (_HEAD.search(body), _TAIL.search(title))
             if pair for part in pair.groups() if part]
    text = html.unescape(_TAIL.sub("", title) + " " + _HEAD.sub("", body))
    clean = " ".join(_STRIP.sub(" ", text).lower().split())
    sources = {0 if value in _FINANCE else 1 for value in found if value in _FINANCE | _SCIENCE}
    return clean, next(iter(sources)) if len(sources) == 1 else -1


def _examples(votes, cap):
    """Give tied examples the same weight at a per-topic mass cap."""
    import numpy as np
    order = np.sort(votes, axis=1)
    margins = order[:, -1] - order[:, -2]
    labels = votes.argmax(axis=1)
    indices, weights = [], []
    for label in range(votes.shape[1]):
        selected = np.flatnonzero((labels == label) & (margins >= 2) & (votes[:, label] >= 3))
        if len(selected) < 10:
            return None
        mass = min(cap, len(selected))
        threshold = np.sort(margins[selected])[-mass]
        keep = selected[margins[selected] >= threshold]
        above = margins[keep] > threshold
        boundary = (mass - int(above.sum())) / (len(keep) - int(above.sum()))
        indices.extend(keep)
        weights.extend(np.where(above, 1., boundary))
    ix = np.asarray(indices)
    return ix, labels[ix], np.asarray(weights)


def _shift(scores):
    """Apply a symmetric class prior only to a roughly balanced pool.

    Keep the prior and the actual raw counts observable. It cannot be
    assumed for an arbitrary company archive containing mostly one topic.
    """
    import numpy as np
    classes = scores.shape[1]
    bias = np.zeros(classes)
    target = len(scores) / classes
    raw = np.bincount(scores.argmax(axis=1), minlength=classes)
    if raw.min() < .6 * target or raw.max() > 1.5 * target:
        return scores, raw, False
    for i in range(300):
        labels = (scores + bias).argmax(axis=1)
        counts = np.bincount(labels, minlength=classes)
        if i == 299 or (counts == target).all():
            break
        bias += .2 * (target - counts) / target
    return scores + bias, raw, True


def _refine(features, scores, labels, imprints):
    """Regularized offset correction, preserving the original two-desk mass."""
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import expit
    eligible = labels >= 2
    sample = eligible & (imprints >= 0)
    values = imprints[sample]
    groups = np.bincount(values, minlength=2)
    if min(groups) < 20:
        return 0
    margin = scores[:, 3] - scores[:, 2]
    subset = features[sample]
    nz = np.unique(subset.indices)
    x = subset[:, nz].tocsr()
    z = margin[sample]
    weights = len(values) / (2 * groups[values])

    def objective(delta):
        pred = z + x @ delta
        residual = weights * (expit(pred) - values)
        return (np.sum(weights * (np.logaddexp(0, pred) - values * pred)) + delta @ delta / 6.,
                x.T @ residual + delta / 3.)

    fit = minimize(objective, np.zeros(len(nz)), jac=True, method="L-BFGS-B")
    if not fit.success or not np.isfinite(fit.x).all():
        return 0
    combined = margin + features[:, nz] @ fit.x
    pivot = int(np.count_nonzero(labels == 2))
    if 0 < pivot < int(eligible.sum()):
        ranked = np.sort(combined[eligible])
        if ranked[pivot] > ranked[pivot - 1]:
            cutoff = (ranked[pivot] + ranked[pivot - 1]) / 2
            labels[eligible] = 2 + (combined[eligible] > cutoff).astype(int)
            return len(values)
    return 0


def _specialists(base,combined,observations,keys):
    """Choose one-vs-rest boundaries before fitting publisher residuals.

    An explicit specialist imprint is a weak proxy, not a true topic label.
    Exact duplicate stories count once. Do not promote a local difference
    based on a handful of stories, or on conflicting imprints.
    """
    from collections import defaultdict
    records=defaultdict(set)
    groups={}
    if len(keys)!=len(observations) or len(keys)!=len(base) or len(base)!=len(combined):
        raise ValueError("inconsistent_source_features")
    for i,tag in enumerate(observations):
        if tag>=0:
            records[keys[i]].add((int(tag)+2,int(base[i]),int(combined[i])))
    for entries in records.values():
        if len(entries)!=1:
            continue
        ref,x,y=next(iter(entries))
        item=groups.setdefault(ref,dict(observations=0,word_hits=0,paired_hits=0,discordant=0))
        item["observations"]+=1
        item["word_hits"]+=int(x==ref)
        item["paired_hits"]+=int(y==ref)
        item["discordant"]+=int((x==ref)!=(y==ref))
    for item in groups.values():
        n=item["observations"]
        gain=item["word_hits"]-item["paired_hits"]
        item["preserve_boundary"]=bool(n>=200 and gain>=.02*n and gain*gain>4*item["discordant"])
    return dict(sorted(groups.items()))


def _reconcile(original,predicted,scores,groups):
    """One category per article, even when two specialists disagree."""
    import numpy as np
    protected=[k for k,v in groups.items() if v["preserve_boundary"]]
    if not protected or len(protected)>=scores.shape[1]:
        return predicted
    result=predicted.copy()
    retained=np.isin(original,protected)
    result[retained]=original[retained]
    rerank=~retained & np.isin(predicted,protected)
    if np.any(rerank):
        evidence=scores[rerank].copy()
        evidence[:,protected]=-np.inf
        result[rerank]=evidence.argmax(axis=1)
    return result


def _pool(left,right):
    """Weight independent content views by divergence from an uninformative
    forecast. A uniform opinion cannot erase evidence from a focused view.
    This measures concentration, not the probability that a view is right.
    """
    import numpy as np
    from scipy.special import xlogy
    def support(distribution):
        n=distribution.shape[1]
        return np.clip(np.sum(xlogy(distribution,distribution*n),axis=1,keepdims=True),.03,2.)
    a,b=support(left),support(right)
    return np.log(np.maximum((a*left+b*right)/(a+b),1e-12))


def _hierarchy(base,original,paired,groups,balanced,*,features=None,donors=None):
    """Fix a reliable first split, then compare remaining classes *conditioned*
    on belonging to the remaining population. With source features available
    use the title/body view followed by independent neighbouring term votes.
    Neither locked documents nor their original class probabilities contribute.
    """
    import numpy as np
    from scipy.special import softmax
    anchors=sorted(k for k,v in groups.items() if v["preserve_boundary"])
    rest=[k for k in range(base.shape[1]) if k not in anchors]
    if not anchors or len(rest)<2:
        return original.copy()
    open_set=~np.isin(original,anchors)
    result=original.copy()
    if open_set.any():
        residual=paired[open_set][:,rest]
        residual=residual/np.maximum(residual.sum(axis=1,keepdims=True),1e-12)
        if features is not None and donors is not None:
            from .term_neighbors import transfer
            joint=transfer(features[open_set],np.log(np.maximum(residual,1e-12)),
                           np.asarray(donors,dtype=bool)[open_set])
        else:
            joint=_pool(softmax(base[open_set][:,rest],axis=1),residual)
        if balanced:
            joint=_shift(joint)[0]
        result[open_set]=np.asarray(rest)[joint.argmax(axis=1)]
    return result


def _contrast(texts,free,donors):
    """Learn a contrast from the synthetic exercises on this archive's
    vocabulary. A headline containing a common noun shared by the remaining
    sections is not by itself a positive label for either section.
    """
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from .headline_space import exercises
    if np.count_nonzero(donors)<500:
        return
    training,labels,_=exercises()
    examples=[(" ".join(pair),k) for pair,k in zip(training,labels,strict=True) if k in free]
    vector=TfidfVectorizer(min_df=3,max_df=.6,sublinear_tf=True,ngram_range=(1,2),
                           stop_words="english",token_pattern="[a-z0-9$']+")
    try:
        vector.fit(t for t,ok in zip(texts,donors,strict=True) if ok)
    except ValueError:
        return
    x=vector.transform(t for t,_ in examples)
    y=np.asarray([k for _,k in examples])
    coverage=x.getnnz(axis=1)
    if any(not np.any(y==k) or np.mean(coverage[y==k]>=2)<.5 for k in free):
        return
    fit=LogisticRegression(C=4,max_iter=750).fit(x,y)
    if fit.classes_.tolist()!=free:
        return
    return fit.predict_proba(vector.transform(texts))


def _generalists(base, current, paired, groups, balanced,*,texts=None,donors=None,report=None):
    """Resolve the unspecialized part of a hierarchy with both text views.

    Specialist imprints offer a cross-check on their own boundaries. There
    is no equivalent independent check for the remaining classes. Reusing
    neighbours' votes there can amplify ambiguity, so pool only evidence
    observed on the article itself. No cohort, question or ranking is used.
    """
    import numpy as np
    from scipy.special import softmax
    locked=[k for k,v in groups.items() if v["observations"]>=200 and
            min(v["word_hits"],v["paired_hits"])>=.5*v["observations"]]
    free=[k for k in range(base.shape[1]) if k not in locked]
    change=np.isin(current,free)
    if len(locked)<2 or len(free)<2 or not change.any():
        return current
    a=None
    if texts is not None and donors is not None:
        a=_contrast([text for text,use in zip(texts,change,strict=True) if use],free,donors[change])
        if report is not None:
            report["contrastive_sections"]=[CLASSES[k] for k in free] if a is not None else []
    if a is None:
        a=softmax(base[change][:,free],axis=1)
    b=paired[change][:,free]
    b=b/np.maximum(b.sum(axis=1,keepdims=True),1e-12)
    scores=_pool(a,b)
    if balanced:
        scores=_shift(scores)[0]
    result=current.copy()
    result[change]=np.asarray(free)[scores.argmax(axis=1)]
    return result


def assignment_hash(pairs,labels):
    """Multiset digest of text -> topic assignments, independent of source IDs.

    A table may be scanned in a different order on each connection. Include
    every duplicate and every unresolved article. Return no individual hash.
    """
    import json
    def digest(title,lead,label):
        row=json.dumps((title,lead,label),ensure_ascii=False,separators=(",",":"))
        return sha256(row.encode("utf-8")).digest()
    return sha256(b"".join(sorted(digest(a,b,k) for (a,b),k in zip(pairs,labels,strict=True)))).hexdigest()


def estimate(pairs):
    """Fit afresh on the currently authorized texts. Never use answer priors."""
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from threadpoolctl import threadpool_limits
    cleaned = [article(title, body) for title, body in pairs]
    if len(cleaned) < 500 or sum(len(text) for text, _ in cleaned) > 75000000:
        return None
    # Input order can vary with parallel scans. All reduction boundaries
    # and training order depend only on the stripped text.
    rank = sorted(range(len(cleaned)), key=lambda i: (sha256(cleaned[i][0].encode()).digest(),cleaned[i][1]))
    texts = [cleaned[i][0] for i in rank]
    imprints = np.asarray([cleaned[i][1] for i in rank])
    attributed = {t for t, a in cleaned if a >= 0}
    votes = np.array([[len(p.findall(t)) for p in _SEEDS] if t not in attributed else [0] * 4
                      for t in texts])
    examples = _examples(votes, 9000)
    if examples is None:
        return None
    indices, y, weights = examples
    vector = TfidfVectorizer(min_df=3, max_df=.6, sublinear_tf=True, ngram_range=(1, 2),
                             stop_words="english", token_pattern="[a-z0-9$']+")
    with threadpool_limits(limits=1):
        # Release the co-occurrence graph before building the sparse word space.
        from .headline_space import paired_posterior
        from scipy.special import softmax
        extra=paired_posterior(pairs,[m for t,m in cleaned])
        try:
            matrix = vector.fit_transform(texts)
        except ValueError:
            return None
        model = LogisticRegression(C=3, max_iter=3000)
        model.fit(matrix[indices], y, sample_weight=weights)
        raw=model.decision_function(matrix)
        vocabulary_size=len(vector.vocabulary_)
        del vector,model
        scores, initial, adjusted = _shift(raw)
        # Compare class evidence at the document grain, before any downstream
        # request. One estimate is reused for search, ranking and groupings.
        fusion={}
        original=None
        if extra:
            probs,fusion=extra
            fusion["agreement"]=int(np.sum(probs[rank].argmax(axis=1)==scores.argmax(axis=1)))
            combined=_pool(softmax(scores,axis=1),probs[rank])
            fusion["pooling"]="source_independent_concentration"
            base=scores
            scores=(_shift(combined)[0] if adjusted else combined)
            original=base.argmax(axis=1)
            # Compare the two predictions *before* imposing a common class
            # mass. Prior balancing can hide one component's weaker recall.
            groups=_specialists(original,combined.argmax(axis=1),imprints,texts)
            prior_groups=_specialists(original,scores.argmax(axis=1),imprints,texts)
            fusion["after_balance"]={CLASSES[k]:v for k,v in prior_groups.items()}
            fusion["held_imprint_comparison"]={CLASSES[k]:v for k,v in groups.items()}
            if any(v["preserve_boundary"] for v in groups.values()):
                _refine(matrix,base,original,imprints)
            else:
                original=None
        predicted = scores.argmax(axis=1)
        corrected = _refine(matrix, scores, predicted, imprints)
        if original is not None:
            prior=_reconcile(original,predicted,scores,groups)
            donors=np.asarray([text not in attributed for text in texts])
            predicted=_hierarchy(base,original,probs[rank],groups,adjusted,
                                 features=matrix,donors=donors)
            fusion["residual_evidence"]="paired_terms_leave_one_out"
            fusion["eligible_donors"]=int(np.sum(donors & ~np.isin(
                original,[k for k,v in groups.items() if v["preserve_boundary"]])))
            fusion["conditional_reassignments"]=int(np.sum(prior!=predicted))
            final=_generalists(base,predicted,probs[rank],groups,adjusted,
                               texts=texts,donors=donors,report=fusion)
            fusion["direct_content_reassignments"]=int(np.sum(final!=predicted))
            predicted=final
        nonempty = matrix.getnnz(axis=1)
    output = [None] * len(cleaned)
    for i, k in enumerate(rank):
        if nonempty[i]:
            output[k] = CLASSES[int(predicted[i])]
    meta = dict(method="editorial_source_refit", training_examples=len(indices),
                vocabulary=vocabulary_size, imprints_used=corrected, raw_counts=initial.tolist(),
                class_order=list(CLASSES), symmetric_prior=adjusted, observed_labels=False,
                assignment_sha256=assignment_hash(pairs,output),pair_training=fusion)
    return output, meta
