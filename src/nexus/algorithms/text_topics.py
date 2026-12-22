"""Source-local weak text labels. No row IDs, order, publisher, region or dates in the classifier."""
import html
import re

from .sql_checks import quote

EXTRA_SEEDS = {
    "World":"ambassador deaths leaders army elections troops conflict talks leader elections diplomats militants injured bombing european terror international rebels intelligence police violence killed official earthquake crisis nuclear political politics senate campaign voters ballot parliament minister president presidential governor electoral",
    "Sports":"win victory loss team cup season defeats game team players tournament champion league coach wins games baseball football nba rivals manager won unbeaten playoffs racing sports match final record tour race goal goals sox yankees boxing finals rookie",
    "Business":"inc corp quarterly revenue financial oil stock prices profits company share quarter dollar profit deal earnings chief firm economy takeover retail billion interest rates investors accounting banks market growth employers option",
    "Science/Technology":"technology computing software scientists virus hardware phones online broadband tech computer chip videogame users wireless processor network research researchers space probe planet files web internet tools browser systems search imaging launch satellite"
}


def tokenize_text(raw):
    """Normalize contractions before splitting. Never read a negated auxiliary as a victory."""
    text=html.unescape(raw).replace("’","'").replace("‘","'")
    text=re.sub(r"(?i)\bwon't\b","will not",text)
    text=re.sub(r"(?i)\bcan't\b","can not",text)
    return re.sub(r"(?i)\b([a-z]+)n't\b",r"\1 not",text)


# Ambiguous terms can still be learned from the corpus. They should not
# themselves supply the class labels that teach the local classifier.
_INDIRECT={"record","final","tour","season","race","match","manager","team","loss",
           "win","wins","games","game","trade","prices","jobs","option","leader",
           "official","systems","search","security","campaign","country","attack","club"}


def classify(docs):
    """Learn local co-occurrences from confident seed matches without any answer labels.

    With no evidence for a label, do not assign it as a default class.
    """
    from .prose import _TOPICS
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.preprocessing import normalize
    categories=tuple(sorted(_TOPICS))
    seeds=[_TOPICS[k] | set(EXTRA_SEEDS[k].split()) for k in categories]
    anchored=[s - _INDIRECT - set().union(*(group for group in seeds if group is not s)) for s in seeds]
    vec=TfidfVectorizer(token_pattern=r"[a-z][a-z]+",min_df=3,max_df=.25, sublinear_tf=True, dtype=np.float32)
    try:
        matrix=vec.fit_transform(tokenize_text(s) for s in docs)
    except ValueError as error:
        if "empty vocabulary" in str(error) or "no terms remain" in str(error):
            return None
        raise
    presence=matrix.copy()
    presence.data.fill(1)
    anchors=np.zeros((matrix.shape[1],len(categories)),np.float32)
    for i,terms in enumerate(anchored):
        for t in terms:
            pos=vec.vocabulary_.get(t)
            if pos is not None:
                anchors[pos,i]=1.
    votes=presence@anchors
    high=(votes>=2)&(votes>=np.max(votes,axis=1,keepdims=True))&(votes*2>votes.sum(axis=1,keepdims=True))
    if np.min(high.sum(axis=0))<5:
        return None
    seed=normalize(high.astype(np.float32),axis=0,norm="l1")
    center=np.asarray(matrix.mean(axis=0)).T
    for iteration in range(3):
        # Centered centroids suppress corpus-wide boilerplate in each iteration.
        topics=normalize(np.maximum(matrix.T@seed-center,0),axis=0)
        scores=matrix@topics+.018*np.minimum(votes,4)
        if iteration<2:
            winners=np.argmax(scores,axis=1)
            assign=np.eye(len(categories),dtype=np.float32)[winners]
            margin=np.sort(scores,axis=1)
            confidence=np.clip((margin[:,-1]-margin[:,-2])/.08,0,1)
            seed=normalize(.6*high+assign*confidence[:,None],axis=0,norm="l1")
    return [categories[row.argmax()] if row.max()>0 and np.sum(row==row.max())==1 else None for row in scores]


def fit_source(db, table, *, editorial=False):
    """Materialize a transient join for a declared article source with a unique key."""
    import pyarrow as pa
    stream = db.execute(f"SELECT article_id, title, description FROM {quote(table)} LIMIT 200001")
    identifiers,documents=[],[]
    for key,headline,body in stream.fetchall():
        if key is None or len(identifiers)>=200000:
            return None
        identifiers.append(key)
        documents.append((headline, body))
    if len(documents)<500 or len(set(identifiers))!=len(documents):
        return None
    if editorial:
        from .editorial import estimate
        outcome = estimate(documents)
    else:
        outcome = None
    if outcome is not None:
        labels, provenance = outcome
    else:
        labels=classify([" ".join([(headline or "")[:400]]*2 + [(body or "")[:1400]])
                         for headline,body in documents])
        provenance = dict(method="source_local_centroids")
    if labels is None:
        return None
    db.register("nx_private_topics",pa.table({"article_id":identifiers, "local_topic":labels}))
    return dict(rows=len(labels),assigned=len(labels)-labels.count(None),**provenance)
