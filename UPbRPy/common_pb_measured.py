"""Pinned measured common-Pb compositions and covariance propagation.

Covariances are absolute one-sigma, ordered 206/204, 207/204, 208/204.
No database or graphical dependencies are used here.
"""
from dataclasses import dataclass, field
from copy import deepcopy

import numpy as np
from scipy.optimize import minimize_scalar


def _composition(record):
    values = np.array([record[k] for k in ('r64', 'r74', 'r84')], dtype=float)
    cov = np.asarray(record['cov'], dtype=float)
    if not np.all(np.isfinite(values)) or np.any(values <= 0):
        raise ValueError('Common-Pb ratios must be finite and positive.')
    if cov.shape != (3, 3) or not np.all(np.isfinite(cov)):
        raise ValueError('Common-Pb covariance must be a finite 3 by 3 matrix.')
    if not np.allclose(cov, cov.T, rtol=1e-12, atol=0):
        raise ValueError('Common-Pb covariance must be symmetric.')
    try:
        np.linalg.cholesky(cov)
    except np.linalg.LinAlgError as error:
        raise ValueError('Common-Pb covariance must be positive definite.') from error
    return values, cov


def derived_ratios(values, cov):
    """Return 207/206 and 206/208 with propagated absolute one-sigma errors."""
    a, b, c = values
    g76 = np.array([-b/a**2, 1/a, 0.])
    g68 = np.array([1/c, 0., -a/c**2])
    return dict(r76=float(b/a), r76_1s=float(np.sqrt(g76 @ cov @ g76)),
                r68=float(a/c), r68_1s=float(np.sqrt(g68 @ cov @ g68)))


def combine_multivariate(records):
    """Iterated GLS with one relative overdispersion term (contract D.2)."""
    if not records:
        raise ValueError('Select at least one measured composition.')
    pairs = [_composition(r) for r in records]
    x, covs = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    n = len(x)

    def gls(omega):
        mu = x.mean(axis=0)
        for _ in range(500):
            matrices = covs + np.diag((omega*mu)**2)
            weights = np.linalg.inv(matrices)
            covariance = np.linalg.inv(weights.sum(axis=0))
            new = covariance @ np.einsum('nij,nj->i', weights, x)
            if np.max(np.abs(new-mu)/np.maximum(np.abs(mu), 1.)) < 1e-13:
                mu = new
                break
            mu = new
        else:
            raise ValueError('Measured common-Pb GLS did not converge.')
        matrices = covs + np.diag((omega*mu)**2)
        weights = np.linalg.inv(matrices)
        covariance = np.linalg.inv(weights.sum(axis=0))
        residual = x-mu
        objective = np.linalg.slogdet(matrices)[1].sum() + np.einsum('ni,nij,nj', residual, weights, residual)
        return mu, covariance, float(objective)

    mu0, cov0, _ = gls(0.)
    mswd = None if n == 1 else float(np.einsum('ni,nij,nj', x-mu0, np.linalg.inv(covs), x-mu0)/(3*(n-1)))
    omega = 0.
    mu, cov = x[0].copy(), covs[0].copy()
    if n > 1:
        upper = max(.01, 4*float(np.max(np.std(x, axis=0)/np.mean(x, axis=0))))
        while gls(upper*2)[2] < gls(upper)[2]:
            upper *= 2
            if upper > 1e6:
                raise ValueError('Cannot bound common-Pb overdispersion.')
        fit = minimize_scalar(lambda w: gls(w)[2], bounds=(0., upper), method='bounded', options={'xatol': 1e-13})
        omega = float(fit.x) if fit.fun < gls(0.)[2] else 0.
        mu, cov, _ = gls(omega)
    result = dict(zip(('r64', 'r74', 'r84'), map(float, mu)))
    result.update(cov=cov.tolist(), n=n, mswd=mswd, overdispersion_rel=omega,
                  overdispersion_76=0.)
    result.update(derived_ratios(mu, cov))
    return result


@dataclass
class MeasuredCommonPb:
    """Contract C snapshot, including immutable revision identities and values."""
    records: list[dict]
    combine: str = 'single'
    resolved: dict = field(default_factory=dict)
    extra_rel_1s_pct: float = 0.
    source: str = field(default='measured', init=False)

    def __post_init__(self):
        self.records = deepcopy(self.records)
        if self.combine not in {'single', 'weighted_mean'}:
            raise ValueError('combine must be single or weighted_mean.')
        if not self.records or (self.combine == 'single' and len(self.records) != 1):
            raise ValueError('single requires exactly one measured record.')
        if not np.isfinite(self.extra_rel_1s_pct) or self.extra_rel_1s_pct < 0:
            raise ValueError('Extra relative uncertainty must be finite and nonnegative.')
        ids = []
        for record in self.records:
            for key in ('revision_id', 'content_hash', 'label', 'sample_id'):
                if not isinstance(record.get(key), str) or not record[key]:
                    raise ValueError(f'Measured record requires {key}.')
            values, covariance = _composition(record)
            record['cov'] = covariance.tolist()
            record.update(zip(('r64','r74','r84'),map(float,values)))
            ids.append(record['revision_id'])
        if len(set(ids)) != len(ids):
            raise ValueError('A measured revision cannot be selected twice.')
        # Recompute from the pinned inputs: stale or edited derived values must
        # never override the authoritative composition and covariance.
        self.resolved = combine_multivariate(self.records)
        if len(self.records) > 1:
            ratios = [derived_ratios(*_composition(r)) for r in self.records]
            anchor = combine_univariate_isoplotr([r['r76'] for r in ratios], [r['r76_1s'] for r in ratios])
            self.resolved['overdispersion_76'] = anchor['overdispersion']

    @property
    def r76(self):
        return self.resolved['r76']

    @property
    def r68(self):
        return self.resolved['r68']

    @property
    def r76_1s(self):
        return self.resolved['r76_1s']

    @property
    def r68_1s(self):
        return self.resolved['r68_1s']

    def ratio_sigma(self, ratio):
        """Derived ratio sigma plus the independent user uncertainty."""
        return float(np.hypot(self.resolved[ratio+'_1s'], self.resolved[ratio]*self.extra_rel_1s_pct/100))

    def covariance(self):
        """Three-ratio covariance with independent extra ratio variances."""
        values, cov = _composition(self.resolved)
        return cov + np.diag((values*self.extra_rel_1s_pct/100)**2)

    def anchor(self):
        """Return the univariate 207/206 mean and one-sigma anchor error."""
        if len(self.records) == 1:
            return self.r76, self.ratio_sigma('r76')
        ratios = [derived_ratios(*_composition(r)) for r in self.records]
        result = combine_univariate_isoplotr([r['r76'] for r in ratios], [r['r76_1s'] for r in ratios])
        return result['mean'], float(np.hypot(result['sigma'], result['mean']*self.extra_rel_1s_pct/100))

    def to_dict(self):
        """Return a detached, JSON-safe contract C snapshot."""
        return deepcopy(dict(source=self.source, records=self.records, combine=self.combine,
                             resolved=self.resolved, extra_rel_1s_pct=float(self.extra_rel_1s_pct)))

    @classmethod
    def from_dict(cls, value):
        """Validate and resolve a pinned contract C snapshot."""
        if value.get('source') != 'measured':
            raise ValueError('Measured composition source must be measured.')
        return cls(records=value['records'], combine=value['combine'],
                   resolved=value.get('resolved', {}), extra_rel_1s_pct=value.get('extra_rel_1s_pct', 0.))


def combine_univariate_isoplotr(values, sigmas):
    """Reproduce IsoplotR 6.6 positive-input random-effects weightedmean.

    The R function uses log ratios and relative one-sigma errors for positive
    inputs. This differs from the absolute-normal wording in contract D.1;
    see docs/measured_common_pb.md and the separately labelled R references.
    Outlier detection is disabled and errors include fitted overdispersion.
    """
    return _combine_univariate_positive_isoplotr(values, sigmas)


def _continuous_mixture_isoplotr(values, sigmas):
    """Port central.R continuous_mixture's 30 Galbraith iterations.

    IsoplotR reports the inverse sum of weights, including overdispersion,
    and uses the previous iteration's weights for its returned standard error.
    """
    x=np.asarray(values,dtype=float);s=np.asarray(sigmas,dtype=float)
    if x.ndim!=1 or s.shape!=x.shape or not x.size or not np.isfinite(x).all() or not np.isfinite(s).all() or np.any(s<=0):
        raise ValueError('Values and sigmas must be finite matching vectors with positive sigmas.')
    if x.size==1:return dict(mean=float(x[0]),sigma=float(s[0]),overdispersion=0.,mswd=None)
    if np.unique(x).size==1:
        omega=0.;weights=1/s**2;mu=x[0]
    else:
        omega=float(np.std(x,ddof=1))
        for _ in range(30):
            weights=1/(omega**2+s**2)
            mu=np.sum(weights*x)/np.sum(weights)
            kappa=np.log(omega)
            def equation(k):
                w=1/(np.exp(k)**2+s*s)
                return (1-np.sum((w*(x-mu))**2)/np.sum(w))**2
            optimum=_r_optimize(equation,kappa-3,kappa+3)
            omega=float(np.exp(optimum))
    ordinary=np.sum(x/s**2)/np.sum(1/s**2)
    mswd=float(np.sum(((x-ordinary)/s)**2)/(x.size-1))
    return dict(mean=float(mu),sigma=float(1/np.sqrt(np.sum(weights))),overdispersion=omega,mswd=mswd)


def _combine_univariate_normal_isoplotr(values,sigmas):
    """Contract D.1 absolute-normal model (distinct from positive weightedmean)."""
    return _continuous_mixture_isoplotr(values,sigmas)


def _combine_univariate_positive_isoplotr(values,sigmas):
    """Actual positive-input weightedmean(random.effects=TRUE), IsoplotR 6.6."""
    x=np.asarray(values,dtype=float);s=np.asarray(sigmas,dtype=float)
    if x.size==0 or np.any(x<=0):raise ValueError('Positive ratios are required.')
    fit=_continuous_mixture_isoplotr(np.log(x),s/x)
    mean=float(np.exp(fit['mean']))
    fit.update(mean=mean,sigma=mean*fit['sigma'],overdispersion=mean*fit['overdispersion'])
    # IsoplotR central.default uses this subtractive expression verbatim.
    z=np.log(x);rel=s/x
    fit['mswd']=float((np.sum((z/rel)**2)-np.sum(z/rel**2)**2/np.sum(1/rel**2))/(x.size-1)) if x.size>1 else None
    return fit


def _r_optimize(function, lower, upper):
    """Brent search with R optimize's double precision and default tolerance."""
    from math import sqrt, copysign
    golden=(3-sqrt(5))/2
    a,b=lower,upper
    x=w=v=a+golden*(b-a)
    fx=fw=fv=function(x)
    d=e=0.
    eps=sqrt(np.finfo(float).eps)
    tolerance=np.finfo(float).eps**.25/3
    for _ in range(1000):
        midpoint=(a+b)/2
        tol=eps*abs(x)+tolerance
        if abs(x-midpoint)<=2*tol-(b-a)/2:return x
        if abs(e)>tol:
            r=(x-w)*(fx-fv);q=(x-v)*(fx-fw)
            p=(x-v)*q-(x-w)*r;q=2*(q-r)
            if q>0:p=-p
            else:q=-q
            previous=e;e=d
            if abs(p)<abs(.5*q*previous) and p>q*(a-x) and p<q*(b-x):
                d=p/q
                candidate=x+d
                if candidate-a<2*tol or b-candidate<2*tol:d=copysign(tol,midpoint-x)
            else:
                e=(a-x) if x>=midpoint else (b-x);d=golden*e
        else:
            e=(a-x) if x>=midpoint else (b-x);d=golden*e
        candidate=x+d if abs(d)>=tol else x+copysign(tol,d)
        fc=function(candidate)
        if fc<=fx:
            if candidate>=x:a=x
            else:b=x
            v,fv=w,fw;w,fw=x,fx;x,fx=candidate,fc
        else:
            if candidate<x:a=candidate
            else:b=candidate
            if fc<=fw or w==x:v,fv=w,fw;w,fw=candidate,fc
            elif fc<=fv or v==x or v==w:v,fv=candidate,fc
    raise ValueError('IsoplotR scalar search did not converge.')
