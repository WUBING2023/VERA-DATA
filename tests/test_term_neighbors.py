import numpy as np
import pytest
from scipy.sparse import csr_matrix

from nexus.algorithms.term_neighbors import transfer


def test_only_other_records_vote_and_roles_cannot_leak_from_holdout():
    # Units 0 and 1 share term X, 2 is isolated, 3 can read but cannot teach.
    features=csr_matrix([[1.,.2,0,0],[1.,0,0,0],[0.,0,1.,0],[0.,0,1.,.5]])
    a=np.array([[1.,0],[0,1.],[2.,1.],[.4,.6]])
    donors=[1,1,1,0]
    result=transfer(features,a,donors)
    assert result[0,1]>a[0,1] and result[1,0]>a[1,0]
    np.testing.assert_allclose(result[2],a[2])
    assert result[3,0]>a[3,0]
    b=a.copy()
    b[3]=[99,-99]
    np.testing.assert_allclose(transfer(features,b,donors)[:3],result[:3])
    np.testing.assert_allclose(transfer(features[::-1],a[::-1],donors[::-1]),result[::-1])


def test_unrelated_text_and_missing_rows():
    a=np.array([[.3,.6],[.7,.1],[.01,.9]])
    np.testing.assert_allclose(transfer(csr_matrix(np.eye(3)),a),a)
    with pytest.raises(ValueError):
        transfer(csr_matrix(np.eye(3)),a[:2])
    with pytest.raises(ValueError):
        transfer(csr_matrix(np.eye(3)),a,[1,1])
