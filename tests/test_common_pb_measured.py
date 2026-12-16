"""Measured compositions: covariance, corrections and frozen legacy results."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from UPbRPy.common_pb_measured import MeasuredCommonPb, combine_multivariate
from UPbRPy.isochron import apply_common_pb_corrections, apply_204pb_common_pb_correction


def record(**updates):
    return dict(revision_id='revision-a', content_hash='invented-hash', label='Synthetic L4',
                sample_id='synthetic-sample', r64=18.2, r74=15.4, r84=38.1,
                cov=[[.04,.012,.01],[.012,.0225,.008],[.01,.008,.09]], **updates)


def legacy():
    return json.loads((Path(__file__).parent/'fixtures/isoplotr/legacy_common_pb.json').read_text())


@pytest.mark.parametrize('model', ['stacey_kramers', None])
def test_legacy_correction_outputs_frozen_before_changes(model):
    fixture = legacy()
    frame = pd.DataFrame(fixture['input'])
    kw = dict(common_pb_model=model)
    if model is None:
        kw.update(fixture['fixed'])
    # Numeric companions were captured only after matching both original hashes.
    # Verify that provenance here, then compare floats rather than processor bits.
    references = json.loads((Path(__file__).parent/'fixtures/isoplotr/legacy_common_pb_values.json').read_text())
    for kind, function in [('204',apply_204pb_common_pb_correction),('all',apply_common_pb_corrections)]:
        if kind == 'all' and model is None:
            kw.update(common_pb207_pb206=15.4/18.2,common_pb206_pb208=18.2/38.1)
        result = function(frame, **kw)
        expected = pd.DataFrame({c: pd.Series(v['values'], dtype=v['dtype'])
                                 for c, v in references[str(model)+'_'+kind].items()})
        digest=hashlib.sha256(expected.to_json(double_precision=15,orient='split').encode()).hexdigest()
        assert digest == fixture['hashes'][str(model)+'_'+kind]
        exact=hashlib.sha256()
        for column in expected:
            array=expected[column].to_numpy()
            exact.update(column.encode());exact.update(str(array.dtype).encode())
            exact.update(json.dumps(array.tolist(),allow_nan=True).encode()
                         if array.dtype.kind in 'OU' else array.tobytes())
        assert exact.hexdigest()==fixture['byte_hashes'][str(model)+'_'+kind]
        # 1e-12 relative/absolute permits last-bit math-library differences,
        # retaining exact labels, dtypes, shapes and NaN positions.
        pd.testing.assert_frame_equal(result, expected, check_exact=False, rtol=1e-12, atol=1e-12)



def test_single_covariance_derivatives_and_snapshot():
    measured=MeasuredCommonPb([record()], extra_rel_1s_pct=1.)
    assert measured.resolved['cov'] == record()['cov']
    assert measured.resolved['mswd'] is None
    assert measured.to_dict() == MeasuredCommonPb.from_dict(measured.to_dict()).to_dict()
    gradient=np.array([-15.4/18.2**2,1/18.2,0])
    assert measured.ratio_sigma('r76')**2 == pytest.approx(gradient@np.array(record()['cov'])@gradient+(measured.r76*.01)**2)
    assert measured.anchor() == (measured.r76,measured.ratio_sigma('r76'))
    detached=measured.to_dict(); detached['records'][0]['r64']=1
    assert measured.records[0]['r64']==18.2


@pytest.mark.parametrize('cov', [[[1,2,0],[0,1,0],[0,0,1]], [[1,0,0],[0,0,0],[0,0,1]], [[1,0],[0,1]]])
def test_invalid_covariances_rejected(cov):
    r=record();r['cov']=cov
    with pytest.raises(ValueError): MeasuredCommonPb([r])


def test_multivariate_analytical_and_overdispersed():
    a=record(); b={**record(),'revision_id':'revision-b'}
    fit=combine_multivariate([a,b])
    np.testing.assert_allclose(fit['cov'], np.array(a['cov'])/2,rtol=1e-10)
    assert fit['mswd']==pytest.approx(0,abs=1e-25)
    assert fit['overdispersion_rel']==0
    b['r64']=24.;b['r74']=20.;b['r84']=45.
    fit=combine_multivariate([a,b])
    assert fit['overdispersion_rel']>0.05
    assert fit['mswd']>10


def test_measured_corrections_match_explicit_covariance():
    frame=pd.DataFrame(legacy()['input']);m=MeasuredCommonPb([record()])
    sigmas=np.sqrt(np.diag(m.covariance()))
    rho=tuple(m.covariance()[i,j]/(sigmas[i]*sigmas[j]) for i,j in ((0,1),(0,2),(1,2)))
    measured=apply_common_pb_corrections(frame,common_pb_model='measured',measured_common_pb=m)
    explicit=apply_common_pb_corrections(frame,common_pb_model=None,**legacy()['fixed'],
        common_pb207_pb206=m.r76,common_pb206_pb208=m.r68,
        common_pb207_pb206_1s=m.ratio_sigma('r76'),common_pb206_pb208_1s=m.ratio_sigma('r68'),
        common_pb206_pb204_1s=sigmas[0],common_pb207_pb204_1s=sigmas[1],common_pb208_pb204_1s=sigmas[2],common_pb_correlations=rho)
    pd.testing.assert_frame_equal(measured,explicit,check_exact=False,rtol=1e-12,atol=1e-14)
    assert measured.attrs['measured_common_pb']['records'][0]['revision_id']=='revision-a'


@pytest.mark.parametrize('convention',['positive','normal'])
def test_both_explicit_univariate_conventions_match_r(convention):
    from UPbRPy.common_pb_measured import (_combine_univariate_positive_isoplotr,
        _combine_univariate_normal_isoplotr)
    function=(_combine_univariate_positive_isoplotr if convention=='positive' else _combine_univariate_normal_isoplotr)
    fixture=json.loads((Path(__file__).parent/'fixtures/isoplotr/measured_means.json').read_text())
    for case in fixture['cases']:
        result=function(case['values'],case['sigmas'])
        for key,value in case[convention].items():
            assert result[key]==pytest.approx(value,rel=1e-8,abs=0.)


@pytest.mark.parametrize('index',range(6))
def test_anchored_tw_models_match_isoplotr(index):
    from UPbRPy.regression import Anchor,fit_discordia
    fixture=json.loads((Path(__file__).parent/'fixtures/isoplotr/measured_anchors.json').read_text())
    x,sx,y,sy,rho=np.array(fixture['input']).T
    ref=fixture['references'][index]
    fit=fit_discordia(x,y,sx,sy,rho,model=ref['model'],anchor=Anchor('common_pb',.86,ref['sigma']))
    # Compare the public one-sigma report from concordia(..., oerr=1),
    # including its model-1 expanded errors when present.
    actual=dict(age=fit.lower.age_ma,reported_age_1s=fit.lower.sigma_ma,
        r76=fit.common_pb_76,reported_r76_1s=fit.common_pb_76_sigma,mswd=fit.line.mswd)
    for key,value in actual.items():assert value==pytest.approx(ref[key],rel=1e-6,abs=0.)
    assert fit.line.df==ref['df']


def test_weighted_anchor_uses_actual_positive_isoplotr():
    from UPbRPy.common_pb_measured import combine_univariate_isoplotr,derived_ratios
    a=record();b={**record(),'revision_id':'revision-b','r74':16.8}
    m=MeasuredCommonPb([a,b],combine='weighted_mean',extra_rel_1s_pct=.3)
    inputs=[derived_ratios(np.array([r[k] for k in ('r64','r74','r84')]),np.array(r['cov'])) for r in [a,b]]
    mean=combine_univariate_isoplotr([r['r76'] for r in inputs],[r['r76_1s'] for r in inputs])
    assert m.anchor()==pytest.approx((mean['mean'],np.hypot(mean['sigma'],mean['mean']*.003)))
    assert m.resolved['overdispersion_76']==mean['overdispersion']
    assert MeasuredCommonPb.from_dict(json.loads(json.dumps(m.to_dict()))).to_dict()==m.to_dict()


@pytest.mark.parametrize('index',range(6))
def test_low_scatter_anchored_cases_with_stable_r_optimizer(index):
    from UPbRPy.regression import Anchor,fit_discordia
    f=json.loads((Path(__file__).parent/'fixtures/isoplotr/measured_anchors_low_scatter.json').read_text())
    x,sx,y,sy,rho=np.array(f['input']).T;r=f['references'][index]
    q=fit_discordia(x,y,sx,sy,rho,model=r['model'],anchor=Anchor('common_pb',.86,r['sigma']))
    actual=dict(age=q.lower.age_ma,age_1s=q.lower.sigma_ma,r76=q.common_pb_76,r76_1s=q.common_pb_76_sigma,mswd=q.line.mswd)
    for k,v in actual.items():assert v==pytest.approx(r[k],rel=1e-6,abs=0.)


@pytest.mark.parametrize('index',range(6))
def test_changed_benchmark_anchors_against_independent_r(index):
    from benchmarks.fit_timing import mixtures,ANCHORS
    from UPbRPy.regression import fit_discordia
    cases=json.loads((Path(__file__).parent/'fixtures/isoplotr/benchmark_measured_anchors.json').read_text())
    c=cases[index];r=c['reference']
    f=fit_discordia(*mixtures(30,c['space']),space=c['space'],model=c['model'],
        anchor=ANCHORS['common±' if c['sigma'] else 'common'])
    actual=dict(age=f.lower.age_ma,age_1s=f.lower.sigma_ma,r76=f.common_pb_76,
                r76_1s=f.common_pb_76_sigma,mswd=f.line.mswd)
    if c['model']==3:
        actual.update(dispersion=f.line.dispersion,dispersion_1s=f.line.dispersion_sigma)
    # Independent R references validate the corrected baseline cases strictly.
    for key,value in actual.items():
        assert value==pytest.approx(r[key],rel=1e-6,abs=1e-12)

