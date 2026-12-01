"""Read-only compilation rows, provenance, filtering and data-only CSV export."""
from dataclasses import dataclass, field
import csv
import io
import json
import math

import pandas as pd

PALETTE = ('#0072B2', '#D55E00', '#009E73', '#CC79A7', '#E69F00', '#56B4E9', '#000000', '#F0E442')
AGES = ('208Pb/232Th_age', '207Pb/235U_age', '206Pb/238U_age', '207Pb/206Pb_age',
        '207Pb_corrected_age', '208Pb_corrected_age', 'preferred_date')
BASIS_FIELDS = ('primary_reference_material', 'secondary_reference_material', 'decay_constants',
                'uncertainty', 'common_pb', 'tracer', 'blank_model')


def object_value(value):
    """Decode stored JSON without evaluating engine text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def number(value):
    if isinstance(value, bool) or value is None or value == '':
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def recorded(value):
    return 'not recorded' if value is None or value == '' else json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else str(value)


def basis_of(*sources):
    merged = {}
    for source in sources:
        merged.update(object_value(source))
        merged.update(object_value(source.get('parameter_document')))
        merged.update(object_value(source.get('provenance')))
        merged.update(object_value(source.get('basis')))
    merged.setdefault('primary_reference_material', {k: merged[k] for k in ('primary_68_standard', 'primary_76_standard', 'primary_82_standard') if merged.get(k)} or None)
    merged.setdefault('secondary_reference_material', merged.get('secondary_standards'))
    return {key: merged.get(key, merged.get('constants_version') if key == 'decay_constants' else
                             merged.get('uncertainty_level', 'internal' if merged.get('internal_available') is True else None) if key == 'uncertainty' else
                             merged.get('spike_version_id') if key == 'tracer' else None)
            for key in BASIS_FIELDS}


@dataclass
class Dataset:
    """A saved dataset reference plus stored rows; never a reduction or a fit."""
    ref: dict
    rows: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _positions: dict[str, int] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self.ref['style'] = dict(self.ref.get('style') or {})

    @property
    def key(self):
        return f"{self.ref['kind']}:{self.ref['ref_id']}"

    @property
    def label(self):
        return self.ref.get('label') or self.ref['ref_id']

    @property
    def color(self):
        return PALETTE[self.ref.get('style', {}).get('color_index', 0) % len(PALETTE)]

    @property
    def marker(self):
        return {'circle': 'o', 'square': 's', 'triangle': 't', 'diamond': 'd', 'cross': '+'}.get(
            self.ref.get('style', {}).get('marker'), 's' if self.ref['kind'].startswith('tims') else 'o')

    def add(self, raw, metadata=None, *, tims=False):
        """Preserve stored values and attach dataset and source identities to every point."""
        metadata = metadata or {}
        values = {**object_value(raw.get('canonical_results')), **raw}
        row = {**values}
        for isotope, code in (('208Pb/232Th', '82'), ('206Pb/238U', '68'), ('207Pb/235U', '75'), ('207Pb/206Pb', '76')):
            for suffix in ('', '_no_calibration', '_with_calibration', '_sys'):
                age = f'{isotope}_age{suffix}'
                err = f'{isotope}_age_2e{suffix}'
                row[age] = number(values.get(age, values.get(isotope + ' date' + suffix)))
                row[err] = number(values.get(err, values.get(isotope + ' date ±' + suffix)))
            if tims:
                row[isotope + '_age'] = number(values.get(f'date{code}_ma', row[isotope + '_age']))
                row[isotope + '_age_2e'] = number(values.get(f'date{code}_2s_ma', row[isotope + '_age_2e']))
                ratio = number(values.get(f'ratio{code}', values.get(isotope)))
                pct = number(values.get(f'ratio{code}_2s_pct'))
                row[isotope] = ratio
                row[isotope + '_2e'] = abs(ratio)*pct/100 if ratio is not None and pct is not None else number(values.get(isotope + '_2e'))
        if tims:
            row['err_corr'] = number(values.get('rho75_68', values.get('corr. coef. 7/5-6/8', values.get('err_corr'))))
            # Coordinate geometry only, with covariance transformed from the stored Wetherill values.
            r68, e68 = row.get('206Pb/238U'), row.get('206Pb/238U_2e')
            r75, e75 = row.get('207Pb/235U'), row.get('207Pb/235U_2e')
            if r68 and r68 > 0:
                row['238U/206Pb'] = 1/r68
                row['238U/206Pb_2e'] = e68/(r68*r68) if e68 is not None else None
                r76 = row.get('207Pb/206Pb')
                e76 = row.get('207Pb/206Pb_2e')
                rho = row.get('err_corr')
                if all(v is not None and v != 0 for v in (r75, e75, e68, r76, e76)) and rho is not None:
                    row['tw_rho'] = (r76/r68*(e68/r68)**2-r76/r75/(r68*r68)*rho*e75*e68)/(row['238U/206Pb_2e']*e76)
        identity = str(raw.get('id') or raw.get('acquisition_id') or raw.get('spot_name') or raw.get('label') or len(self.rows))
        row.update(dataset_key=self.key, dataset=self.label, source_point_id=identity,
                   source_name=raw.get('session_key') or metadata.get('session_key') or metadata.get('run_name') or self.label,
                   method='TIMS' if tims else 'LA-ICP-MS',
                   analysis_date=raw.get('session_started_at') or metadata.get('acquired_at') or metadata.get('started_at'),
                   instrument=metadata.get('instrument') or raw.get('instrument') or 'not recorded',
                   sample_id=raw.get('sample_id') or metadata.get('sample_id'),
                   sample=raw.get('sample_name') or metadata.get('sample_name') or raw.get('sample') or metadata.get('sample_id') or raw.get('sample_id') or 'not recorded',
                   analysis=raw.get('label') or raw.get('spot_name') or metadata.get('name') or raw.get('fraction_id') or identity,
                   spot_name=f'{self.key}:{identity}',
                   basis=basis_of(metadata, object_value(raw.get('settings_canonical_json')), object_value(raw.get('canonical_results')), raw))
        row.setdefault('err_corr', None)
        row.setdefault('tw_rho', None)
        if isinstance(row['instrument'], dict):
            row['instrument'] = row['instrument'].get('name') or row['instrument'].get('model') or recorded(row['instrument'])
        row['disc%'] = number(values.get('disc%', values.get('% disc', values.get('discordance_percent'))))
        row['accepted'] = next((values[k] for k in ('accepted', 'is_accepted', 'preferred_date_pass') if isinstance(values.get(k), bool)), None)
        if identity in self._positions:
            self.rows[self._positions[identity]] = row
        else:
            self._positions[identity] = len(self.rows)
            self.rows.append(row)

    def filtered(self):
        f = self.ref['filters']
        return [r for r in self.rows if
                (not f.get('accepted_only') or r['accepted'] is True)
                and (r['accepted'] is not False or f.get('show_rejected_grey', False))
                and (f.get('disc_max_pct') is None or r['disc%'] is not None and abs(r['disc%']) <= f['disc_max_pct'])
                and (not self.ref.get('sample_ids') or str(r.get('sample_id') or '') in self.ref['sample_ids'])]


def basis_warnings(rows):
    """Describe incompatible or missing bases before a pooled fit is requested."""
    warnings = []
    labels = {'primary_reference_material': 'Primary reference materials', 'secondary_reference_material': 'Secondary reference materials',
              'decay_constants': 'Decay constants', 'uncertainty': 'Uncertainty levels', 'common_pb': 'Common Pb models',
              'tracer': 'TIMS tracers', 'blank_model': 'Blank models'}
    for key in BASIS_FIELDS:
        values = {recorded(r['basis'].get(key)) for r in rows}
        if len(values) > 1:
            warnings.append(labels[key] + ' differ between points or datasets.')
        if 'not recorded' in values and key in BASIS_FIELDS[:4]:
            warnings.append(labels[key] + ' are not recorded for some points; compatibility cannot be checked.')
    return warnings


def level_frame(rows, level):
    """Use explicit stored uncertainty branches; never relabel unknown errors."""
    result = []
    suffix = '_no_calibration' if level == 'internal' else '_with_calibration'
    for source in rows:
        row = dict(source)
        explicit = source['basis'].get('uncertainty') in ({'internal', 'analytical'} if level == 'internal' else {'with_systematics'})
        for key in source:
            if '_2e' in key or key in {'err_corr', 'tw_rho'}:
                if not key.endswith(('_no_calibration', '_with_calibration', '_with_systematics', '_sys')):
                    branch_key = key + suffix if level == 'internal' else key + '_with_systematics'
                    branch = number(source.get(branch_key))
                    if level == 'with_systematics' and key.endswith('_age_2e'):
                        branch = number(source.get(key + '_sys')) if branch is None else branch
                    row[key] = branch if branch is not None else number(source.get(key)) if explicit else None
                    row[key + suffix] = row[key]
        result.append(row)
    return pd.DataFrame(result)


def export_csv(datasets, level):
    """Export stored data and per-source footnotes, without fit rows or records."""
    out = io.StringIO(newline='')
    writer = csv.writer(out)
    identity = ['dataset', 'dataset_key', 'source_name', 'source_point_id', 'method', 'analysis_date', 'instrument', 'sample', 'analysis', 'accepted']
    dates = [part for age in AGES for part in (age, age+'_2e', age+'_2e_no_calibration', age+'_2e_with_calibration', age+'_2e_sys')]
    rows = [r for d in datasets if d.ref.get('visible', True) for r in d.filtered()]
    extra = sorted({k for r in rows for k, v in r.items() if isinstance(v, (str, int, float, bool)) and k not in identity + dates and k not in {'canonical_results', 'settings_canonical_json', 'canonical_row', 'spot_name'} and 'fit' not in k.lower() and not k.startswith('weighted_mean')})
    columns = identity + dates + extra
    writer.writerow(columns)
    for row in rows:
        writer.writerow([row.get(k) for k in columns])
    writer.writerow([])
    writer.writerow([f'Dates in Ma; errors absolute 2σ. Viewing level: {level}. Stored values only; unavailable ages are blank. Preferred dates retain the fixed 1000 Ma rule.'])
    for dataset in datasets:
        bases = {json.dumps(r['basis'], sort_keys=True) for r in dataset.rows}
        sources = sorted({recorded(r['source_name']) for r in dataset.rows})
        writer.writerow([f'{dataset.label} [{dataset.key}]; source session/run: {", ".join(sources) or "not recorded"}; method: {"TIMS" if dataset.ref["kind"].startswith("tims") else "LA-ICP-MS"}; filters: {json.dumps(dataset.ref["filters"], sort_keys=True)}'])
        for basis in sorted(bases):
            writer.writerow([dataset.label + ': ' + '; '.join(f'{key}: {recorded(value)}' for key, value in json.loads(basis).items())])
    return out.getvalue()
