"""One step of leave-one-out agreement propagation via terms, with no dense
document graph. Both inputs must cover exactly the current authorized data.
"""
from __future__ import annotations


def transfer(matrix,scores,training=None):
    """Return new logits. Every term receives evidence from OTHER articles.

    The donor set is prepared before the user groups the data. Exclude
    specialist outlets used as proxy validation and identical copies of
    them. Shrink terms with little support. Self-votes are subtracted on the
    unnormalised scale. Evaluate and scale only on training documents.
    """
    import numpy as np
    from scipy.special import softmax
    if len(scores)!=matrix.shape[0] or scores.ndim!=2 or not np.isfinite(scores).all():
        raise ValueError("inconsistent_source_features")
    active=(np.asarray(training,dtype=bool) if training is not None
            else np.ones(len(scores),dtype=bool))
    if active.shape!=(len(scores),):
        raise ValueError("inconsistent_source_features")
    if active.sum()<=1:
        return scores
    prior=softmax(scores,axis=1)
    centered=prior-prior[active].mean(axis=0)
    weight=np.sqrt(np.sum(centered*centered,axis=1,keepdims=True))
    weight[~active]=0
    vote=weight*centered
    full=matrix.T@vote
    normalizer=1./(1.+matrix.T@weight)
    # diagonal of X @ diag(normalizer) @ X.T in bounded blocks
    msg=matrix@(full*normalizer)
    for k in range(0,len(scores),4096):
        piece=slice(k,k+4096)
        msg[piece]-=(matrix[piece].power(2)@normalizer)*vote[piece]
    rms=float(np.sqrt(np.mean(np.square(msg[active]))))
    if rms<1e-9 or not np.isfinite(rms):
        return scores
    center=scores[active]
    scale=(center-center.mean(axis=1,keepdims=True)).std()/rms
    return scores+scale*msg
